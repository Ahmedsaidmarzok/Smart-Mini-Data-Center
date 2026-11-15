"""
Project Name: SmartMiniDataCenter
File Name: SCRUM-23_Power_Telemetry_Collector.py
Related SCRUM ID: SCRUM-23
Purpose: Direct hardware power telemetry collector for CPU Package (Intel RAPL) and GPU (NVIDIA NVML).
Main Responsibilities:
    - Collect Intel RAPL energy-counter deltas and compute actual power and energy with monotonic timing.
    - Handle RAPL energy counter wrap-around using max_energy_range_uj.
    - Collect NVIDIA GPU power telemetry via NVML using numerical trapezoidal integration.
    - Differentiate distinctly between GPU absence, NVML unavailability, and collection failure.
    - Return strongly typed PowerTelemetrySample objects with valid Scope and Source combinations.
    - Enforce strict database quality rules: emit MISSING with descriptive reason on absence, never crash.
Related Modules or Dependencies:
    - os, time, logging, pathlib, typing, models.SCRUM-23_Collected_Sample, pynvml (optional)
Related SCRUM Tickets:
    - SCRUM-25 (Validation Engine): Enforces closed Scope/Source matrix and physical bounds.
    - SCRUM-24 (SQL Server Persistence): Maps samples to dbo.PowerReading records.
    - SCRUM-26 (Test Fixtures): Provides test harnesses for hardware power telemetry.
"""

import logging
import os
import time
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from models.SCRUM_23_Collected_Sample import PowerTelemetrySample

logger = logging.getLogger(__name__)


class IntelRAPLCollector:
    """Collector for CPU Package energy counter deltas via Linux Intel RAPL sysfs interface."""

    def __init__(self, rapl_base_path: str = "/sys/class/powercap/intel-rapl/intel-rapl:0"):
        self.rapl_path = Path(rapl_base_path)
        self.energy_file = self.rapl_path / "energy_uj"
        self.max_range_file = self.rapl_path / "max_energy_range_uj"

        self._last_energy_joules: Optional[float] = None
        self._last_timestamp: Optional[float] = None
        self._max_range_joules: Optional[float] = None

    def _read_max_range(self) -> Optional[float]:
        """Read max energy counter range in Joules to handle counter wrapping."""
        if self._max_range_joules is not None:
            return self._max_range_joules
        try:
            if self.max_range_file.exists():
                val_uj = int(self.max_range_file.read_text().strip())
                self._max_range_joules = val_uj / 1_000_000.0
                return self._max_range_joules
        except Exception as e:
            logger.debug("Could not read RAPL max_energy_range_uj: %s", e)
        return None

    def _read_energy_joules(self) -> float:
        """Read instantaneous energy counter in Joules."""
        val_uj = int(self.energy_file.read_text().strip())
        return val_uj / 1_000_000.0

    def is_available(self) -> bool:
        """Check if Intel RAPL sysfs path exists and is readable."""
        try:
            return self.energy_file.exists() and os.access(self.energy_file, os.R_OK)
        except Exception:
            return False

    def collect(self) -> PowerTelemetrySample:
        """
        Collect Intel RAPL CPU Package power and energy telemetry.
        :return: PowerTelemetrySample with scope='CPU_PACKAGE', source='HARDWARE_SENSOR'.
        """
        scope = "CPU_PACKAGE"
        source = "HARDWARE_SENSOR"
        method = "INTEL_RAPL_POWERCAP"

        if not self.is_available():
            return PowerTelemetrySample(
                power_scope=scope,
                telemetry_source=source,
                calculation_method=method,
                raw_watts=None,
                raw_energy_wh=None,
                actual_duration_seconds=None,
                collection_status="MISSING",
                error_detail="Intel RAPL sysfs interface not available (non-Linux or virtualized environment).",
            )

        try:
            current_energy = self._read_energy_joules()
            current_time = time.monotonic()

            if self._last_energy_joules is None or self._last_timestamp is None:
                # Prime initial reading baseline
                self._last_energy_joules = current_energy
                self._last_timestamp = current_time
                return PowerTelemetrySample(
                    power_scope=scope,
                    telemetry_source=source,
                    calculation_method=method,
                    raw_watts=None,
                    raw_energy_wh=None,
                    actual_duration_seconds=None,
                    collection_status="MISSING",
                    error_detail="Priming initial RAPL energy counter baseline.",
                )

            old_energy = self._last_energy_joules
            old_time = self._last_timestamp
            delta_t = current_time - old_time
            delta_joules = current_energy - old_energy

            # Update cache for next cycle
            self._last_energy_joules = current_energy
            self._last_timestamp = current_time

            if delta_t <= 0:
                return PowerTelemetrySample(
                    power_scope=scope,
                    telemetry_source=source,
                    calculation_method=method,
                    raw_watts=None,
                    raw_energy_wh=None,
                    actual_duration_seconds=None,
                    collection_status="ERROR",
                    error_detail=f"Invalid non-positive elapsed monotonic time: {delta_t:.6f}s",
                )

            # Counter wrap-around detection
            if delta_joules < 0:
                max_range = self._read_max_range()
                if max_range is not None and max_range > 0:
                    delta_joules = (max_range - old_energy) + current_energy
                    logger.info("Intel RAPL counter wrap handled using max_energy_range_uj: %.4f J", delta_joules)
                else:
                    # Counter reset / reboot without known max range
                    return PowerTelemetrySample(
                        power_scope=scope,
                        telemetry_source=source,
                        calculation_method=method,
                        raw_watts=None,
                        raw_energy_wh=None,
                        actual_duration_seconds=None,
                        collection_status="MISSING",
                        error_detail="RAPL counter reset or wrapped without valid max_energy_range_uj.",
                    )

            # Mathematical contracts
            power_watts = delta_joules / delta_t
            energy_wh = delta_joules / 3600.0

            return PowerTelemetrySample(
                power_scope=scope,
                telemetry_source=source,
                calculation_method=method,
                raw_watts=float(power_watts),
                raw_energy_wh=float(energy_wh),
                actual_duration_seconds=float(delta_t),
                collection_status="COLLECTED",
                error_detail=None,
            )

        except Exception as e:
            logger.error("Exception reading Intel RAPL telemetry: %s", e, exc_info=True)
            return PowerTelemetrySample(
                power_scope=scope,
                telemetry_source=source,
                calculation_method=method,
                raw_watts=None,
                raw_energy_wh=None,
                actual_duration_seconds=None,
                collection_status="ERROR",
                error_detail=f"Intel RAPL read failure: {str(e)}",
            )


