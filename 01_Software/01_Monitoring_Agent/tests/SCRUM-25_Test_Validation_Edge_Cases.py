"""
Project Name: SmartMiniDataCenter
File Name: SCRUM-25_Test_Validation_Edge_Cases.py
Related SCRUM ID: SCRUM-25
Purpose: Edge case, precision, extreme counter, and mathematical tolerance unit tests.
Main Responsibilities:
    - Test floating point rounding and Decimal quantization half-up rules.
    - Test mathematical tolerance threshold boundaries (0.0005 Wh).
    - Test extreme scale network byte counters and Unicode subsystem instance names.
    - Test concurrent multi-scope power validation in a single cycle.
Related Modules or Dependencies:
    - unittest, decimal, datetime, models, validation
Related SCRUM Tickets:
    - SCRUM-23 (Metric Collection): Upstream telemetry producer.
    - SCRUM-24 (SQL Server Persistence): Enforces strict precision and composite unique constraints.
    - SCRUM-26 (Test Fixtures): Edge-case test harnesses.
"""

from datetime import datetime, timezone
from decimal import Decimal
import os
import sys
import unittest

_AGENT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if _AGENT_ROOT not in sys.path:
    sys.path.insert(0, _AGENT_ROOT)

import models
import validation

from models import (
    MetricSample,
    TemperatureSample,
    PowerTelemetrySample,
    CollectedSample,
)
from validation import (
    TelemetryValidationEngine,
    SubsystemMetricValidator,
    PowerTelemetryValidator,
)


