"""
Project Name: SmartMiniDataCenter
File Name: SCRUM-23_RAM_Collector.py
Related SCRUM ID: SCRUM-23
Purpose: Hardware RAM memory utilization telemetry collector using psutil.
Main Responsibilities:
    - Collect aggregate physical memory utilization percentage (0.0 to 100.0%).
    - Handle psutil virtual memory inspection exceptions gracefully.
    - Return strongly typed MetricSample objects.
Related Modules or Dependencies:
    - psutil, logging, models.SCRUM-23_Collected_Sample
Related SCRUM Tickets:
    - SCRUM-25 (Validation Engine): Validates RAM_PERCENT range [0.0, 100.0].
    - SCRUM-24 (SQL Server Persistence): Maps sample to dbo.Measurement record.
    - SCRUM-26 (Test Fixtures): Provides test harnesses for RAM collection.
"""

import logging
import psutil

from models.SCRUM_23_Collected_Sample import MetricSample

logger = logging.getLogger(__name__)


class RAMCollector:
    """Collector for system-wide RAM utilization percentage."""

    def collect(self) -> MetricSample:
        """
        Collect aggregate RAM memory utilization percentage.
        :return: MetricSample with metric_code='RAM_PERCENT'.
        """
        try:
            mem = psutil.virtual_memory()
            return MetricSample(
                metric_code="RAM_PERCENT",
                instance_name="",
                raw_value=float(mem.percent),
                collection_status="COLLECTED",
                error_detail=None,
            )
        except Exception as e:
            logger.error("RAMCollector encountered an exception: %s", e, exc_info=True)
            return MetricSample(
                metric_code="RAM_PERCENT",
                instance_name="",
                raw_value=None,
                collection_status="ERROR",
                error_detail=f"RAM collection failure: {str(e)}",
            )
