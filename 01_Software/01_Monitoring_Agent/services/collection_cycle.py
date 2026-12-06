"""
Project Name: SmartMiniDataCenter
File Name: collection_cycle.py
Related SCRUM ID: SCRUM-23
Purpose: Collection cycle orchestrator coordinating all subsystem telemetry collectors.
Main Responsibilities:
    - Generate unique run_id correlation UUID4 per cycle.
    - Stamp a single unified UTC timestamp across all metrics in the cycle.
    - Coordinate CPU, RAM, Disk, Network, Temperature, and Power collection.
    - Enforce host-type boundaries (skip power collection entirely for VM hosts).
    - Isolate collector errors using individual exception handlers.
    - Assemble and return the complete CollectedSample container.
Related Modules or Dependencies:
    - uuid, datetime, logging, typing, config, models, collectors
Related SCRUM Tickets:
    - SCRUM-25 (Validation Engine): Consumes CollectedSample for range and sanity verification.
    - SCRUM-24 (SQL Server Persistence): Persists validated cycle data to SQL Server.
    - SCRUM-26 (Test Fixtures): Provides test harnesses for end-to-end collection cycles.
"""

from datetime import datetime, timezone
import logging
from typing import List, Optional
import uuid

from config.agent_config import AgentConfig
from models.collected_sample import (
    CollectedSample,
    MetricSample,
    PowerTelemetrySample,
    TemperatureSample,
)
from collectors.cpu_collector import CPUCollector
from collectors.ram_collector import RAMCollector
from collectors.disk_collector import DiskCollector
from collectors.network_collector import NetworkInterfaceCollector
from collectors.temperature_collector import TemperatureCollector
from collectors.power_telemetry_collector import HardwarePowerCollector
from collectors.power_estimator import CPUPowerEstimator

logger = logging.getLogger(__name__)


