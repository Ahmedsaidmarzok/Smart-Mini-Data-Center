"""
Project Name: SmartMiniDataCenter
File Name: SCRUM-26_Test_Pipeline_Integration.py
Related SCRUM ID: SCRUM-26
Purpose: End-to-end integration tests connecting Collectors, Validation, and Persistence pipelines.
Main Responsibilities:
    - Test full pipeline: Fake Providers -> Collectors -> Cycle -> Validation -> Writer -> Database.
    - Verify healthy physical host collection and transactional persistence across all tables.
    - Verify virtual machine host cycle skips power collection and obeys TR_PowerReading_PhysicalOnly.
    - Verify partial degradation: missing sensors, unsupported platforms, and invalid values preserve NULL semantics.
Related Modules or Dependencies:
    - unittest, unittest.mock, pathlib, tempfile, shutil, datetime, decimal
    - config, models, collectors, services, validation, persistence, tests.fixtures
Related SCRUM Tickets:
    - SCRUM-23 (Metric Collection): Upstream telemetry pipeline.
    - SCRUM-25 (Validation Engine): Midstream validation and quality engine.
    - SCRUM-24 (SQL Server Persistence): Downstream transactional persistence.
"""

from datetime import datetime, timezone
from decimal import Decimal
import os
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch

_AGENT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if _AGENT_ROOT not in sys.path:
    sys.path.insert(0, _AGENT_ROOT)

import config
import models
import collectors
import services
import validation
import persistence
import tests.fixtures as fixtures

from config import AgentConfig
from services import CollectionCycleService
from validation import TelemetryValidationEngine
from persistence import (
    SQLServerWriter,
    TransactionManager,
    MetricCatalog,
    RetryHandler,
    QueueManager,
)
from tests.fixtures import (
    DeterministicClock,
    FakeCPUProvider,
    FakeRAMProvider,
    FakeDiskProvider,
    FakeNetworkProvider,
    FakeTemperatureProvider,
    FakeIntelRAPLProvider,
    FakeNVMLProvider,
    MockSQLServerDatabase,
    MockSQLConnection,
)


