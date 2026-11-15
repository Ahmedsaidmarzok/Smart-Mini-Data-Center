"""
Project Name: SmartMiniDataCenter
File Name: SCRUM-23_Collected_Sample.py
Related SCRUM ID: SCRUM-23
Purpose: Data models representing raw collected telemetry samples before validation.
Main Responsibilities:
    - Define typed dataclasses for subsystem metric samples (CPU, RAM, Disk, Network).
    - Define typed dataclasses for temperature sensor readings.
    - Define typed dataclasses for direct hardware and estimated power telemetry samples.
    - Define the composite CollectedSample dataclass bundling an entire cycle's readings.
Related Modules or Dependencies:
    - dataclasses, datetime, typing
Related SCRUM Tickets:
    - SCRUM-25 (Validation Engine): Consumes CollectedSample and outputs ValidatedReading.
    - SCRUM-24 (SQL Server Persistence): Persists validated readings to SQL Server.
    - SCRUM-26 (Test Fixtures): Generates mock CollectedSample instances for test pipelines.
"""

from dataclasses import dataclass, field
from datetime import datetime
from typing import Dict, List, Optional, Any


@dataclass
class MetricSample:
    """Represents an individual subsystem performance measurement."""
    metric_code: str
    instance_name: str = ""
    raw_value: Optional[float] = None
    collection_status: str = "COLLECTED"  # COLLECTED, MISSING, ERROR
    error_detail: Optional[str] = None


@dataclass
class TemperatureSample:
    """Represents an individual component temperature sensor reading."""
    sensor_name: str
    component_type: str  # CPU, GPU, DISK, MOTHERBOARD, OTHER
    raw_celsius: Optional[float] = None
    collection_status: str = "COLLECTED"  # COLLECTED, MISSING, UNSUPPORTED, ERROR
    error_detail: Optional[str] = None


@dataclass
class PowerTelemetrySample:
    """Represents an individual power measurement or model estimation."""
    power_scope: str  # CPU_PACKAGE, GPU, CPU_ESTIMATED, TOTAL_ESTIMATED
    telemetry_source: str  # HARDWARE_SENSOR, MODEL_ESTIMATE
    calculation_method: str  # INTEL_RAPL_POWERCAP, NVIDIA_NVML_DIRECT, CPU_LINEAR_MODEL_V1, HOST_LINEAR_SYSTEM_V1
    raw_watts: Optional[float] = None
    raw_energy_wh: Optional[float] = None
    actual_duration_seconds: Optional[float] = None
    model_version: Optional[str] = None
    model_parameters: Optional[Dict[str, Any]] = None
    collection_status: str = "COLLECTED"  # COLLECTED, MISSING, ERROR
    error_detail: Optional[str] = None


@dataclass
class CollectedSample:
    """Composite data container holding all raw telemetry gathered in one collection cycle."""
    run_id: str
    host_name: str
    host_type: str  # 'Physical' or 'VM'
    collected_at: datetime
    interval_seconds: int = 5
    agent_version: str = "1.0.0"
    metrics: List[MetricSample] = field(default_factory=list)
    temperatures: List[TemperatureSample] = field(default_factory=list)
    power_readings: List[PowerTelemetrySample] = field(default_factory=list)
    collector_errors: List[str] = field(default_factory=list)
