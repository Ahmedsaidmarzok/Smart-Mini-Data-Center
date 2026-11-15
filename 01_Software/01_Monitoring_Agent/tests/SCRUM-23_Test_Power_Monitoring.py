"""
Project Name: SmartMiniDataCenter
File Name: SCRUM-23_Test_Power_Monitoring.py
Related SCRUM ID: SCRUM-23
Purpose: Specialized unit tests for Intel RAPL, NVIDIA NVML, and power telemetry mathematical contracts.
Main Responsibilities:
    - Verify Intel RAPL power and energy calculation across short, long, and nominal durations.
    - Verify counter wrap-around handling using max_energy_range_uj.
    - Verify NVIDIA NVML trapezoidal energy integration and distinct missing-state handling.
    - Verify strict adherence to the closed PowerScope / TelemetrySource database matrix.
    - Enforce that UNSUPPORTED is never emitted for PowerReading.
Related Modules or Dependencies:
    - unittest, unittest.mock, math, os, sys, models, collectors
Related SCRUM Tickets:
    - SCRUM-25 (Validation Engine): Enforces Scope/Source validation and duration checks.
    - SCRUM-24 (SQL Server Persistence): Maps ActualDurationSeconds and canonical columns.
    - SCRUM-26 (Test Fixtures): Provides power telemetry mocks.
"""

import math
import os
import sys
import unittest
from unittest.mock import MagicMock, patch

_AGENT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if _AGENT_ROOT not in sys.path:
    sys.path.insert(0, _AGENT_ROOT)

import models
import collectors

from collectors import (
    IntelRAPLCollector,
    NvidiaNVMLCollector,
    HardwarePowerCollector,
    CPUPowerEstimator,
)

APPROVED_POWER_MATRIX = {
    ("CPU_PACKAGE", "HARDWARE_SENSOR"),
    ("GPU", "HARDWARE_SENSOR"),
    ("CPU_ESTIMATED", "MODEL_ESTIMATE"),
    ("TOTAL_ESTIMATED", "MODEL_ESTIMATE"),
}