class TestValidationEdgeCasesAndTolerances(unittest.TestCase):
    """Deep edge cases and boundary testing for telemetry validation."""

    def setUp(self):
        self.metric_val = SubsystemMetricValidator()
        self.power_val = PowerTelemetryValidator()
        self.engine = TelemetryValidationEngine()

    def test_decimal_rounding_half_up(self):
        """Verify decimal quantization uses ROUND_HALF_UP exact arithmetic."""
        # MetricValue 4 decimal places: 12.34565 -> 12.3457
        sample_m = MetricSample(metric_code="CPU_PERCENT", raw_value=12.34565)
        res_m = self.metric_val.validate_measurement(sample_m)
        self.assertEqual(res_m.metric_value, Decimal("12.3457"))

        # Temperature 2 decimal places: 36.455 -> 36.46
        sample_t = TemperatureSample(sensor_name="t1", component_type="CPU", raw_celsius=36.455)
        res_t = self.metric_val.validate_temperature(sample_t)
        self.assertEqual(res_t.temperature_celsius, Decimal("36.46"))

    def test_mathematical_tolerance_within_threshold(self):
        """Discrepancy of 0.0004 Wh is WITHIN tolerance (<= 0.0005 Wh) -> OK."""
        # 100W over 5.0s -> Expected = 100 * 5 / 3600 = 0.13888889 Wh
        # Provided = 0.13888889 + 0.0004 = 0.13928889 Wh
        sample = PowerTelemetrySample(
            power_scope="TOTAL_ESTIMATED",
            telemetry_source="MODEL_ESTIMATE",
            calculation_method="HOST_LINEAR_SYSTEM_V1",
            raw_watts=100.0,
            raw_energy_wh=0.13928889,
            actual_duration_seconds=5.0,
            model_version="1.0",
            model_parameters={"system_idle_watts": 80.0, "system_max_watts": 300.0, "model": "HOST_LINEAR_SYSTEM_V1"},
        )
        res = self.power_val.validate_power_reading(sample)
        self.assertEqual(res.quality, "OK")
        self.assertEqual(res.power_watts, Decimal("100.0000"))

    def test_mathematical_tolerance_exceeding_threshold(self):
        """Discrepancy of 0.0006 Wh EXCEEDS tolerance (> 0.0005 Wh) -> INVALID."""
        # Provided = 0.13888889 + 0.0006 = 0.13948889 Wh
        sample = PowerTelemetrySample(
            power_scope="TOTAL_ESTIMATED",
            telemetry_source="MODEL_ESTIMATE",
            calculation_method="HOST_LINEAR_SYSTEM_V1",
            raw_watts=100.0,
            raw_energy_wh=0.13948889,
            actual_duration_seconds=5.0,
            model_version="1.0",
            model_parameters={"system_idle_watts": 80.0, "system_max_watts": 300.0, "model": "HOST_LINEAR_SYSTEM_V1"},
        )
        res = self.power_val.validate_power_reading(sample)
        self.assertEqual(res.quality, "INVALID")
        self.assertIsNone(res.power_watts)
        self.assertIn("Mathematical formula violation", res.error_message)

    def test_extreme_counter_scale_network_bytes(self):
        """Large cumulative byte counters (e.g. 50 Terabytes) are handled without loss of precision."""
        tb50_bytes = 54_975_581_388_800.0  # 50 TB
        sample = MetricSample(metric_code="NET_RECV_BYTES", instance_name="bond0", raw_value=tb50_bytes)
        res = self.metric_val.validate_measurement(sample)
        self.assertEqual(res.quality, "OK")
        self.assertEqual(res.metric_value, Decimal("54975581388800.0000"))

    def test_unicode_and_special_character_instance_names(self):
        """Ensure Unicode instance names (e.g. Arabic or special chars from Windows/Linux) are preserved."""
        arabic_nic = "شبكة Wi-Fi"
        sample_nic = MetricSample(metric_code="NET_SENT_BYTES", instance_name=arabic_nic, raw_value=5000.0)
        res_nic = self.metric_val.validate_measurement(sample_nic)
        self.assertEqual(res_nic.quality, "OK")
        self.assertEqual(res_nic.instance_name, arabic_nic)

        disk_mount = "C:\\Data Center Storage (Vol 1)"
        sample_disk = MetricSample(metric_code="DISK_PERCENT", instance_name=disk_mount, raw_value=65.0)
        res_disk = self.metric_val.validate_measurement(sample_disk)
        self.assertEqual(res_disk.quality, "OK")
        self.assertEqual(res_disk.instance_name, disk_mount)

    def test_concurrent_multi_scope_power_readings(self):
        """Ensure multiple valid power readings with distinct scopes within one cycle validate simultaneously."""
        sample = CollectedSample(
            run_id="multi-scope-run",
            host_name="BIG-PHYS-01",
            host_type="Physical",
            collected_at=datetime.now(timezone.utc),
            metrics=[MetricSample("CPU_PERCENT", raw_value=50.0), MetricSample("RAM_PERCENT", raw_value=70.0)],
            power_readings=[
                PowerTelemetrySample("CPU_PACKAGE", "HARDWARE_SENSOR", "INTEL_RAPL_POWERCAP", 65.0, 0.09027778, 5.0),
                PowerTelemetrySample("GPU", "HARDWARE_SENSOR", "NVIDIA_NVML_DIRECT", 120.0, 0.16666667, 5.0),
                PowerTelemetrySample("CPU_ESTIMATED", "MODEL_ESTIMATE", "CPU_LINEAR_MODEL_V1", 75.0, 0.10416667, 5.0),
            ],
        )
        res = self.engine.validate_cycle(sample)
        self.assertEqual(res.cycle_status, "OK")
        self.assertEqual(len(res.power_readings), 3)

        scopes = [p.power_scope for p in res.power_readings]
        self.assertIn("CPU_PACKAGE", scopes)
        self.assertIn("GPU", scopes)
        self.assertIn("CPU_ESTIMATED", scopes)
        for p in res.power_readings:
            self.assertEqual(p.quality, "OK")
            self.assertIsNotNone(p.power_watts)
            self.assertIsNotNone(p.energy_wh)


if __name__ == "__main__":
    unittest.main()
