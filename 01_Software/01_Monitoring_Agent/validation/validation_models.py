"""
Project Name: SmartMiniDataCenter
File Name: validation_models.py
Related SCRUM ID: SCRUM-25
Purpose: Strongly-typed data models representing validated telemetry readings ready for persistence.
Main Responsibilities:
    - Define ValidatedMeasurement dataclass for subsystem metric readings.
    - Define ValidatedTemperature dataclass for component temperature readings.
    - Define ValidatedPowerReading dataclass for physical host power/energy telemetry.
    - Define the composite ValidatedReading dataclass for the entire collection cycle.
Related Modules or Dependencies:
    - dataclasses, datetime, decimal, typing, models.collected_sample
Related SCRUM Tickets:
    - SCRUM-23 (Metric Collection): Provides raw CollectedSample input.
    - SCRUM-24 (SQL Server Persistence): Consumes ValidatedReading for transactional insertion.
    - SCRUM-26 (Test Fixtures): Provides fixtures and assertions for validated structures.
"""

from dataclasses import dataclass, field
from datetime import datetime, timezone, timedelta
from decimal import Decimal
import hashlib
import json
import math
from typing import Dict, List, Optional, Any

from models.collected_sample import (
    MetricSample,
    TemperatureSample,
    PowerTelemetrySample,
)


def canonical_decimal_str(val: Optional[Any]) -> Optional[str]:
    """
    Convert a value to a canonical string representation for cryptographic hashing.
    Preserves NULL (None) as distinct from numeric zero ("0").
    Rejects NaN and Infinity before fingerprinting.
    Normalizes exponents (e.g. Decimal('100.00') -> '100', Decimal('35.5000') -> '35.5').
    """
    if val is None:
        return None
    if isinstance(val, bool):
        raise TypeError("Boolean value cannot be serialized as a canonical decimal.")
    if isinstance(val, (int, float)):
        if math.isnan(val) or math.isinf(val):
            raise ValueError(f"Non-finite numeric value rejected before fingerprinting: {val}")
        d = Decimal(str(val))
    elif isinstance(val, Decimal):
        if val.is_nan() or val.is_infinite():
            raise ValueError(f"Non-finite decimal rejected before fingerprinting: {val}")
        d = val
    elif isinstance(val, str):
        d = Decimal(val)
        if d.is_nan() or d.is_infinite():
            raise ValueError(f"Non-finite decimal string rejected before fingerprinting: {val}")
    else:
        raise TypeError(f"Unsupported value type for decimal serialization: {type(val)}")

    if d == 0:
        return "0"
    norm = d.normalize()
    return f"{norm:f}"


def normalize_datetime2_3(dt: datetime) -> datetime:
    """
    Normalize a datetime to SQL Server datetime2(3) precision.
    Rounds microseconds to the nearest millisecond (3 fractional digits), matching SQL Server storage.
    """
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    else:
        dt = dt.astimezone(timezone.utc)
    micro = dt.microsecond
    rounded_ms = (micro + 500) // 1000
    if rounded_ms >= 1000:
        return dt.replace(microsecond=0) + timedelta(seconds=1)
    return dt.replace(microsecond=rounded_ms * 1000)


def canonical_datetime_str(dt: datetime) -> str:
    """
    Format datetime to consistent UTC representation YYYY-MM-DDTHH:MM:SS.fffZ
    matching SQL Server datetime2(3) millisecond precision.
    """
    norm = normalize_datetime2_3(dt)
    ms = norm.microsecond // 1000
    return norm.strftime("%Y-%m-%dT%H:%M:%S") + f".{ms:03d}Z"


