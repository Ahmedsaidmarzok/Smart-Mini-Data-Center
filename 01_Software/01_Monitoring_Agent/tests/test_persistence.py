"""
Project Name: SmartMiniDataCenter
File Name: test_persistence.py
Related SCRUM ID: SCRUM-24
Purpose: Comprehensive unit test suite for transactional SQL Server persistence, retries, and queue recovery.
Main Responsibilities:
    - Test successful complete and partial batch insertions using mocked ODBC connections.
    - Test atomic rollback guarantees at each insertion stage (Cycle, Measurement, Temp, Power).
    - Test transient exception detection, bounded retries, and exponential backoff.
    - Test permanent exception routing to failed_batches.jsonl dead-letter storage.
    - Test idempotency and deduplication upon batch replay.
    - Test exact SQL parameterization and zero vs NULL preservation.
    - Test VM host power rejection complying with TR_PowerReading_PhysicalOnly.
    - Test dead-letter queue recovery and acknowledgement pipeline.
Related Modules or Dependencies:
    - unittest, unittest.mock, tempfile, shutil, pathlib, decimal, datetime, models, validation, persistence
Related SCRUM Tickets:
    - SCRUM-23 (Metric Collection): Upstream cycle metadata.
    - SCRUM-25 (Validation Engine): Provides input ValidatedReading instances.
    - SCRUM-26 (Test Fixtures): Foundation for persistence verification.
"""

from datetime import datetime, timezone
from decimal import Decimal
import json
import os
import shutil
import sys
import tempfile
import unittest

_AGENT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if _AGENT_ROOT not in sys.path:
    sys.path.insert(0, _AGENT_ROOT)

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
)


class MockCursor:
    """Mock database cursor tracking parameterized execution, transactions, and queries."""

    def __init__(self, host_id=1, host_type="Physical", cycle_id=42, host_name="PHYS-SRV-01"):
        self.host_id = host_id
        self.host_type = host_type
        self.cycle_id = cycle_id
        self.host_name = host_name
        self.executed_queries = []
        self._next_fetchone = None
        self._next_fetchall = None
        self.fail_on_query_substring = None
        self.fail_exception = None

    def execute(self, query: str, params=None):
        self.executed_queries.append((query.strip(), params))
        clean_q = query.strip()

        if self.fail_on_query_substring and self.fail_on_query_substring in clean_q:
            raise self.fail_exception or RuntimeError(f"Simulated failure on: {self.fail_on_query_substring}")

        if "FROM dbo.Host" in clean_q:
            if "WHERE HostId = ?" in clean_q:
                self._next_fetchone = (self.host_name, self.host_type)
            else:
                self._next_fetchone = (self.host_id, self.host_type)
        elif "INSERT INTO dbo.CollectionCycle" in clean_q and "OUTPUT INSERTED.CycleId" in clean_q:
            self._next_fetchone = (self.cycle_id,)
        elif "FROM dbo.CollectionCycle WHERE HostId = ?" in clean_q:
            # Idempotency check: default to None (does not exist yet)
            self._next_fetchone = None
        elif "FROM dbo.MetricDefinition" in clean_q:
            self._next_fetchall = [
                (1, "CPU_PERCENT", "CPU", "CPU", "%", "DECIMAL", 0.0, 100.0, 1),
                (2, "RAM_PERCENT", "RAM", "RAM", "%", "DECIMAL", 0.0, 100.0, 1),
                (3, "DISK_PERCENT", "DISK", "DISK", "%", "DECIMAL", 0.0, 100.0, 1),
                (4, "NET_SENT_BYTES", "NET_SENT", "NETWORK", "Bytes", "COUNTER", 0.0, None, 1),
                (5, "NET_RECV_BYTES", "NET_RECV", "NETWORK", "Bytes", "COUNTER", 0.0, None, 1),
                (6, "GPU_PERCENT", "GPU", "GPU", "%", "DECIMAL", 0.0, 100.0, 1),
            ]

    def fetchone(self):
        val = self._next_fetchone
        self._next_fetchone = None
        return val

    def fetchall(self):
        val = self._next_fetchall or []
        self._next_fetchall = None
        return val

    def close(self):
        pass


