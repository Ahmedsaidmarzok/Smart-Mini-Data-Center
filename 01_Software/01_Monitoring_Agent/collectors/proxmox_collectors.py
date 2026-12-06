"""
Project Name: SmartMiniDataCenter
File Name: proxmox_collectors.py
Related SCRUM ID: SCRUM-23
Purpose: Telemetry collectors gathering Physical Node and QEMU VM metrics via Proxmox VE REST API.
Main Responsibilities:
    - Collect CPU, RAM, and root/storage disk usage for the physical Proxmox node.
    - Calculate software-estimated CPU power for the physical node without requiring hardware sensors.
    - Collect VM runtime status, CPU, RAM, cumulative netin/netout, and optional guest-agent disk usage.
    - Emit honest MISSING/ERROR records when VMs are stopped or Guest Agent metrics are unavailable.
    - Strictly enforce VM zero-power-reading rule per TR_PowerReading_PhysicalOnly.
Related Modules or Dependencies:
    - uuid, datetime, logging, typing, models, collectors.proxmox_client, collectors.power_estimator
Related SCRUM Tickets:
    - SCRUM-23 (Metric Collection): Remote Proxmox VE 9.2.2 physical host and VM monitoring.
    - SCRUM-25 (Validation Engine): Produces CollectedSample compatible with downstream validation.
"""

from datetime import datetime, timezone
import logging
import math
from typing import Any, List, Optional
import uuid

from collectors.power_estimator import CPUPowerEstimator
from collectors.power_telemetry_collector import HardwarePowerCollector
from collectors.proxmox_client import ProxmoxAPIClient
from models.collected_sample import (
    CollectedSample,
    MetricSample,
    PowerTelemetrySample,
    TemperatureSample,
)

logger = logging.getLogger(__name__)


def _is_real_number(val: Any) -> bool:
    """Return True if val is a finite int/float and strictly not a Python bool."""
    return isinstance(val, (int, float)) and not isinstance(val, bool) and math.isfinite(val)


def _proxmox_cpu_to_percent(raw_cpu: Any) -> Optional[float]:
    """Convert Proxmox CPU fraction (0.0..1.0) to percent, clamping small hypervisor overshoot."""
    if not _is_real_number(raw_cpu):
        return None
    frac = float(raw_cpu)
    if 1.0 < frac <= 1.10:
        return 100.0
    return frac * 100.0


def _safe_percent(used: Optional[float], total: Optional[float]) -> Optional[float]:
    """Compute bounded percentage (used / total) * 100 when total > 0."""
    if not _is_real_number(used) or not _is_real_number(total):
        return None
    u = float(used)
    t = float(total)
    if t <= 0:
        return None
    return (u / t) * 100.0


