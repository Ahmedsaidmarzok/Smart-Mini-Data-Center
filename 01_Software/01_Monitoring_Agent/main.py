"""
Project Name: SmartMiniDataCenter
File Name: main.py
Purpose: Composition Root and production CLI entrypoint for the Smart Mini Data Center
         Monitoring Agent running on offline Ubuntu Server 26.04.1 LTS (app-server).
Usage:
    python main.py --check-config
    python main.py --once
    python main.py --env-file /opt/smart-mini-datacenter/agent/.env
"""

import argparse
import json
import logging
from pathlib import Path
import sys
import threading
from typing import List, Optional, Sequence

_AGENT_ROOT = Path(__file__).resolve().parent
if str(_AGENT_ROOT) not in sys.path:
    sys.path.insert(0, str(_AGENT_ROOT))

from collectors import (
    CPUPowerEstimator,
    ProxmoxAPIClient,
    ProxmoxNodeCollector,
    ProxmoxVMCollector,
)
from config import (
    AgentConfig,
    ConfigurationError,
    load_config_from_env,
    safe_config_summary,
    validate_deployment_readiness,
)
from models.protocols import (
    ClosableProtocol,
    LocalCycleServiceProtocol,
    PersistenceWriterProtocol,
    TargetCollectorProtocol,
    VMTargetCollectorProtocol,
    ValidationEngineProtocol,
)
from persistence import (
    MetricCatalog,
    QueueManager,
    RetryHandler,
    SQLServerWriter,
    TransactionManager,
    resolve_sql_connection_string,
)
from services import CollectionCycleService, MonitoringAgentRunner
from validation import TelemetryValidationEngine

logger = logging.getLogger(__name__)


def build_agent_runner(
    config: AgentConfig,
    local_service: Optional[LocalCycleServiceProtocol] = None,
    proxmox_client: Optional[ProxmoxAPIClient] = None,
    node_collector: Optional[TargetCollectorProtocol] = None,
    vm_collectors: Optional[Sequence[VMTargetCollectorProtocol]] = None,
    validation_engine: Optional[ValidationEngineProtocol] = None,
    sql_writer: Optional[PersistenceWriterProtocol] = None,
    stop_event: Optional[threading.Event] = None,
    max_replay_batches_per_cycle: int = 25,
) -> MonitoringAgentRunner:
    """Composition root wiring concrete SQL Server, Proxmox, and psutil adapters into MonitoringAgentRunner."""
    resolved_local = local_service or CollectionCycleService(config)
    resolved_validator = validation_engine or TelemetryValidationEngine()

    if sql_writer is not None:
        resolved_writer: PersistenceWriterProtocol = sql_writer
    else:
        conn_str = resolve_sql_connection_string(config)
        if not conn_str:
            raise ConfigurationError(
                "SQL Server connection is not configured (set SQL_SERVER_HOST or SMDC_SQL_CONNECTION_STRING)."
            )
        tx_manager = TransactionManager(connection_string=conn_str, timeout=5, login_timeout=5)
        resolved_writer = SQLServerWriter(
            transaction_manager=tx_manager,
            metric_catalog=MetricCatalog(),
            retry_handler=RetryHandler(),
            queue_manager=QueueManager(queue_file_path=config.failed_queue_path),
        )

    closables: List[ClosableProtocol] = []
    resolved_node = node_collector
    resolved_vms: List[VMTargetCollectorProtocol] = list(vm_collectors) if vm_collectors is not None else []

    if config.proxmox_enabled:
        client = proxmox_client
        if client is None:
            if not config.proxmox_host:
                raise ConfigurationError("PROXMOX_HOST is required when Proxmox monitoring is enabled.")
            client = ProxmoxAPIClient(
                host=config.proxmox_host,
                port=config.proxmox_port,
                token_id=config.proxmox_token_id or "",
                token_secret=config.proxmox_token_secret or "",
                verify_ssl=config.proxmox_verify_ssl,
                timeout_seconds=config.proxmox_timeout_seconds,
            )
            closables.append(client)

        if resolved_node is None:
            power_estimator: Optional[CPUPowerEstimator] = None
            if config.is_power_estimation_configured():
                power_estimator = CPUPowerEstimator(
                    idle_watts=config.power_idle_watts,
                    max_watts=config.power_max_watts,
                    model_version=config.power_model_version,
                    interval_seconds=config.collection_interval,
                )
            elif config.enable_estimation:
                logger.warning(
                    "SMDC_ENABLE_ESTIMATION=true but idle/max watts are unset; physical host power estimation disabled."
                )

            resolved_node = ProxmoxNodeCollector(
                client=client,
                node_name=config.proxmox_node,
                host_name=config.proxmox_physical_host_name,
                power_estimator=power_estimator,
                hw_power_collector=None,
                interval_seconds=config.collection_interval,
                agent_version=config.agent_version,
                include_storage_pools=config.proxmox_include_storage_pools,
            )

        if vm_collectors is None:
            resolved_vms = [
                ProxmoxVMCollector(
                    client=client,
                    node_name=config.proxmox_node,
                    vmid=vmid,
                    host_name=vm_host_name,
                    interval_seconds=config.collection_interval,
                    agent_version=config.agent_version,
                    enable_guest_agent_fs=config.proxmox_enable_guest_agent_fs,
                )
                for vmid, vm_host_name in config.proxmox_vm_targets
            ]

    return MonitoringAgentRunner(
        config=config,
        local_service=resolved_local,
        validation_engine=resolved_validator,
        sql_writer=resolved_writer,
        node_collector=resolved_node,
        vm_collectors=resolved_vms,
        closables=closables,
        stop_event=stop_event,
        max_replay_batches_per_cycle=max_replay_batches_per_cycle,
    )


