"""
Project Name: SmartMiniDataCenter
File Name: agent_config.py
Purpose: Immutable Monitoring Agent configuration model, python-dotenv environment
         loader, Proxmox VM target parser, and deployment readiness validation.
"""

from dataclasses import dataclass, field
import os
from typing import Dict, List, Optional, Tuple, Union

from config.redaction import mask_secret_value

_PLACEHOLDER_PREFIX = "CHANGE_ME"


class ConfigurationError(ValueError):
    """Raised when agent configuration parameters are missing, malformed, or out of bounds."""


@dataclass(frozen=True)
class AgentConfig:
    """Immutable agent configuration object."""

    host_name: str
    host_type: str = "Physical"
    collection_interval: int = 5
    agent_version: str = "1.0.0"
    sql_connection_string: Optional[str] = field(default=None, repr=False)
    power_idle_watts: Optional[float] = None
    power_max_watts: Optional[float] = None
    power_model_version: str = "1.0"
    disk_exclude_fs: List[str] = field(
        default_factory=lambda: [
            "squashfs", "tmpfs", "devtmpfs", "overlay", "nullfs",
            "tracefs", "iso9660", "cgroup", "sysfs", "proc",
        ]
    )
    net_exclude_ifaces: List[str] = field(
        default_factory=lambda: ["lo", "loopback", "docker0", "veth"]
    )
    rapl_base_path: str = "/sys/class/powercap/intel-rapl/intel-rapl:0"
    enable_rapl: bool = False
    enable_nvml: bool = False
    enable_estimation: bool = True
    failed_queue_path: str = "failed_batches.jsonl"
    sql_server_host: Optional[str] = None
    sql_server_port: int = 1433
    sql_server_database: str = "SmartMiniDataCenter"
    sql_server_auth_mode: str = "SQL_AUTH"
    sql_server_username: Optional[str] = None
    sql_server_password: Optional[str] = field(default=None, repr=False)
    sql_server_driver: str = "ODBC Driver 18 for SQL Server"
    sql_server_encrypt: str = "yes"
    sql_server_trust_server_certificate: str = "yes"
    proxmox_enabled: bool = False
    proxmox_host: Optional[str] = None
    proxmox_port: int = 8006
    proxmox_node: str = "pve"
    proxmox_token_id: Optional[str] = None
    proxmox_token_secret: Optional[str] = field(default=None, repr=False)
    proxmox_verify_ssl: Union[bool, str] = False
    proxmox_timeout_seconds: float = 2.0
    proxmox_physical_host_name: str = "pve"
    proxmox_vm_targets: Tuple[Tuple[int, str], ...] = (
        (100, "Monitor-server"),
        (101, "app-server"),
        (102, "db-server"),
    )
    proxmox_enable_guest_agent_fs: bool = True
    proxmox_include_storage_pools: bool = True
    app_server_host_name: Optional[str] = None

    def __post_init__(self) -> None:
        if not self.host_name or not self.host_name.strip():
            raise ConfigurationError("SMDC_HOST_NAME must not be empty.")
        if len(self.host_name) > 128:
            raise ConfigurationError("SMDC_HOST_NAME cannot exceed 128 characters.")

        if self.host_type not in ("Physical", "VM"):
            raise ConfigurationError(
                f"SMDC_HOST_TYPE must be 'Physical' or 'VM', got '{self.host_type}'."
            )

        if self.collection_interval != 5:
            raise ConfigurationError(
                f"SMDC_COLLECTION_INTERVAL must be exactly 5 (enforced by DB CHECK constraint), "
                f"got {self.collection_interval}."
            )

        if len(self.agent_version) > 40:
            raise ConfigurationError(
                f"SMDC_AGENT_VERSION cannot exceed 40 characters (VARCHAR(40)), got {len(self.agent_version)}."
            )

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
        """Return True if software linear CPU power estimation parameters are validly configured."""
        return (
            self.enable_estimation
            and self.power_idle_watts is not None
            and self.power_max_watts is not None
            and self.power_idle_watts > 0
            and self.power_max_watts > self.power_idle_watts
        )

    def __repr__(self) -> str:
        conn_str = "***MASKED***" if (self.sql_connection_string or self.sql_server_host) else None
        return (
            f"AgentConfig(host_name='{self.host_name}', host_type='{self.host_type}', "
            f"interval={self.collection_interval}, agent_version='{self.agent_version}', "
            f"connection_string={conn_str})"
        )