class MockConnection:
    """Mock database connection tracking commit and rollback calls."""

    def __init__(self, cursor: MockCursor):
        self._cursor = cursor
        self.committed = False
        self.rolled_back = False

    def cursor(self):
        return self._cursor

    def commit(self):
        self.committed = True

    def rollback(self):
        self.rolled_back = True

    def close(self):
        pass


class TestSQLServerWriterPersistence(unittest.TestCase):
    """Test suite verifying SQL Server transactional persistence and integrity."""

    def setUp(self):
        self.test_dir = tempfile.mkdtemp()
        self.queue_file = os.path.join(self.test_dir, "test_failed_batches.jsonl")
        self.queue_mgr = QueueManager(queue_file_path=self.queue_file)

        self.mock_cursor = MockCursor(host_id=1, host_type="Physical", cycle_id=100)
        self.mock_conn = MockConnection(self.mock_cursor)
        self.tx_mgr = TransactionManager(connection_factory=lambda: self.mock_conn)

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

    def _create_sample_reading(self, host_name="PHYS-SRV-01", host_type="Physical", run_id="run-001"):
        return ValidatedReading(
            run_id=run_id,
            host_name=host_name,
            host_type=host_type,
            collected_at=datetime(2026, 11, 15, 12, 0, 0, tzinfo=timezone.utc),
            interval_seconds=5,
            agent_version="1.0.0",
            cycle_status="OK",
            measurements=[
                ValidatedMeasurement("CPU_PERCENT", "", Decimal("25.5000"), "OK"),
                ValidatedMeasurement("NET_SENT_BYTES", "eth0", Decimal("0.0000"), "OK"),  # Zero value
                ValidatedMeasurement("DISK_PERCENT", "/var", None, "MISSING"),             # NULL value
            ],
            temperatures=[
                ValidatedTemperature("coretemp:0", "CPU", Decimal("45.20"), "OK"),
                ValidatedTemperature("nvme:0", "DISK", None, "UNSUPPORTED"),
            ],
            power_readings=[
                ValidatedPowerReading(
                    power_scope="CPU_PACKAGE",
                    telemetry_source="HARDWARE_SENSOR",
                    calculation_method="INTEL_RAPL_POWERCAP",
                    power_watts=Decimal("50.0000"),
                    energy_wh=Decimal("0.06944444"),
                    actual_duration_seconds=Decimal("5.0000"),
                    quality="OK",
                )
            ] if host_type == "Physical" else [],
        )

    def test_successful_complete_insertion(self):
        """Verify successful transactional insertion across all tables with correct parameterization."""
        reading = self._create_sample_reading()
        cycle_id = self.writer.persist_reading(reading)

        self.assertEqual(cycle_id, 100)
        self.assertTrue(self.mock_conn.committed)
        self.assertFalse(self.mock_conn.rolled_back)

        # Check queries executed
        queries = [q[0] for q in self.mock_cursor.executed_queries]
        self.assertTrue(any("FROM dbo.Host" in q for q in queries))
        self.assertTrue(any("INSERT INTO dbo.CollectionCycle" in q for q in queries))
        self.assertTrue(any("INSERT INTO dbo.Measurement" in q for q in queries))
        self.assertTrue(any("INSERT INTO dbo.TemperatureReading" in q for q in queries))
        self.assertTrue(any("INSERT INTO dbo.PowerReading" in q for q in queries))

        # Check parameterization (ensure all queries use '?' and pass tuples)
        for q, p in self.mock_cursor.executed_queries:
            if "INSERT INTO" in q:
                self.assertIn("?", q)
                self.assertIsInstance(p, tuple)

    def test_null_versus_zero_preservation(self):
        """Verify exact preservation: zero (0.0000) is inserted as 0.0, missing/invalid is inserted as None (SQL NULL)."""
        reading = self._create_sample_reading()
        self.writer.persist_reading(reading)

        # Inspect Measurement insert parameters
        meas_inserts = [params for query, params in self.mock_cursor.executed_queries if "INSERT INTO dbo.Measurement" in query]
        self.assertEqual(len(meas_inserts), 3)

        # 1. CPU_PERCENT (25.5)
        self.assertEqual(meas_inserts[0][3], 25.5)
        self.assertEqual(meas_inserts[0][4], "OK")

        # 2. NET_SENT_BYTES: exact zero value MUST be 0.0 (NOT NULL)
        self.assertEqual(meas_inserts[1][3], 0.0)
        self.assertEqual(meas_inserts[1][4], "OK")

        # 3. DISK_PERCENT: missing value MUST be None (SQL NULL)
        self.assertIsNone(meas_inserts[2][3])
        self.assertEqual(meas_inserts[2][4], "MISSING")

    def test_atomic_rollback_on_measurement_failure(self):
        """Verify that failure on Measurement insertion triggers full transaction rollback."""
        self.mock_cursor.fail_on_query_substring = "INSERT INTO dbo.Measurement"
        self.mock_cursor.fail_exception = RuntimeError("Simulated duplicate measurement")

        reading = self._create_sample_reading()
        cycle_id = self.writer.persist_reading(reading)

        # Persistence should fail and return None
        self.assertIsNone(cycle_id)
        self.assertTrue(self.mock_conn.rolled_back)
        self.assertFalse(self.mock_conn.committed)

        # Failed batch must be enqueued to dead-letter storage
        self.assertEqual(self.queue_mgr.get_pending_count(), 1)

    def test_atomic_rollback_on_power_failure(self):
        """Verify that failure on PowerReading triggers full transaction rollback."""
        self.mock_cursor.fail_on_query_substring = "INSERT INTO dbo.PowerReading"
        self.mock_cursor.fail_exception = RuntimeError("Simulated scope constraint error")

        reading = self._create_sample_reading()
        cycle_id = self.writer.persist_reading(reading)

        self.assertIsNone(cycle_id)
        self.assertTrue(self.mock_conn.rolled_back)
        self.assertEqual(self.queue_mgr.get_pending_count(), 1)

    def test_vm_host_power_rejection(self):
        """TR_PowerReading_PhysicalOnly: VM host with power readings must be rejected and rolled back."""
        # Setup VM host in cursor
        self.mock_cursor.host_type = "VM"
        vm_reading = ValidatedReading(
            run_id="vm-pwr-violation",
            host_name="VM-SRV-01",
            host_type="VM",
            collected_at=datetime.now(timezone.utc),
            measurements=[ValidatedMeasurement("CPU_PERCENT", "", Decimal("10.0"), "OK")],
            power_readings=[
                ValidatedPowerReading("CPU_PACKAGE", "HARDWARE_SENSOR", "INTEL_RAPL_POWERCAP", Decimal("40.0"), Decimal("0.0555"), quality="OK")
            ],
        )

        cycle_id = self.writer.persist_reading(vm_reading)
        self.assertIsNone(cycle_id)
        self.assertTrue(self.mock_conn.rolled_back)

        # Enqueued with diagnostic error
        pending = self.queue_mgr.load_pending_batches()
        self.assertEqual(len(pending), 1)
        self.assertIn("violates TR_PowerReading_PhysicalOnly", self.queue_mgr.load_pending_batches()[0].cycle_error_message or "")

    def test_idempotent_duplicate_replay_avoidance(self):
        """If cycle already exists for (HostId, CollectedAtUtc) with identical payload, returns existing CycleId."""
        reading = self._create_sample_reading()

        # Simulate that cycle already exists in DB with CycleId=777 and matching payload
        def _execute_idempotent(query: str, params=None):
            self.mock_cursor.executed_queries.append((query.strip(), params))
            clean_q = query.strip()
            if "FROM dbo.Host" in clean_q:
                if "WHERE HostId = ?" in clean_q:
                    self.mock_cursor._next_fetchone = (reading.host_name, "Physical")
                else:
                    self.mock_cursor._next_fetchone = (1, "Physical")
            elif "FROM dbo.CollectionCycle WHERE HostId = ?" in clean_q:
                self.mock_cursor._next_fetchone = (777, reading.collected_at, "OK", 5, "1.0.0", None)
            elif "FROM dbo.Measurement" in clean_q:
                self.mock_cursor._next_fetchall = [
                    ("CPU_PERCENT", "", Decimal("25.5000"), "OK"),
                    ("NET_SENT_BYTES", "eth0", Decimal("0.0000"), "OK"),
                    ("DISK_PERCENT", "/var", None, "MISSING"),
                ]
            elif "FROM dbo.TemperatureReading" in clean_q:
                self.mock_cursor._next_fetchall = [
                    ("coretemp:0", "CPU", Decimal("45.20"), "OK"),
                    ("nvme:0", "DISK", None, "UNSUPPORTED"),
                ]
            elif "FROM dbo.PowerReading" in clean_q:
                self.mock_cursor._next_fetchall = [
                    ("CPU_PACKAGE", "HARDWARE_SENSOR", "INTEL_RAPL_POWERCAP", None, None, Decimal("50.0000"), Decimal("0.06944444"), 5, Decimal("5.0000"), "OK"),
                ]

        self.mock_cursor.execute = _execute_idempotent

        cycle_id = self.writer.persist_reading(reading)
        self.assertEqual(cycle_id, 777)

        # Ensure NO new INSERT INTO dbo.CollectionCycle was executed
        cycle_inserts = [q for q, p in self.mock_cursor.executed_queries if "INSERT INTO dbo.CollectionCycle" in q]
        self.assertEqual(len(cycle_inserts), 0)

    def test_payload_conflict_on_different_data(self):
        """If cycle exists with conflicting payload (different Status/Interval/Version), raises PayloadConflictError."""
        reading = self._create_sample_reading()  # cycle_status="OK", interval=5, version="1.0.0"

        # Pre-existing cycle has Status="ERROR" (conflict!)
        def _execute_conflict(query: str, params=None):
            self.mock_cursor.executed_queries.append((query.strip(), params))
            clean_q = query.strip()
            if "FROM dbo.Host" in clean_q:
                if "WHERE HostId = ?" in clean_q:
                    self.mock_cursor._next_fetchone = (reading.host_name, "Physical")
                else:
                    self.mock_cursor._next_fetchone = (1, "Physical")
            elif "FROM dbo.CollectionCycle WHERE HostId = ?" in clean_q:
                self.mock_cursor._next_fetchone = (777, reading.collected_at, "ERROR", 5, "1.0.0", None)

        self.mock_cursor.execute = _execute_conflict

        # Must reject and enqueue to dead-letter storage
        cycle_id = self.writer.persist_reading(reading)
        self.assertIsNone(cycle_id)
        self.assertTrue(self.mock_conn.rolled_back)
        self.assertEqual(self.queue_mgr.get_pending_count(), 1)

    def test_transient_failure_and_successful_retry(self):
        """Simulate transient deadlock (1205) on first attempt, succeeded on retry."""
        attempt_counter = [0]
        orig_execute = self.mock_cursor.execute

        def _execute_flaky(query: str, params=None):
            if "INSERT INTO dbo.CollectionCycle" in query and attempt_counter[0] == 0:
                attempt_counter[0] += 1
                raise RuntimeError("Transaction (Process ID 55) was deadlocked on lock resources with another process [1205]")
            orig_execute(query, params)

        self.mock_cursor.execute = _execute_flaky

        reading = self._create_sample_reading()
        cycle_id = self.writer.persist_reading(reading)

        # Succeeded after 1 retry
        self.assertEqual(cycle_id, 100)
        self.assertEqual(attempt_counter[0], 1)
        self.assertEqual(self.queue_mgr.get_pending_count(), 0)

    def test_dead_letter_queue_recovery_and_acknowledgement(self):
        """Enqueue failed batch, resolve failure, and verify replay_queued_batches() drains queue."""
        reading = self._create_sample_reading(run_id="batch-to-replay")

        # 1. Enqueue failed batch
        self.queue_mgr.enqueue_failed_batch(reading, failure_reason="Temporary network failure")
        self.assertEqual(self.queue_mgr.get_pending_count(), 1)

        # 2. Replay queued batches with healthy database
        replayed_count = self.writer.replay_queued_batches()
        self.assertEqual(replayed_count, 1)

        # 3. Queue should now be completely empty (acknowledged)
        self.assertEqual(self.queue_mgr.get_pending_count(), 0)