def _configure_logging(level_name: str) -> None:
    level = getattr(logging, level_name.upper(), logging.INFO)
    logging.basicConfig(
        level=level,
        format="%(asctime)s | %(levelname)-7s | %(name)s | %(message)s",
        datefmt="%Y-%m-%dT%H:%M:%SZ",
    )


def _resolve_default_env_file(explicit_env_file: Optional[str]) -> Optional[str]:
    if explicit_env_file is not None:
        return explicit_env_file
    default_dotenv = _AGENT_ROOT / ".env"
    if default_dotenv.is_file():
        return str(default_dotenv)
    return None


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Smart Mini Data Center Monitoring Agent (Proxmox VE + app-server + SQL Server)"
    )
    parser.add_argument(
        "--env-file",
        default=None,
        help="Path to .env configuration file (defaults to ./.env if present).",
    )
    parser.add_argument(
        "--check-config",
        action="store_true",
        help="Validate configuration and print non-sensitive summary JSON, then exit.",
    )
    parser.add_argument(
        "--once",
        action="store_true",
        help="Execute one collection and persistence cycle, then exit.",
    )
    parser.add_argument(
        "--max-cycles",
        type=int,
        default=None,
        help="Optional maximum number of cycles before exiting (useful for smoke tests).",
    )
    parser.add_argument(
        "--log-level",
        choices=["DEBUG", "INFO", "WARNING", "ERROR"],
        default="INFO",
        help="Logging verbosity level (default: INFO).",
    )
    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = build_arg_parser()
    args = parser.parse_args(argv)
    _configure_logging(args.log_level)

    env_file = _resolve_default_env_file(args.env_file)
    try:
        config = load_config_from_env(env_file=env_file)
    except ConfigurationError as exc:
        print(f"Configuration error: {exc}", file=sys.stderr)
        return 2

    readiness_errors = validate_deployment_readiness(config)

    if args.check_config:
        payload = {
            "status": "READY" if not readiness_errors else "INCOMPLETE",
            "errors": readiness_errors,
            "config": safe_config_summary(config),
        }
        print(json.dumps(payload, indent=2))
        return 0 if not readiness_errors else 2

    if readiness_errors:
        for err in readiness_errors:
            logging.error("Configuration error: %s", err)
        return 2

    runner = build_agent_runner(config)
    if args.once:
        try:
            outcomes = runner.run_once()
        finally:
            runner.close()
        failed = [o for o in outcomes if o.error is not None]
        return 1 if failed else 0

    runner.run_forever(max_cycles=args.max_cycles)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