def _parse_bool(raw: Optional[str], default: bool) -> bool:
    if raw is None or not str(raw).strip():
        return default
    val = str(raw).strip().lower()
    if val in ("true", "1", "yes", "on"):
        return True
    if val in ("false", "0", "no", "off"):
        return False
    raise ConfigurationError(f"Invalid boolean configuration value: {raw!r}")


def _parse_verify_ssl(raw: Optional[str], default: Union[bool, str] = False) -> Union[bool, str]:
    if raw is None or not str(raw).strip():
        return default
    cleaned = str(raw).strip()
    lower = cleaned.lower()
    if lower in ("true", "1", "yes"):
        return True
    if lower in ("false", "0", "no"):
        return False
    return cleaned


def parse_vm_targets(raw: Optional[str]) -> Tuple[Tuple[int, str], ...]:
    """Parse '100:Monitor-server,101:app-server,102:db-server' into immutable (vmid, host_name) pairs."""
    if raw is None:
        return ((100, "Monitor-server"), (101, "app-server"), (102, "db-server"))
    stripped = raw.strip()
    if not stripped:
        return ()
    targets: List[Tuple[int, str]] = []
    seen_vmids = set()
    seen_hosts = set()
    for item in stripped.split(","):
        entry = item.strip()
        if not entry:
            continue
        if ":" not in entry:
            raise ConfigurationError(
                f"Invalid PROXMOX_VM_TARGETS entry {entry!r}; expected '<vmid>:<host_name>'."
            )
        vmid_str, host_name = entry.split(":", 1)
        try:
            vmid = int(vmid_str.strip())
        except ValueError as exc:
            raise ConfigurationError(f"Invalid VM ID in PROXMOX_VM_TARGETS: {vmid_str!r}") from exc
        if vmid <= 0:
            raise ConfigurationError(f"VM ID in PROXMOX_VM_TARGETS must be > 0, got {vmid}")
        clean_host = host_name.strip()
        if not clean_host:
            raise ConfigurationError(f"Empty host name for VM {vmid} in PROXMOX_VM_TARGETS")
        if vmid in seen_vmids:
            raise ConfigurationError(f"Duplicate VM ID {vmid} in PROXMOX_VM_TARGETS")
        if clean_host in seen_hosts:
            raise ConfigurationError(f"Duplicate host name {clean_host!r} in PROXMOX_VM_TARGETS")
        seen_vmids.add(vmid)
        seen_hosts.add(clean_host)
        targets.append((vmid, clean_host))
    return tuple(targets)


def load_dotenv_file(env_path: str, override: bool = False) -> Dict[str, str]:
    """Load key=value pairs from a .env file using python-dotenv (with offline stdlib fallback)."""
    if not os.path.isfile(env_path):
        raise ConfigurationError(f".env file not found: {env_path}")

    try:
        from dotenv import dotenv_values, load_dotenv  # type: ignore[import-not-found]

        raw_values = dotenv_values(env_path, encoding="utf-8-sig")
        parsed_dotenv: Dict[str, str] = {
            str(k).lstrip("\ufeff").strip(): (str(v).strip() if v is not None else "")
            for k, v in raw_values.items()
            if k is not None and str(k).lstrip("\ufeff").strip()
        }
        if override:
            load_dotenv(dotenv_path=env_path, override=True, encoding="utf-8-sig")
        return parsed_dotenv
    except ImportError:
        pass

    parsed: Dict[str, str] = {}
    with open(env_path, "r", encoding="utf-8-sig") as fh:
        for line_num, raw_line in enumerate(fh, start=1):
            line = raw_line.strip()
            if not line or line.startswith("#"):
                continue
            if line.startswith("export "):
                line = line[len("export "):].strip()
            if "=" not in line:
                raise ConfigurationError(f"Malformed line {line_num} in {env_path}: expected KEY=VALUE")
            key, val = line.split("=", 1)
            key = key.strip()
            if not key:
                raise ConfigurationError(f"Empty key on line {line_num} in {env_path}")
            val = val.strip()
            if len(val) >= 2 and val[0] == val[-1] and val[0] in ('"', "'"):
                val = val[1:-1]
            else:
                hash_idx = val.find(" #")
                if hash_idx != -1:
                    val = val[:hash_idx].rstrip()
            parsed[key] = val
            if override:
                os.environ[key] = val
    return parsed


def _has_sql_connection_config(config: AgentConfig) -> bool:
    return bool(
        (config.sql_connection_string and config.sql_connection_string.strip())
        or (config.sql_server_host and config.sql_server_host.strip())
    )


