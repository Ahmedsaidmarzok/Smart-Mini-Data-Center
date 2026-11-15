"""
Project Name: SmartMiniDataCenter
File Name: SCRUM-25_Test_Validation_Engine.py
Related SCRUM ID: SCRUM-25
Purpose: Unit test suite for SCRUM-25 telemetry validation engine and quality assignment.
Main Responsibilities:
    - Test positive validation for CPU, RAM, Disk, Network, Temperature, and Power readings.
    - Test negative and boundary validation: out of bounds, non-finite (NaN, Inf), unknown codes.
    - Test exact zero-value preservation (0.0 is valid, never NULL/MISSING).
    - Test closed Scope/Source/Method power matrix enforcement and mathematical checks.
    - Test host boundary enforcement (virtual machines strictly forbidden from having power readings).
    - Test cycle aggregate status determination ('OK', 'PARTIAL', 'ERROR').
Related Modules or Dependencies:
    - unittest, math, decimal, datetime, models, validation
Related SCRUM Tickets:
    - SCRUM-23 (Metric Collection): Input telemetry provider.
    - SCRUM-24 (SQL Server Persistence): Target schema for validated rows.
    - SCRUM-26 (Test Fixtures): Provides foundation for validation fixtures.
"""

from datetime import datetime, timezone
from decimal import Decimal
import math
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


class TestSubsystemMetricValidation(unittest.TestCase):
    """Test suite for subsystem metrics validation against catalog boundaries."""

    def setUp(self):
        self.validator = SubsystemMetricValidator()

    def test_positive_in_range_cpu_percent(self):
        sample = MetricSample(metric_code="CPU_PERCENT", raw_value=45.2678)
        res = self.validator.validate_measurement(sample)
        self.assertEqual(res.quality, "OK")
        self.assertEqual(res.metric_value, Decimal("45.2678"))
        self.assertIsNone(res.error_message)

    def test_positive_zero_value_preserved_as_ok(self):
        """Zero is a valid physical value and MUST NOT be coerced to NULL or MISSING."""
        sample_cpu = MetricSample(metric_code="CPU_PERCENT", raw_value=0.0)
        res_cpu = self.validator.validate_measurement(sample_cpu)
        self.assertEqual(res_cpu.quality, "OK")
        self.assertEqual(res_cpu.metric_value, Decimal("0.0000"))

        sample_net = MetricSample(metric_code="NET_SENT_BYTES", instance_name="eth0", raw_value=0.0)
        res_net = self.validator.validate_measurement(sample_net)
        self.assertEqual(res_net.quality, "OK")
        self.assertEqual(res_net.metric_value, Decimal("0.0000"))

    def test_boundary_values_exact(self):
        # Min boundary (0.0)
        res_min = self.validator.validate_measurement(MetricSample("RAM_PERCENT", raw_value=0.0))
        self.assertEqual(res_min.quality, "OK")
        self.assertEqual(res_min.metric_value, Decimal("0.0000"))

        # Max boundary (100.0)
        res_max = self.validator.validate_measurement(MetricSample("RAM_PERCENT", raw_value=100.0))
        self.assertEqual(res_max.quality, "OK")
        self.assertEqual(res_max.metric_value, Decimal("100.0000"))

    def test_negative_out_of_bounds_high(self):
        sample = MetricSample(metric_code="CPU_PERCENT", raw_value=100.0001)
        res = self.validator.validate_measurement(sample)
        self.assertEqual(res.quality, "INVALID")
        self.assertIsNone(res.metric_value)
        self.assertIn("violates MaxValid constraint", res.error_message)

    def test_negative_out_of_bounds_low(self):
        sample = MetricSample(metric_code="DISK_PERCENT", instance_name="/", raw_value=-0.01)
        res = self.validator.validate_measurement(sample)
        self.assertEqual(res.quality, "INVALID")
        self.assertIsNone(res.metric_value)
        self.assertIn("violates MinValid constraint", res.error_message)

    def test_negative_non_finite_nan(self):
        sample = MetricSample(metric_code="CPU_PERCENT", raw_value=float("nan"))
        res = self.validator.validate_measurement(sample)
        self.assertEqual(res.quality, "INVALID")
        self.assertIsNone(res.metric_value)
        self.assertIn("non-finite or NaN", res.error_message)

    def test_negative_non_finite_infinity(self):
        sample_pos = MetricSample(metric_code="NET_SENT_BYTES", raw_value=float("inf"))
        res_pos = self.validator.validate_measurement(sample_pos)
        self.assertEqual(res_pos.quality, "INVALID")
        self.assertIsNone(res_pos.metric_value)

        sample_neg = MetricSample(metric_code="CPU_PERCENT", raw_value=float("-inf"))
        res_neg = self.validator.validate_measurement(sample_neg)
        self.assertEqual(res_neg.quality, "INVALID")
        self.assertIsNone(res_neg.metric_value)

    def test_negative_unknown_metric_code(self):
        sample = MetricSample(metric_code="UNKNOWN_METRIC_CODE", raw_value=50.0)
        res = self.validator.validate_measurement(sample)
        self.assertEqual(res.quality, "INVALID")
        self.assertIsNone(res.metric_value)
        self.assertIn("not defined in MetricDefinition catalog", res.error_message)

    def test_upstream_error_mapped_to_invalid(self):
        sample = MetricSample(metric_code="CPU_PERCENT", raw_value=None, collection_status="ERROR", error_detail="psutil failed")
        res = self.validator.validate_measurement(sample)
        self.assertEqual(res.quality, "INVALID")
        self.assertIsNone(res.metric_value)
        self.assertIn("psutil failed", res.error_message)

    def test_missing_telemetry_mapped_to_missing(self):
        sample = MetricSample(metric_code="RAM_PERCENT", raw_value=None, collection_status="MISSING")
        res = self.validator.validate_measurement(sample)
        self.assertEqual(res.quality, "MISSING")
        self.assertIsNone(res.metric_value)


