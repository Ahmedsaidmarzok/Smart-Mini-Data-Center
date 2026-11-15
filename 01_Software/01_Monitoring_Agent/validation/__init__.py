"""Package validation initialization for Monitoring Agent."""

import sys
from pathlib import Path
import importlib.util

def _load_module(module_name: str, file_name: str):
    file_path = Path(__file__).parent / file_name
    spec = importlib.util.spec_from_file_location(module_name, file_path)
    if spec is None or spec.loader is None:
        raise ImportError(f"Could not load {file_name} from {file_path}")
    mod = importlib.util.module_from_spec(spec)

    # Register both unqualified and package-qualified names
    sys.modules[module_name] = mod
    sys.modules[f"{__name__}.{module_name}"] = mod

    spec.loader.exec_module(mod)
    return mod

_models_mod = _load_module("SCRUM_25_Validation_Models", "SCRUM-25_Validation_Models.py")
_rules_mod = _load_module("SCRUM_25_Reading_Quality_Rules", "SCRUM-25_Reading_Quality_Rules.py")
_metric_mod = _load_module("SCRUM_25_Metric_Validator", "SCRUM-25_Metric_Validator.py")
_power_mod = _load_module("SCRUM_25_Power_Validation", "SCRUM-25_Power_Validation.py")
_engine_mod = _load_module("SCRUM_25_Validation_Engine", "SCRUM-25_Validation_Engine.py")

ValidatedMeasurement = _models_mod.ValidatedMeasurement
ValidatedTemperature = _models_mod.ValidatedTemperature
ValidatedPowerReading = _models_mod.ValidatedPowerReading
ValidatedReading = _models_mod.ValidatedReading
canonical_decimal_str = _models_mod.canonical_decimal_str
normalize_datetime2_3 = _models_mod.normalize_datetime2_3
canonical_datetime_str = _models_mod.canonical_datetime_str
compute_canonical_fingerprint = _models_mod.compute_canonical_fingerprint
compute_payload_fingerprint = _models_mod.compute_payload_fingerprint

MEASUREMENT_QUALITIES = _rules_mod.MEASUREMENT_QUALITIES
TEMPERATURE_QUALITIES = _rules_mod.TEMPERATURE_QUALITIES
POWER_QUALITIES = _rules_mod.POWER_QUALITIES
APPROVED_POWER_MATRIX = _rules_mod.APPROVED_POWER_MATRIX

SubsystemMetricValidator = _metric_mod.SubsystemMetricValidator
MetricRule = _metric_mod.MetricRule
PowerTelemetryValidator = _power_mod.PowerTelemetryValidator
TelemetryValidationEngine = _engine_mod.TelemetryValidationEngine

__all__ = [
    "ValidatedMeasurement",
    "ValidatedTemperature",
    "ValidatedPowerReading",
    "ValidatedReading",
    "canonical_decimal_str",
    "canonical_datetime_str",
    "compute_canonical_fingerprint",
    "compute_payload_fingerprint",
    "MEASUREMENT_QUALITIES",
    "TEMPERATURE_QUALITIES",
    "POWER_QUALITIES",
    "APPROVED_POWER_MATRIX",
    "SubsystemMetricValidator",
    "MetricRule",
    "PowerTelemetryValidator",
    "TelemetryValidationEngine",
]
