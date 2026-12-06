"""
Project Name: SmartMiniDataCenter
File Name: metric_validator.py
Related SCRUM ID: SCRUM-25
Purpose: Subsystem performance metrics and temperature validation against database catalog definitions.
Main Responsibilities:
    - Validate MetricSample against seeded MetricDefinition min/max boundaries and types.
    - Validate TemperatureSample against physical Celsius bounds (-40.0 to 150.0) and component types.
    - Reject non-finite values (NaN, Inf) and preserve exact zero readings (0.0).
    - Map samples to ValidatedMeasurement and ValidatedTemperature dataclasses.
Related Modules or Dependencies:
    - logging, typing, decimal, models.collected_sample, validation.validation_models
Related SCRUM Tickets:
    - SCRUM-23 (Metric Collection): Input telemetry provider.
    - SCRUM-24 (SQL Server Persistence): Target schema for validated rows.
    - SCRUM-26 (Test Fixtures): Test harnesses for range validation.
"""

from decimal import Decimal
import hashlib
import logging
from typing import Dict, NamedTuple, Optional

from models.collected_sample import MetricSample, TemperatureSample
from validation.validation_models import ValidatedMeasurement, ValidatedTemperature
from validation.reading_quality_rules import (
    COMPONENT_TYPES,
    DECIMAL_20_4_MAX,
    TEMP_MIN_CELSIUS,
    TEMP_MAX_CELSIUS,
    is_valid_finite_number,
    to_decimal,
)

logger = logging.getLogger(__name__)


def _truncate_sql_identifier(value: Optional[str], max_len: int = 128) -> str:
    """Ensure SQL NVARCHAR(128) identifiers stay within length limits without hash collisions."""
    clean = value if value is not None else ""
    if len(clean) <= max_len:
        return clean
    digest = hashlib.sha256(clean.encode("utf-8")).hexdigest()[:7]
    return f"{clean[:max_len - 8]}#{digest}"


class MetricRule(NamedTuple):
    """Catalog definition bounds for a metric."""
    value_type: str  # 'DECIMAL' or 'COUNTER'
    min_valid: Optional[float]
    max_valid: Optional[float]


# Authoritative catalog definition bounds derived from dbo.MetricDefinition
SEEDED_METRIC_RULES: Dict[str, MetricRule] = {
    "CPU_PERCENT": MetricRule("DECIMAL", 0.0, 100.0),
    "RAM_PERCENT": MetricRule("DECIMAL", 0.0, 100.0),
    "DISK_PERCENT": MetricRule("DECIMAL", 0.0, 100.0),
    "NET_SENT_BYTES": MetricRule("COUNTER", 0.0, None),
    "NET_RECV_BYTES": MetricRule("COUNTER", 0.0, None),
    "GPU_PERCENT": MetricRule("DECIMAL", 0.0, 100.0),
    "GPU_MEM_PERCENT": MetricRule("DECIMAL", 0.0, 100.0),
}