class TestFullPipelineIntegration(unittest.TestCase):
    """End-to-end integration test suite connecting SCRUM-23, SCRUM-25, and SCRUM-24."""

    def setUp(self):
        self.test_dir = tempfile.mkdtemp()
        self.queue_file = os.path.join(self.test_dir, "pipeline_failed_batches.jsonl")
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
        self.validation_engine = TelemetryValidationEngine()

    def tearDown(self):
        shutil.rmtree(self.test_dir, ignore_errors=True)

    def test_end_to_end_physical_host_healthy_pipeline(self):
        """Simulate healthy physical host: collect -> validate -> persist -> verify DB state."""
        cpu_p = FakeCPUProvider(default_percent=42.0)
        ram_p = FakeRAMProvider(percent=70.0)
        disk_p = FakeDiskProvider()
        net_p = FakeNetworkProvider()
        temp_p = FakeTemperatureProvider()

        rapl_dir = Path(self.test_dir) / "rapl"
        rapl_p = FakeIntelRAPLProvider(base_dir=rapl_dir, initial_energy_uj=1_000_000_000)

        cfg = AgentConfig(
            host_name="PHYS-SRV-01",
            host_type="Physical",
            power_idle_watts=45.0,
            power_max_watts=185.0,
            rapl_base_path=str(rapl_dir),
            enable_nvml=False,  # Test without NVML
        )

        with patch("psutil.cpu_percent", side_effect=cpu_p.cpu_percent), \
             patch("psutil.virtual_memory", side_effect=ram_p.virtual_memory), \
             patch("psutil.disk_partitions", side_effect=disk_p.disk_partitions), \
             patch("psutil.disk_usage", side_effect=disk_p.disk_usage), \
             patch("psutil.net_io_counters", side_effect=net_p.net_io_counters), \
             patch("psutil.sensors_temperatures", side_effect=temp_p.sensors_temperatures, create=True):

            cycle_service = CollectionCycleService(cfg)

            # Prime RAPL counter
            cycle_service.execute_cycle()
            # Advance simulated energy by 300 Joules
            rapl_p.consume_energy(300.0)

            # Cycle 2: Produces full valid telemetry
            raw_sample = cycle_service.execute_cycle()
            validated_reading = self.validation_engine.validate_cycle(raw_sample)
            cycle_id = self.writer.persist_reading(validated_reading)

            self.assertIsNotNone(cycle_id)
            self.assertEqual(validated_reading.cycle_status, "OK")

            # Verify persisted records in mock database
            self.assertIn(cycle_id, self.db.collection_cycles)
            cycle_row = self.db.collection_cycles[cycle_id]
            self.assertEqual(cycle_row["HostId"], 1)
            self.assertEqual(cycle_row["Status"], "OK")
            self.assertEqual(cycle_row["IntervalSeconds"], 5)

            # Verify measurements
            persisted_metrics = [m["MetricId"] for m in self.db.measurements if m["CycleId"] == cycle_id]
            self.assertIn(1, persisted_metrics)  # CPU_PERCENT
            self.assertIn(2, persisted_metrics)  # RAM_PERCENT
            self.assertIn(3, persisted_metrics)  # DISK_PERCENT
            self.assertIn(4, persisted_metrics)  # NET_SENT_BYTES
            self.assertIn(5, persisted_metrics)  # NET_RECV_BYTES

            # Verify temperature readings
            temp_rows = [t for t in self.db.temperature_readings if t["CycleId"] == cycle_id]
            self.assertTrue(len(temp_rows) > 0)
            self.assertEqual(temp_rows[0]["Quality"], "OK")

            # Verify power readings
            pwr_rows = [p for p in self.db.power_readings if p["CycleId"] == cycle_id]
            self.assertTrue(len(pwr_rows) > 0)
            scopes = [p["PowerScope"] for p in pwr_rows]
            self.assertIn("CPU_ESTIMATED", scopes)

    def test_end_to_end_vm_host_skips_power_readings(self):
        """Simulate VM host: collectors skip power, validation passes, zero power rows inserted."""
        cpu_p = FakeCPUProvider(default_percent=20.0)
        ram_p = FakeRAMProvider(percent=45.0)

        cfg = AgentConfig(
            host_name="VM-GUEST-01",
            host_type="VM",
        )

        with patch("psutil.cpu_percent", side_effect=cpu_p.cpu_percent), \
             patch("psutil.virtual_memory", side_effect=ram_p.virtual_memory), \
             patch("psutil.disk_partitions", return_value=[]), \
             patch("psutil.net_io_counters", return_value={}):

            cycle_service = CollectionCycleService(cfg)
            raw_sample = cycle_service.execute_cycle()
            validated_reading = self.validation_engine.validate_cycle(raw_sample)
            cycle_id = self.writer.persist_reading(validated_reading)

            self.assertIsNotNone(cycle_id)
            self.assertEqual(validated_reading.host_type, "VM")
            self.assertEqual(len(validated_reading.power_readings), 0)

            # Strictly verify NO power readings in database for this VM cycle
            pwr_rows = [p for p in self.db.power_readings if p["CycleId"] == cycle_id]
            self.assertEqual(len(pwr_rows), 0)

    def test_partial_degradation_preserves_null_and_quality(self):
        """When disk is inaccessible and temperature unsupported, verifies PARTIAL status and NULL semantics."""
        cpu_p = FakeCPUProvider(default_percent=30.0)
        ram_p = FakeRAMProvider(percent=50.0)
        disk_p = FakeDiskProvider()
        disk_p.should_raise = PermissionError("EACCES /data denied")
        temp_p = FakeTemperatureProvider(is_supported=False)

        cfg = AgentConfig(
            host_name="PHYS-SRV-01",
            host_type="Physical",
            power_idle_watts=45.0,
            power_max_watts=185.0,
            enable_rapl=False,
            enable_nvml=False,
        )

        with patch("psutil.cpu_percent", side_effect=cpu_p.cpu_percent), \
             patch("psutil.virtual_memory", side_effect=ram_p.virtual_memory), \
             patch("psutil.disk_partitions", side_effect=disk_p.disk_partitions), \
             patch("psutil.disk_usage", side_effect=disk_p.disk_usage), \
             patch("psutil.net_io_counters", return_value={}), \
             patch("psutil.sensors_temperatures", side_effect=temp_p.sensors_temperatures, create=True):

            cycle_service = CollectionCycleService(cfg)
            raw_sample = cycle_service.execute_cycle()
            validated_reading = self.validation_engine.validate_cycle(raw_sample)
            cycle_id = self.writer.persist_reading(validated_reading)

            self.assertIsNotNone(cycle_id)
            self.assertEqual(validated_reading.cycle_status, "PARTIAL")

            # Check temperature reading in DB: must be Quality='UNSUPPORTED' with TemperatureC=NULL
            temp_rows = [t for t in self.db.temperature_readings if t["CycleId"] == cycle_id]
            self.assertEqual(len(temp_rows), 1)
            self.assertEqual(temp_rows[0]["Quality"], "UNSUPPORTED")
            self.assertIsNone(temp_rows[0]["TemperatureC"])


if __name__ == "__main__":
    unittest.main()
