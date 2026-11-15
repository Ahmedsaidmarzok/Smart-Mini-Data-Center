"""Package models initialization for Monitoring Agent."""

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

_models_mod = _load_module("SCRUM_23_Collected_Sample", "SCRUM-23_Collected_Sample.py")

MetricSample = _models_mod.MetricSample
TemperatureSample = _models_mod.TemperatureSample
PowerTelemetrySample = _models_mod.PowerTelemetrySample
CollectedSample = _models_mod.CollectedSample

__all__ = [
    "MetricSample",
    "TemperatureSample",
    "PowerTelemetrySample",
    "CollectedSample",
]