class ProxmoxNodeCollector:
    """Collector for the physical Proxmox VE host node via REST API + linear CPU power model."""

    def __init__(
        self,
        client: ProxmoxAPIClient,
        node_name: str,
        host_name: str = "pve",
        power_estimator: Optional[CPUPowerEstimator] = None,
        hw_power_collector: Optional[HardwarePowerCollector] = None,
        interval_seconds: int = 5,
        agent_version: str = "1.0.0",
        include_storage_pools: bool = True,
    ):
        self.client = client
        self.node_name = node_name
        self.host_name = host_name
        self.power_estimator = power_estimator
        self.hw_power_collector = hw_power_collector
        self.interval_seconds = interval_seconds
        self.agent_version = agent_version
        self.include_storage_pools = include_storage_pools

    def collect(self, collected_at: Optional[datetime] = None) -> CollectedSample:
        """Poll physical Proxmox node metrics and return a Physical CollectedSample."""
        run_id = str(uuid.uuid4())
        ts = collected_at or datetime.now(timezone.utc)

        metrics: List[MetricSample] = []
        temperatures: List[TemperatureSample] = []
        power_readings: List[PowerTelemetrySample] = []
        errors: List[str] = []

        cpu_pct: Optional[float] = None

        try:
            status = self.client.get_node_status(self.node_name)

            # 1. CPU Usage (Proxmox reports fraction 0.0..1.0; small >1.0 burst clamped to 100.0%)
            cpu_pct = _proxmox_cpu_to_percent(status.get("cpu"))
            if cpu_pct is not None:
                metrics.append(MetricSample("CPU_PERCENT", "", cpu_pct, "COLLECTED"))
            else:
                metrics.append(
                    MetricSample(
                        "CPU_PERCENT", "", None, "MISSING",
                        f"Proxmox /nodes/{self.node_name}/status did not include numeric 'cpu'.",
                    )
                )

            # 2. RAM Usage
            mem = status.get("memory") or {}
            ram_pct = _safe_percent(mem.get("used"), mem.get("total"))
            if ram_pct is not None:
                metrics.append(MetricSample("RAM_PERCENT", "", ram_pct, "COLLECTED"))
            else:
                metrics.append(
                    MetricSample(
                        "RAM_PERCENT", "", None, "MISSING",
                        f"Proxmox /nodes/{self.node_name}/status missing valid memory total/used.",
                    )
                )

            # 3. Root Filesystem Disk Usage
            rootfs = status.get("rootfs") or {}
            root_pct = _safe_percent(rootfs.get("used"), rootfs.get("total"))

            if root_pct is not None:
                metrics.append(MetricSample("DISK_PERCENT", "/", root_pct, "COLLECTED"))
            else:
                metrics.append(
                    MetricSample(
                        "DISK_PERCENT", "/", None, "MISSING",
                        f"Proxmox /nodes/{self.node_name}/status missing valid rootfs usage.",
                    )
                )

            # 4. Additional Active Proxmox Storage Pools
            if self.include_storage_pools:
                try:
                    pools = self.client.get_node_storage(self.node_name)
                    seen_instances = {"/"}
                    for pool in pools:
                        if not isinstance(pool, dict):
                            continue
                        if pool.get("active") != 1:
                            continue
                        st_name = str(pool.get("storage", "")).strip()
                        if not st_name:
                            continue
                        pct = _safe_percent(pool.get("used"), pool.get("total"))
                        inst = f"storage:{st_name}"
                        if pct is not None and inst not in seen_instances:
                            seen_instances.add(inst)
                            metrics.append(MetricSample("DISK_PERCENT", inst, pct, "COLLECTED"))
                except Exception as st_ex:
                    logger.warning("Failed to query Proxmox node storage pools for '%s': %s", self.node_name, st_ex)

            # Proxmox REST API /status does not expose cumulative physical host hardware temperature sensors
            temperatures.append(
                TemperatureSample(
                    sensor_name="PROXMOX_NODE_TEMP",
                    component_type="CPU",
                    raw_celsius=None,
                    collection_status="UNSUPPORTED",
                    error_detail="Proxmox VE REST API does not expose host hardware temperature sensors.",
                )
            )

        except Exception as e:
            msg = f"Proxmox node telemetry failure for '{self.node_name}': {e}"
            logger.error(msg)
            errors.append(msg)
            metrics.extend([
                MetricSample("CPU_PERCENT", "", None, "ERROR", msg),
                MetricSample("RAM_PERCENT", "", None, "ERROR", msg),
                MetricSample("DISK_PERCENT", "/", None, "ERROR", msg),
            ])
            temperatures.append(
                TemperatureSample("PROXMOX_NODE_TEMP", "CPU", None, "ERROR", msg)
            )

        # Software Power Estimation (primary requirement)
        if self.power_estimator is not None:
            try:
                power_readings.append(self.power_estimator.estimate(cpu_pct))
            except Exception as pe:
                pmsg = f"Physical host CPU power estimation failed: {pe}"
                logger.error(pmsg)
                errors.append(pmsg)

        # Optional hardware power sensors (only if explicitly enabled)
        if self.hw_power_collector is not None:
            try:
                power_readings.extend(self.hw_power_collector.collect())
            except Exception as hwe:
                hwmsg = f"Optional hardware power sensor collection failed: {hwe}"
                logger.warning(hwmsg)

        return CollectedSample(
            run_id=run_id,
            host_name=self.host_name,
            host_type="Physical",
            collected_at=ts,
            interval_seconds=self.interval_seconds,
            agent_version=self.agent_version,
            metrics=metrics,
            temperatures=temperatures,
            power_readings=power_readings,
            collector_errors=errors,
        )


