"""Package collectors initialization for Monitoring Agent."""

import sys
from pathlib import Path
import importlib.util

# Ensure models package is loaded first so submodules can reference it
import models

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

_cpu_mod = _load_module("SCRUM_23_CPU_Collector", "SCRUM-23_CPU_Collector.py")
_ram_mod = _load_module("SCRUM_23_RAM_Collector", "SCRUM-23_RAM_Collector.py")
_disk_mod = _load_module("SCRUM_23_Disk_Collector", "SCRUM-23_Disk_Collector.py")
_net_mod = _load_module("SCRUM_23_Network_Interface_Collector", "SCRUM-23_Network_Interface_Collector.py")
_temp_mod = _load_module("SCRUM_23_Temperature_Collector", "SCRUM-23_Temperature_Collector.py")
_pwr_tel_mod = _load_module("SCRUM_23_Power_Telemetry_Collector", "SCRUM-23_Power_Telemetry_Collector.py")
_pwr_est_mod = _load_module("SCRUM_23_Power_Estimator", "SCRUM-23_Power_Estimator.py")

CPUCollector = _cpu_mod.CPUCollector
RAMCollector = _ram_mod.RAMCollector
DiskCollector = _disk_mod.DiskCollector
NetworkInterfaceCollector = _net_mod.NetworkInterfaceCollector
TemperatureCollector = _temp_mod.TemperatureCollector
IntelRAPLCollector = _pwr_tel_mod.IntelRAPLCollector
NvidiaNVMLCollector = _pwr_tel_mod.NvidiaNVMLCollector
HardwarePowerCollector = _pwr_tel_mod.HardwarePowerCollector
CPUPowerEstimator = _pwr_est_mod.CPUPowerEstimator

__all__ = [
    "CPUCollector",
    "RAMCollector",
    "DiskCollector",
    "NetworkInterfaceCollector",
    "TemperatureCollector",
    "IntelRAPLCollector",
    "NvidiaNVMLCollector",
    "HardwarePowerCollector",
    "CPUPowerEstimator",
]
