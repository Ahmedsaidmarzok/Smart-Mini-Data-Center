"""
Project Name: SmartMiniDataCenter
File Name: SCRUM-26_Test_Metric_Catalog_Resilience.py
Related SCRUM ID: SCRUM-26
Purpose: Comprehensive resilience, caching, TTL lifecycle, and error handling tests for MetricCatalog.
Main Responsibilities:
    - Test cold-start fallback to baseline seed rules when DB is unreachable.
    - Test initial loading and parsing of dbo.MetricDefinition records from SQL Server mock.
    - Test cache hits prior to TTL expiration without accessing database.
    - Test TTL expiration transitioning state to AUTHORITATIVE_STALE.
    - Test stale-while-revalidate behavior during temporary database outage.
    - Test maximum permitted stale cache age expiration raising MetricCatalogExpiredError.
    - Test rejection of conflicting bounds (MinValid > MaxValid) preserving existing cache.
    - Test rejection of duplicate MetricCode records preserving existing cache.
Related Modules or Dependencies:
    - unittest, time, typing, unittest.mock
    - persistence.SCRUM-24_Metric_Catalog, tests.fixtures
Related SCRUM Tickets:
    - SCRUM-24 (SQL Server Persistence): SUT MetricCatalog lifecycle.
    - SCRUM-25 (Validation Engine): Consumers of cached metric bounds.
    - SCRUM-26 (Test Fixtures): Integration test infrastructure and DeterministicClock.
"""

import os
import shutil
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from decimal import Decimal
from unittest.mock import MagicMock

_AGENT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if _AGENT_ROOT not in sys.path:
    sys.path.insert(0, _AGENT_ROOT)

import validation
import persistence
import tests.fixtures as fixtures

from validation import ValidatedReading, ValidatedMeasurement
from persistence import (
    MetricCatalog,
    CatalogState,
    MetricCatalogExpiredError,
    MetricDefinitionConflictError,
    MetricResolutionError,
    RetryableMetricCatalogError,
    SQLServerWriter,
    TransactionManager,
    RetryHandler,
    QueueManager,
)
from tests.fixtures import (
    DeterministicClock,
    MockSQLServerDatabase,
    MockSQLConnection,
    make_test_validated_reading,
)