class TestTemperatureValidation(unittest.TestCase):
    """Test suite for temperature sensor readings validation."""

    def setUp(self):
        self.validator = SubsystemMetricValidator()

    def test_positive_valid_temperature(self):
        sample = TemperatureSample(sensor_name="coretemp:Package_0", component_type="CPU", raw_celsius=52.345)
        res = self.validator.validate_temperature(sample)
        self.assertEqual(res.quality, "OK")
        self.assertEqual(res.temperature_celsius, Decimal("52.35"))
        self.assertEqual(res.component_type, "CPU")

    def test_unsupported_platform_mapped_to_unsupported(self):
        sample = TemperatureSample(
            sensor_name="SYSTEM_TEMP", component_type="CPU", raw_celsius=None,
            collection_status="UNSUPPORTED", error_detail="Windows platform unsupported"
        )
        res = self.validator.validate_temperature(sample)
        self.assertEqual(res.quality, "UNSUPPORTED")
        self.assertIsNone(res.temperature_celsius)

    def test_out_of_range_high_celsius(self):
        sample = TemperatureSample(sensor_name="coretemp:Package_0", component_type="CPU", raw_celsius=155.0)
        res = self.validator.validate_temperature(sample)
        self.assertEqual(res.quality, "INVALID")
        self.assertIsNone(res.temperature_celsius)
        self.assertIn("outside physical bounds", res.error_message)

    def test_out_of_range_low_celsius(self):
        sample = TemperatureSample(sensor_name="ambient", component_type="OTHER", raw_celsius=-45.0)
        res = self.validator.validate_temperature(sample)
        self.assertEqual(res.quality, "INVALID")
        self.assertIsNone(res.temperature_celsius)

    def test_invalid_component_type(self):
        sample = TemperatureSample(sensor_name="ambient", component_type="QUANTUM_CORE", raw_celsius=40.0)
        res = self.validator.validate_temperature(sample)
        self.assertEqual(res.quality, "INVALID")
        self.assertIsNone(res.temperature_celsius)