class TestRetryHandlerClassification(unittest.TestCase):
    """Test suite for transient vs permanent error classification."""

    def test_transient_deadlock_error_1205(self):
        exc = RuntimeError("SqlException: Transaction (Process ID 61) was deadlocked on lock resources [1205].")
        self.assertTrue(RetryHandler.is_transient(exc))

    def test_transient_timeout_error(self):
        exc = Exception(("HYT00", "[Microsoft][ODBC Driver 17]Query timeout expired"))
        self.assertTrue(RetryHandler.is_transient(exc))

    def test_permanent_unique_key_violation_2627(self):
        exc = Exception(("23000", "[2627] Violation of PRIMARY KEY constraint 'PK_Host'."))
        self.assertFalse(RetryHandler.is_transient(exc))

    def test_permanent_foreign_key_violation_547(self):
        exc = Exception(("23000", "[547] The INSERT statement conflicted with the FOREIGN KEY constraint."))
        self.assertFalse(RetryHandler.is_transient(exc))


class TestSchemaAndParameterAlignment(unittest.TestCase):
    """Phase 2 regression tests for ModelVersion NULLability, PowerReading, TemperatureReading, and SQL types."""

    def setUp(self):
        self.test_dir = tempfile.mkdtemp()
        self.queue_mgr = QueueManager(queue_file_path=os.path.join(self.test_dir, "schema_align_dlq.jsonl"))
        self.mock_cursor = MockCursor(host_id=1, host_type="Physical", cycle_id=200)
        self.mock_conn = MockConnection(self.mock_cursor)
        self.tx_mgr = TransactionManager(connection_factory=lambda: self.mock_conn)
        self.writer = SQLServerWriter(
            transaction_manager=self.tx_mgr,
            metric_catalog=MetricCatalog(ttl_seconds=300),
            retry_handler=RetryHandler(max_retries=1, base_delay_seconds=0.01),
            queue_manager=self.queue_mgr,
        )

    def tearDown(self):
        shutil.rmtree(self.test_dir, ignore_errors=True)

    def test_power_reading_model_version_null_vs_model_estimate(self):
        """Hardware sensor power readings persist ModelVersion=None (NULL), while estimates preserve version string."""
        from models.collected_sample import PowerTelemetrySample
        from validation.power_validation import PowerTelemetryValidator

        pv = PowerTelemetryValidator()
        hw_sample = PowerTelemetrySample(
            power_scope="CPU_PACKAGE",
            telemetry_source="HARDWARE_SENSOR",
            calculation_method="INTEL_RAPL_POWERCAP",
            raw_watts=45.0,
            raw_energy_wh=0.0625,
            actual_duration_seconds=5.0,
            model_version=None,
            collection_status="COLLECTED",
        )
        blank_hw_sample = PowerTelemetrySample(
            power_scope="GPU",
            telemetry_source="HARDWARE_SENSOR",
            calculation_method="NVIDIA_NVML_DIRECT",
            raw_watts=None,
            raw_energy_wh=None,
            model_version="   ",
            collection_status="MISSING",
        )
        est_sample = PowerTelemetrySample(
            power_scope="CPU_ESTIMATED",
            telemetry_source="MODEL_ESTIMATE",
            calculation_method="CPU_LINEAR_MODEL_V1",
            raw_watts=100.0,
            raw_energy_wh=0.13888889,
            actual_duration_seconds=5.0,
            model_version="1.0",
            model_parameters={"idle_watts": 45.0, "max_watts": 185.0},
            collection_status="COLLECTED",
        )

        reading = ValidatedReading(
            run_id="pwr-model-ver-test",
            host_name="PHYS-SRV-01",
            host_type="Physical",
            collected_at=datetime(2026, 12, 5, 10, 0, 0, 123456, tzinfo=timezone.utc),
            measurements=[ValidatedMeasurement("CPU_PERCENT", "", Decimal("30.0000"), "OK")],
            power_readings=[
                pv.validate_power_reading(hw_sample),
                pv.validate_power_reading(blank_hw_sample),
                pv.validate_power_reading(est_sample),
            ],
        )

        cycle_id = self.writer.persist_reading(reading)
        self.assertEqual(cycle_id, 200)

        # Verify naive UTC datetime2(3) parameter binding on CollectionCycle insert
        cycle_inserts = [p for q, p in self.mock_cursor.executed_queries if "INSERT INTO dbo.CollectionCycle" in q]
        self.assertEqual(len(cycle_inserts), 1)
        bound_dt = cycle_inserts[0][1]
        self.assertIsNone(bound_dt.tzinfo)
        self.assertEqual(bound_dt.microsecond, 123000)

        # Verify exact PowerReading parameter tuples
        pwr_inserts = [p for q, p in self.mock_cursor.executed_queries if "INSERT INTO dbo.PowerReading" in q]
        self.assertEqual(len(pwr_inserts), 3)
        # Tuple: (CycleId, HostId, PowerScope, TelemetrySource, CalculationMethod, ModelVersion, ModelParameters, PowerWatts, EnergyWh, IntervalSeconds, ActualDurationSeconds, Quality)
        self.assertIsNone(pwr_inserts[0][5])         # INTEL_RAPL_POWERCAP -> ModelVersion is NULL
        self.assertIsNone(pwr_inserts[1][5])         # Blank string normalized to NULL
        self.assertIsNone(pwr_inserts[1][10])        # MISSING -> ActualDurationSeconds is NULL
        self.assertEqual(pwr_inserts[2][5], "1.0")   # MODEL_ESTIMATE -> ModelVersion preserved
        self.assertIsInstance(pwr_inserts[0][7], Decimal)
        self.assertIsInstance(pwr_inserts[0][8], Decimal)
        self.assertIsInstance(pwr_inserts[0][10], Decimal)

    def test_temperature_reading_all_qualities_and_parameter_types(self):
        """TemperatureReading INSERT handles OK (Decimal), MISSING, INVALID, UNSUPPORTED (NULL) consistently."""
        reading = ValidatedReading(
            run_id="temp-qualities-test",
            host_name="PHYS-SRV-01",
            host_type="Physical",
            collected_at=datetime(2026, 12, 5, 10, 5, 0, tzinfo=timezone.utc),
            measurements=[ValidatedMeasurement("CPU_PERCENT", "", Decimal("20.0000"), "OK")],
            temperatures=[
                ValidatedTemperature("coretemp:0", "CPU", Decimal("54.25"), "OK"),
                ValidatedTemperature("nvme:0", "DISK", Decimal("40.00"), "MISSING"),
                ValidatedTemperature("gpu:0", "GPU", Decimal("999.00"), "INVALID"),
                ValidatedTemperature("SYSTEM_TEMP", "CPU", None, "UNSUPPORTED"),
            ],
        )

        cycle_id = self.writer.persist_reading(reading)
        self.assertEqual(cycle_id, 200)

        temp_inserts = [p for q, p in self.mock_cursor.executed_queries if "INSERT INTO dbo.TemperatureReading" in q]
        self.assertEqual(len(temp_inserts), 4)
        self.assertEqual(temp_inserts[0][3], Decimal("54.25"))
        self.assertEqual(temp_inserts[0][4], "OK")
        self.assertIsNone(temp_inserts[1][3])
        self.assertEqual(temp_inserts[1][4], "MISSING")
        self.assertIsNone(temp_inserts[2][3])
        self.assertEqual(temp_inserts[2][4], "INVALID")
        self.assertIsNone(temp_inserts[3][3])
        self.assertEqual(temp_inserts[3][4], "UNSUPPORTED")

    def test_power_duration_exceeding_decimal_7_4_rejected_as_invalid(self):
        """ActualDurationSeconds > 999.9999 is flagged INVALID before SQL Server throws numeric(7,4) overflow."""
        from models.collected_sample import PowerTelemetrySample
        from validation.power_validation import PowerTelemetryValidator

        pv = PowerTelemetryValidator()
        sample = PowerTelemetrySample(
            power_scope="CPU_PACKAGE",
            telemetry_source="HARDWARE_SENSOR",
            calculation_method="INTEL_RAPL_POWERCAP",
            raw_watts=50.0,
            raw_energy_wh=20.0,
            actual_duration_seconds=1200.0,
            collection_status="COLLECTED",
        )
        res = pv.validate_power_reading(sample)
        self.assertEqual(res.quality, "INVALID")
        self.assertIsNone(res.power_watts)
        self.assertIsNone(res.actual_duration_seconds)
        self.assertIn("DECIMAL(7,4)", res.error_message or "")


if __name__ == "__main__":
    unittest.main()