class NvidiaNVMLCollector:
    """Collector for NVIDIA GPU power telemetry via NVML direct hardware interface."""

    def __init__(self):
        self._nvml_initialized = False
        self._nvml_available = False
        self._nvml_error_reason: Optional[str] = None
        self._device_handle = None
        self._device_count = 0

        self._last_power_sample: Optional[float] = None
        self._last_timestamp: Optional[float] = None

        self._init_nvml()

    def _init_nvml(self):
        """Attempt to initialize NVML safely."""
        try:
            import pynvml
            self._pynvml = pynvml
            pynvml.nvmlInit()
            self._device_count = pynvml.nvmlDeviceGetCount()
            if self._device_count > 0:
                self._device_handle = pynvml.nvmlDeviceGetHandleByIndex(0)
                self._nvml_available = True
                self._nvml_initialized = True
            else:
                self._nvml_available = False
                self._nvml_error_reason = "No NVIDIA GPU devices found."
        except ImportError:
            self._nvml_available = False
            self._nvml_error_reason = "pynvml module not installed."
        except Exception as e:
            self._nvml_available = False
            self._nvml_error_reason = f"NVML initialization failed: {str(e)}"

    def collect(self) -> PowerTelemetrySample:
        """
        Collect NVIDIA GPU power telemetry using trapezoidal integration.
        :return: PowerTelemetrySample with scope='GPU', source='HARDWARE_SENSOR'.
        """
        scope = "GPU"
        source = "HARDWARE_SENSOR"
        method = "NVIDIA_NVML_DIRECT"

        if not self._nvml_available:
            return PowerTelemetrySample(
                power_scope=scope,
                telemetry_source=source,
                calculation_method=method,
                raw_watts=None,
                raw_energy_wh=None,
                actual_duration_seconds=None,
                collection_status="MISSING",
                error_detail=self._nvml_error_reason or "NVIDIA NVML unavailable.",
            )

        try:
            power_mw = self._pynvml.nvmlDeviceGetPowerUsage(self._device_handle)
            current_watts = power_mw / 1000.0
            current_time = time.monotonic()

            if self._last_power_sample is None or self._last_timestamp is None:
                # Prime initial reading baseline
                self._last_power_sample = current_watts
                self._last_timestamp = current_time
                # First sample: estimate nominal energy over 5s default
                nominal_energy = current_watts * (5.0 / 3600.0)
                return PowerTelemetrySample(
                    power_scope=scope,
                    telemetry_source=source,
                    calculation_method=method,
                    raw_watts=float(current_watts),
                    raw_energy_wh=float(nominal_energy),
                    actual_duration_seconds=5.0,
                    collection_status="COLLECTED",
                    error_detail=None,
                )

            delta_t = current_time - self._last_timestamp
            if delta_t <= 0:
                delta_t = 5.0

            # Trapezoidal integration between last and current sample
            avg_watts = (self._last_power_sample + current_watts) / 2.0
            energy_wh = avg_watts * (delta_t / 3600.0)

            # Update cache
            self._last_power_sample = current_watts
            self._last_timestamp = current_time

            return PowerTelemetrySample(
                power_scope=scope,
                telemetry_source=source,
                calculation_method=method,
                raw_watts=float(avg_watts),
                raw_energy_wh=float(energy_wh),
                actual_duration_seconds=float(delta_t),
                collection_status="COLLECTED",
                error_detail=None,
            )

        except Exception as e:
            logger.error("Exception reading NVML power telemetry: %s", e, exc_info=True)
            return PowerTelemetrySample(
                power_scope=scope,
                telemetry_source=source,
                calculation_method=method,
                raw_watts=None,
                raw_energy_wh=None,
                actual_duration_seconds=None,
                collection_status="ERROR",
                error_detail=f"NVML power collection error: {str(e)}",
            )


class HardwarePowerCollector:
    """Composite collector querying all available direct hardware power sensors."""

    def __init__(self, rapl_base_path: str = "/sys/class/powercap/intel-rapl/intel-rapl:0",
                 enable_rapl: bool = True, enable_nvml: bool = True):
        self.rapl = IntelRAPLCollector(rapl_base_path) if enable_rapl else None
        self.nvml = NvidiaNVMLCollector() if enable_nvml else None

    def collect(self) -> List[PowerTelemetrySample]:
        """Collect all direct hardware power samples."""
        samples: List[PowerTelemetrySample] = []
        if self.rapl is not None:
            samples.append(self.rapl.collect())
        if self.nvml is not None:
            samples.append(self.nvml.collect())
        return samples