def safe_config_summary(config: AgentConfig) -> Dict[str, object]:
    """Return a non-sensitive summary suitable for startup logs and --check-config output."""
    return {
        "host_name": config.host_name,
        "host_type": config.host_type,
        "collection_interval": config.collection_interval,
        "agent_version": config.agent_version,
        "sql_server_host": config.sql_server_host,
        "sql_server_port": config.sql_server_port,
        "sql_server_database": config.sql_server_database,
        "sql_server_auth_mode": config.sql_server_auth_mode,
        "sql_server_username": config.sql_server_username,
        "sql_server_password": mask_secret_value(config.sql_server_password),
        "sql_connection_configured": _has_sql_connection_config(config),
        "proxmox_enabled": config.proxmox_enabled,
        "proxmox_host": config.proxmox_host,
        "proxmox_port": config.proxmox_port,
        "proxmox_node": config.proxmox_node,
        "proxmox_token_id": config.proxmox_token_id,
        "proxmox_token_secret": mask_secret_value(config.proxmox_token_secret),
        "proxmox_physical_host_name": config.proxmox_physical_host_name,
        "proxmox_vm_targets": list(config.proxmox_vm_targets),
        "app_server_host_name": config.app_server_host_name or config.host_name,
        "enable_rapl": config.enable_rapl,
        "enable_nvml": config.enable_nvml,
        "enable_estimation": config.enable_estimation,
        "failed_queue_path": config.failed_queue_path,
    }


def validate_deployment_readiness(config: AgentConfig) -> List[str]:
    """Validate that runtime configuration is complete for live SQL/Proxmox execution."""
    errors: List[str] = []
    if not _has_sql_connection_config(config):
        errors.append("SQL Server connection is not configured (set SQL_SERVER_HOST or SMDC_SQL_CONNECTION_STRING).")
    else:
        if config.sql_server_host and config.sql_server_host.strip().upper().startswith(_PLACEHOLDER_PREFIX):
            errors.append("SQL_SERVER_HOST still contains a template CHANGE_ME placeholder.")
        if not config.sql_connection_string and config.sql_server_auth_mode.upper() in ("SQL_AUTH", "SQL", "SQLSERVER"):
            if not config.sql_server_username or not config.sql_server_username.strip():
                errors.append("SQL_SERVER_USERNAME is required when SQL_SERVER_AUTH_MODE=SQL_AUTH.")
            if not config.sql_server_password:
                errors.append("SQL_SERVER_PASSWORD is required when SQL_SERVER_AUTH_MODE=SQL_AUTH.")

    if config.sql_server_username and config.sql_server_username.strip().upper().startswith(_PLACEHOLDER_PREFIX):
        errors.append("SQL_SERVER_USERNAME still contains a template CHANGE_ME placeholder.")
    if config.sql_server_password and config.sql_server_password.strip().upper().startswith(_PLACEHOLDER_PREFIX):
        errors.append("SQL_SERVER_PASSWORD still contains a template CHANGE_ME placeholder.")

    if config.proxmox_enabled:
        if not config.proxmox_host or not config.proxmox_host.strip():
            errors.append("PROXMOX_HOST is required when Proxmox monitoring is enabled.")
        elif config.proxmox_host.strip().upper().startswith(_PLACEHOLDER_PREFIX):
            errors.append("PROXMOX_HOST still contains a template CHANGE_ME placeholder.")
        if not config.proxmox_token_id or not config.proxmox_token_id.strip():
            errors.append("PROXMOX_TOKEN_ID is required when Proxmox monitoring is enabled.")
        elif config.proxmox_token_id.strip().upper().startswith(_PLACEHOLDER_PREFIX):
            errors.append("PROXMOX_TOKEN_ID still contains a template CHANGE_ME placeholder.")
        if not config.proxmox_token_secret or not config.proxmox_token_secret.strip():
            errors.append("PROXMOX_TOKEN_SECRET is required when Proxmox monitoring is enabled.")
        elif config.proxmox_token_secret.strip().upper().startswith(_PLACEHOLDER_PREFIX):
            errors.append("PROXMOX_TOKEN_SECRET still contains a template CHANGE_ME placeholder.")

    return errors


def _get_first(source: dict, *keys: str) -> Optional[str]:
    for key in keys:
        if key in source and source[key] is not None:
            val = str(source[key]).strip()
            if val:
                return val
    return None


