"""
Project Name: SmartMiniDataCenter
File Name: SCRUM-26_Fake_Hardware_Providers.py
Related SCRUM ID: SCRUM-26
Purpose: Configurable fake hardware telemetry providers simulating CPU, RAM, Disk, Network, Temp, RAPL, and NVML.
Main Responsibilities:
    - Simulate real hardware telemetry responses without accessing host devices.
    - Provide configurable faults, exceptions, missing sensors, and out-of-range values.
    - Explicitly mark all synthetic output as SIMULATED / TEST DATA.
    - Support Intel RAPL sysfs directory trees and NVIDIA NVML API simulation.
Related Modules or Dependencies:
    - unittest.mock, pathlib, typing, models.SCRUM-23_Collected_Sample
Related SCRUM Tickets:
    - SCRUM-23 (Metric Collection): Target collector subsystem.
    - SCRUM-25 (Validation Engine): Boundary and negative test verification.
    - SCRUM-24 (SQL Server Persistence): Full end-to-end simulation.
"""

from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, NamedTuple, Optional
from unittest.mock import MagicMock

IS_SYNTHETIC_TEST_DATA = True


@dataclass
class FakeDiskUsage:
    percent: float
    total: int = 1_000_000_000_000
    used: int = 500_000_000_000
    free: int = 500_000_000_000


@dataclass
class FakePartition:
    device: str
    mountpoint: str
    fstype: str
    opts: str = "rw"


@dataclass
class FakeNetIOCounters:
    bytes_sent: int
    bytes_recv: int
    packets_sent: int = 1000
    packets_recv: int = 2000
    errin: int = 0
    errout: int = 0
    dropin: int = 0
    dropout: int = 0


@dataclass
class FakeTempEntry:
    label: str
    current: Optional[float]
    high: Optional[float] = 85.0
    critical: Optional[float] = 100.0


class FakeCPUProvider:
    """Simulates psutil.cpu_percent with configurable values and faults."""

    def __init__(self, default_percent: float = 35.0):
        self.default_percent = default_percent
        self.is_synthetic = True
        self.should_raise: Optional[Exception] = None

    def cpu_percent(self, interval=None):
        if self.should_raise:
            raise self.should_raise
        return self.default_percent


class FakeRAMProvider:
    """Simulates psutil.virtual_memory with configurable memory usage."""

    def __init__(self, percent: float = 65.0):
        self.percent = percent
        self.is_synthetic = True
        self.should_raise: Optional[Exception] = None

    def virtual_memory(self):
        if self.should_raise:
            raise self.should_raise
        mock_mem = MagicMock()
        mock_mem.percent = self.percent
        mock_mem.total = 34_359_738_368  # 32 GB
        mock_mem.available = 12_025_908_428
        return mock_mem


class FakeDiskProvider:
    """Simulates psutil.disk_partitions and psutil.disk_usage."""

    def __init__(self, partitions: Optional[List[FakePartition]] = None, usages: Optional[Dict[str, FakeDiskUsage]] = None):
        self.is_synthetic = True
        self.partitions = partitions or [
            FakePartition(device="/dev/sda1", mountpoint="/", fstype="ext4"),
            FakePartition(device="/dev/sdb1", mountpoint="/data", fstype="xfs"),
            FakePartition(device="tmpfs", mountpoint="/run", fstype="tmpfs"),  # Should be excluded
        ]
        self.usages = usages or {
            "/": FakeDiskUsage(percent=45.0),
            "/data": FakeDiskUsage(percent=75.0),
        }
        self.should_raise: Optional[Exception] = None

    def disk_partitions(self, all=False):
        if self.should_raise:
            raise self.should_raise
        return self.partitions

    def disk_usage(self, path: str):
        if self.should_raise:
            raise self.should_raise
        if path in self.usages:
            return self.usages[path]
        return FakeDiskUsage(percent=50.0)


class FakeNetworkProvider:
    """Simulates psutil.net_io_counters."""

    def __init__(self, counters: Optional[Dict[str, FakeNetIOCounters]] = None):
        self.is_synthetic = True
        self.counters = counters or {
            "eth0": FakeNetIOCounters(bytes_sent=10240, bytes_recv=20480),
            "lo": FakeNetIOCounters(bytes_sent=99999, bytes_recv=99999),  # Should be excluded
            "eth1": FakeNetIOCounters(bytes_sent=0, bytes_recv=0),        # Zero values valid
        }
        self.should_raise: Optional[Exception] = None

    def net_io_counters(self, pernic=True):
        if self.should_raise:
            raise self.should_raise
        return self.counters


class FakeTemperatureProvider:
    """Simulates psutil.sensors_temperatures."""

    def __init__(self, temps: Optional[Dict[str, List[FakeTempEntry]]] = None, is_supported: bool = True):
        self.is_synthetic = True
        self.is_supported = is_supported
        self.temps = temps or {
            "coretemp": [FakeTempEntry(label="Package id 0", current=48.5)],
            "nvme": [FakeTempEntry(label="Composite", current=38.0)],
        }
        self.should_raise: Optional[Exception] = None

    def sensors_temperatures(self):
        if not self.is_supported:
            return {}
        if self.should_raise:
            raise self.should_raise
        return self.temps


class FakeIntelRAPLProvider:
    """Simulates Intel RAPL sysfs directory structure in a temporary path."""

    def __init__(self, base_dir: Path, initial_energy_uj: int = 1_000_000_000, max_energy_range_uj: int = 10_000_000_000):
        self.is_synthetic = True
        self.base_dir = base_dir
        self.energy_uj = initial_energy_uj
        self.max_range_uj = max_energy_range_uj

        self.energy_file = self.base_dir / "energy_uj"
        self.max_range_file = self.base_dir / "max_energy_range_uj"

        self._setup_files()

    def _setup_files(self):
        self.base_dir.mkdir(parents=True, exist_ok=True)
        self.energy_file.write_text(str(self.energy_uj), encoding="utf-8")
        self.max_range_file.write_text(str(self.max_range_uj), encoding="utf-8")

    def consume_energy(self, delta_joules: float):
        """Advance energy counter by delta Joules, handling wrap."""
        delta_uj = int(delta_joules * 1_000_000)
        self.energy_uj += delta_uj
        if self.energy_uj > self.max_range_uj:
            self.energy_uj = self.energy_uj % self.max_range_uj
        self.energy_file.write_text(str(self.energy_uj), encoding="utf-8")


class FakeNVMLProvider:
    """Simulates pynvml library and NVIDIA GPU device handle."""

    def __init__(self, device_count: int = 1, initial_power_mw: int = 75000):
        self.is_synthetic = True
        self.device_count = device_count
        self.power_mw = initial_power_mw
        self.is_available = True
        self.should_raise: Optional[Exception] = None

    def nvmlInit(self):
        if not self.is_available:
            raise RuntimeError("NVIDIA driver not available")
        if self.should_raise:
            raise self.should_raise

    def nvmlDeviceGetCount(self):
        return self.device_count

    def nvmlDeviceGetHandleByIndex(self, index: int):
        if index >= self.device_count:
            raise IndexError("Device index out of bounds")
        return MagicMock(name=f"gpu_handle_{index}")

    def nvmlDeviceGetPowerUsage(self, handle):
        if self.should_raise:
            raise self.should_raise
        return self.power_mw
