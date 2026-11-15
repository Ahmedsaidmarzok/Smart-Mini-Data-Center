"""
Project Name: SmartMiniDataCenter
File Name: SCRUM-23_Agent_Config.py
Related SCRUM ID: SCRUM-23
Purpose: Configuration management and environment validation for the monitoring agent.
Main Responsibilities:
    - Load configuration parameters from OS environment variables.
    - Provide secure, strongly-typed configuration objects.
    - Validate critical bounds (collection interval = 5s, host types, power model parameters).
    - Prevent credential logging in string representations.
Related Modules or Dependencies:
    - os, dataclasses, typing, socket
Related SCRUM Tickets:
    - SCRUM-25 (Validation Engine): Enforces interval and host-type constraints.
    - SCRUM-24 (SQL Server Persistence): Consumes validated connection string and queue path.
    - SCRUM-26 (Test Fixtures): Provides isolated mock configuration overrides.
"""

import os
import re
from dataclasses import dataclass, field
from typing import List, Optional


class ConfigurationError(ValueError):
    """Raised when required configuration is missing, malformed, or invalid."""
    pass


@dataclass(frozen=True)
class AgentConfig:
    """Immutable agent configuration object."""
    host_name: str
    host_type: str = "Physical"
    collection_interval: int = 5
    agent_version: str = "1.0.0"
    sql_connection_string: Optional[str] = None
    power_idle_watts: Optional[float] = None
    power_max_watts: Optional[float] = None
    power_model_version: str = "1.0"
    disk_exclude_fs: List[str] = field(
        default_factory=lambda: [
            "squashfs", "tmpfs", "devtmpfs", "overlay", "nullfs",
            "tracefs", "iso9660", "cgroup", "sysfs", "proc"
        ]
    )
    net_exclude_ifaces: List[str] = field(
        default_factory=lambda: [
            "lo", "loopback", "docker0", "veth"
        ]
    )
    rapl_base_path: str = "/sys/class/powercap/intel-rapl/intel-rapl:0"
    enable_rapl: bool = True
    enable_nvml: bool = True
    enable_estimation: bool = True
    failed_queue_path: str = "failed_batches.jsonl"

    def __post_init__(self):
        # 1. HostName validation
        if not self.host_name or not self.host_name.strip():
            raise ConfigurationError("SMDC_HOST_NAME must not be empty.")
        if len(self.host_name) > 128:
            raise ConfigurationError("SMDC_HOST_NAME cannot exceed 128 characters.")

        # 2. HostType validation (Strictly 'Physical' or 'VM')
        if self.host_type not in ("Physical", "VM"):
            raise ConfigurationError(
                f"SMDC_HOST_TYPE must be 'Physical' or 'VM', got '{self.host_type}'."
            )

        # 3. Collection interval validation (Database constraint requires exactly 5)
        if self.collection_interval != 5:
            raise ConfigurationError(
                f"SMDC_COLLECTION_INTERVAL must be exactly 5 (enforced by DB CHECK constraint), "
                f"got {self.collection_interval}."
            )

        # 4. Power estimation model parameter validation
        if self.power_idle_watts is not None or self.power_max_watts is not None:
            if self.power_idle_watts is None or self.power_max_watts is None:
                raise ConfigurationError(
                    "Both SMDC_POWER_IDLE_WATTS and SMDC_POWER_MAX_WATTS must be set if either is specified."
                )
            if self.power_idle_watts <= 0:
                raise ConfigurationError(
                    f"SMDC_POWER_IDLE_WATTS must be > 0, got {self.power_idle_watts}."
                )
            if self.power_max_watts <= self.power_idle_watts:
                raise ConfigurationError(
                    f"SMDC_POWER_MAX_WATTS ({self.power_max_watts}) must be strictly greater than "
                    f"SMDC_POWER_IDLE_WATTS ({self.power_idle_watts})."
                )

    def is_power_estimation_configured(self) -> bool:
        """Returns True if power estimation model parameters are fully and validly configured."""
        return (
            self.enable_estimation and
            self.power_idle_watts is not None and
            self.power_max_watts is not None and
            self.power_idle_watts > 0 and
            self.power_max_watts > self.power_idle_watts
        )

    def __repr__(self) -> str:
        """Mask credentials from representation."""
        conn_str = "***MASKED***" if self.sql_connection_string else None
        return (
            f"AgentConfig(host_name='{self.host_name}', host_type='{self.host_type}', "
            f"interval={self.collection_interval}, agent_version='{self.agent_version}', "
            f"connection_string={conn_str})"
        )