def load_config_from_env(
    env_dict: Optional[dict] = None,
    env_file: Optional[str] = None,
) -> AgentConfig:
    """Load and validate AgentConfig from an explicit mapping, .env file, or os.environ."""
    if env_dict is not None:
        source = dict(env_dict)
    else:
        source = {}
        target_env_file = env_file or os.environ.get("SMDC_ENV_FILE")
        if target_env_file:
            source.update(load_dotenv_file(target_env_file, override=False))
        source.update(os.environ)

    app_host = _get_first(source, "AGENT_HOST_NAME", "APP_SERVER_HOST_NAME")
    host_name = app_host or _get_first(source, "SMDC_HOST_NAME") or ""
    if not host_name:
        import socket
        host_name = socket.gethostname()

    host_type = _get_first(source, "SMDC_HOST_TYPE") or "Physical"
    interval_raw = _get_first(source, "COLLECTION_INTERVAL_SECONDS", "SMDC_COLLECTION_INTERVAL") or "5"
    try:
        collection_interval = int(interval_raw)
    except ValueError as exc:
        raise ConfigurationError(f"Invalid collection interval: '{interval_raw}'") from exc

    agent_version = _get_first(source, "SMDC_AGENT_VERSION") or "1.0.0"

    idle_raw = _get_first(source, "POWER_IDLE_WATTS", "SMDC_POWER_IDLE_WATTS")
    max_raw = _get_first(source, "POWER_MAX_WATTS", "SMDC_POWER_MAX_WATTS")
    try:
        idle_watts = float(idle_raw) if idle_raw is not None else None
        max_watts = float(max_raw) if max_raw is not None else None
    except ValueError as exc:
        raise ConfigurationError(f"Invalid power watt threshold: idle={idle_raw!r}, max={max_raw!r}") from exc
    model_version = _get_first(source, "POWER_MODEL_VERSION", "SMDC_POWER_MODEL_VERSION") or "1.0"

    disk_exclude_raw = source.get("SMDC_DISK_EXCLUDE_FS")
    if disk_exclude_raw:
        disk_exclude = [fs.strip().lower() for fs in str(disk_exclude_raw).split(",") if fs.strip()]
    else:
        disk_exclude = [
            "squashfs", "tmpfs", "devtmpfs", "overlay", "nullfs",
            "tracefs", "iso9660", "cgroup", "sysfs", "proc",
        ]

    net_exclude_raw = source.get("SMDC_NET_EXCLUDE_IFACES")
    if net_exclude_raw:
        net_exclude = [nic.strip().lower() for nic in str(net_exclude_raw).split(",") if nic.strip()]
    else:
        net_exclude = ["lo", "loopback", "docker0", "veth"]

    rapl_base_path = _get_first(source, "SMDC_RAPL_PATH") or "/sys/class/powercap/intel-rapl/intel-rapl:0"
    enable_rapl = _parse_bool(source.get("SMDC_ENABLE_RAPL"), False)
    enable_nvml = _parse_bool(source.get("SMDC_ENABLE_NVML"), False)
    enable_estimation = _parse_bool(source.get("SMDC_ENABLE_ESTIMATION"), True)
    failed_queue_path = _get_first(source, "SMDC_FAILED_QUEUE_PATH") or "failed_batches.jsonl"

    sql_host = _get_first(source, "SQL_SERVER_HOST", "SMDC_SQL_HOST")
    sql_port_raw = _get_first(source, "SQL_SERVER_PORT", "SMDC_SQL_PORT") or "1433"
    try:
        sql_port = int(sql_port_raw)
    except ValueError as exc:
        raise ConfigurationError(f"Invalid SQL_SERVER_PORT: {sql_port_raw!r}") from exc
    if not (1 <= sql_port <= 65535):
        raise ConfigurationError(f"SQL_SERVER_PORT must be between 1 and 65535, got {sql_port}")

    sql_database = _get_first(source, "SQL_SERVER_DATABASE", "SMDC_SQL_DATABASE") or "SmartMiniDataCenter"
    sql_auth_mode = (_get_first(source, "SQL_SERVER_AUTH_MODE") or "SQL_AUTH").upper()
    sql_username = _get_first(source, "SQL_SERVER_USERNAME")
    sql_password = source.get("SQL_SERVER_PASSWORD")
    if sql_password is not None and not str(sql_password):
        sql_password = None
    sql_driver = _get_first(source, "SQL_SERVER_DRIVER") or "ODBC Driver 18 for SQL Server"
    sql_encrypt = _get_first(source, "SQL_SERVER_ENCRYPT") or "yes"
    sql_trust_cert = _get_first(source, "SQL_SERVER_TRUST_SERVER_CERTIFICATE") or "yes"
    explicit_sql_conn = _get_first(source, "SMDC_SQL_CONNECTION_STRING")

    if not explicit_sql_conn and sql_host:
        if sql_auth_mode in ("SQL_AUTH", "SQL", "SQLSERVER"):
            if not sql_username:
                raise ConfigurationError("SQL_SERVER_USERNAME is required when SQL_SERVER_AUTH_MODE=SQL_AUTH.")
            if not sql_password:
                raise ConfigurationError("SQL_SERVER_PASSWORD is required when SQL_SERVER_AUTH_MODE=SQL_AUTH.")
        elif sql_auth_mode not in ("WINDOWS_AUTH", "WINDOWS", "TRUSTED"):
            raise ConfigurationError(
                f"Unsupported SQL_SERVER_AUTH_MODE {sql_auth_mode!r}; expected 'SQL_AUTH' or 'WINDOWS_AUTH'."
            )

    proxmox_host = _get_first(source, "PROXMOX_HOST")
    proxmox_enabled = _parse_bool(source.get("SMDC_ENABLE_PROXMOX"), proxmox_host is not None)
    proxmox_port_raw = _get_first(source, "PROXMOX_PORT") or "8006"
    try:
        proxmox_port = int(proxmox_port_raw)
    except ValueError as exc:
        raise ConfigurationError(f"Invalid PROXMOX_PORT: {proxmox_port_raw!r}") from exc
    if not (1 <= proxmox_port <= 65535):
        raise ConfigurationError(f"PROXMOX_PORT must be between 1 and 65535, got {proxmox_port}")

    proxmox_node = _get_first(source, "PROXMOX_NODE") or "pve"
    proxmox_token_id = _get_first(source, "PROXMOX_TOKEN_ID")
    proxmox_token_secret = source.get("PROXMOX_TOKEN_SECRET")
    if proxmox_token_secret is not None and not str(proxmox_token_secret):
        proxmox_token_secret = None
    proxmox_verify_ssl = _parse_verify_ssl(source.get("PROXMOX_VERIFY_SSL"), False)

    proxmox_timeout_raw = _get_first(source, "PROXMOX_TIMEOUT_SECONDS") or "2.0"
    try:
        proxmox_timeout = float(proxmox_timeout_raw)
    except ValueError as exc:
        raise ConfigurationError(f"Invalid PROXMOX_TIMEOUT_SECONDS: {proxmox_timeout_raw!r}") from exc
    if proxmox_timeout <= 0:
        raise ConfigurationError(f"PROXMOX_TIMEOUT_SECONDS must be > 0, got {proxmox_timeout}")

    proxmox_physical_host_name = _get_first(source, "PROXMOX_PHYSICAL_HOST_NAME") or "pve"
    proxmox_vm_targets = parse_vm_targets(source.get("PROXMOX_VM_TARGETS"))
    proxmox_enable_guest_agent = _parse_bool(
        source.get("SMDC_ENABLE_QEMU_AGENT") or source.get("PROXMOX_ENABLE_GUEST_AGENT"),
        True,
    )
    proxmox_include_storage_pools = _parse_bool(source.get("PROXMOX_INCLUDE_STORAGE_POOLS"), True)

    return AgentConfig(
        host_name=host_name,
        host_type=host_type,
        collection_interval=collection_interval,
        agent_version=agent_version,
        sql_connection_string=explicit_sql_conn,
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
        sql_server_host=sql_host,
        sql_server_port=sql_port,
        sql_server_database=sql_database,
        sql_server_auth_mode=sql_auth_mode,
        sql_server_username=sql_username,
        sql_server_password=sql_password,
        sql_server_driver=sql_driver,
        sql_server_encrypt=sql_encrypt,
        sql_server_trust_server_certificate=sql_trust_cert,
        proxmox_enabled=proxmox_enabled,
        proxmox_host=proxmox_host,
        proxmox_port=proxmox_port,
        proxmox_node=proxmox_node,
        proxmox_token_id=proxmox_token_id,
        proxmox_token_secret=proxmox_token_secret,
        proxmox_verify_ssl=proxmox_verify_ssl,
        proxmox_timeout_seconds=proxmox_timeout,
        proxmox_physical_host_name=proxmox_physical_host_name,
        proxmox_vm_targets=proxmox_vm_targets,
        proxmox_enable_guest_agent_fs=proxmox_enable_guest_agent,
        proxmox_include_storage_pools=proxmox_include_storage_pools,
        app_server_host_name=app_host,
    )
