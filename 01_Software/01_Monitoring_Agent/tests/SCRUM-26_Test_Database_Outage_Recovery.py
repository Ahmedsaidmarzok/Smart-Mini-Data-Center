"""
Project Name: SmartMiniDataCenter
File Name: SCRUM-26_Test_Database_Outage_Recovery.py
Related SCRUM ID: SCRUM-26
Purpose: Database outage, network partition, deadlock recovery, and restart resilience tests.
Main Responsibilities:
    - Test SQL Server total unavailability on startup and graceful fallback to dead-letter storage.
    - Test transient deadlock (1205) and timeout recovery within bounded retry loops.
    - Test permanent constraint errors routing immediately to queue without retry loops.
    - Test process restart recovery: batches queued before shutdown survive and replay on reboot.
Related Modules or Dependencies:
    - unittest, tempfile, shutil, os, datetime, decimal
    - validation, persistence, tests.fixtures
Related SCRUM Tickets:
    - SCRUM-24 (SQL Server Persistence): SUT retry and queue mechanisms.
    - SCRUM-26 (Test Fixtures): Database fault injection.
"""

from datetime import datetime, timezone
from decimal import Decimal
import os
import shutil
import sys
import tempfile
import unittest

_AGENT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if _AGENT_ROOT not in sys.path:
    sys.path.insert(0, _AGENT_ROOT)

import validation
import persistence
import tests.fixtures as fixtures

from persistence import (
    SQLServerWriter,
    TransactionManager,
    MetricCatalog,
    RetryHandler,
    QueueManager,
    DatabaseConnectionError,
)
from tests.fixtures import (
    make_test_validated_reading,
    MockSQLServerDatabase,
    MockSQLConnection,
)


class TestDatabaseOutageAndRecovery(unittest.TestCase):
    """Test suite for transient outages, deadlocks, and restart recovery."""

    def setUp(self):
        self.test_dir = tempfile.mkdtemp()
        self.queue_file = os.path.join(self.test_dir, "outage_failed_batches.jsonl")
        self.queue_mgr = QueueManager(queue_file_path=self.queue_file)

        self.db = MockSQLServerDatabase()
        self.tx_mgr = TransactionManager(connection_factory=lambda: MockSQLConnection(self.db))
        self.catalog = MetricCatalog(ttl_seconds=300)
        self.retry_handler = RetryHandler(max_retries=2, base_delay_seconds=0.01)

        self.writer = SQLServerWriter(
            transaction_manager=self.tx_mgr,
            metric_catalog=self.catalog,
            retry_handler=self.retry_handler,
            queue_manager=self.queue_mgr,
        )

    def tearDown(self):
        shutil.rmtree(self.test_dir, ignore_errors=True)

    def test_database_initially_unavailable_enqueues_batch(self):
        """When database is offline on startup, batches are safely preserved in failed_batches.jsonl."""
        # Inject connection drop
        broken_tx_mgr = TransactionManager(connection_factory=lambda: (_ for _ in ()).throw(
            DatabaseConnectionError("TCP connection refused: server offline")
        ))
        writer_offline = SQLServerWriter(
            transaction_manager=broken_tx_mgr,
            metric_catalog=self.catalog,
            retry_handler=self.retry_handler,
            queue_manager=self.queue_mgr,
        )

        reading = make_test_validated_reading(run_id="run-offline-01")
        cycle_id = writer_offline.persist_reading(reading)

        self.assertIsNone(cycle_id)
        self.assertEqual(self.queue_mgr.get_pending_count(), 1)

        pending = self.queue_mgr.load_pending_batches()
        self.assertEqual(len(pending), 1)
        self.assertEqual(pending[0].run_id, "run-offline-01")

    def test_recovery_after_temporary_failure(self):
        """Batches fail when DB is down; once DB recovers, replay_queued_batches() flushes them."""
        # Step 1: Enqueue 3 batches while database is down
        for idx in range(3):
            r = make_test_validated_reading(
                run_id=f"run-recovery-{idx}",
                collected_at=datetime(2026, 11, 15, 13, idx, 0, tzinfo=timezone.utc),
            )
            self.queue_mgr.enqueue_failed_batch(r, failure_reason="Database offline")

        self.assertEqual(self.queue_mgr.get_pending_count(), 3)

        # Step 2: Database recovers; execute replay
        replayed = self.writer.replay_queued_batches()
        self.assertEqual(replayed, 3)

        # Step 3: All 3 batches now in database, queue is empty
        self.assertEqual(self.queue_mgr.get_pending_count(), 0)
        self.assertEqual(len(self.db.collection_cycles), 3)

    def test_transient_deadlock_recovers_within_retry_limit(self):
        """A transient deadlock (1205) is retried and succeeds on attempt 2."""
        self.db.fail_on_query_substr = "INSERT INTO dbo.CollectionCycle"
        self.db.fail_on_attempt_number = 1
        self.db.injected_exception = RuntimeError("Transaction was deadlocked on lock resources [1205]")

        reading = make_test_validated_reading(run_id="run-deadlock-ok")
        cycle_id = self.writer.persist_reading(reading)

        self.assertIsNotNone(cycle_id)
        self.assertEqual(self.queue_mgr.get_pending_count(), 0)
        self.assertEqual(self.db.attempt_counts.get("INSERT INTO dbo.CollectionCycle"), 2)

    def test_permanent_constraint_error_routed_immediately_to_queue(self):
        """Permanent error (CHECK constraint 547) must abort retries immediately and enqueue."""
        self.db.fail_on_query_substr = "INSERT INTO dbo.Measurement"
        self.db.injected_exception = Exception(("23000", "[547] The INSERT statement conflicted with the CHECK constraint."))

        reading = make_test_validated_reading(run_id="run-perm-547")
        cycle_id = self.writer.persist_reading(reading)

        self.assertIsNone(cycle_id)
        # Verify it was enqueued and not retried multiple times
        self.assertEqual(self.queue_mgr.get_pending_count(), 1)
        self.assertEqual(self.db.attempt_counts.get("INSERT INTO dbo.Measurement"), 1)

    def test_process_restart_with_queued_batches(self):
        """Simulate agent process crash and restart: queued batches on disk must be recovered."""
        # 1. Enqueue 2 batches before process crash
        r1 = make_test_validated_reading(run_id="crash-run-1", collected_at=datetime(2026, 11, 15, 14, 0, 0, tzinfo=timezone.utc))
        r2 = make_test_validated_reading(run_id="crash-run-2", collected_at=datetime(2026, 11, 15, 14, 0, 5, tzinfo=timezone.utc))
        self.queue_mgr.enqueue_failed_batch(r1, "Pre-crash failure 1")
        self.queue_mgr.enqueue_failed_batch(r2, "Pre-crash failure 2")

        # 2. Simulate process restart: instantiate brand new QueueManager and SQLServerWriter pointing to existing file
        new_queue_mgr = QueueManager(queue_file_path=self.queue_file)
        self.assertEqual(new_queue_mgr.get_pending_count(), 2)

        new_writer = SQLServerWriter(
            transaction_manager=self.tx_mgr,
            metric_catalog=self.catalog,
            retry_handler=self.retry_handler,
            queue_manager=new_queue_mgr,
        )

        # 3. Replay from new process
        replayed = new_writer.replay_queued_batches()
        self.assertEqual(replayed, 2)
        self.assertEqual(new_queue_mgr.get_pending_count(), 0)
        self.assertEqual(len(self.db.collection_cycles), 2)


if __name__ == "__main__":
    unittest.main()
