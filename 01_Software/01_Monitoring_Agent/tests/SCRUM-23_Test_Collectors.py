"""
Project Name: SmartMiniDataCenter
File Name: SCRUM-23_Test_Collectors.py
Related SCRUM ID: SCRUM-23
Purpose: Unit test suite for SCRUM-23 telemetry collectors, configuration, and orchestration.
Main Responsibilities:
    - Test AgentConfig loading, environment parsing, and validation boundaries.
    - Test CPU, RAM, Disk, Network, and Temperature collectors.
    - Test failure isolation and zero-value preservation.
    - Test CollectionCycleService orchestration for Physical vs VM hosts.
Related Modules or Dependencies:
    - unittest, unittest.mock, math, os, sys, config, models, collectors, services
Related SCRUM Tickets:
    - SCRUM-25 (Validation Engine): Verifies compatibility with downstream validation contracts.
    - SCRUM-26 (Test Fixtures): Provides foundation for system fixture testing.
"""

import math
import os
import sys
import unittest
from unittest.mock import MagicMock, patch

# Ensure agent root is in sys.path
_AGENT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if _AGENT_ROOT not in sys.path:
    sys.path.insert(0, _AGENT_ROOT)

import models
import config
import collectors
import services

from config import AgentConfig, ConfigurationError, load_config_from_env
from collectors import (
    CPUCollector,
    RAMCollector,
    DiskCollector,
    NetworkInterfaceCollector,
    TemperatureCollector,
    CPUPowerEstimator,
)
from services import CollectionCycleService


class TestAgentConfig(unittest.TestCase):
    """Test suite for agent configuration loading and validation."""

    def test_default_config_valid(self):
        cfg = AgentConfig(host_name="TEST-SRV-01")
        self.assertEqual(cfg.host_name, "TEST-SRV-01")
        self.assertEqual(cfg.host_type, "Physical")
        self.assertEqual(cfg.collection_interval, 5)
        self.assertEqual(cfg.agent_version, "1.0.0")

    def test_invalid_interval_raises_error(self):
        """Database constraint enforces IntervalSeconds = 5 strictly."""
        with self.assertRaises(ConfigurationError):
            AgentConfig(host_name="TEST-SRV", collection_interval=10)

    def test_invalid_host_type_raises_error(self):
        with self.assertRaises(ConfigurationError):
            AgentConfig(host_name="TEST-SRV", host_type="Container")

    def test_empty_host_name_raises_error(self):
        with self.assertRaises(ConfigurationError):
            AgentConfig(host_name="   ")

    def test_invalid_power_parameters_ordering(self):
        """P_max must be strictly greater than P_idle."""
        with self.assertRaises(ConfigurationError):
            AgentConfig(host_name="TEST-SRV", power_idle_watts=150.0, power_max_watts=100.0)

    def test_invalid_negative_power_parameters(self):
        with self.assertRaises(ConfigurationError):
            AgentConfig(host_name="TEST-SRV", power_idle_watts=-10.0, power_max_watts=100.0)

    def test_load_from_custom_env_dict(self):
        env = {
            "SMDC_HOST_NAME": "HOST-PROD-99",
            "SMDC_HOST_TYPE": "VM",
            "SMDC_COLLECTION_INTERVAL": "5",
            "SMDC_AGENT_VERSION": "2.1.0",
            "SMDC_POWER_IDLE_WATTS": "50.0",
            "SMDC_POWER_MAX_WATTS": "200.0",
        }
        cfg = load_config_from_env(env)
        self.assertEqual(cfg.host_name, "HOST-PROD-99")
        self.assertEqual(cfg.host_type, "VM")
        self.assertEqual(cfg.collection_interval, 5)
        self.assertEqual(cfg.power_idle_watts, 50.0)
        self.assertEqual(cfg.power_max_watts, 200.0)


class TestCPUCollector(unittest.TestCase):
    """Test suite for CPU utilization collector."""

    @patch("psutil.cpu_percent", return_value=42.5)
    def test_cpu_collect_success(self, mock_psutil):
        collector = CPUCollector(prime_on_init=False)
        sample = collector.collect()
        self.assertEqual(sample.metric_code, "CPU_PERCENT")
        self.assertEqual(sample.raw_value, 42.5)
        self.assertEqual(sample.collection_status, "COLLECTED")
        self.assertIsNone(sample.error_detail)

    @patch("psutil.cpu_percent", side_effect=RuntimeError("Kernel query error"))
    def test_cpu_collect_exception_isolation(self, mock_psutil):
        collector = CPUCollector(prime_on_init=False)
        sample = collector.collect()
        self.assertEqual(sample.metric_code, "CPU_PERCENT")
        self.assertIsNone(sample.raw_value)
        self.assertEqual(sample.collection_status, "ERROR")
        self.assertIn("Kernel query error", sample.error_detail)


