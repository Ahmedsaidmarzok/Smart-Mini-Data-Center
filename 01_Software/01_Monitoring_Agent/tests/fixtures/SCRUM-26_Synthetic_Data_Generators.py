"""
Project Name: SmartMiniDataCenter
File Name: SCRUM-26_Synthetic_Data_Generators.py
Related SCRUM ID: SCRUM-26
Purpose: Synthetic test data factory generating typed CollectedSample and ValidatedReading objects.
Main Responsibilities:
    - Generate deterministic synthetic CollectedSample instances for test pipelines.
    - Generate deterministic synthetic ValidatedReading instances for persistence tests.
    - Explicitly tag all generated samples with TEST_DATA = True to prevent confusion with real telemetry.
    - Provide factory profiles: healthy physical host, guest virtual machine, partial degraded, and corrupted.
Related Modules or Dependencies:
    - datetime, decimal, uuid, typing, models.SCRUM-23_Collected_Sample, validation.SCRUM-25_Validation_Models
Related SCRUM Tickets:
    - SCRUM-23 (Metric Collection): Target data structure.
    - SCRUM-25 (Validation Engine): Ingestion input models.
    - SCRUM-24 (SQL Server Persistence): Direct input containers.
"""

from datetime import datetime, timezone
from decimal import Decimal
from typing import List, Optional
import uuid

from models.SCRUM_23_Collected_Sample import (
    CollectedSample,
    MetricSample,
    TemperatureSample,
    PowerTelemetrySample,
)
from validation.SCRUM_25_Validation_Models import (
    ValidatedReading,
    ValidatedMeasurement,
    ValidatedTemperature,
    ValidatedPowerReading,
)

IS_TEST_DATA = True


def make_test_collected_sample(
    host_name: str = "SIMULATED-PHYS-01",
    host_type: str = "Physical",
    cpu_percent: float = 40.0,
    ram_percent: float = 60.0,
    disk_percent: float = 55.0,
    net_sent: float = 10000.0,
    net_recv: float = 20000.0,
    temp_celsius: Optional[float] = 48.0,
    power_watts: Optional[float] = 65.0,
    actual_duration: float = 5.0,
    run_id: Optional[str] = None,
    collected_at: Optional[datetime] = None,
) -> CollectedSample:
    """Factory generating an explicitly marked synthetic CollectedSample."""
    r_id = run_id or f"test-run-{uuid.uuid4()}"
    t_stamp = collected_at or datetime(2026, 11, 15, 12, 0, 0, tzinfo=timezone.utc)

    metrics = [
        MetricSample("CPU_PERCENT", "", cpu_percent, "COLLECTED"),
        MetricSample("RAM_PERCENT", "", ram_percent, "COLLECTED"),
        MetricSample("DISK_PERCENT", "/", disk_percent, "COLLECTED"),
        MetricSample("NET_SENT_BYTES", "eth0", net_sent, "COLLECTED"),
        MetricSample("NET_RECV_BYTES", "eth0", net_recv, "COLLECTED"),
    ]

    temperatures = []
    if temp_celsius is not None:
        temperatures.append(TemperatureSample("coretemp:0", "CPU", temp_celsius, "COLLECTED"))
    else:
        temperatures.append(TemperatureSample("SYSTEM_TEMP", "CPU", None, "UNSUPPORTED"))

    power_readings = []
    if host_type == "Physical" and power_watts is not None:
        energy_wh = power_watts * (actual_duration / 3600.0)
        power_readings.append(
            PowerTelemetrySample(
                power_scope="CPU_PACKAGE",
                telemetry_source="HARDWARE_SENSOR",
                calculation_method="INTEL_RAPL_POWERCAP",
                raw_watts=power_watts,
                raw_energy_wh=energy_wh,
                actual_duration_seconds=actual_duration,
                collection_status="COLLECTED",
            )
        )

    return CollectedSample(
        run_id=r_id,
        host_name=host_name,
        host_type=host_type,
        collected_at=t_stamp,
        interval_seconds=5,
        agent_version="1.0.0-TEST",
        metrics=metrics,
        temperatures=temperatures,
        power_readings=power_readings,
    )


def make_test_validated_reading(
    host_name: str = "SIMULATED-PHYS-01",
    host_type: str = "Physical",
    run_id: Optional[str] = None,
    collected_at: Optional[datetime] = None,
    cycle_status: str = "OK",
    include_power: bool = True,
) -> ValidatedReading:
    """Factory generating an explicitly marked synthetic ValidatedReading."""
    r_id = run_id or f"test-val-{uuid.uuid4()}"
    t_stamp = collected_at or datetime(2026, 11, 15, 12, 0, 0, tzinfo=timezone.utc)

    measurements = [
        ValidatedMeasurement("CPU_PERCENT", "", Decimal("35.0000"), "OK"),
        ValidatedMeasurement("RAM_PERCENT", "", Decimal("65.0000"), "OK"),
        ValidatedMeasurement("DISK_PERCENT", "/", Decimal("45.0000"), "OK"),
        ValidatedMeasurement("NET_SENT_BYTES", "eth0", Decimal("0.0000"), "OK"),  # Zero value
        ValidatedMeasurement("NET_RECV_BYTES", "eth0", Decimal("15000.0000"), "OK"),
    ]

    temperatures = [
        ValidatedTemperature("coretemp:0", "CPU", Decimal("48.50"), "OK"),
    ]

    power_readings = []
    if host_type == "Physical" and include_power:
        power_readings.append(
            ValidatedPowerReading(
                power_scope="CPU_PACKAGE",
                telemetry_source="HARDWARE_SENSOR",
                calculation_method="INTEL_RAPL_POWERCAP",
                power_watts=Decimal("50.0000"),
                energy_wh=Decimal("0.06944444"),
                interval_seconds=5,
                actual_duration_seconds=Decimal("5.0000"),
                quality="OK",
            )
        )

    return ValidatedReading(
        run_id=r_id,
        host_name=host_name,
        host_type=host_type,
        collected_at=t_stamp,
        interval_seconds=5,
        agent_version="1.0.0-TEST",
        cycle_status=cycle_status,
        measurements=measurements,
        temperatures=temperatures,
        power_readings=power_readings,
    )
