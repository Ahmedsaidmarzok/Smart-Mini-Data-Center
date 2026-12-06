"""
Project Name: SmartMiniDataCenter
File Name: agent_runner.py
Purpose: Application-layer 5-second scheduler coordinating telemetry collection,
         VM 101 merge reconciliation, catalog rule sync, persistence, bounded DLQ
         replay, and interruptible graceful shutdown via Protocol ports.
"""

from dataclasses import dataclass
from datetime import datetime, timezone
import logging
import signal
import threading
import time
from typing import Any, Dict, List, Optional, Sequence, Tuple

from config.agent_config import AgentConfig, safe_config_summary
from models.collected_sample import (
    CollectedSample,
    MetricSample,
    PowerTelemetrySample,
    TemperatureSample,
)
from models.protocols import (
    ClosableProtocol,
    LocalCycleServiceProtocol,
    PersistenceWriterProtocol,
    TargetCollectorProtocol,
    VMTargetCollectorProtocol,
    ValidationEngineProtocol,
)

logger = logging.getLogger(__name__)


@dataclass
class HostCycleOutcome:
    """Summary of one host's telemetry validation and persistence attempt."""

    host_name: str
    host_type: str
    cycle_id: Optional[int]
    cycle_status: str
    queued_to_dlq: bool
    error: Optional[str] = None


def merge_app_server_and_proxmox_vm(
    local_sample: CollectedSample,
    vm_sample: Optional[CollectedSample],
) -> CollectedSample:
    """Merge local App Server psutil telemetry with Proxmox VM telemetry for the same host.

    Local inside-OS metrics are authoritative so NIC/filesystem breakdowns from psutil
    are preserved without duplicate (HostId, CollectedAtUtc) cycles or double-counted NICs.
    Proxmox metrics only fill a metric_code that local collection failed to capture cleanly.
    """
    if vm_sample is None:
        return local_sample

    if vm_sample.collector_errors:
        logger.warning(
            "Proxmox VM telemetry check for '%s' reported warnings while local psutil succeeded: %s",
            local_sample.host_name,
            "; ".join(vm_sample.collector_errors),
        )

    merged_metrics: List[MetricSample] = []
    seen_keys: set[Tuple[str, str]] = set()
    healthy_local_codes: set[str] = set()

    for m in local_sample.metrics:
        key = (m.metric_code, m.instance_name)
        if key in seen_keys:
            continue
        seen_keys.add(key)
        merged_metrics.append(m)
        if m.collection_status == "COLLECTED":
            healthy_local_codes.add(m.metric_code)

    for m in vm_sample.metrics:
        if m.metric_code in healthy_local_codes:
            continue
        key = (m.metric_code, m.instance_name)
        if key in seen_keys:
            continue
        if m.collection_status == "COLLECTED":
            seen_keys.add(key)
            merged_metrics.append(m)

    power_readings: List[PowerTelemetrySample] = (
        list(local_sample.power_readings) if local_sample.host_type != "VM" else []
    )
    temperatures: List[TemperatureSample] = list(local_sample.temperatures)

    return CollectedSample(
        run_id=local_sample.run_id,
        host_name=local_sample.host_name,
        host_type=local_sample.host_type,
        collected_at=local_sample.collected_at,
        interval_seconds=local_sample.interval_seconds,
        agent_version=local_sample.agent_version,
        metrics=merged_metrics,
        temperatures=temperatures,
        power_readings=power_readings,
        collector_errors=list(local_sample.collector_errors),
    )