class TestRAMCollector(unittest.TestCase):
    """Test suite for RAM memory collector."""

    @patch("psutil.virtual_memory")
    def test_ram_collect_success(self, mock_vmem):
        mock_obj = MagicMock()
        mock_obj.percent = 68.2
        mock_vmem.return_value = mock_obj

        collector = RAMCollector()
        sample = collector.collect()
        self.assertEqual(sample.metric_code, "RAM_PERCENT")
        self.assertEqual(sample.raw_value, 68.2)
        self.assertEqual(sample.collection_status, "COLLECTED")

    @patch("psutil.virtual_memory", side_effect=OSError("Memory info error"))
    def test_ram_collect_exception_isolation(self, mock_vmem):
        collector = RAMCollector()
        sample = collector.collect()
        self.assertEqual(sample.metric_code, "RAM_PERCENT")
        self.assertIsNone(sample.raw_value)
        self.assertEqual(sample.collection_status, "ERROR")


class TestDiskCollector(unittest.TestCase):
    """Test suite for storage disk collector."""

    @patch("psutil.disk_usage")
    @patch("psutil.disk_partitions")
    def test_disk_collect_filters_squashfs_and_tmpfs(self, mock_parts, mock_usage):
        # 3 partitions: 1 real (ext4), 1 squashfs, 1 tmpfs
        p1 = MagicMock(mountpoint="/", fstype="ext4")
        p2 = MagicMock(mountpoint="/snap/core", fstype="squashfs")
        p3 = MagicMock(mountpoint="/run", fstype="tmpfs")
        mock_parts.return_value = [p1, p2, p3]

        usage_root = MagicMock(percent=55.0)
        mock_usage.return_value = usage_root

        collector = DiskCollector()
        samples = collector.collect()

        self.assertEqual(len(samples), 1)
        self.assertEqual(samples[0].instance_name, "/")
        self.assertEqual(samples[0].raw_value, 55.0)
        self.assertEqual(samples[0].collection_status, "COLLECTED")

    @patch("psutil.disk_usage", side_effect=PermissionError("Access denied"))
    @patch("psutil.disk_partitions")
    def test_disk_collect_inaccessible_mount_emits_missing(self, mock_parts, mock_usage):
        p1 = MagicMock(mountpoint="/secure", fstype="ext4")
        mock_parts.return_value = [p1]

        collector = DiskCollector()
        samples = collector.collect()

        self.assertEqual(len(samples), 1)
        self.assertEqual(samples[0].instance_name, "/secure")
        self.assertIsNone(samples[0].raw_value)
        self.assertEqual(samples[0].collection_status, "MISSING")


class TestNetworkInterfaceCollector(unittest.TestCase):
    """Test suite for network interface collector."""

    @patch("psutil.net_io_counters")
    def test_network_collect_filters_loopback_and_preserves_zero(self, mock_net):
        c_eth0 = MagicMock(bytes_sent=10240, bytes_recv=20480)
        c_lo = MagicMock(bytes_sent=99999, bytes_recv=99999)
        c_eth1 = MagicMock(bytes_sent=0, bytes_recv=0)  # Zero traffic is valid!
        mock_net.return_value = {"eth0": c_eth0, "lo": c_lo, "eth1": c_eth1}

        collector = NetworkInterfaceCollector()
        samples = collector.collect()

        # Should have eth0 (sent, recv) and eth1 (sent, recv) -> 4 samples; 'lo' excluded
        self.assertEqual(len(samples), 4)

        eth0_sent = [s for s in samples if s.instance_name == "eth0" and s.metric_code == "NET_SENT_BYTES"][0]
        self.assertEqual(eth0_sent.raw_value, 10240.0)

        # Confirm 0.0 is preserved and NOT coerced to None or MISSING
        eth1_sent = [s for s in samples if s.instance_name == "eth1" and s.metric_code == "NET_SENT_BYTES"][0]
        self.assertEqual(eth1_sent.raw_value, 0.0)
        self.assertEqual(eth1_sent.collection_status, "COLLECTED")


