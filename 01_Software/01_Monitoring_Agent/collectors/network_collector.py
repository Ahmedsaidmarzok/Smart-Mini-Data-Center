"""
Project Name: SmartMiniDataCenter
File Name: network_collector.py
Related SCRUM ID: SCRUM-23
Purpose: Network interface cumulative traffic telemetry collector using psutil.
Main Responsibilities:
    - Inspect cumulative bytes sent and received per network interface.
    - Exclude loopback and configured virtual bridge interfaces.
    - Emit NET_SENT_BYTES and NET_RECV_BYTES metric samples.
    - Preserve exact 0 byte values (zero is a valid measurement).
    - Handle psutil inspection errors gracefully.
Related Modules or Dependencies:
    - psutil, logging, typing, models.collected_sample
Related SCRUM Tickets:
    - SCRUM-25 (Validation Engine): Validates COUNTER monotonicity and non-negativity (>= 0).
    - SCRUM-24 (SQL Server Persistence): Maps samples to dbo.Measurement with NIC InstanceName.
    - SCRUM-26 (Test Fixtures): Provides test harnesses for network counters.
"""

import logging
from typing import List, Optional
import psutil

from models.collected_sample import MetricSample

logger = logging.getLogger(__name__)

DEFAULT_EXCLUDED_IFACES = {"lo", "loopback", "docker0", "veth"}


class NetworkInterfaceCollector:
    """Collector for cumulative network traffic counters per physical/active network interface."""

    def __init__(self, excluded_interfaces: Optional[List[str]] = None):
        """
        Initialize network interface collector with optional interface blacklist.
        """
        if excluded_interfaces is not None:
            self.excluded_ifaces = set(nic.strip().lower() for nic in excluded_interfaces)
        else:
            self.excluded_ifaces = set(DEFAULT_EXCLUDED_IFACES)

    def _is_excluded(self, iface_name: str) -> bool:
        """
        Check whether an interface name matches the exclusion blacklist.
        Avoids accidental substring hits (e.g. 'lo' matching Windows 'Local Area Connection').
        """
        name_lower = iface_name.strip().lower()
        for excluded in self.excluded_ifaces:
            if not excluded:
                continue
            if len(excluded) <= 3:
                # Short names like 'lo': match exact, alias ('lo:0'), or loopback digit ('lo0')
                if name_lower == excluded or name_lower.startswith(f"{excluded}:") or (
                    name_lower.startswith(excluded) and name_lower[len(excluded):].isdigit()
                ):
                    return True
            else:
                # Virtual prefixes/names like 'loopback', 'docker0', 'veth'
                if (
                    name_lower == excluded
                    or name_lower.startswith(excluded)
                    or f" {excluded}" in name_lower
                    or f"-{excluded}" in name_lower
                    or f"_{excluded}" in name_lower
                ):
                    return True
        return False

    def collect(self) -> List[MetricSample]:
        """
        Collect cumulative sent and received byte counters per qualifying network interface.
        :return: List of MetricSample objects for NET_SENT_BYTES and NET_RECV_BYTES.
        """
        samples: List[MetricSample] = []
        try:
            net_io = psutil.net_io_counters(pernic=True)
        except Exception as e:
            logger.error("Failed to collect network IO counters: %s", e, exc_info=True)
            return [
                MetricSample(
                    metric_code="NET_SENT_BYTES",
                    instance_name="",
                    raw_value=None,
                    collection_status="ERROR",
                    error_detail=f"Network counter collection failed: {str(e)}",
                ),
                MetricSample(
                    metric_code="NET_RECV_BYTES",
                    instance_name="",
                    raw_value=None,
                    collection_status="ERROR",
                    error_detail=f"Network counter collection failed: {str(e)}",
                ),
            ]

        for iface_name, counters in net_io.items():
            if self._is_excluded(iface_name):
                logger.debug("Skipping excluded network interface: %s", iface_name)
                continue

            # Sent Bytes
            samples.append(
                MetricSample(
                    metric_code="NET_SENT_BYTES",
                    instance_name=iface_name,
                    raw_value=float(counters.bytes_sent),
                    collection_status="COLLECTED",
                    error_detail=None,
                )
            )

            # Received Bytes
            samples.append(
                MetricSample(
                    metric_code="NET_RECV_BYTES",
                    instance_name=iface_name,
                    raw_value=float(counters.bytes_recv),
                    collection_status="COLLECTED",
                    error_detail=None,
                )
            )

        if not samples:
            logger.warning("No qualifying network interfaces found.")
            samples.extend([
                MetricSample(
                    metric_code="NET_SENT_BYTES",
                    instance_name="",
                    raw_value=None,
                    collection_status="MISSING",
                    error_detail="No non-excluded network interfaces detected.",
                ),
                MetricSample(
                    metric_code="NET_RECV_BYTES",
                    instance_name="",
                    raw_value=None,
                    collection_status="MISSING",
                    error_detail="No non-excluded network interfaces detected.",
                ),
            ])

        return samples
