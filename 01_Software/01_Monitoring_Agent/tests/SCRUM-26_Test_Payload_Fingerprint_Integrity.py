"""
Project Name: SmartMiniDataCenter
File Name: SCRUM-26_Test_Payload_Fingerprint_Integrity.py
Related SCRUM ID: SCRUM-26 / SCRUM-24
Purpose: Test suite verifying payload fingerprint determinism, replay idempotency, conflict detection, zero vs NULL semantics, decimal normalization, ordering invariance, and queue safety without database overwrites.
Main Responsibilities:
    - Verify deterministic SHA-256 payload fingerprint generation.
    - Verify conflict detection across CPU, RAM, Network, Temperature, and Power changes.
    - Verify zero vs NULL semantic distinction.
    - Verify Decimal normalization invariance.
    - Verify collection ordering invariance.
    - Verify operational metadata invariance (run_id, failure_reason).
    - Verify existing database rows are never overwritten on conflict.
    - Verify conflicting DLQ batches are never acknowledged or deleted.
Related Modules or Dependencies:
    - unittest, tempfile, shutil, datetime, decimal
    - validation.SCRUM-25_Validation_Models
    - persistence.SCRUM-24_SQL_Server_Writer
    - tests.fixtures.SCRUM-26_Mock_SQL_Server
Related SCRUM Tickets:
    - SCRUM-24 (SQL Server Persistence)
    - SCRUM-25 (Validation Engine)
    - SCRUM-26 (Test Fixtures & System Integration)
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
    canonical_decimal_str,
    canonical_datetime_str,
    compute_canonical_fingerprint,
    compute_payload_fingerprint,
)
from persistence import (
    SQLServerWriter,
    TransactionManager,
    MetricCatalog,
    RetryHandler,
    QueueManager,
    PayloadConflictError,
)
from tests.fixtures import (
    make_test_validated_reading,
    MockSQLServerDatabase,
    MockSQLConnection,
)


class TestPayloadFingerprintIntegrity(unittest.TestCase):
    """
    Test suite for SCRUM-24/26 Idempotency Integrity Fix.
    Verifies full child payload fingerprinting, replay safety, and DLQ retention.
    """

    def setUp(self):
        self.test_dir = tempfile.mkdtemp()
        self.queue_file = os.path.join(self.test_dir, "test_fingerprint_dlq.jsonl")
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
        self.base_time = datetime(2026, 11, 15, 18, 0, 0, tzinfo=timezone.utc)

    def tearDown(self):
        shutil.rmtree(self.test_dir, ignore_errors=True)

    def test_01_identical_metadata_and_measurements_identical_fingerprint(self):
        """Case 1: Identical metadata and identical measurements produce identical fingerprint and idempotent replay."""
        r1 = make_test_validated_reading(run_id="run-fp-01a", collected_at=self.base_time)
        r2 = make_test_validated_reading(run_id="run-fp-01b", collected_at=self.base_time)

        fp1 = r1.compute_fingerprint()
        fp2 = r2.compute_fingerprint()
        self.assertEqual(fp1, fp2)
        self.assertEqual(len(fp1), 64)

        cycle_id_1 = self.writer.persist_reading(r1)
        self.assertIsNotNone(cycle_id_1)
        self.assertEqual(len(self.db.collection_cycles), 1)

        # Second replay must be recognized as identical replay without duplicates
        cycle_id_2 = self.writer.persist_reading(r2)
        self.assertEqual(cycle_id_1, cycle_id_2)
        self.assertEqual(len(self.db.collection_cycles), 1)

    def test_02_different_cpu_value_causes_conflict(self):
        """Case 2: Same metadata but different CPU value produces different fingerprint and causes PayloadConflictError."""
        r1 = make_test_validated_reading(run_id="run-cpu-orig", collected_at=self.base_time)
        r2 = make_test_validated_reading(run_id="run-cpu-conflict", collected_at=self.base_time)
        # Modify CPU measurement in r2
        r2.measurements = [
            m if m.metric_code != "CPU_PERCENT" else ValidatedMeasurement("CPU_PERCENT", "", Decimal("75.0000"), "OK")
            for m in r2.measurements
        ]

        self.assertNotEqual(r1.compute_fingerprint(), r2.compute_fingerprint())

        c1 = self.writer.persist_reading(r1)
        self.assertIsNotNone(c1)

        # Attempt inserting conflicting CPU reading
        c2 = self.writer.persist_reading(r2)
        self.assertIsNone(c2)  # Routed to DLQ due to conflict
        self.assertEqual(self.queue_mgr.get_pending_count(), 1)
        pending = self.queue_mgr.load_pending_batches()
        self.assertIn("Payload conflict detected", pending[0].cycle_error_message or "")

    def test_03_different_ram_value_causes_conflict(self):
        """Case 3: Same metadata but different RAM value produces different fingerprint and causes PayloadConflictError."""
        r1 = make_test_validated_reading(run_id="run-ram-orig", collected_at=self.base_time)
        r2 = make_test_validated_reading(run_id="run-ram-conflict", collected_at=self.base_time)
        r2.measurements = [
            m if m.metric_code != "RAM_PERCENT" else ValidatedMeasurement("RAM_PERCENT", "", Decimal("85.0000"), "OK")
            for m in r2.measurements
        ]

        self.assertNotEqual(r1.compute_fingerprint(), r2.compute_fingerprint())

        c1 = self.writer.persist_reading(r1)
        self.assertIsNotNone(c1)

        c2 = self.writer.persist_reading(r2)
        self.assertIsNone(c2)
        self.assertEqual(self.queue_mgr.get_pending_count(), 1)

    def test_04_different_network_instance_or_value_causes_conflict(self):
        """Case 4: Same metadata but different network instance or value produces different fingerprint."""
        # Subtest 4a: Different network instance name
        r_base = make_test_validated_reading(run_id="run-net-base", collected_at=self.base_time)
        r_inst = make_test_validated_reading(run_id="run-net-inst", collected_at=self.base_time)
        r_inst.measurements = [
            m if m.metric_code != "NET_SENT_BYTES" else ValidatedMeasurement("NET_SENT_BYTES", "eth1", Decimal("0.0000"), "OK")
            for m in r_inst.measurements
        ]
        self.assertNotEqual(r_base.compute_fingerprint(), r_inst.compute_fingerprint())

        # Subtest 4b: Different network bytes value
        r_val = make_test_validated_reading(run_id="run-net-val", collected_at=self.base_time)
        r_val.measurements = [
            m if m.metric_code != "NET_RECV_BYTES" else ValidatedMeasurement("NET_RECV_BYTES", "eth0", Decimal("99999.0000"), "OK")
            for m in r_val.measurements
        ]
        self.assertNotEqual(r_base.compute_fingerprint(), r_val.compute_fingerprint())

        # Persist base and verify conflict on instance change
        c_base = self.writer.persist_reading(r_base)
        self.assertIsNotNone(c_base)
        c_conflict = self.writer.persist_reading(r_inst)
        self.assertIsNone(c_conflict)
        self.assertEqual(self.queue_mgr.get_pending_count(), 1)

    def test_05_different_temperature_reading_causes_conflict(self):
        """Case 5: Different temperature reading causes fingerprint change and PayloadConflictError."""
        r1 = make_test_validated_reading(run_id="run-temp-1", collected_at=self.base_time)
        r2 = make_test_validated_reading(run_id="run-temp-2", collected_at=self.base_time)
        r2.temperatures = [
            ValidatedTemperature("coretemp:0", "CPU", Decimal("65.00"), "OK")
        ]

        self.assertNotEqual(r1.compute_fingerprint(), r2.compute_fingerprint())

        c1 = self.writer.persist_reading(r1)
        self.assertIsNotNone(c1)
        c2 = self.writer.persist_reading(r2)
        self.assertIsNone(c2)
        self.assertEqual(self.queue_mgr.get_pending_count(), 1)

    def test_06_different_power_reading_causes_conflict(self):
        """Case 6: Different power reading causes fingerprint change and PayloadConflictError."""
        r1 = make_test_validated_reading(run_id="run-pwr-1", collected_at=self.base_time)
        r2 = make_test_validated_reading(run_id="run-pwr-2", collected_at=self.base_time)
        r2.power_readings = [
            ValidatedPowerReading(
                power_scope="CPU_PACKAGE",
                telemetry_source="HARDWARE_SENSOR",
                calculation_method="INTEL_RAPL_POWERCAP",
                power_watts=Decimal("85.5000"),
                energy_wh=Decimal("0.11875000"),
                interval_seconds=5,
                actual_duration_seconds=Decimal("5.0000"),
                quality="OK",
            )
        ]

        self.assertNotEqual(r1.compute_fingerprint(), r2.compute_fingerprint())

        c1 = self.writer.persist_reading(r1)
        self.assertIsNotNone(c1)
        c2 = self.writer.persist_reading(r2)
        self.assertIsNone(c2)
        self.assertEqual(self.queue_mgr.get_pending_count(), 1)

    def test_07_null_and_zero_produce_different_fingerprints(self):
        """Case 7: NULL and numeric zero produce strictly different fingerprints."""
        r_zero = ValidatedReading(
            run_id="run-zero",
            host_name="SIMULATED-PHYS-01",
            host_type="Physical",
            collected_at=self.base_time,
            measurements=[ValidatedMeasurement("CPU_PERCENT", "", Decimal("0.0"), "OK")],
        )
        r_null = ValidatedReading(
            run_id="run-null",
            host_name="SIMULATED-PHYS-01",
            host_type="Physical",
            collected_at=self.base_time,
            measurements=[ValidatedMeasurement("CPU_PERCENT", "", None, "MISSING")],
        )

        self.assertEqual(canonical_decimal_str(Decimal("0.0")), "0")
        self.assertIsNone(canonical_decimal_str(None))
        self.assertNotEqual(r_zero.compute_fingerprint(), r_null.compute_fingerprint())

    def test_08_decimal_representations_normalized_consistently(self):
        """Case 8: Differently scaled decimal representations normalize consistently."""
        self.assertEqual(canonical_decimal_str(Decimal("100.00")), "100")
        self.assertEqual(canonical_decimal_str(Decimal("100")), "100")
        self.assertEqual(canonical_decimal_str(Decimal("35.5000")), "35.5")
        self.assertEqual(canonical_decimal_str(Decimal("35.5")), "35.5")
        self.assertEqual(canonical_decimal_str(Decimal("0.0000")), "0")
        self.assertEqual(canonical_decimal_str(Decimal("0")), "0")

        r_scaled = ValidatedReading(
            run_id="run-scaled",
            host_name="SIMULATED-PHYS-01",
            host_type="Physical",
            collected_at=self.base_time,
            measurements=[
                ValidatedMeasurement("CPU_PERCENT", "", Decimal("35.5000"), "OK"),
                ValidatedMeasurement("RAM_PERCENT", "", Decimal("100.00"), "OK"),
            ],
        )
        r_unscaled = ValidatedReading(
            run_id="run-unscaled",
            host_name="SIMULATED-PHYS-01",
            host_type="Physical",
            collected_at=self.base_time,
            measurements=[
                ValidatedMeasurement("CPU_PERCENT", "", Decimal("35.5"), "OK"),
                ValidatedMeasurement("RAM_PERCENT", "", Decimal("100"), "OK"),
            ],
        )
        self.assertEqual(r_scaled.compute_fingerprint(), r_unscaled.compute_fingerprint())

    def test_09_collection_ordering_invariance(self):
        """Case 9: Collection ordering of child arrays does not change the payload fingerprint."""
        m_a = ValidatedMeasurement("CPU_PERCENT", "", Decimal("30.0"), "OK")
        m_b = ValidatedMeasurement("RAM_PERCENT", "", Decimal("60.0"), "OK")
        m_c = ValidatedMeasurement("DISK_PERCENT", "/", Decimal("40.0"), "OK")
        m_d = ValidatedMeasurement("NET_SENT_BYTES", "eth0", Decimal("100.0"), "OK")

        t_a = ValidatedTemperature("coretemp:0", "CPU", Decimal("45.0"), "OK")
        t_b = ValidatedTemperature("nvme:0", "Storage", Decimal("38.0"), "OK")

        p_a = ValidatedPowerReading("CPU_PACKAGE", "HARDWARE_SENSOR", "INTEL_RAPL_POWERCAP", Decimal("45.0"), Decimal("0.06"), quality="OK")
        p_b = ValidatedPowerReading("GPU", "HARDWARE_SENSOR", "NVIDIA_NVML", Decimal("30.0"), Decimal("0.04"), quality="OK")

        r_ordered = ValidatedReading(
            run_id="run-order-1",
            host_name="SIMULATED-PHYS-01",
            host_type="Physical",
            collected_at=self.base_time,
            measurements=[m_a, m_b, m_c, m_d],
            temperatures=[t_a, t_b],
            power_readings=[p_a, p_b],
        )

        r_reversed = ValidatedReading(
            run_id="run-order-2",
            host_name="SIMULATED-PHYS-01",
            host_type="Physical",
            collected_at=self.base_time,
            measurements=[m_d, m_b, m_a, m_c],  # Shuffled
            temperatures=[t_b, t_a],            # Reversed
            power_readings=[p_b, p_a],          # Reversed
        )

        self.assertEqual(r_ordered.compute_fingerprint(), r_reversed.compute_fingerprint())

    def test_10_operational_metadata_invariance(self):
        """Case 10: Operational metadata (run_id, failure_reason) does not change fingerprint."""
        r1 = make_test_validated_reading(run_id="run-alpha-12345", collected_at=self.base_time)
        r2 = make_test_validated_reading(run_id="run-beta-98765", collected_at=self.base_time)
        r2.failure_reason = "Connection reset by peer during commit return"

        self.assertEqual(r1.compute_fingerprint(), r2.compute_fingerprint())

    def test_11_existing_database_rows_never_overwritten_on_conflict(self):
        """Case 11: Existing database rows are never overwritten when a conflicting payload is rejected."""
        r_orig = make_test_validated_reading(run_id="run-orig", collected_at=self.base_time)
        r_conflict = make_test_validated_reading(run_id="run-conflict", collected_at=self.base_time)
        r_conflict.measurements = [
            m if m.metric_code != "CPU_PERCENT" else ValidatedMeasurement("CPU_PERCENT", "", Decimal("99.9999"), "OK")
            for m in r_conflict.measurements
        ]

        # Persist original
        c_id = self.writer.persist_reading(r_orig)
        self.assertIsNotNone(c_id)

        # Inspect database before conflict attempt
        db_meas_before = [m for m in self.db.measurements if m["CycleId"] == c_id]
        cpu_val_before = next(m["MetricValue"] for m in db_meas_before if m["MetricId"] == 1)
        self.assertEqual(cpu_val_before, Decimal("35.0000"))

        # Attempt to persist conflicting batch
        c_conflict = self.writer.persist_reading(r_conflict)
        self.assertIsNone(c_conflict)

        # Inspect database after conflict attempt - MUST BE EXACTLY IDENTICAL
        db_meas_after = [m for m in self.db.measurements if m["CycleId"] == c_id]
        cpu_val_after = next(m["MetricValue"] for m in db_meas_after if m["MetricId"] == 1)
        self.assertEqual(cpu_val_after, Decimal("35.0000"))  # NEVER OVERWRITTEN!
        self.assertEqual(len(self.db.collection_cycles), 1)

    def test_12_conflicting_dlq_batch_never_acknowledged_as_replayed(self):
        """Case 12: Conflicting DLQ batch is never acknowledged as successfully replayed and remains in DLQ."""
        # Setup: cycle already exists in DB
        r_db = make_test_validated_reading(run_id="run-committed-db", collected_at=self.base_time)
        c_id = self.writer.persist_reading(r_db)
        self.assertIsNotNone(c_id)

        # Enqueue conflicting batch into DLQ
        r_bad = make_test_validated_reading(run_id="run-bad-conflict", collected_at=self.base_time)
        r_bad.measurements = [
            m if m.metric_code != "CPU_PERCENT" else ValidatedMeasurement("CPU_PERCENT", "", Decimal("99.0000"), "OK")
            for m in r_bad.measurements
        ]
        self.queue_mgr.enqueue_failed_batch(r_bad, "Pre-existing failure")
        self.assertEqual(self.queue_mgr.get_pending_count(), 1)

        # Replay queued batches: replay MUST FAIL for the conflicting batch
        replayed_count = self.writer.replay_queued_batches()
        self.assertEqual(replayed_count, 0)

        # The conflicting batch MUST STILL REMAIN in DLQ
        self.assertEqual(self.queue_mgr.get_pending_count(), 1)
        pending = self.queue_mgr.load_pending_batches()
        self.assertEqual(len(pending), 1)
        self.assertEqual(pending[0].run_id, "run-bad-conflict")

    def test_13_datetime2_3_non_multiple_of_1000_microseconds_replay(self):
        """Case 13: Timestamp with 6-digit microseconds (e.g. 123456) produces identical fingerprint after datetime2(3) storage."""
        t_micro = datetime(2026, 11, 15, 12, 30, 10, 123456, tzinfo=timezone.utc)
        self.assertEqual(canonical_datetime_str(t_micro), "2026-11-15T12:30:10.123Z")

        reading = make_test_validated_reading(run_id="run-microsec-test", collected_at=t_micro)

        # 1. First attempt: commits in SQL Server (storing datetime2(3) precision .123000), but connection drops before ack
        self.db.drop_connection_after_commit = True
        c_id1 = self.writer.persist_reading(reading)
        self.assertIsNone(c_id1)
        self.assertEqual(self.queue_mgr.get_pending_count(), 1)

        # Confirm DB stored the cycle with datetime2(3) precision
        self.assertEqual(len(self.db.collection_cycles), 1)
        stored_cycle = list(self.db.collection_cycles.values())[0]
        self.assertEqual(stored_cycle["CollectedAtUtc"].microsecond, 123000)

        # 2. Replay from DLQ after link recovers
        self.db.drop_connection_after_commit = False
        replayed_count = self.writer.replay_queued_batches()

        # Replay MUST succeed idempotently without PayloadConflictError!
        self.assertEqual(replayed_count, 1)
        self.assertEqual(len(self.db.collection_cycles), 1)
        self.assertEqual(self.queue_mgr.get_pending_count(), 0)

    def test_14_inconsistent_host_identity_causes_conflict(self):
        """Case 14: Inconsistent host identity between incoming reading and stored dbo.Host triggers PayloadConflictError."""
        # Setup: Cycle already exists for HostId=10 (authoritative HostName='SIMULATED-PHYS-01')
        t_stamp = datetime(2026, 11, 15, 14, 0, 0, tzinfo=timezone.utc)
        r_orig = make_test_validated_reading(run_id="run-host-orig", collected_at=t_stamp, host_name="SIMULATED-PHYS-01")
        c_id = self.writer.persist_reading(r_orig)
        self.assertIsNotNone(c_id)

        # Incoming batch attempts replay on HostId=10, but claims host_name='ROGUE-HOST-02'
        r_rogue = make_test_validated_reading(run_id="run-host-rogue", collected_at=t_stamp, host_name="ROGUE-HOST-02")
        with self.assertRaises(PayloadConflictError) as ctx:
            # Call _check_existing_cycle directly with host_id=10
            cursor = self.tx_mgr.get_connection().cursor()
            self.writer._check_existing_cycle(cursor, host_id=10, reading=r_rogue, db_host_type="Physical")
        self.assertIn("Payload conflict detected", str(ctx.exception))

    def test_15_decimal_20_4_boundary_values_and_normalization(self):
        """Case 15: DECIMAL(20,4) boundary values and arbitrary exponents normalize without rounding."""
        # DECIMAL(20,4) maximum boundary: 16 integer digits, 4 fractional digits
        max_decimal = Decimal("9999999999999999.9999")
        min_decimal = Decimal("-9999999999999999.9999")
        small_decimal = Decimal("0.0001")
        trailing_decimal = Decimal("1234567890123456.1200")

        self.assertEqual(canonical_decimal_str(max_decimal), "9999999999999999.9999")
        self.assertEqual(canonical_decimal_str(min_decimal), "-9999999999999999.9999")
        self.assertEqual(canonical_decimal_str(small_decimal), "0.0001")
        self.assertEqual(canonical_decimal_str(trailing_decimal), "1234567890123456.12")

        # Persistence with boundary decimal value
        t_stamp = datetime(2026, 11, 15, 14, 30, 0, tzinfo=timezone.utc)
        r_boundary = ValidatedReading(
            run_id="run-boundary-dec",
            host_name="SIMULATED-PHYS-01",
            host_type="Physical",
            collected_at=t_stamp,
            measurements=[
                ValidatedMeasurement("NET_RECV_BYTES", "eth0", max_decimal, "OK"),
            ],
        )
        c_id = self.writer.persist_reading(r_boundary)
        self.assertIsNotNone(c_id)

        # Idempotent replay with different exponent scaling (trailing zeros)
        r_boundary_scaled = ValidatedReading(
            run_id="run-boundary-dec-scaled",
            host_name="SIMULATED-PHYS-01",
            host_type="Physical",
            collected_at=t_stamp,
            measurements=[
                ValidatedMeasurement("NET_RECV_BYTES", "eth0", Decimal("9999999999999999.999900"), "OK"),
            ],
        )
        c_id2 = self.writer.persist_reading(r_boundary_scaled)
        self.assertEqual(c_id, c_id2)
        self.assertEqual(len(self.db.collection_cycles), 1)


if __name__ == "__main__":
    unittest.main()