class TestPowerValidation(unittest.TestCase):
    """Test suite for power reading closed matrix and mathematical invariant validation."""

    def setUp(self):
        self.validator = PowerTelemetryValidator()

    def test_positive_intel_rapl_power_reading(self):
        # 50.0W over 4.8s -> Energy = 50.0 * 4.8 / 3600 = 0.06666667 Wh
        sample = PowerTelemetrySample(
            power_scope="CPU_PACKAGE",
            telemetry_source="HARDWARE_SENSOR",
            calculation_method="INTEL_RAPL_POWERCAP",
            raw_watts=50.0,
            raw_energy_wh=0.06666667,
            actual_duration_seconds=4.8,
            collection_status="COLLECTED",
        )
        res = self.validator.validate_power_reading(sample)
        self.assertEqual(res.quality, "OK")
        self.assertEqual(res.power_watts, Decimal("50.0000"))
        self.assertEqual(res.energy_wh, Decimal("0.06666667"))
        self.assertEqual(res.actual_duration_seconds, Decimal("4.8000"))

    def test_positive_nvidia_nvml_power_reading(self):
        # 70.0W over 5.0s -> Energy = 70.0 * 5.0 / 3600 = 0.09722222 Wh
        sample = PowerTelemetrySample(
            power_scope="GPU",
            telemetry_source="HARDWARE_SENSOR",
            calculation_method="NVIDIA_NVML_DIRECT",
            raw_watts=70.0,
            raw_energy_wh=0.09722222,
            actual_duration_seconds=5.0,
            collection_status="COLLECTED",
        )
        res = self.validator.validate_power_reading(sample)
        self.assertEqual(res.quality, "OK")
        self.assertEqual(res.power_watts, Decimal("70.0000"))
        self.assertEqual(res.energy_wh, Decimal("0.09722222"))

    def test_positive_cpu_linear_estimate(self):
        # 125.0W nominal 5.0s -> Energy = 125.0 * 5.0 / 3600 = 0.17361111 Wh
        sample = PowerTelemetrySample(
            power_scope="CPU_ESTIMATED",
            telemetry_source="MODEL_ESTIMATE",
            calculation_method="CPU_LINEAR_MODEL_V1",
            raw_watts=125.0,
            raw_energy_wh=0.17361111,
            actual_duration_seconds=5.0,
            model_version="1.0",
            model_parameters={"idle_watts": 50.0, "max_watts": 200.0},
            collection_status="COLLECTED",
        )
        res = self.validator.validate_power_reading(sample)
        self.assertEqual(res.quality, "OK")
        self.assertEqual(res.power_watts, Decimal("125.0000"))
        self.assertIn('"idle_watts": 50.0', res.model_parameters_json)

    def test_negative_disallowed_matrix_combination(self):
        """CPU_PACKAGE cannot be produced by MODEL_ESTIMATE."""
        sample = PowerTelemetrySample(
            power_scope="CPU_PACKAGE",
            telemetry_source="MODEL_ESTIMATE",
            calculation_method="CPU_LINEAR_MODEL_V1",
            raw_watts=50.0,
            raw_energy_wh=0.0694,
        )
        res = self.validator.validate_power_reading(sample)
        self.assertEqual(res.quality, "INVALID")
        self.assertIsNone(res.power_watts)
        self.assertIn("not in approved matrix", res.error_message)

    def test_negative_unapproved_calculation_method(self):
        sample = PowerTelemetrySample(
            power_scope="GPU",
            telemetry_source="HARDWARE_SENSOR",
            calculation_method="RADEON_ROCM_MOCK",  # Not approved
            raw_watts=60.0,
            raw_energy_wh=0.0833,
        )
        res = self.validator.validate_power_reading(sample)
        self.assertEqual(res.quality, "INVALID")
        self.assertIsNone(res.power_watts)
        self.assertIn("not approved for matrix combination", res.error_message)

    def test_negative_mathematical_inconsistency(self):
        """Discrepancy exceeds tolerance (0.0005 Wh)."""
        # Power = 50.0W, Duration = 5.0s -> Expected Energy = 0.06944444 Wh
        # Actual Energy supplied = 0.08000000 Wh (difference = 0.0105 Wh > 0.0005)
        sample = PowerTelemetrySample(
            power_scope="CPU_PACKAGE",
            telemetry_source="HARDWARE_SENSOR",
            calculation_method="INTEL_RAPL_POWERCAP",
            raw_watts=50.0,
            raw_energy_wh=0.08000000,
            actual_duration_seconds=5.0,
        )
        res = self.validator.validate_power_reading(sample)
        self.assertEqual(res.quality, "INVALID")
        self.assertIsNone(res.power_watts)
        self.assertIn("Mathematical formula violation", res.error_message)

    def test_negative_non_positive_duration(self):
        sample = PowerTelemetrySample(
            power_scope="CPU_PACKAGE",
            telemetry_source="HARDWARE_SENSOR",
            calculation_method="INTEL_RAPL_POWERCAP",
            raw_watts=50.0,
            raw_energy_wh=0.0694,
            actual_duration_seconds=-0.5,
        )
        res = self.validator.validate_power_reading(sample)
        self.assertEqual(res.quality, "INVALID")
        self.assertIsNone(res.power_watts)
        self.assertIn("Duration seconds must be strictly positive", res.error_message)

    def test_no_unsupported_status_in_power_reading(self):
        """Ensure PowerReading never produces UNSUPPORTED (normalizes to MISSING)."""
        sample = PowerTelemetrySample(
            power_scope="GPU",
            telemetry_source="HARDWARE_SENSOR",
            calculation_method="NVIDIA_NVML_DIRECT",
            raw_watts=None,
            collection_status="UNSUPPORTED",
            error_detail="No GPU present",
        )
        res = self.validator.validate_power_reading(sample)
        self.assertEqual(res.quality, "MISSING")
        self.assertNotEqual(res.quality, "UNSUPPORTED")


