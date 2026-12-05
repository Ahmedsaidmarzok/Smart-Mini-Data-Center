"""Telemetry collectors for local psutil subsystems and remote Proxmox VE nodes/VMs."""

from collectors.cpu_collector import CPUCollector
from collectors.disk_collector import DiskCollector
from collectors.network_collector import NetworkInterfaceCollector
from collectors.power_estimator import CPUPowerEstimator
from collectors.power_telemetry_collector import (
    HardwarePowerCollector,
    IntelRAPLCollector,
    NvidiaNVMLCollector,
)
from collectors.proxmox_client import ProxmoxAPIClient, ProxmoxAPIError
from collectors.proxmox_collectors import ProxmoxNodeCollector, ProxmoxVMCollector
from collectors.ram_collector import RAMCollector
from collectors.temperature_collector import TemperatureCollector

__all__ = [
    "CPUCollector",
    "CPUPowerEstimator",
    "DiskCollector",
    "HardwarePowerCollector",
    "IntelRAPLCollector",
    "NetworkInterfaceCollector",
    "NvidiaNVMLCollector",
    "ProxmoxAPIClient",
    "ProxmoxAPIError",
    "ProxmoxNodeCollector",
    "ProxmoxVMCollector",
    "RAMCollector",
    "TemperatureCollector",
]