class CollectionCycleService:
    """Orchestrator for a single monitoring collection cycle."""

    def __init__(self, config: AgentConfig):
        self.config = config

        # Subsystem collectors
        self.cpu_collector = CPUCollector(prime_on_init=True)
        self.ram_collector = RAMCollector()
        self.disk_collector = DiskCollector(excluded_filesystems=config.disk_exclude_fs)
        self.net_collector = NetworkInterfaceCollector(excluded_interfaces=config.net_exclude_ifaces)
        self.temp_collector = TemperatureCollector()

        # Power collectors (Physical hosts only)
        if self.config.host_type == "Physical":
            self.hw_power_collector: Optional[HardwarePowerCollector] = HardwarePowerCollector(
                rapl_base_path=config.rapl_base_path,
                enable_rapl=config.enable_rapl,
                enable_nvml=config.enable_nvml,
            )
            self.cpu_power_estimator: Optional[CPUPowerEstimator] = CPUPowerEstimator(
                idle_watts=config.power_idle_watts,
                max_watts=config.power_max_watts,
                model_version=config.power_model_version,
                interval_seconds=config.collection_interval,
            ) if config.enable_estimation else None
        else:
            self.hw_power_collector = None
            self.cpu_power_estimator = None

    def execute_cycle(self, collected_at: Optional[datetime] = None) -> CollectedSample:
        """
        Execute one full telemetry collection cycle.
        :param collected_at: Optional unified cycle UTC timestamp from orchestrator.
        :return: CollectedSample containing all raw metrics, temperatures, and power readings.
        """
        run_id = str(uuid.uuid4())
        collected_at = collected_at or datetime.now(timezone.utc)

        metrics: List[MetricSample] = []
        temperatures: List[TemperatureSample] = []
        power_readings: List[PowerTelemetrySample] = []
        collector_errors: List[str] = []

        logger.info(
            "Starting collection cycle run_id=%s host='%s' (%s) at %s",
            run_id, self.config.host_name, self.config.host_type, collected_at.isoformat()
        )

        # 1. CPU Collection
        raw_cpu_val: Optional[float] = None
        try:
            cpu_sample = self.cpu_collector.collect()
            metrics.append(cpu_sample)
            if cpu_sample.collection_status == "COLLECTED":
                raw_cpu_val = cpu_sample.raw_value
        except Exception as e:
            msg = f"CPU collection failed: {str(e)}"
            logger.error(msg, exc_info=True)
            collector_errors.append(msg)
            metrics.append(
                MetricSample(
                    metric_code="CPU_PERCENT",
                    instance_name="",
                    raw_value=None,
                    collection_status="ERROR",
                    error_detail=msg,
                )
            )

        # 2. RAM Collection
        try:
            ram_sample = self.ram_collector.collect()
            metrics.append(ram_sample)
        except Exception as e:
            msg = f"RAM collection failed: {str(e)}"
            logger.error(msg, exc_info=True)
            collector_errors.append(msg)
            metrics.append(
                MetricSample(
                    metric_code="RAM_PERCENT",
                    instance_name="",
                    raw_value=None,
                    collection_status="ERROR",
                    error_detail=msg,
                )
            )

        # 3. Disk Collection
        try:
            disk_samples = self.disk_collector.collect()
            metrics.extend(disk_samples)
        except Exception as e:
            msg = f"Disk collection failed: {str(e)}"
            logger.error(msg, exc_info=True)
            collector_errors.append(msg)
            metrics.append(
                MetricSample(
                    metric_code="DISK_PERCENT",
                    instance_name="",
                    raw_value=None,
                    collection_status="ERROR",
                    error_detail=msg,
                )
            )

        # 4. Network Interface Collection
        try:
            net_samples = self.net_collector.collect()
            metrics.extend(net_samples)
        except Exception as e:
            msg = f"Network collection failed: {str(e)}"
            logger.error(msg, exc_info=True)
            collector_errors.append(msg)
            metrics.extend([
                MetricSample(
                    metric_code="NET_SENT_BYTES",
                    instance_name="",
                    raw_value=None,
                    collection_status="ERROR",
                    error_detail=msg,
                ),
                MetricSample(
                    metric_code="NET_RECV_BYTES",
                    instance_name="",
                    raw_value=None,
                    collection_status="ERROR",
                    error_detail=msg,
                ),
            ])

        # 5. Temperature Collection
        try:
            temp_samples = self.temp_collector.collect()
            temperatures.extend(temp_samples)
        except Exception as e:
            msg = f"Temperature collection failed: {str(e)}"
            logger.error(msg, exc_info=True)
            collector_errors.append(msg)
            temperatures.append(
                TemperatureSample(
                    sensor_name="SYSTEM_TEMP",
                    component_type="CPU",
                    raw_celsius=None,
                    collection_status="ERROR",
                    error_detail=msg,
                )
            )

        # 6. Power Collection (Physical Hosts Only)
        if self.config.host_type == "Physical":
            # 6a. Direct Hardware Power (RAPL, NVML)
            if self.hw_power_collector is not None:
                try:
                    hw_samples = self.hw_power_collector.collect()
                    power_readings.extend(hw_samples)
                except Exception as e:
                    msg = f"Hardware power collection failed: {str(e)}"
                    logger.error(msg, exc_info=True)
                    collector_errors.append(msg)

            # 6b. Linear CPU Power Estimator
            if self.cpu_power_estimator is not None:
                try:
                    est_sample = self.cpu_power_estimator.estimate(raw_cpu_val)
                    power_readings.append(est_sample)
                except Exception as e:
                    msg = f"Power estimation failed: {str(e)}"
                    logger.error(msg, exc_info=True)
                    collector_errors.append(msg)
        else:
            logger.debug("Host is VM; power telemetry collection skipped per TR_PowerReading_PhysicalOnly.")

        sample = CollectedSample(
            run_id=run_id,
            host_name=self.config.host_name,
            host_type=self.config.host_type,
            collected_at=collected_at,
            interval_seconds=self.config.collection_interval,
            agent_version=self.config.agent_version,
            metrics=metrics,
            temperatures=temperatures,
            power_readings=power_readings,
            collector_errors=collector_errors,
        )

        logger.info(
            "Collection cycle run_id=%s completed: %d metrics, %d temps, %d power readings, %d errors",
            run_id, len(metrics), len(temperatures), len(power_readings), len(collector_errors)
        )

        return sample
