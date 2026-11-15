"""
Project Name: SmartMiniDataCenter
File Name: SCRUM-23_CPU_Collector.py
Related SCRUM ID: SCRUM-23
Purpose: Hardware CPU utilization telemetry collector using psutil.
Main Responsibilities:
    - Collect aggregate host CPU percentage (0.0 to 100.0%).
    - Support non-blocking and sampled CPU measurement modes.
    - Handle psutil runtime exceptions gracefully without crashing.
    - Return strongly typed MetricSample objects.
Related Modules or Dependencies:
    - psutil, logging, typing, models.SCRUM-23_Collected_Sample
Related SCRUM Tickets:
    - SCRUM-25 (Validation Engine): Validates CPU_PERCENT range [0.0, 100.0].
    - SCRUM-24 (SQL Server Persistence): Maps sample to dbo.Measurement record.
    - SCRUM-26 (Test Fixtures): Provides test harnesses for CPU collection.
"""

import logging
from typing import Optional
import psutil

from models.SCRUM_23_Collected_Sample import MetricSample

logger = logging.getLogger(__name__)


class CPUCollector:
    """Collector for system-wide CPU utilization percentage."""

    def __init__(self, prime_on_init: bool = True):
        """
        Initialize CPU collector.
        If prime_on_init is True, makes an initial non-blocking call to prime psutil's internal timer.
        """
        if prime_on_init:
            try:
                psutil.cpu_percent(interval=None)
            except Exception as e:
                logger.warning("Failed to prime psutil.cpu_percent: %s", e)

    def collect(self, sample_interval: Optional[float] = None) -> MetricSample:
        """
        Collect aggregate CPU utilization percentage.
        :param sample_interval: Optional blocking sample duration in seconds.
                               If None, returns utilization since previous call.
        :return: MetricSample with metric_code='CPU_PERCENT'.
        """
        try:
            val = psutil.cpu_percent(interval=sample_interval)
            return MetricSample(
                metric_code="CPU_PERCENT",
                instance_name="",
                raw_value=float(val),
                collection_status="COLLECTED",
                error_detail=None,
            )
        except Exception as e:
            logger.error("CPUCollector encountered an exception: %s", e, exc_info=True)
            return MetricSample(
                metric_code="CPU_PERCENT",
                instance_name="",
                raw_value=None,
                collection_status="ERROR",
                error_detail=f"CPU collection failure: {str(e)}",
            )
