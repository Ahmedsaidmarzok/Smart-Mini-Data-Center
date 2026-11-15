"""
Project Name: SmartMiniDataCenter
File Name: SCRUM-23_Disk_Collector.py
Related SCRUM ID: SCRUM-23
Purpose: Storage filesystem utilization telemetry collector using psutil.
Main Responsibilities:
    - Inspect real storage partitions and mount points.
    - Filter pseudo, read-only container, and virtual filesystems (e.g. squashfs, tmpfs).
    - Collect disk utilization percentage per real mount point.
    - Handle permission errors and unready drives gracefully without failing the cycle.
    - Return strongly typed MetricSample objects per partition.
Related Modules or Dependencies:
    - psutil, logging, typing, models.SCRUM-23_Collected_Sample
Related SCRUM Tickets:
    - SCRUM-25 (Validation Engine): Validates DISK_PERCENT range [0.0, 100.0] and instance uniqueness.
    - SCRUM-24 (SQL Server Persistence): Maps samples to dbo.Measurement records with InstanceName.
    - SCRUM-26 (Test Fixtures): Provides test harnesses for multi-disk systems.
"""

import logging
from typing import List, Optional
import psutil

from models.SCRUM_23_Collected_Sample import MetricSample

logger = logging.getLogger(__name__)

DEFAULT_EXCLUDED_FS = {
    "squashfs", "tmpfs", "devtmpfs", "overlay", "nullfs",
    "tracefs", "iso9660", "cgroup", "sysfs", "proc"
}


class DiskCollector:
    """Collector for filesystem utilization metrics per real mount point."""

    def __init__(self, excluded_filesystems: Optional[List[str]] = None):
        """
        Initialize disk collector with optional filesystem blacklist.
        """
        if excluded_filesystems is not None:
            self.excluded_fs = set(fs.strip().lower() for fs in excluded_filesystems)
        else:
            self.excluded_fs = set(DEFAULT_EXCLUDED_FS)

    def collect(self) -> List[MetricSample]:
        """
        Collect disk utilization percentage across all non-excluded mount points.
        :return: List of MetricSample objects with metric_code='DISK_PERCENT' and instance_name=mountpoint.
        """
        samples: List[MetricSample] = []
        try:
            partitions = psutil.disk_partitions(all=False)
        except Exception as e:
            logger.error("Failed to inspect disk partitions: %s", e, exc_info=True)
            return [
                MetricSample(
                    metric_code="DISK_PERCENT",
                    instance_name="",
                    raw_value=None,
                    collection_status="ERROR",
                    error_detail=f"Disk partition discovery failed: {str(e)}",
                )
            ]

        seen_mounts = set()
        for part in partitions:
            fstype = part.fstype.lower() if part.fstype else ""
            if fstype in self.excluded_fs:
                logger.debug("Skipping excluded filesystem '%s' at %s", fstype, part.mountpoint)
                continue

            mountpoint = part.mountpoint
            if mountpoint in seen_mounts:
                continue
            seen_mounts.add(mountpoint)

            try:
                usage = psutil.disk_usage(mountpoint)
                samples.append(
                    MetricSample(
                        metric_code="DISK_PERCENT",
                        instance_name=mountpoint,
                        raw_value=float(usage.percent),
                        collection_status="COLLECTED",
                        error_detail=None,
                    )
                )
            except (PermissionError, FileNotFoundError) as pe:
                logger.warning("Mountpoint '%s' inaccessible (%s); recording MISSING.", mountpoint, pe)
                samples.append(
                    MetricSample(
                        metric_code="DISK_PERCENT",
                        instance_name=mountpoint,
                        raw_value=None,
                        collection_status="MISSING",
                        error_detail=f"Mountpoint inaccessible: {str(pe)}",
                    )
                )
            except Exception as ex:
                logger.error("Error reading disk usage for '%s': %s", mountpoint, ex, exc_info=True)
                samples.append(
                    MetricSample(
                        metric_code="DISK_PERCENT",
                        instance_name=mountpoint,
                        raw_value=None,
                        collection_status="ERROR",
                        error_detail=f"Disk usage check failed: {str(ex)}",
                    )
                )

        if not samples:
            logger.warning("No qualifying disk partitions found.")
            samples.append(
                MetricSample(
                    metric_code="DISK_PERCENT",
                    instance_name="",
                    raw_value=None,
                    collection_status="MISSING",
                    error_detail="No accessible real disk partitions discovered.",
                )
            )

        return samples