class SubsystemMetricValidator:
    """Validator for subsystem metrics and hardware temperature readings."""

    def __init__(self, custom_rules: Optional[Dict[str, MetricRule]] = None):
        self.rules = dict(SEEDED_METRIC_RULES)
        if custom_rules:
            self.rules.update(custom_rules)

    def sync_rules(self, authoritative_rules: Dict[str, MetricRule]) -> None:
        """Update validation bounds dynamically from authoritative MetricCatalog rules."""
        if authoritative_rules:
            self.rules.update(authoritative_rules)

    def validate_measurement(self, sample: MetricSample) -> ValidatedMeasurement:
        """
        Validate an individual MetricSample against catalog rules and bounds.
        :param sample: Raw MetricSample.
        :return: ValidatedMeasurement with assigned Quality ('OK', 'MISSING', 'INVALID').
        """
        code = sample.metric_code
        instance = _truncate_sql_identifier(sample.instance_name, max_len=128)

        # 1. Unknown metric code check
        if code not in self.rules:
            return ValidatedMeasurement(
                metric_code=code,
                instance_name=instance,
                metric_value=None,
                quality="INVALID",
                error_message=f"MetricCode '{code}' is not defined in MetricDefinition catalog.",
                raw_sample=sample,
            )

        rule = self.rules[code]

        # 2. Upstream collection failure check
        if sample.collection_status == "ERROR":
            return ValidatedMeasurement(
                metric_code=code,
                instance_name=instance,
                metric_value=None,
                quality="INVALID",
                error_message=sample.error_detail or "Upstream collection reported ERROR.",
                raw_sample=sample,
            )

        # 3. Missing reading check
        if sample.collection_status == "MISSING" or sample.raw_value is None:
            return ValidatedMeasurement(
                metric_code=code,
                instance_name=instance,
                metric_value=None,
                quality="MISSING",
                error_message=sample.error_detail or "Metric telemetry is missing.",
                raw_sample=sample,
            )

        val = sample.raw_value

        # 4. Finite number check (reject NaN, +Inf, -Inf)
        if not is_valid_finite_number(val):
            return ValidatedMeasurement(
                metric_code=code,
                instance_name=instance,
                metric_value=None,
                quality="INVALID",
                error_message=f"Metric value is non-finite or NaN: {val}",
                raw_sample=sample,
            )

        # 5. Quantize to 4 decimal places per decimal(20,4) and enforce SQL overflow & range bounds
        dec_val = to_decimal(val, decimal_places=4)
        if dec_val is None or abs(dec_val) > DECIMAL_20_4_MAX:
            return ValidatedMeasurement(
                metric_code=code,
                instance_name=instance,
                metric_value=None,
                quality="INVALID",
                error_message=f"Value {val} exceeds SQL DECIMAL(20,4) precision bounds.",
                raw_sample=sample,
            )

        if rule.min_valid is not None and dec_val < Decimal(str(rule.min_valid)):
            return ValidatedMeasurement(
                metric_code=code,
                instance_name=instance,
                metric_value=None,
                quality="INVALID",
                error_message=f"Value {val} violates MinValid constraint ({rule.min_valid}).",
                raw_sample=sample,
            )

        if rule.max_valid is not None and dec_val > Decimal(str(rule.max_valid)):
            return ValidatedMeasurement(
                metric_code=code,
                instance_name=instance,
                metric_value=None,
                quality="INVALID",
                error_message=f"Value {val} violates MaxValid constraint ({rule.max_valid}).",
                raw_sample=sample,
            )

        return ValidatedMeasurement(
            metric_code=code,
            instance_name=instance,
            metric_value=dec_val,
            quality="OK",
            error_message=None,
            raw_sample=sample,
        )

    def validate_temperature(self, sample: TemperatureSample) -> ValidatedTemperature:
        """
        Validate an individual TemperatureSample against physical temperature limits.
        :param sample: Raw TemperatureSample.
        :return: ValidatedTemperature with assigned Quality ('OK', 'MISSING', 'INVALID', 'UNSUPPORTED').
        """
        sensor = _truncate_sql_identifier(sample.sensor_name, max_len=128)
        comp_type = sample.component_type

        # 1. ComponentType validation against allowed categories
        if comp_type not in COMPONENT_TYPES:
            return ValidatedTemperature(
                sensor_name=sensor,
                component_type="OTHER",
                temperature_celsius=None,
                quality="INVALID",
                error_message=f"Invalid ComponentType '{comp_type}' not in {COMPONENT_TYPES}.",
                raw_sample=sample,
            )

        # 2. Unsupported platform check
        if sample.collection_status == "UNSUPPORTED":
            return ValidatedTemperature(
                sensor_name=sensor,
                component_type=comp_type,
                temperature_celsius=None,
                quality="UNSUPPORTED",
                error_message=sample.error_detail or "Hardware temperature not supported on this platform.",
                raw_sample=sample,
            )

        # 3. Upstream collection error check
        if sample.collection_status == "ERROR":
            return ValidatedTemperature(
                sensor_name=sensor,
                component_type=comp_type,
                temperature_celsius=None,
                quality="INVALID",
                error_message=sample.error_detail or "Upstream temperature query reported ERROR.",
                raw_sample=sample,
            )

        # 4. Missing reading check
        if sample.collection_status == "MISSING" or sample.raw_celsius is None:
            return ValidatedTemperature(
                sensor_name=sensor,
                component_type=comp_type,
                temperature_celsius=None,
                quality="MISSING",
                error_message=sample.error_detail or "Temperature reading is missing.",
                raw_sample=sample,
            )

        celsius = sample.raw_celsius

        # 5. Finite number check (reject NaN, +Inf, -Inf)
        if not is_valid_finite_number(celsius):
            return ValidatedTemperature(
                sensor_name=sensor,
                component_type=comp_type,
                temperature_celsius=None,
                quality="INVALID",
                error_message=f"Temperature value is non-finite or NaN: {celsius}",
                raw_sample=sample,
            )

        # 6. Physical temperature boundary check [-40.00, 150.00]
        if celsius < TEMP_MIN_CELSIUS or celsius > TEMP_MAX_CELSIUS:
            return ValidatedTemperature(
                sensor_name=sensor,
                component_type=comp_type,
                temperature_celsius=None,
                quality="INVALID",
                error_message=f"Temperature {celsius}C outside physical bounds [{TEMP_MIN_CELSIUS}, {TEMP_MAX_CELSIUS}].",
                raw_sample=sample,
            )

        # 7. Valid temperature: quantize to 2 decimal places per decimal(6,2)
        dec_temp = to_decimal(celsius, decimal_places=2)
        return ValidatedTemperature(
            sensor_name=sensor,
            component_type=comp_type,
            temperature_celsius=dec_temp,
            quality="OK",
            error_message=None,
            raw_sample=sample,
        )
