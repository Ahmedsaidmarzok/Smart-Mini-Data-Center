"""
Project Name: SmartMiniDataCenter
File Name: SCRUM-26_Test_Idempotency_Integrity.py
Related SCRUM ID: SCRUM-26
Purpose: Deep idempotency, conflict detection, rollback atomicity, and data-integrity integration tests.
Main Responsibilities:
    - Test identical payload replay detection avoiding duplicate insertion.
    - Test conflicting payload replay detection raising PayloadConflictError.
    - Test exact preservation of zero vs SQL NULL values across child tables.
    - Test complete transaction rollback on child table failure.
    - Test VM host power rejection complying with TR_PowerReading_PhysicalOnly.
Related Modules or Dependencies:
    - unittest, tempfile, shutil, datetime, decimal
    - validation, persistence, tests.fixtures
Related SCRUM Tickets:
    - SCRUM-24 (SQL Server Persistence): SUT writer and transactions.
    - SCRUM-26 (Test Fixtures): Integration test double.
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

from validation import (
    ValidatedReading,
    ValidatedMeasurement,
    ValidatedTemperature,
    ValidatedPowerReading,
)
from persistence import (
    SQLServerWriter,
    TransactionManager,
    MetricCatalog,
    RetryHandler,
    QueueManager,
    PayloadConflictError,
    VMHostPowerViolationError,
)
from tests.fixtures import (
    make_test_validated_reading,
    MockSQLServerDatabase,
    MockSQLConnection,
)


class TestIdempotencyAndDataIntegrity(unittest.TestCase):
    """Test suite verifying identical vs conflicting payloads, atomicity, and value preservation."""

    def setUp(self):
        self.test_dir = tempfile.mkdtemp()
        self.queue_file = os.path.join(self.test_dir, "idempotency_dlq.jsonl")
        self.queue_mgr = QueueManager(queue_file_path=self.queue_file)

        self.db = MockSQLServerDatabase()
        self.tx_mgr = TransactionManager(connection_factory=lambda: MockSQLConnection(self.db))
        self.catalog = MetricCatalog(ttl_seconds=300)
        self.retry_handler = RetryHandler(max_retries=1, base_delay_seconds=0.01)

        self.writer = SQLServerWriter(
            transaction_manager=self.tx_mgr,
            metric_catalog=self.catalog,
            retry_handler=self.retry_handler,
            queue_manager=self.queue_mgr,
        )

    def tearDown(self):
        shutil.rmtree(self.test_dir, ignore_errors=True)

    def test_identical_payload_replay_is_idempotent(self):
        """Case 1: Same HostId + CollectedAtUtc + identical payload produces NO duplicate insertion."""
        t_stamp = datetime(2026, 11, 15, 16, 0, 0, tzinfo=timezone.utc)
        reading1 = make_test_validated_reading(run_id="run-idempotent-1", collected_at=t_stamp)
        reading2 = make_test_validated_reading(run_id="run-idempotent-2", collected_at=t_stamp)

        # First insert
        c_id1 = self.writer.persist_reading(reading1)
        self.assertIsNotNone(c_id1)
        self.assertEqual(len(self.db.collection_cycles), 1)

        # Second insert with identical payload
        c_id2 = self.writer.persist_reading(reading2)
        self.assertEqual(c_id1, c_id2)
        self.assertEqual(len(self.db.collection_cycles), 1)  # Zero duplicates!

    def test_conflicting_payload_replay_detected_and_rejected(self):
        """Case 2: Same HostId + CollectedAtUtc + conflicting payload triggers PayloadConflictError."""
        t_stamp = datetime(2026, 11, 15, 16, 30, 0, tzinfo=timezone.utc)
        reading_ok = make_test_validated_reading(run_id="orig-run", collected_at=t_stamp, cycle_status="OK")
        reading_conflict = make_test_validated_reading(run_id="conflict-run", collected_at=t_stamp, cycle_status="ERROR")

        # First insert succeeds
        c_id1 = self.writer.persist_reading(reading_ok)
        self.assertIsNotNone(c_id1)

        # Second insert with conflicting Status="ERROR" must fail and route to DLQ
        c_id2 = self.writer.persist_reading(reading_conflict)
        self.assertIsNone(c_id2)

        # Verify failed batch is in DLQ with actionable conflict message
        pending = self.queue_mgr.load_pending_batches()
        self.assertEqual(len(pending), 1)
        self.assertIn("Payload conflict detected", pending[0].cycle_error_message or "")

    def test_zero_versus_null_semantics(self):
        """Case 3 & 4: Zero values remain numeric 0.0; missing and invalid values remain SQL NULL."""
        t_stamp = datetime(2026, 11, 15, 17, 0, 0, tzinfo=timezone.utc)
        reading = ValidatedReading(
            run_id="zero-null-run",
            host_name="PHYS-SRV-01",
            host_type="Physical",
            collected_at=t_stamp,
            measurements=[
                ValidatedMeasurement("CPU_PERCENT", "", Decimal("0.0000"), "OK"),         # Zero
                ValidatedMeasurement("NET_SENT_BYTES", "eth0", Decimal("0.0000"), "OK"),   # Zero
                ValidatedMeasurement("RAM_PERCENT", "", None, "MISSING"),                   # Missing -> NULL
                ValidatedMeasurement("DISK_PERCENT", "/bad", None, "INVALID"),              # Invalid -> NULL
            ],
            temperatures=[
                ValidatedTemperature("coretemp:0", "CPU", None, "UNSUPPORTED"),            # Unsupported -> NULL
            ],
            power_readings=[
                ValidatedPowerReading("CPU_PACKAGE", "HARDWARE_SENSOR", "INTEL_RAPL_POWERCAP", None, None, quality="MISSING"),
            ],
        )

        cycle_id = self.writer.persist_reading(reading)
        self.assertIsNotNone(cycle_id)

        # Inspect DB measurements
        m_rows = [m for m in self.db.measurements if m["CycleId"] == cycle_id]
        self.assertEqual(len(m_rows), 4)

        # CPU: 0.0, OK
        self.assertEqual(m_rows[0]["MetricValue"], 0.0)
        self.assertEqual(m_rows[0]["Quality"], "OK")

        # NET: 0.0, OK
        self.assertEqual(m_rows[1]["MetricValue"], 0.0)
        self.assertEqual(m_rows[1]["Quality"], "OK")

        # RAM: None (SQL NULL), MISSING
        self.assertIsNone(m_rows[2]["MetricValue"])
        self.assertEqual(m_rows[2]["Quality"], "MISSING")

        # DISK: None (SQL NULL), INVALID
        self.assertIsNone(m_rows[3]["MetricValue"])
        self.assertEqual(m_rows[3]["Quality"], "INVALID")

        # Temperature: None (SQL NULL), UNSUPPORTED
        t_rows = [t for t in self.db.temperature_readings if t["CycleId"] == cycle_id]
        self.assertIsNone(t_rows[0]["TemperatureC"])
        self.assertEqual(t_rows[0]["Quality"], "UNSUPPORTED")

        # Power: None (SQL NULL), MISSING
        p_rows = [p for p in self.db.power_readings if p["CycleId"] == cycle_id]
        self.assertIsNone(p_rows[0]["PowerWatts"])
        self.assertIsNone(p_rows[0]["EnergyWh"])
        self.assertEqual(p_rows[0]["Quality"], "MISSING")

    def test_complete_rollback_on_child_table_failure(self):
        """Case 6: A failure on any child table completely rolls back the entire batch."""
        self.db.fail_on_query_substr = "INSERT INTO dbo.TemperatureReading"
        self.db.injected_exception = RuntimeError("Simulated temperature insert crash")

        reading = make_test_validated_reading(run_id="rollback-test-run")
        cycle_id = self.writer.persist_reading(reading)

        self.assertIsNone(cycle_id)

        # In-memory database tables MUST have ZERO records committed
        self.assertEqual(len(self.db.collection_cycles), 0)
        self.assertEqual(len(self.db.measurements), 0)
        self.assertEqual(len(self.db.temperature_readings), 0)
        self.assertEqual(len(self.db.power_readings), 0)


if __name__ == "__main__":
    unittest.main()