class MonitoringAgentRunner:
    """Long-running scheduler loop executing 5-second monitoring cycles via injected ports."""

    def __init__(
        self,
        config: AgentConfig,
        local_service: LocalCycleServiceProtocol,
        validation_engine: ValidationEngineProtocol,
        sql_writer: PersistenceWriterProtocol,
        node_collector: Optional[TargetCollectorProtocol] = None,
        vm_collectors: Optional[Sequence[VMTargetCollectorProtocol]] = None,
        closables: Optional[Sequence[ClosableProtocol]] = None,
        stop_event: Optional[threading.Event] = None,
        max_replay_batches_per_cycle: int = 25,
    ):
        self.config = config
        self.local_service = local_service
        self.validation_engine = validation_engine
        self.sql_writer = sql_writer
        self.node_collector = node_collector
        self.vm_collectors: List[VMTargetCollectorProtocol] = (
            list(vm_collectors) if vm_collectors is not None else []
        )
        self._closables: List[ClosableProtocol] = list(closables) if closables is not None else []
        self._stop_event = stop_event or threading.Event()
        self.max_replay_batches_per_cycle = max_replay_batches_per_cycle
        self._rules_synced = False
        self._last_rule_snapshot: Dict[str, Tuple[Optional[float], Optional[float]]] = {}
        self._last_cycle_ts_ms: Optional[int] = None

    def request_stop(self, signum: Optional[int] = None, _frame: Any = None) -> None:
        """Signal the runner loop to stop cleanly."""
        if signum is not None:
            logger.info("Received shutdown signal (%s); stopping after current step.", signum)
        self._stop_event.set()

    def install_signal_handlers(self) -> None:
        """Register SIGINT and SIGTERM handlers when running on the main thread."""
        for sig_name in ("SIGINT", "SIGTERM"):
            sig = getattr(signal, sig_name, None)
            if sig is None:
                continue
            try:
                signal.signal(sig, self.request_stop)
            except ValueError:
                logger.debug("Skipping signal handler registration for %s outside main thread.", sig_name)

    def _apply_catalog_rules_if_available(self) -> None:
        """Sync loaded MetricCatalog validation rules into ValidationEngineProtocol if changed."""
        rules = self.sql_writer.catalog.get_validation_rules()
        if not rules:
            return
        snapshot = {
            code: (rule.min_valid, rule.max_valid)
            for code, rule in rules.items()
        }
        if not self._rules_synced or snapshot != self._last_rule_snapshot:
            self.validation_engine.sync_metric_rules(rules)
            self._last_rule_snapshot = snapshot
            self._rules_synced = True
            logger.info("Synced %d authoritative metric validation rules from SQL catalog.", len(rules))

    def _sync_validation_rules(self) -> None:
        """Best-effort catalog refresh before validation; keeps cycle non-blocking when SQL is offline."""
        catalog = self.sql_writer.catalog
        if not self._rules_synced or catalog.is_stale():
            try:
                with self.sql_writer.tx_mgr.transaction() as cursor:
                    catalog.refresh_from_database(cursor)
            except Exception as exc:
                logger.warning("Unable to pre-refresh MetricCatalog before validation (will retry on persist): %s", exc)
        self._apply_catalog_rules_if_available()

    def _collect_all_samples(self, cycle_ts: datetime) -> List[CollectedSample]:
        """Collect telemetry across local App Server, Proxmox physical node, and VMs without HostName collisions."""
        samples: List[CollectedSample] = []

        local_sample: Optional[CollectedSample] = None
        local_host_name = self.config.app_server_host_name or self.config.host_name
        try:
            local_sample = self.local_service.execute_cycle(collected_at=cycle_ts)
            local_host_name = local_sample.host_name
        except Exception as exc:
            logger.error("Local App Server telemetry collection failed for '%s': %s", local_host_name, exc)

        if self.node_collector is not None:
            try:
                samples.append(self.node_collector.collect(collected_at=cycle_ts))
            except Exception as exc:
                logger.error("Physical Proxmox node collector crashed: %s", exc)

        local_merged = False
        for vm_col in self.vm_collectors:
            vm_sample: Optional[CollectedSample] = None
            try:
                vm_sample = vm_col.collect(collected_at=cycle_ts)
            except Exception as exc:
                logger.error("Proxmox VM %s (%s) collector crashed: %s", vm_col.vmid, vm_col.host_name, exc)

            if vm_col.host_name == local_host_name and local_sample is not None:
                samples.append(merge_app_server_and_proxmox_vm(local_sample, vm_sample))
                local_merged = True
            elif vm_sample is not None:
                samples.append(vm_sample)

        if local_sample is not None and not local_merged:
            samples.append(local_sample)

        return samples

    def _resolve_monotonic_cycle_ts(self, collected_at: Optional[datetime]) -> datetime:
        """Normalize cycle_ts to UTC and guard against backward NTP steps colliding on datetime2(3)."""
        if collected_at is not None:
            return collected_at
        now = datetime.now(timezone.utc)
        ms = int(now.timestamp() * 1000)
        if self._last_cycle_ts_ms is not None and ms <= self._last_cycle_ts_ms:
            ms = self._last_cycle_ts_ms + 1
            now = datetime.fromtimestamp(ms / 1000.0, tz=timezone.utc)
        self._last_cycle_ts_ms = ms
        return now

    def run_once(self, collected_at: Optional[datetime] = None) -> List[HostCycleOutcome]:
        """Execute one complete collection, validation, SQL persistence, and bounded DLQ replay cycle."""
        cycle_ts = self._resolve_monotonic_cycle_ts(collected_at)
        start = time.monotonic()

        self._sync_validation_rules()
        raw_samples = self._collect_all_samples(cycle_ts)

        outcomes: List[HostCycleOutcome] = []
        sql_unreachable_err: Optional[str] = None

        for sample in raw_samples:
            try:
                validated = self.validation_engine.validate_cycle(sample)
                if sql_unreachable_err is not None:
                    enqueue_fn = getattr(self.sql_writer, "enqueue_offline", None)
                    if callable(enqueue_fn):
                        enqueue_fn(validated, sql_unreachable_err)
                        cycle_id = None
                    else:
                        cycle_id = self.sql_writer.persist_reading(validated)
                else:
                    cycle_id = self.sql_writer.persist_reading(validated)
                    conn_err = getattr(self.sql_writer, "last_connection_error", None)
                    if cycle_id is None and isinstance(conn_err, str) and conn_err:
                        sql_unreachable_err = conn_err
                outcomes.append(
                    HostCycleOutcome(
                        host_name=sample.host_name,
                        host_type=sample.host_type,
                        cycle_id=cycle_id,
                        cycle_status=validated.cycle_status,
                        queued_to_dlq=(cycle_id is None),
                    )
                )
            except Exception as exc:
                logger.error("Unexpected error processing sample for '%s': %s", sample.host_name, exc)
                outcomes.append(
                    HostCycleOutcome(
                        host_name=sample.host_name,
                        host_type=sample.host_type,
                        cycle_id=None,
                        cycle_status="FAILED",
                        queued_to_dlq=False,
                        error=str(exc),
                    )
                )

        self._apply_catalog_rules_if_available()

        replayed = 0
        if sql_unreachable_err is not None:
            logger.warning("Skipping DLQ replay this cycle because SQL Server is unreachable (%s).", sql_unreachable_err)
        else:
            try:
                replayed = self.sql_writer.replay_queued_batches(
                    max_batches=self.max_replay_batches_per_cycle
                )
            except Exception as exc:
                logger.warning("DLQ replay attempt failed cleanly (will retry next cycle): %s", exc)

        elapsed_ms = (time.monotonic() - start) * 1000.0
        persisted_count = sum(1 for o in outcomes if o.cycle_id is not None)
        dlq_count = sum(1 for o in outcomes if o.queued_to_dlq)
        logger.info(
            "Cycle finished in %.1fms | hosts=%d persisted=%d dlq=%d replayed=%d",
            elapsed_ms,
            len(outcomes),
            persisted_count,
            dlq_count,
            replayed,
        )
        return outcomes

    def run_forever(self, max_cycles: Optional[int] = None) -> int:
        """Execute monitoring cycles every collection_interval seconds until stopped."""
        self.install_signal_handlers()
        logger.info("Starting SmartMiniDataCenter Monitoring Agent: %s", safe_config_summary(self.config))

        completed_cycles = 0
        try:
            while not self._stop_event.is_set():
                if max_cycles is not None and completed_cycles >= max_cycles:
                    break

                cycle_start = time.monotonic()
                try:
                    self.run_once()
                except Exception as exc:
                    logger.exception("Unhandled cycle error (continuing next interval): %s", exc)
                completed_cycles += 1

                if max_cycles is not None and completed_cycles >= max_cycles:
                    break

                elapsed = time.monotonic() - cycle_start
                sleep_seconds = max(0.0, float(self.config.collection_interval) - elapsed)
                if self._stop_event.wait(timeout=sleep_seconds):
                    break
        finally:
            self.close()
            logger.info("SmartMiniDataCenter Monitoring Agent stopped cleanly after %d cycle(s).", completed_cycles)

        return completed_cycles

    def close(self) -> None:
        """Cleanly release owned transport sessions."""
        for resource in self._closables:
            try:
                resource.close()
            except Exception:
                pass