def compute_canonical_fingerprint(
    host_name: str,
    host_type: str,
    collected_at: datetime,
    interval_seconds: int,
    agent_version: str,
    cycle_status: str,
    cycle_error_message: Optional[str],
    measurements: List[Dict[str, Any]],
    temperatures: List[Dict[str, Any]],
    power_readings: List[Dict[str, Any]],
) -> str:
    """
    Compute a deterministic SHA-256 fingerprint for a collection cycle payload.
    Excludes operational metadata (run_id, queued_at, failure_reason).
    Deterministically sorts dictionary keys and all sub-collections.
    """
    # 1. Measurements
    meas_list = []
    for m in measurements:
        meas_list.append({
            "metric_code": str(m["metric_code"]).strip(),
            "instance_name": str(m.get("instance_name") or "").strip(),
            "metric_value": canonical_decimal_str(m.get("metric_value")),
            "quality": str(m["quality"]).strip(),
        })
    meas_list.sort(key=lambda x: (x["metric_code"], x["instance_name"]))

    # 2. Temperatures
    temp_list = []
    for t in temperatures:
        temp_list.append({
            "sensor_name": str(t["sensor_name"]).strip(),
            "component_type": str(t["component_type"]).strip(),
            "temperature_celsius": canonical_decimal_str(t.get("temperature_celsius") if t.get("temperature_celsius") is not None else t.get("temperature_c")),
            "quality": str(t["quality"]).strip(),
        })
    temp_list.sort(key=lambda x: (x["sensor_name"], x["component_type"]))

    # 3. Power Readings
    pwr_list = []
    for p in power_readings:
        params_str = None
        p_params = p.get("model_parameters") if p.get("model_parameters") is not None else p.get("model_parameters_json")
        if p_params is not None:
            if isinstance(p_params, dict):
                params_str = json.dumps(p_params, sort_keys=True)
            elif isinstance(p_params, str) and p_params.strip():
                try:
                    parsed = json.loads(p_params)
                    params_str = json.dumps(parsed, sort_keys=True)
                except Exception:
                    params_str = p_params.strip()

        pwr_list.append({
            "power_scope": str(p["power_scope"]).strip(),
            "telemetry_source": str(p["telemetry_source"]).strip(),
            "calculation_method": str(p["calculation_method"]).strip(),
            "model_version": str(p["model_version"]).strip() if p.get("model_version") else None,
            "model_parameters": params_str,
            "power_watts": canonical_decimal_str(p.get("power_watts")),
            "energy_wh": canonical_decimal_str(p.get("energy_wh")),
            "interval_seconds": int(p.get("interval_seconds", 5)),
            "actual_duration_seconds": canonical_decimal_str(p.get("actual_duration_seconds")),
            "quality": str(p["quality"]).strip(),
        })
    pwr_list.sort(key=lambda x: (x["power_scope"], x["calculation_method"]))

    canonical_obj = {
        "host_name": str(host_name).strip(),
        "host_type": str(host_type).strip(),
        "collected_at": canonical_datetime_str(collected_at),
        "interval_seconds": int(interval_seconds),
        "agent_version": str(agent_version).strip(),
        "cycle_status": str(cycle_status).strip(),
        "cycle_error_message": str(cycle_error_message).strip() if cycle_error_message else None,
        "measurements": meas_list,
        "temperatures": temp_list,
        "power_readings": pwr_list,
    }

    serialized = json.dumps(canonical_obj, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(serialized).hexdigest()


@dataclass
class ValidatedMeasurement:
    """Represents a validated subsystem measurement mapped to dbo.Measurement."""
    metric_code: str
    instance_name: str
    metric_value: Optional[Decimal]  # NULL if Quality != 'OK'
    quality: str  # 'OK', 'MISSING', 'INVALID'
    error_message: Optional[str] = None
    raw_sample: Optional[MetricSample] = None


@dataclass
class ValidatedTemperature:
    """Represents a validated temperature reading mapped to dbo.TemperatureReading."""
    sensor_name: str
    component_type: str  # 'CPU', 'GPU', 'DISK', 'MOTHERBOARD', 'OTHER'
    temperature_celsius: Optional[Decimal]  # NULL if Quality != 'OK'
    quality: str  # 'OK', 'MISSING', 'INVALID', 'UNSUPPORTED'
    error_message: Optional[str] = None
    raw_sample: Optional[TemperatureSample] = None


@dataclass
class ValidatedPowerReading:
    """Represents a validated power/energy reading mapped to dbo.PowerReading."""
    power_scope: str  # 'CPU_PACKAGE', 'GPU', 'CPU_ESTIMATED', 'TOTAL_ESTIMATED'
    telemetry_source: str  # 'HARDWARE_SENSOR', 'MODEL_ESTIMATE'
    calculation_method: str
    power_watts: Optional[Decimal]  # NULL if Quality != 'OK'
    energy_wh: Optional[Decimal]  # NULL if Quality != 'OK'
    interval_seconds: int = 5
    actual_duration_seconds: Optional[Decimal] = None
    model_version: Optional[str] = None
    model_parameters_json: Optional[str] = None
    quality: str = "OK"  # 'OK', 'MISSING', 'INVALID' (strictly NO 'UNSUPPORTED')
    error_message: Optional[str] = None
    raw_sample: Optional[PowerTelemetrySample] = None


@dataclass
class ValidatedReading:
    """Composite container holding all validated telemetry for a collection cycle."""
    run_id: str
    host_name: str
    host_type: str  # 'Physical' or 'VM'
    collected_at: datetime
    interval_seconds: int = 5
    agent_version: str = "1.0.0"
    cycle_status: str = "OK"  # 'OK', 'PARTIAL', 'ERROR'
    cycle_error_message: Optional[str] = None
    measurements: List[ValidatedMeasurement] = field(default_factory=list)
    temperatures: List[ValidatedTemperature] = field(default_factory=list)
    power_readings: List[ValidatedPowerReading] = field(default_factory=list)
    validation_errors: List[str] = field(default_factory=list)
    failure_reason: Optional[str] = None
    _telemetry_error_message: Optional[str] = field(init=False, repr=False, default=None)

    def __post_init__(self):
        if self._telemetry_error_message is None:
            self._telemetry_error_message = self.cycle_error_message

    @property
    def telemetry_error_message(self) -> Optional[str]:
        """
        Return the genuine telemetry cycle error message intended for dbo.CollectionCycle.ErrorMessage,
        strictly excluding DLQ operational failure_reason injected upon queue deserialization.
        """
        if self._telemetry_error_message is not None:
            return self._telemetry_error_message
        if self.failure_reason is None:
            return self.cycle_error_message
        return None

    def compute_fingerprint(self) -> str:
        """
        Compute the deterministic SHA-256 payload fingerprint for this ValidatedReading.
        Operational metadata (run_id, failure_reason) does not change the payload fingerprint.
        Only telemetry collection state (including cycle error message mapped to DB) is hashed.
        """
        meas_dicts = [
            {
                "metric_code": m.metric_code,
                "instance_name": m.instance_name,
                "metric_value": m.metric_value,
                "quality": m.quality,
            }
            for m in self.measurements
        ]
        temp_dicts = [
            {
                "sensor_name": t.sensor_name,
                "component_type": t.component_type,
                "temperature_celsius": t.temperature_celsius,
                "quality": t.quality,
            }
            for t in self.temperatures
        ]
        pwr_dicts = [
            {
                "power_scope": p.power_scope,
                "telemetry_source": p.telemetry_source,
                "calculation_method": p.calculation_method,
                "model_version": p.model_version,
                "model_parameters_json": p.model_parameters_json,
                "power_watts": p.power_watts,
                "energy_wh": p.energy_wh,
                "interval_seconds": p.interval_seconds,
                "actual_duration_seconds": p.actual_duration_seconds,
                "quality": p.quality,
            }
            for p in self.power_readings
        ]
        # Use telemetry collection error message (distinct from DLQ operational failure_reason)
        err_msg = self._telemetry_error_message if self._telemetry_error_message is not None else (
            self.cycle_error_message if self.failure_reason is None else None
        )
        return compute_canonical_fingerprint(
            host_name=self.host_name,
            host_type=self.host_type,
            collected_at=self.collected_at,
            interval_seconds=self.interval_seconds,
            agent_version=self.agent_version,
            cycle_status=self.cycle_status,
            cycle_error_message=err_msg,
            measurements=meas_dicts,
            temperatures=temp_dicts,
            power_readings=pwr_dicts,
        )


def compute_payload_fingerprint(reading: ValidatedReading) -> str:
    """Convenience functional wrapper to compute the payload fingerprint of a ValidatedReading."""
    return reading.compute_fingerprint()
