"""
Project Name: SmartMiniDataCenter
File Name: SCRUM-25_Validation_Engine.py
Related SCRUM ID: SCRUM-25
Purpose: Core telemetry validation engine orchestrating measurement, temperature, and power validation.
Main Responsibilities:
    - Ingest raw CollectedSample from SCRUM-23.
    - Validate all metrics, temperatures, and power readings against database contracts.
    - Enforce host-type boundary: guarantee zero power readings for virtual machine hosts.
    - Compute aggregate CollectionCycle status ('OK', 'PARTIAL', 'ERROR') with diagnostic messages.
    - Produce typed ValidatedReading instances for SQL Server persistence.
Related Modules or Dependencies:
    - logging, typing, models.SCRUM-23_Collected_Sample, validation.*
Related SCRUM Tickets:
    - SCRUM-23 (Metric Collection): Input telemetry provider.
    - SCRUM-24 (SQL Server Persistence): Persists ValidatedReading transactions.
    - SCRUM-26 (Test Fixtures): Provides test harnesses for end-to-end validation.
"""

from datetime import datetime
import logging
from typing import List, Optional

from models.SCRUM_23_Collected_Sample import CollectedSample
from validation.SCRUM_25_Validation_Models import (
    ValidatedReading,
    ValidatedMeasurement,
    ValidatedTemperature,
    ValidatedPowerReading,
)
from validation.SCRUM_25_Metric_Validator import SubsystemMetricValidator
from validation.SCRUM_25_Power_Validation import PowerTelemetryValidator

logger = logging.getLogger(__name__)

CORE_METRIC_CODES = {"CPU_PERCENT", "RAM_PERCENT"}


class TelemetryValidationEngine:
    """Master validation engine enforcing data integrity, bounds, and schema contracts."""

    def __init__(
        self,
        metric_validator: Optional[SubsystemMetricValidator] = None,
        power_validator: Optional[PowerTelemetryValidator] = None,
    ):
        self.metric_validator = metric_validator or SubsystemMetricValidator()
        self.power_validator = power_validator or PowerTelemetryValidator()

    def validate_cycle(self, sample: CollectedSample) -> ValidatedReading:
        """
        Validate an entire collected cycle sample and produce a ValidatedReading container.
        :param sample: Raw CollectedSample from SCRUM-23.
        :return: ValidatedReading with assigned Quality values and cycle status.
        """
        validation_errors: List[str] = list(sample.collector_errors)

        # 1. Validate Measurements
        validated_measurements: List[ValidatedMeasurement] = []
        for m in sample.metrics:
            vm = self.metric_validator.validate_measurement(m)
            validated_measurements.append(vm)
            if vm.quality == "INVALID" and vm.error_message:
                validation_errors.append(f"Measurement {vm.metric_code}[{vm.instance_name}]: {vm.error_message}")

        # 2. Validate Temperatures
        validated_temperatures: List[ValidatedTemperature] = []
        for t in sample.temperatures:
            vt = self.metric_validator.validate_temperature(t)
            validated_temperatures.append(vt)
            if vt.quality == "INVALID" and vt.error_message:
                validation_errors.append(f"Temperature {vt.sensor_name}: {vt.error_message}")

        # 3. Validate Power Readings (Enforce Physical-only host restriction)
        validated_power: List[ValidatedPowerReading] = []
        if sample.host_type == "VM":
            if sample.power_readings:
                msg = f"Host '{sample.host_name}' is a VM: power readings are prohibited by TR_PowerReading_PhysicalOnly."
                logger.warning(msg)
                validation_errors.append(msg)
                # Prohibit power readings for VMs completely
                validated_power = []
        else:
            # Physical host
            for p in sample.power_readings:
                vp = self.power_validator.validate_power_reading(p)
                validated_power.append(vp)
                if vp.quality == "INVALID" and vp.error_message:
                    validation_errors.append(f"Power {vp.power_scope}: {vp.error_message}")

        # 4. Determine Aggregate Cycle Health Status ('OK', 'PARTIAL', 'ERROR')
        all_readings_ok = True
        core_ok_count = 0
        core_total_count = 0

        # Check measurements
        for vm in validated_measurements:
            if vm.metric_code in CORE_METRIC_CODES:
                core_total_count += 1
                if vm.quality == "OK":
                    core_ok_count += 1
            if vm.quality != "OK":
                all_readings_ok = False

        # Check temperatures (UNSUPPORTED on non-Linux is acceptable, but not 'OK')
        for vt in validated_temperatures:
            if vt.quality != "OK":
                all_readings_ok = False

        # Check power readings
        for vp in validated_power:
            if vp.quality != "OK":
                all_readings_ok = False

        if all_readings_ok and not validation_errors:
            cycle_status = "OK"
            cycle_error_msg = None
        elif core_ok_count > 0:
            cycle_status = "PARTIAL"
            degraded_summary = "; ".join(validation_errors[:3])
            cycle_error_msg = f"Cycle completed with partial degradation: {degraded_summary}" if validation_errors else "Partial cycle."
        else:
            cycle_status = "ERROR"
            cycle_error_msg = "Critical cycle failure: all core metrics failed validation."

        return ValidatedReading(
            run_id=sample.run_id,
            host_name=sample.host_name,
            host_type=sample.host_type,
            collected_at=sample.collected_at,
            interval_seconds=sample.interval_seconds,
            agent_version=sample.agent_version,
            cycle_status=cycle_status,
            cycle_error_message=cycle_error_msg,
            measurements=validated_measurements,
            temperatures=validated_temperatures,
            power_readings=validated_power,
            validation_errors=validation_errors,
        )