class ProxmoxVMCollector:
    """Collector for a QEMU Virtual Machine (e.g. VM 100, 101, 102) via Proxmox VE API."""

    def __init__(
        self,
        client: ProxmoxAPIClient,
        node_name: str,
        vmid: int,
        host_name: str,
        interval_seconds: int = 5,
        agent_version: str = "1.0.0",
        enable_guest_agent_fs: bool = True,
    ):
        self.client = client
        self.node_name = node_name
        self.vmid = int(vmid)
        self.host_name = host_name
        self.interval_seconds = interval_seconds
        self.agent_version = agent_version
        self.enable_guest_agent_fs = enable_guest_agent_fs
        self.last_vm_status: Optional[str] = None

    def collect(self, collected_at: Optional[datetime] = None) -> CollectedSample:
        """Poll VM status via Proxmox API and return a VM CollectedSample (never includes power readings)."""
        run_id = str(uuid.uuid4())
        ts = collected_at or datetime.now(timezone.utc)

        metrics: List[MetricSample] = []
        temperatures: List[TemperatureSample] = []
        errors: List[str] = []

        try:
            vm = self.client.get_vm_status(self.node_name, self.vmid)
            vm_state = str(vm.get("status", "unknown")).lower()
            self.last_vm_status = vm_state

            if vm_state != "running":
                reason = f"VM {self.vmid} ({self.host_name}) Proxmox state is '{vm_state}'."
                logger.info(reason)
                metrics.extend([
                    MetricSample("CPU_PERCENT", "", None, "MISSING", reason),
                    MetricSample("RAM_PERCENT", "", None, "MISSING", reason),
                    MetricSample("DISK_PERCENT", "/", None, "MISSING", reason),
                    MetricSample("NET_SENT_BYTES", "proxmox_net", None, "MISSING", reason),
                    MetricSample("NET_RECV_BYTES", "proxmox_net", None, "MISSING", reason),
                ])
            else:
                # 1. CPU Utilization
                vm_cpu_pct = _proxmox_cpu_to_percent(vm.get("cpu"))
                if vm_cpu_pct is not None:
                    metrics.append(MetricSample("CPU_PERCENT", "", vm_cpu_pct, "COLLECTED"))
                else:
                    metrics.append(
                        MetricSample(
                            "CPU_PERCENT", "", None, "MISSING",
                            f"VM {self.vmid} status response missing numeric 'cpu'.",
                        )
                    )

                # 2. RAM Utilization
                ram_pct = _safe_percent(vm.get("mem"), vm.get("maxmem"))
                if ram_pct is not None:
                    metrics.append(MetricSample("RAM_PERCENT", "", ram_pct, "COLLECTED"))
                else:
                    metrics.append(
                        MetricSample(
                            "RAM_PERCENT", "", None, "MISSING",
                            f"VM {self.vmid} status response missing valid mem/maxmem.",
                        )
                    )

                # 3. Network Cumulative Byte Counters
                netout = vm.get("netout")
                netin = vm.get("netin")
                if _is_real_number(netout):
                    metrics.append(MetricSample("NET_SENT_BYTES", "proxmox_net", float(netout), "COLLECTED"))
                else:
                    metrics.append(MetricSample("NET_SENT_BYTES", "proxmox_net", None, "MISSING", "Missing VM 'netout'."))

                if _is_real_number(netin):
                    metrics.append(MetricSample("NET_RECV_BYTES", "proxmox_net", float(netin), "COLLECTED"))
                else:
                    metrics.append(MetricSample("NET_RECV_BYTES", "proxmox_net", None, "MISSING", "Missing VM 'netin'."))

                # 4. Guest Filesystem Disk Usage (only when QEMU Guest Agent provides real used-bytes/total-bytes)
                # NEVER report Proxmox 'disk: 0' as 0% disk usage.
                disk_collected = False
                if self.enable_guest_agent_fs:
                    fs_entries = self.client.get_vm_fsinfo(self.node_name, self.vmid)
                    if fs_entries:
                        seen_mounts = set()
                        for fs in fs_entries:
                            if not isinstance(fs, dict):
                                continue
                            mount = str(fs.get("mountpoint") or fs.get("name") or "").strip()
                            if not mount or mount in seen_mounts:
                                continue
                            fs_pct = _safe_percent(fs.get("used-bytes"), fs.get("total-bytes"))
                            if fs_pct is not None:
                                seen_mounts.add(mount)
                                metrics.append(MetricSample("DISK_PERCENT", mount, fs_pct, "COLLECTED"))
                                disk_collected = True

                if not disk_collected:
                    metrics.append(
                        MetricSample(
                            "DISK_PERCENT",
                            "/",
                            None,
                            "MISSING",
                            f"QEMU Guest Agent filesystem telemetry unavailable for VM {self.vmid}; guest disk usage unmeasured.",
                        )
                    )

            temperatures.append(
                TemperatureSample(
                    sensor_name="VM_VIRTUAL_TEMP",
                    component_type="CPU",
                    raw_celsius=None,
                    collection_status="UNSUPPORTED",
                    error_detail="Virtual machine guests do not expose hardware temperature sensors via Proxmox API.",
                )
            )

        except Exception as e:
            msg = f"Proxmox VM {self.vmid} telemetry failure: {e}"
            logger.error(msg)
            errors.append(msg)
            self.last_vm_status = "error"
            metrics.extend([
                MetricSample("CPU_PERCENT", "", None, "ERROR", msg),
                MetricSample("RAM_PERCENT", "", None, "ERROR", msg),
                MetricSample("DISK_PERCENT", "/", None, "ERROR", msg),
                MetricSample("NET_SENT_BYTES", "proxmox_net", None, "ERROR", msg),
                MetricSample("NET_RECV_BYTES", "proxmox_net", None, "ERROR", msg),
            ])
            temperatures.append(
                TemperatureSample("VM_VIRTUAL_TEMP", "CPU", None, "ERROR", msg)
            )

        return CollectedSample(
            run_id=run_id,
            host_name=self.host_name,
            host_type="VM",
            collected_at=ts,
            interval_seconds=self.interval_seconds,
            agent_version=self.agent_version,
            metrics=metrics,
            temperatures=temperatures,
            power_readings=[],  # Strictly empty for VM hosts
            collector_errors=errors,
        )