class TestMetricCatalogResilience(unittest.TestCase):
    """Test suite verifying MetricCatalog caching, stale-while-revalidate, and boundary validation."""

    def setUp(self):
        self.clock = DeterministicClock(initial_timestamp=1700000000.0)
        self.db = MockSQLServerDatabase()
        self.conn = MockSQLConnection(self.db)
        self.cursor = self.conn.cursor()

    def test_cold_start_fallback_to_seeds(self):
        """On cold start without database, catalog falls back to baseline domain bounds but NEVER guesses MetricId."""
        catalog = MetricCatalog(ttl_seconds=300.0, max_stale_age_seconds=3600.0)

        self.assertEqual(catalog.state, CatalogState.COLD_SEED_FALLBACK)
        self.assertTrue(catalog.is_stale())

        # CRITICAL SAFETY REQUIREMENT: Must NEVER generate synthetic or guessed MetricId values on cold start!
        self.assertIsNone(catalog.get_metric_id("CPU_PERCENT"))
        self.assertIsNone(catalog.get_metric_id("RAM_PERCENT"))
        self.assertIsNone(catalog.get_metric_id("DISK_PERCENT"))
        self.assertIsNone(catalog.get_metric_id("NET_SENT_BYTES"))
        self.assertIsNone(catalog.get_metric_id("NET_RECV_BYTES"))
        self.assertIsNone(catalog.get_metric_id("GPU_PERCENT"))
        self.assertIsNone(catalog.get_metric_id("GPU_MEM_PERCENT"))
        self.assertIsNone(catalog.get_metric_id("UNKNOWN_METRIC"))

        # Validation rules must still match seeded domain bounds
        rules = catalog.get_validation_rules()
        self.assertIn("CPU_PERCENT", rules)
        self.assertEqual(rules["CPU_PERCENT"].min_valid, 0.0)
        self.assertEqual(rules["CPU_PERCENT"].max_valid, 100.0)

    def test_initial_load_from_database(self):
        """Successful load from database populates cache and sets AUTHORITATIVE_FRESH state."""
        with self.clock.patch_time():
            catalog = MetricCatalog(ttl_seconds=300.0, max_stale_age_seconds=3600.0)
            success = catalog.refresh_from_database(self.cursor)

            self.assertTrue(success)
            self.assertEqual(catalog.state, CatalogState.AUTHORITATIVE_FRESH)
            self.assertFalse(catalog.is_stale())

            # Verified against seeded mock database
            self.assertEqual(catalog.get_metric_id("CPU_PERCENT"), 1)
            rec = catalog.get_metric_record("CPU_PERCENT")
            self.assertIsNotNone(rec)
            self.assertEqual(rec.metric_code, "CPU_PERCENT")
            self.assertEqual(rec.category, "CPU")
            self.assertEqual(rec.unit, "%")
            self.assertEqual(rec.min_valid, 0.0)
            self.assertEqual(rec.max_valid, 100.0)

    def test_cache_hits_before_ttl(self):
        """Requests before TTL expiration do not consider the cache stale."""
        with self.clock.patch_time():
            catalog = MetricCatalog(ttl_seconds=300.0, max_stale_age_seconds=3600.0)
            catalog.refresh_from_database(self.cursor)

            self.assertEqual(catalog.state, CatalogState.AUTHORITATIVE_FRESH)
            self.assertFalse(catalog.is_stale())

            # Advance time by 150 seconds (well within 300s TTL)
            self.clock.advance(150.0)

            self.assertEqual(catalog.state, CatalogState.AUTHORITATIVE_FRESH)
            self.assertFalse(catalog.is_stale())
            self.assertEqual(catalog.get_metric_id("CPU_PERCENT"), 1)

    def test_ttl_expiration_transitions_to_authoritative_stale(self):
        """Advancing past TTL transitions state to AUTHORITATIVE_STALE, but still serves data."""
        with self.clock.patch_time():
            catalog = MetricCatalog(ttl_seconds=300.0, max_stale_age_seconds=3600.0)
            catalog.refresh_from_database(self.cursor)

            # Advance past TTL (301 seconds)
            self.clock.advance(301.0)

            self.assertTrue(catalog.is_stale())
            self.assertEqual(catalog.state, CatalogState.AUTHORITATIVE_STALE)

            # Stale cache must still serve IDs without errors (stale-while-revalidate)
            self.assertEqual(catalog.get_metric_id("CPU_PERCENT"), 1)

    def test_stale_while_revalidate_during_database_outage(self):
        """During DB outage when cache is stale, old cache is retained and continues serving."""
        with self.clock.patch_time():
            catalog = MetricCatalog(ttl_seconds=300.0, max_stale_age_seconds=3600.0)
            catalog.refresh_from_database(self.cursor)

            # Advance past TTL
            self.clock.advance(500.0)
            self.assertEqual(catalog.state, CatalogState.AUTHORITATIVE_STALE)

            # Simulate DB outage
            failing_cursor = MagicMock()
            failing_cursor.execute.side_effect = RuntimeError("TCP Connection dropped by server")

            success = catalog.refresh_from_database(failing_cursor)
            self.assertFalse(success)

            # Catalog remains in stale state and continues returning valid IDs
            self.assertEqual(catalog.state, CatalogState.AUTHORITATIVE_STALE)
            self.assertEqual(catalog.get_metric_id("CPU_PERCENT"), 1)

    def test_refresh_after_ttl_restores_authoritative_fresh(self):
        """When DB is available again after TTL expiration, refresh restores AUTHORITATIVE_FRESH."""
        with self.clock.patch_time():
            catalog = MetricCatalog(ttl_seconds=300.0, max_stale_age_seconds=3600.0)
            catalog.refresh_from_database(self.cursor)

            self.clock.advance(400.0)
            self.assertEqual(catalog.state, CatalogState.AUTHORITATIVE_STALE)

            # DB recovers and refresh succeeds
            success = catalog.refresh_from_database(self.cursor)
            self.assertTrue(success)
            self.assertEqual(catalog.state, CatalogState.AUTHORITATIVE_FRESH)
            self.assertFalse(catalog.is_stale())

    def test_max_permitted_cache_age_expiration(self):
        """When cache age exceeds max_stale_age_seconds, state becomes EXPIRED and raises error."""
        with self.clock.patch_time():
            catalog = MetricCatalog(ttl_seconds=300.0, max_stale_age_seconds=3600.0)
            catalog.refresh_from_database(self.cursor)

            # Advance past max_stale_age_seconds (3601 seconds)
            self.clock.advance(3601.0)

            self.assertEqual(catalog.state, CatalogState.EXPIRED)
            self.assertTrue(catalog.is_stale())

            # Lookups must now raise MetricCatalogExpiredError to prevent unvalidated ingestion
            with self.assertRaises(MetricCatalogExpiredError) as ctx:
                catalog.get_metric_id("CPU_PERCENT")
            self.assertIn("exceeded maximum allowed stale threshold", str(ctx.exception))

    def test_conflicting_bounds_rejected_and_cache_preserved(self):
        """Corrupted/conflicting bounds (MinValid > MaxValid) abort refresh and preserve cache."""
        with self.clock.patch_time():
            catalog = MetricCatalog(ttl_seconds=300.0, max_stale_age_seconds=3600.0)
            catalog.refresh_from_database(self.cursor)

            # Mock DB returning invalid row: MinValid 100.0 > MaxValid 50.0
            bad_cursor = MagicMock()
            bad_cursor.fetchall.return_value = [
                (1, "CPU_PERCENT", "CPU", "CPU", "%", "DECIMAL", 100.0, 50.0, 1),
            ]

            success = catalog.refresh_from_database(bad_cursor)
            self.assertFalse(success)

            # Old cache is preserved
            rec = catalog.get_metric_record("CPU_PERCENT")
            self.assertEqual(rec.min_valid, 0.0)
            self.assertEqual(rec.max_valid, 100.0)

    def test_duplicate_metric_code_rejected_and_cache_preserved(self):
        """Duplicate MetricCode rows from database abort refresh and preserve cache."""
        with self.clock.patch_time():
            catalog = MetricCatalog(ttl_seconds=300.0, max_stale_age_seconds=3600.0)
            catalog.refresh_from_database(self.cursor)

            # Mock DB returning duplicate metric code
            bad_cursor = MagicMock()
            bad_cursor.fetchall.return_value = [
                (1, "CPU_PERCENT", "CPU 1", "CPU", "%", "DECIMAL", 0.0, 100.0, 1),
                (2, "CPU_PERCENT", "CPU 2", "CPU", "%", "DECIMAL", 0.0, 100.0, 1),
            ]

            success = catalog.refresh_from_database(bad_cursor)
            self.assertFalse(success)

            # Old cache is preserved
            self.assertEqual(catalog.get_metric_id("CPU_PERCENT"), 1)

    def test_empty_metric_definitions_table_retains_cache(self):
        """If dbo.MetricDefinition returns 0 active rows, refresh aborts and retains cache."""
        with self.clock.patch_time():
            catalog = MetricCatalog(ttl_seconds=300.0, max_stale_age_seconds=3600.0)
            catalog.refresh_from_database(self.cursor)

            empty_cursor = MagicMock()
            empty_cursor.fetchall.return_value = []

            success = catalog.refresh_from_database(empty_cursor)
            self.assertFalse(success)
            self.assertEqual(catalog.get_metric_id("CPU_PERCENT"), 1)

    def test_catalog_unavailable_at_startup_enqueues_dlq_no_guessed_ids(self):
        """When MetricCatalog cannot load from DB at startup, writer refuses guessed IDs and enqueues to DLQ."""
        td = tempfile.mkdtemp()
        try:
            q_file = os.path.join(td, "cold_catalog_dlq.jsonl")
            queue_mgr = QueueManager(queue_file_path=q_file)
            tx_mgr = TransactionManager(connection_factory=lambda: MockSQLConnection(self.db))
            catalog = MetricCatalog(ttl_seconds=300)
            retry_handler = RetryHandler(max_retries=1, base_delay_seconds=0.01)

            writer = SQLServerWriter(
                transaction_manager=tx_mgr,
                metric_catalog=catalog,
                retry_handler=retry_handler,
                queue_manager=queue_mgr,
            )

            # Inject failure when querying MetricDefinition
            self.db.fail_on_query_substr = "FROM dbo.MetricDefinition"
            self.db.injected_exception = RuntimeError("Database unreachable on cold start")

            reading = make_test_validated_reading(run_id="cold-catalog-batch")

            # Verify direct insertion raises explicit RetryableMetricCatalogError
            with self.assertRaises(RetryableMetricCatalogError):
                with tx_mgr.transaction() as cur:
                    writer._insert_batch_atomic(cur, reading)

            # Persist through writer
            cycle_id = writer.persist_reading(reading)

            # Persistence must fail cleanly and block all inserts
            self.assertIsNone(cycle_id)
            # ZERO measurements must be inserted with guessed IDs!
            self.assertEqual(len(self.db.measurements), 0)
            self.assertEqual(len(self.db.collection_cycles), 0)

            # The complete batch MUST be preserved in the DLQ
            self.assertEqual(queue_mgr.get_pending_count(), 1)
            pending = queue_mgr.load_pending_batches()
            self.assertEqual(len(pending), 1)
            self.assertTrue(
                "MetricCatalog is uninitialized (cold start)" in (pending[0].cycle_error_message or "")
                or "RetryableMetricCatalogError" in (pending[0].cycle_error_message or "")
                or "RetryableMetricCatalogError" in (pending[0].failure_reason or "")
            )
        finally:
            shutil.rmtree(td, ignore_errors=True)

    def test_non_sequential_metric_ids_and_identity_gaps(self):
        """Measurements receive actual non-sequential MetricId values and handle identity gaps with zero 1..7 assumptions."""
        td = tempfile.mkdtemp()
        try:
            q_file = os.path.join(td, "gaps_dlq.jsonl")
            queue_mgr = QueueManager(queue_file_path=q_file)
            tx_mgr = TransactionManager(connection_factory=lambda: MockSQLConnection(self.db))
            catalog = MetricCatalog(ttl_seconds=300)
            writer = SQLServerWriter(
                transaction_manager=tx_mgr,
                metric_catalog=catalog,
                queue_manager=queue_mgr,
            )

            # Configure non-sequential IDs with identity gaps in mock SQL Server
            self.db.metric_definitions = {
                100: ("CPU_PERCENT", "CPU", "%", "DECIMAL", 0.0, 100.0, 1),
                250: ("RAM_PERCENT", "RAM", "%", "DECIMAL", 0.0, 100.0, 1),
                999: ("DISK_PERCENT", "DISK", "%", "DECIMAL", 0.0, 100.0, 1),
                5000: ("NET_SENT_BYTES", "NETWORK", "Bytes", "COUNTER", 0.0, None, 1),
                5001: ("NET_RECV_BYTES", "NETWORK", "Bytes", "COUNTER", 0.0, None, 1),
            }

            reading = make_test_validated_reading(run_id="gaps-batch")
            cycle_id = writer.persist_reading(reading)
            self.assertIsNotNone(cycle_id)

            # Inspect persisted measurements in DB
            db_meas = [m for m in self.db.measurements if m["CycleId"] == cycle_id]
            persisted_ids = {m["MetricId"] for m in db_meas}

            # Must contain the exact non-sequential database IDs, NEVER hardcoded 1..7!
            self.assertIn(100, persisted_ids)
            self.assertIn(250, persisted_ids)
            self.assertIn(999, persisted_ids)
            self.assertIn(5000, persisted_ids)
            self.assertIn(5001, persisted_ids)
            self.assertNotIn(1, persisted_ids)
            self.assertNotIn(2, persisted_ids)
        finally:
            shutil.rmtree(td, ignore_errors=True)

    def test_catalog_refresh_fails_after_startup_uses_stale_authoritative_not_guessed(self):
        """When DB refresh fails after startup, stale authoritative database IDs are retained rather than falling back to 1..7."""
        with self.clock.patch_time():
            # Initial DB with non-sequential IDs
            self.db.metric_definitions = {
                77: ("CPU_PERCENT", "CPU", "%", "DECIMAL", 0.0, 100.0, 1),
                88: ("RAM_PERCENT", "RAM", "%", "DECIMAL", 0.0, 100.0, 1),
            }
            catalog = MetricCatalog(ttl_seconds=300.0, max_stale_age_seconds=3600.0)
            catalog.refresh_from_database(self.cursor)

            self.assertEqual(catalog.get_metric_id("CPU_PERCENT"), 77)

            # Advance past TTL so cache is stale
            self.clock.advance(350.0)
            self.assertTrue(catalog.is_stale())
            self.assertEqual(catalog.state, CatalogState.AUTHORITATIVE_STALE)

            # Attempt refresh against failing cursor
            failing_cursor = MagicMock()
            failing_cursor.execute.side_effect = RuntimeError("Database offline")
            success = catalog.refresh_from_database(failing_cursor)
            self.assertFalse(success)

            # Must STILL return the authoritative DB ID (77), NEVER guessed 1!
            self.assertEqual(catalog.get_metric_id("CPU_PERCENT"), 77)
            self.assertEqual(catalog.get_metric_id("RAM_PERCENT"), 88)

    def test_catalog_refresh_failure_after_startup_blocks_inserts_and_enqueues_dlq(self):
        """When catalog refresh fails after startup, writer blocks ALL inserts, refuses stale IDs, and enqueues to DLQ."""
        td = tempfile.mkdtemp()
        try:
            with self.clock.patch_time():
                q_file = os.path.join(td, "refresh_fail_dlq.jsonl")
                queue_mgr = QueueManager(queue_file_path=q_file)
                tx_mgr = TransactionManager(connection_factory=lambda: MockSQLConnection(self.db))
                catalog = MetricCatalog(ttl_seconds=300)
                writer = SQLServerWriter(
                    transaction_manager=tx_mgr,
                    metric_catalog=catalog,
                    queue_manager=queue_mgr,
                )

                # Batch 1 succeeds at startup: populates catalog from DB
                r1 = make_test_validated_reading(run_id="batch-1-startup")
                c1 = writer.persist_reading(r1)
                self.assertIsNotNone(c1)
                self.assertEqual(len(self.db.collection_cycles), 1)
                self.assertEqual(queue_mgr.get_pending_count(), 0)

                # Advance past TTL so catalog is stale
                self.clock.advance(350.0)
                self.assertTrue(catalog.is_stale())

                # Simulate database outage specifically on MetricDefinition refresh
                self.db.fail_on_query_substr = "FROM dbo.MetricDefinition"
                self.db.injected_exception = RuntimeError("Connection timeout refreshing catalog")

                # Batch 2 arrives with distinct timestamp while catalog refresh fails
                r2 = make_test_validated_reading(
                    run_id="batch-2-stale-refresh-fail",
                    collected_at=datetime(2026, 11, 15, 12, 5, 50, tzinfo=timezone.utc),
                )

                # Verify explicit RetryableMetricCatalogError when inserting inside transaction
                with self.assertRaises(RetryableMetricCatalogError):
                    with tx_mgr.transaction() as cur:
                        writer._insert_batch_atomic(cur, r2)

                # Persist batch 2 via writer: must block all inserts, never use stale IDs, and enqueue to DLQ
                c2 = writer.persist_reading(r2)
                self.assertIsNone(c2)

                # CRITICAL VERIFICATION: No new CollectionCycle or Measurement inserted!
                self.assertEqual(len(self.db.collection_cycles), 1)
                meas_r2 = [m for m in self.db.measurements if m["CycleId"] != c1]
                self.assertEqual(len(meas_r2), 0)

                # Batch 2 is preserved completely in DLQ
                self.assertEqual(queue_mgr.get_pending_count(), 1)
                pending = queue_mgr.load_pending_batches()
                self.assertEqual(len(pending), 1)
                self.assertEqual(pending[0].run_id, "batch-2-stale-refresh-fail")
                self.assertTrue(
                    "MetricCatalog refresh from database failed while cache is stale" in (pending[0].cycle_error_message or "")
                    or "RetryableMetricCatalogError" in (pending[0].cycle_error_message or "")
                    or "RetryableMetricCatalogError" in (pending[0].failure_reason or "")
                )

                # Recovery: DB availability returns
                self.db.fail_on_query_substr = None
                self.db.injected_exception = None

                # Replay batches: authoritative catalog reloaded and batch 2 persisted
                replayed = writer.replay_queued_batches()
                self.assertEqual(replayed, 1)
                self.assertEqual(queue_mgr.get_pending_count(), 0)
                self.assertEqual(len(self.db.collection_cycles), 2)
        finally:
            shutil.rmtree(td, ignore_errors=True)

    def test_recovery_after_sql_availability_returns_without_loss_or_duplication(self):
        """Complete batch recovery: unpersisted batch in DLQ is replayed with authoritative IDs when DB returns."""
        td = tempfile.mkdtemp()
        try:
            q_file = os.path.join(td, "recovery_dlq.jsonl")
            queue_mgr = QueueManager(queue_file_path=q_file)
            tx_mgr = TransactionManager(connection_factory=lambda: MockSQLConnection(self.db))
            catalog = MetricCatalog(ttl_seconds=300)
            writer = SQLServerWriter(
                transaction_manager=tx_mgr,
                metric_catalog=catalog,
                queue_manager=queue_mgr,
            )

            # Phase 1: DB fails to provide metric definition
            self.db.fail_on_query_substr = "FROM dbo.MetricDefinition"
            self.db.injected_exception = RuntimeError("Connection timed out")

            reading = make_test_validated_reading(run_id="recoverable-batch")
            c1 = writer.persist_reading(reading)
            self.assertIsNone(c1)
            self.assertEqual(queue_mgr.get_pending_count(), 1)
            self.assertEqual(len(self.db.collection_cycles), 0)

            # Phase 2: DB availability restored with non-sequential IDs
            self.db.fail_on_query_substr = None
            self.db.injected_exception = None
            self.db.metric_definitions = {
                105: ("CPU_PERCENT", "CPU", "%", "DECIMAL", 0.0, 100.0, 1),
                205: ("RAM_PERCENT", "RAM", "%", "DECIMAL", 0.0, 100.0, 1),
                305: ("DISK_PERCENT", "DISK", "%", "DECIMAL", 0.0, 100.0, 1),
                405: ("NET_SENT_BYTES", "NETWORK", "Bytes", "COUNTER", 0.0, None, 1),
                505: ("NET_RECV_BYTES", "NETWORK", "Bytes", "COUNTER", 0.0, None, 1),
            }

            # Phase 3: Replay queued batch
            replayed_count = writer.replay_queued_batches()
            self.assertEqual(replayed_count, 1)

            # Verify: batch removed from DLQ, exactly 1 cycle in DB, measurements have correct IDs
            self.assertEqual(queue_mgr.get_pending_count(), 0)
            self.assertEqual(len(self.db.collection_cycles), 1)
            c_id = list(self.db.collection_cycles.keys())[0]
            meas_persisted = [m for m in self.db.measurements if m["CycleId"] == c_id]
            persisted_ids = {m["MetricId"] for m in meas_persisted}
            self.assertEqual(persisted_ids, {105, 205, 305, 405, 505})
        finally:
            shutil.rmtree(td, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