class TestTemperatureCollector(unittest.TestCase):
    """Test suite for temperature sensor collector."""

    @patch("psutil.sensors_temperatures", create=True)
    def test_temperature_collect_classification(self, mock_sensors):
        mock_entry_cpu = MagicMock(label="Package id 0", current=48.5)
        mock_entry_nvme = MagicMock(label="Composite", current=35.0)
        mock_sensors.return_value = {
            "coretemp": [mock_entry_cpu],
            "nvme": [mock_entry_nvme],
        }

        collector = TemperatureCollector()
        samples = collector.collect()

        self.assertEqual(len(samples), 2)
        cpu_sample = [s for s in samples if s.component_type == "CPU"][0]
        self.assertEqual(cpu_sample.raw_celsius, 48.5)
        self.assertEqual(cpu_sample.collection_status, "COLLECTED")

        disk_sample = [s for s in samples if s.component_type == "DISK"][0]
        self.assertEqual(disk_sample.raw_celsius, 35.0)
        self.assertEqual(disk_sample.collection_status, "COLLECTED")

    @patch("psutil.sensors_temperatures", return_value={}, create=True)
    def test_temperature_collect_empty_returns_unsupported(self, mock_sensors):
        collector = TemperatureCollector()
        samples = collector.collect()
        self.assertEqual(len(samples), 1)
        self.assertEqual(samples[0].collection_status, "UNSUPPORTED")
        self.assertIsNone(samples[0].raw_celsius)


class TestCPUPowerEstimator(unittest.TestCase):
    """Test suite for CPU linear power estimator."""

    def test_linear_power_calculation(self):
        # Formula: P = 50 + (CPU/100) * (200 - 50)
        # At 50% CPU -> P = 50 + 0.5 * 150 = 125.0 W
        # Energy = 125.0 * (5 / 3600) = 0.17361111 Wh
        estimator = CPUPowerEstimator(idle_watts=50.0, max_watts=200.0, interval_seconds=5)
        sample = estimator.estimate(50.0)

        self.assertEqual(sample.power_scope, "CPU_ESTIMATED")
        self.assertEqual(sample.telemetry_source, "MODEL_ESTIMATE")
        self.assertEqual(sample.calculation_method, "CPU_LINEAR_MODEL_V1")
        self.assertAlmostEqual(sample.raw_watts, 125.0, places=4)
        self.assertAlmostEqual(sample.raw_energy_wh, 125.0 * 5.0 / 3600.0, places=6)
        self.assertEqual(sample.collection_status, "COLLECTED")

    def test_unconfigured_model_returns_missing(self):
        estimator = CPUPowerEstimator(idle_watts=None, max_watts=None)
        sample = estimator.estimate(50.0)
        self.assertEqual(sample.collection_status, "MISSING")
        self.assertIsNone(sample.raw_watts)
        self.assertIsNone(sample.raw_energy_wh)

    def test_none_cpu_utilization_returns_missing(self):
        estimator = CPUPowerEstimator(idle_watts=50.0, max_watts=200.0)
        sample = estimator.estimate(None)
        self.assertEqual(sample.collection_status, "MISSING")
        self.assertIsNone(sample.raw_watts)


class TestCollectionCycleService(unittest.TestCase):
    """Test suite for collection cycle orchestration."""

    @patch("psutil.cpu_percent", return_value=25.0)
    @patch("psutil.virtual_memory")
    @patch("psutil.disk_partitions", return_value=[])
    @patch("psutil.net_io_counters", return_value={})
    def test_physical_host_includes_power_readings(self, mock_net, mock_disk, mock_ram, mock_cpu):
        mock_mem = MagicMock(percent=50.0)
        mock_ram.return_value = mock_mem

        cfg = AgentConfig(
            host_name="PHYS-01",
            host_type="Physical",
            power_idle_watts=40.0,
            power_max_watts=160.0,
        )
        service = CollectionCycleService(cfg)
        cycle = service.execute_cycle()

        self.assertEqual(cycle.host_name, "PHYS-01")
        self.assertEqual(cycle.host_type, "Physical")
        self.assertEqual(cycle.interval_seconds, 5)
        self.assertTrue(len(cycle.run_id) > 0)
        # Power readings should be present for Physical host
        self.assertTrue(len(cycle.power_readings) > 0)

    @patch("psutil.cpu_percent", return_value=25.0)
    @patch("psutil.virtual_memory")
    @patch("psutil.disk_partitions", return_value=[])
    @patch("psutil.net_io_counters", return_value={})
    def test_vm_host_skips_all_power_readings(self, mock_net, mock_disk, mock_ram, mock_cpu):
        mock_mem = MagicMock(percent=50.0)
        mock_ram.return_value = mock_mem

        cfg = AgentConfig(
            host_name="VM-GUEST-01",
            host_type="VM",
        )
        service = CollectionCycleService(cfg)
        cycle = service.execute_cycle()

        self.assertEqual(cycle.host_name, "VM-GUEST-01")
        self.assertEqual(cycle.host_type, "VM")
        # Power readings MUST BE EMPTY for VM hosts per TR_PowerReading_PhysicalOnly
        self.assertEqual(len(cycle.power_readings), 0)


if __name__ == "__main__":
    unittest.main()