class TestIntelRAPLTimingAndEnergyContract(unittest.TestCase):
    """Test suite verifying the Intel RAPL timing and energy mathematical contract."""

    def setUp(self):
        self.collector = IntelRAPLCollector(rapl_base_path="/mock/rapl")

    @patch("time.monotonic")
    @patch.object(IntelRAPLCollector, "_read_energy_joules")
    @patch.object(IntelRAPLCollector, "is_available", return_value=True)
    def test_case_1_short_interval(self, mock_avail, mock_energy, mock_time):
        """Case 1: Actual duration is 4.8000s (DeltaJ = 240 J). Power = 50.0W, Energy = 0.06666667 Wh."""
        # 1st call (prime baseline)
        mock_energy.return_value = 1000.0  # Joules
        mock_time.return_value = 100.0     # Monotonic seconds
        p1 = self.collector.collect()
        self.assertEqual(p1.collection_status, "MISSING")  # Baseline priming

        # 2nd call (4.8s elapsed, 240J consumed)
        mock_energy.return_value = 1240.0
        mock_time.return_value = 104.8
        p2 = self.collector.collect()

        self.assertEqual(p2.collection_status, "COLLECTED")
        self.assertEqual(p2.power_scope, "CPU_PACKAGE")
        self.assertEqual(p2.telemetry_source, "HARDWARE_SENSOR")
        self.assertEqual(p2.calculation_method, "INTEL_RAPL_POWERCAP")

        # Mathematical verification
        expected_watts = 240.0 / 4.8  # 50.0 W
        expected_energy_wh = 240.0 / 3600.0  # 0.06666667 Wh
        self.assertAlmostEqual(p2.raw_watts, expected_watts, places=4)
        self.assertAlmostEqual(p2.raw_energy_wh, expected_energy_wh, places=6)
        self.assertAlmostEqual(p2.actual_duration_seconds, 4.8, places=4)

        # Invariant check: EnergyWh == PowerWatts * ActualDuration / 3600
        recomputed_energy = p2.raw_watts * p2.actual_duration_seconds / 3600.0
        self.assertAlmostEqual(p2.raw_energy_wh, recomputed_energy, places=7)

    @patch("time.monotonic")
    @patch.object(IntelRAPLCollector, "_read_energy_joules")
    @patch.object(IntelRAPLCollector, "is_available", return_value=True)
    def test_case_2_long_interval(self, mock_avail, mock_energy, mock_time):
        """Case 2: Actual duration is 5.2500s (DeltaJ = 315 J). Power = 60.0W, Energy = 0.0875 Wh."""
        # Baseline
        mock_energy.return_value = 5000.0
        mock_time.return_value = 200.0
        self.collector.collect()

        # Delta
        mock_energy.return_value = 5315.0
        mock_time.return_value = 205.25
        p = self.collector.collect()

        self.assertEqual(p.collection_status, "COLLECTED")
        expected_watts = 315.0 / 5.25  # 60.0 W
        expected_energy = 315.0 / 3600.0  # 0.0875 Wh
        self.assertAlmostEqual(p.raw_watts, expected_watts, places=4)
        self.assertAlmostEqual(p.raw_energy_wh, expected_energy, places=6)
        self.assertAlmostEqual(p.actual_duration_seconds, 5.25, places=4)

        # Invariant check
        recomputed_energy = p.raw_watts * p.actual_duration_seconds / 3600.0
        self.assertAlmostEqual(p.raw_energy_wh, recomputed_energy, places=7)

    @patch("time.monotonic")
    @patch.object(IntelRAPLCollector, "_read_energy_joules")
    @patch.object(IntelRAPLCollector, "is_available", return_value=True)
    def test_case_3_nominal_interval(self, mock_avail, mock_energy, mock_time):
        """Case 3: Exactly nominal 5.0000s duration (DeltaJ = 325 J). Power = 65.0W, Energy = 0.09027778 Wh."""
        # Baseline
        mock_energy.return_value = 10000.0
        mock_time.return_value = 300.0
        self.collector.collect()

        # Delta
        mock_energy.return_value = 10325.0
        mock_time.return_value = 305.0
        p = self.collector.collect()

        self.assertEqual(p.collection_status, "COLLECTED")
        expected_watts = 325.0 / 5.0  # 65.0 W
        expected_energy = 325.0 / 3600.0
        self.assertAlmostEqual(p.raw_watts, expected_watts, places=4)
        self.assertAlmostEqual(p.raw_energy_wh, expected_energy, places=6)
        self.assertAlmostEqual(p.actual_duration_seconds, 5.0, places=4)

    @patch("time.monotonic")
    @patch.object(IntelRAPLCollector, "_read_max_range")
    @patch.object(IntelRAPLCollector, "_read_energy_joules")
    @patch.object(IntelRAPLCollector, "is_available", return_value=True)
    def test_counter_wrap_around_handling(self, mock_avail, mock_energy, mock_max, mock_time):
        """RAPL counter wraps around from max_energy_range_uj (e.g. 10000 J)."""
        mock_max.return_value = 10000.0  # Joules max range

        # Baseline reading near max range
        mock_energy.return_value = 9900.0
        mock_time.return_value = 400.0
        self.collector.collect()

        # Wrapped reading past max range (wrapped to 150 J)
        # DeltaJ = (10000 - 9900) + 150 = 250 J over 5.0s -> 50 W
        mock_energy.return_value = 150.0
        mock_time.return_value = 405.0
        p = self.collector.collect()

        self.assertEqual(p.collection_status, "COLLECTED")
        self.assertAlmostEqual(p.raw_watts, 50.0, places=4)
        self.assertAlmostEqual(p.raw_energy_wh, 250.0 / 3600.0, places=6)

    def test_rapl_unavailable_emits_missing_not_unsupported(self):
        """When RAPL is not available, emits MISSING (never UNSUPPORTED)."""
        collector = IntelRAPLCollector(rapl_base_path="/nonexistent/path")
        p = collector.collect()
        self.assertEqual(p.collection_status, "MISSING")
        self.assertNotEqual(p.collection_status, "UNSUPPORTED")
        self.assertIsNone(p.raw_watts)
        self.assertIsNone(p.raw_energy_wh)