class TestTelemetryValidationEngine(unittest.TestCase):
    """Test suite for full cycle validation engine orchestration and host boundaries."""

    def setUp(self):
        self.engine = TelemetryValidationEngine()

    def test_physical_host_full_ok_cycle(self):
        sample = CollectedSample(
            run_id="run-101",
            host_name="PHYS-SRV-01",
            host_type="Physical",
            collected_at=datetime.now(timezone.utc),
            interval_seconds=5,
            metrics=[
                MetricSample("CPU_PERCENT", raw_value=25.0),
                MetricSample("RAM_PERCENT", raw_value=60.0),
                MetricSample("DISK_PERCENT", instance_name="/", raw_value=70.0),
                MetricSample("NET_SENT_BYTES", instance_name="eth0", raw_value=1024.0),
            ],
            temperatures=[
                TemperatureSample("coretemp:0", "CPU", raw_celsius=45.0),
            ],
            power_readings=[
                PowerTelemetrySample("CPU_PACKAGE", "HARDWARE_SENSOR", "INTEL_RAPL_POWERCAP", 50.0, 0.06944444, 5.0),
            ],
        )
        res = self.engine.validate_cycle(sample)
        self.assertEqual(res.cycle_status, "OK")
        self.assertIsNone(res.cycle_error_message)
        self.assertEqual(len(res.measurements), 4)
        self.assertEqual(len(res.temperatures), 1)
        self.assertEqual(len(res.power_readings), 1)

    def test_vm_host_prohibits_power_readings_cleanly(self):
        """TR_PowerReading_PhysicalOnly boundary: VM host cannot have power readings."""
        sample = CollectedSample(
            run_id="run-vm-01",
            host_name="VM-GUEST-01",
            host_type="VM",
            collected_at=datetime.now(timezone.utc),
            metrics=[
                MetricSample("CPU_PERCENT", raw_value=15.0),
                MetricSample("RAM_PERCENT", raw_value=40.0),
            ],
            temperatures=[],
            power_readings=[
                # Illegally injected power reading for VM
                PowerTelemetrySample("CPU_ESTIMATED", "MODEL_ESTIMATE", "CPU_LINEAR_MODEL_V1", 40.0, 0.0555, 5.0),
            ],
        )
        res = self.engine.validate_cycle(sample)
        # Power readings list MUST BE EMPTY for VM
        self.assertEqual(len(res.power_readings), 0)
        self.assertTrue(any("power readings are prohibited" in err for err in res.validation_errors))

    def test_partial_cycle_status(self):
        """Core metrics OK, but disk check failed and temperature is missing."""
        sample = CollectedSample(
            run_id="run-part-01",
            host_name="PHYS-01",
            host_type="Physical",
            collected_at=datetime.now(timezone.utc),
            metrics=[
                MetricSample("CPU_PERCENT", raw_value=30.0),  # OK
                MetricSample("RAM_PERCENT", raw_value=50.0),  # OK
                MetricSample("DISK_PERCENT", instance_name="/mnt/bad", raw_value=-1.0),  # INVALID
            ],
            temperatures=[
                TemperatureSample("temp1", "CPU", raw_celsius=None, collection_status="MISSING"),
            ],
        )
        res = self.engine.validate_cycle(sample)
        self.assertEqual(res.cycle_status, "PARTIAL")
        self.assertIn("partial degradation", res.cycle_error_message)

    def test_error_cycle_status_all_core_metrics_failed(self):
        """All core metrics (CPU and RAM) failed validation."""
        sample = CollectedSample(
            run_id="run-err-01",
            host_name="PHYS-01",
            host_type="Physical",
            collected_at=datetime.now(timezone.utc),
            metrics=[
                MetricSample("CPU_PERCENT", raw_value=150.0),  # INVALID
                MetricSample("RAM_PERCENT", raw_value=None, collection_status="ERROR"),  # INVALID
            ],
        )
        res = self.engine.validate_cycle(sample)
        self.assertEqual(res.cycle_status, "ERROR")
        self.assertIn("all core metrics failed validation", res.cycle_error_message)


if __name__ == "__main__":
    unittest.main()
