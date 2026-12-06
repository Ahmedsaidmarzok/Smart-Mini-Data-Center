"""
Project Name: SmartMiniDataCenter
File Name: temperature_collector.py
Related SCRUM ID: SCRUM-23
Purpose: Hardware temperature telemetry collector using psutil.
Main Responsibilities:
    - Inspect hardware temperature sensors across CPU, GPU, Disk, and Motherboard.
    - Classify sensors into approved ComponentType categories ('CPU', 'GPU', 'DISK', 'MOTHERBOARD', 'OTHER').
    - Construct unique, deterministic sensor names.
    - Handle unsupported operating systems (Windows, VM environments) by returning 'UNSUPPORTED'.
    - Return strongly typed TemperatureSample objects.
Related Modules or Dependencies:
    - psutil, logging, sys, typing, models.collected_sample
Related SCRUM Tickets:
    - SCRUM-25 (Validation Engine): Validates temperature range [-40.0, 150.0] and quality states.
    - SCRUM-24 (SQL Server Persistence): Maps samples to dbo.TemperatureReading records.
    - SCRUM-26 (Test Fixtures): Provides test harnesses for temperature sensors.
"""

import logging
import sys
from typing import Dict, List
import psutil

from models.collected_sample import TemperatureSample

logger = logging.getLogger(__name__)


class TemperatureCollector:
    """Collector for hardware temperature sensors."""

    @staticmethod
    def _classify_component(sensor_key: str, label: str) -> str:
        """Classify sensor into approved ComponentType."""
        combined = f"{sensor_key} {label}".lower()
        if any(token in combined for token in ("coretemp", "k10temp", "cpu", "zenpower")):
            return "CPU"
        elif any(token in combined for token in ("gpu", "nvidia", "amdgpu", "nouveau")):
            return "GPU"
        elif any(token in combined for token in ("nvme", "drivetemp", "disk", "hdd", "ssd")):
            return "DISK"
        elif any(token in combined for token in ("acpitz", "pch", "motherboard", "asus", "gigabyte")):
            return "MOTHERBOARD"
        return "OTHER"

    def collect(self) -> List[TemperatureSample]:
        """
        Collect temperature readings from all available hardware sensors.
        :return: List of TemperatureSample objects.
        """
        samples: List[TemperatureSample] = []

        # psutil.sensors_temperatures() is only supported on Linux
        if not hasattr(psutil, "sensors_temperatures"):
            logger.info("psutil.sensors_temperatures is not supported on platform '%s'.", sys.platform)
            return [
                TemperatureSample(
                    sensor_name="SYSTEM_TEMP",
                    component_type="CPU",
                    raw_celsius=None,
                    collection_status="UNSUPPORTED",
                    error_detail=f"Platform '{sys.platform}' does not support psutil.sensors_temperatures.",
                )
            ]

        try:
            temps: Dict[str, list] = psutil.sensors_temperatures()
        except Exception as e:
            logger.error("Failed to query psutil.sensors_temperatures: %s", e, exc_info=True)
            return [
                TemperatureSample(
                    sensor_name="SYSTEM_TEMP",
                    component_type="CPU",
                    raw_celsius=None,
                    collection_status="ERROR",
                    error_detail=f"Temperature sensor query failed: {str(e)}",
                )
            ]

        if not temps:
            logger.info("No hardware temperature sensors discovered on this host.")
            return [
                TemperatureSample(
                    sensor_name="SYSTEM_TEMP",
                    component_type="CPU",
                    raw_celsius=None,
                    collection_status="UNSUPPORTED",
                    error_detail="No hardware temperature sensors discovered (running in VM or container).",
                )
            ]

        seen_sensors = set()
        for sensor_key, entries in temps.items():
            for idx, entry in enumerate(entries):
                label = entry.label if entry.label else f"sensor_{idx}"
                base_name = f"{sensor_key}:{label}"
                sensor_name = base_name
                suffix = idx
                while sensor_name in seen_sensors:
                    sensor_name = f"{base_name}#{suffix}"
                    suffix += 1
                seen_sensors.add(sensor_name)
                component_type = self._classify_component(sensor_key, label)

                if entry.current is not None:
                    samples.append(
                        TemperatureSample(
                            sensor_name=sensor_name,
                            component_type=component_type,
                            raw_celsius=float(entry.current),
                            collection_status="COLLECTED",
                            error_detail=None,
                        )
                    )
                else:
                    samples.append(
                        TemperatureSample(
                            sensor_name=sensor_name,
                            component_type=component_type,
                            raw_celsius=None,
                            collection_status="MISSING",
                            error_detail="Sensor returned None current temperature.",
                        )
                    )

        return samples