def load_config_from_env(env_dict: Optional[dict] = None) -> AgentConfig:
    """
    Factory function to load and validate AgentConfig from environment variables or custom dict.
    """
    source = env_dict if env_dict is not None else os.environ

    host_name = source.get("SMDC_HOST_NAME", "").strip()
    if not host_name:
        # Fallback to system hostname if not explicitly set
        import socket
        host_name = socket.gethostname()

    host_type = source.get("SMDC_HOST_TYPE", "Physical").strip()
    interval_raw = source.get("SMDC_COLLECTION_INTERVAL", "5")
    try:
        collection_interval = int(interval_raw)
    except ValueError:
        raise ConfigurationError(f"Invalid SMDC_COLLECTION_INTERVAL: '{interval_raw}'")

    agent_version = source.get("SMDC_AGENT_VERSION", "1.0.0").strip()
    sql_conn = source.get("SMDC_SQL_CONNECTION_STRING")

    # Power estimation parameters
    idle_raw = source.get("SMDC_POWER_IDLE_WATTS")
    max_raw = source.get("SMDC_POWER_MAX_WATTS")
    idle_watts = float(idle_raw) if idle_raw is not None and idle_raw.strip() != "" else None
    max_watts = float(max_raw) if max_raw is not None and max_raw.strip() != "" else None
    model_version = source.get("SMDC_POWER_MODEL_VERSION", "1.0").strip()

    # Exclusions
    disk_exclude_raw = source.get("SMDC_DISK_EXCLUDE_FS")
    if disk_exclude_raw:
        disk_exclude = [fs.strip().lower() for fs in disk_exclude_raw.split(",") if fs.strip()]
    else:
        disk_exclude = [
            "squashfs", "tmpfs", "devtmpfs", "overlay", "nullfs",
            "tracefs", "iso9660", "cgroup", "sysfs", "proc"
        ]

    net_exclude_raw = source.get("SMDC_NET_EXCLUDE_IFACES")
    if net_exclude_raw:
        net_exclude = [nic.strip().lower() for nic in net_exclude_raw.split(",") if nic.strip()]
    else:
        net_exclude = ["lo", "loopback", "docker0", "veth"]

    rapl_base_path = source.get("SMDC_RAPL_PATH", "/sys/class/powercap/intel-rapl/intel-rapl:0").strip()
    enable_rapl = source.get("SMDC_ENABLE_RAPL", "true").lower() in ("true", "1", "yes")
    enable_nvml = source.get("SMDC_ENABLE_NVML", "true").lower() in ("true", "1", "yes")
    enable_estimation = source.get("SMDC_ENABLE_ESTIMATION", "true").lower() in ("true", "1", "yes")
    failed_queue_path = source.get("SMDC_FAILED_QUEUE_PATH", "failed_batches.jsonl").strip()

    return AgentConfig(
        host_name=host_name,
        host_type=host_type,
        collection_interval=collection_interval,
        agent_version=agent_version,
        sql_connection_string=sql_conn,
        power_idle_watts=idle_watts,
        power_max_watts=max_watts,
        power_model_version=model_version,
        disk_exclude_fs=disk_exclude,
        net_exclude_ifaces=net_exclude,
        rapl_base_path=rapl_base_path,
        enable_rapl=enable_rapl,
        enable_nvml=enable_nvml,
        enable_estimation=enable_estimation,
        failed_queue_path=failed_queue_path,
    )