class TestNvidiaNVMLPowerTelemetry(unittest.TestCase):
    """Test suite for NVIDIA NVML power telemetry and trapezoidal integration."""

    @patch("time.monotonic")
    def test_nvml_trapezoidal_integration(self, mock_time):
        collector = NvidiaNVMLCollector()
        collector._nvml_available = True
        collector._device_handle = MagicMock()
        mock_pynvml = MagicMock()
        collector._pynvml = mock_pynvml

        # 1st sample: 60,000 mW (60.0 W) at t=10.0s
        mock_pynvml.nvmlDeviceGetPowerUsage.return_value = 60000
        mock_time.return_value = 10.0
        p1 = collector.collect()
        self.assertEqual(p1.collection_status, "COLLECTED")
        self.assertEqual(p1.power_scope, "GPU")
        self.assertEqual(p1.telemetry_source, "HARDWARE_SENSOR")
        self.assertEqual(p1.calculation_method, "NVIDIA_NVML_DIRECT")
        self.assertAlmostEqual(p1.raw_watts, 60.0, places=4)

        # 2nd sample: 80,000 mW (80.0 W) at t=15.0s (delta_t = 5.0s)
        # Trapezoidal avg power = (60.0 + 80.0) / 2 = 70.0 W
        # Energy = 70.0 * 5.0 / 3600.0 = 0.09722222 Wh
        mock_pynvml.nvmlDeviceGetPowerUsage.return_value = 80000
        mock_time.return_value = 15.0
        p2 = collector.collect()

        self.assertEqual(p2.collection_status, "COLLECTED")
        self.assertAlmostEqual(p2.raw_watts, 70.0, places=4)
        self.assertAlmostEqual(p2.raw_energy_wh, 70.0 * 5.0 / 3600.0, places=6)
        self.assertAlmostEqual(p2.actual_duration_seconds, 5.0, places=4)

    def test_gpu_absent_emits_distinct_missing(self):
        collector = NvidiaNVMLCollector()
        collector._nvml_available = False
        collector._nvml_error_reason = "No NVIDIA GPU devices found."

        p = collector.collect()
        self.assertEqual(p.collection_status, "MISSING")
        self.assertIn("No NVIDIA GPU", p.error_detail)
        self.assertNotEqual(p.collection_status, "UNSUPPORTED")

    def test_nvml_unavailable_emits_distinct_missing(self):
        collector = NvidiaNVMLCollector()
        collector._nvml_available = False
        collector._nvml_error_reason = "pynvml module not installed."

        p = collector.collect()
        self.assertEqual(p.collection_status, "MISSING")
        self.assertIn("pynvml module not installed", p.error_detail)
        self.assertNotEqual(p.collection_status, "UNSUPPORTED")


class TestClosedPowerMatrixCompliance(unittest.TestCase):
    """Enforces that all collectors emit valid Scope/Source combinations matching the approved database matrix."""

    def test_hardware_and_estimated_matrix_combinations(self):
        rapl = IntelRAPLCollector(rapl_base_path="/mock/path")
        p_rapl = rapl.collect()
        self.assertIn((p_rapl.power_scope, p_rapl.telemetry_source), APPROVED_POWER_MATRIX)

        nvml = NvidiaNVMLCollector()
        p_nvml = nvml.collect()
        self.assertIn((p_nvml.power_scope, p_nvml.telemetry_source), APPROVED_POWER_MATRIX)

        estimator = CPUPowerEstimator(idle_watts=45.0, max_watts=180.0)
        p_est = estimator.estimate(50.0)
        self.assertIn((p_est.power_scope, p_est.telemetry_source), APPROVED_POWER_MATRIX)

    def test_no_unsupported_status_in_power_readings(self):
        """Database constraint CK_PowerReading_Quality allows only OK, MISSING, INVALID."""
        collectors = [
            IntelRAPLCollector(rapl_base_path="/invalid"),
            NvidiaNVMLCollector(),
            CPUPowerEstimator(idle_watts=None, max_watts=None),
        ]
        for c in collectors:
            sample = c.collect() if hasattr(c, "collect") else c.estimate(50.0)
            self.assertNotEqual(sample.collection_status, "UNSUPPORTED")


if __name__ == "__main__":
    unittest.main()
