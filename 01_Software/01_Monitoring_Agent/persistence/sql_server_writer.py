"""
Project Name: SmartMiniDataCenter
File Name: sql_server_writer.py
Purpose: Transactional persistence coordinator with focused collaborators for
         dbo.Host resolution, SHA-256 cycle idempotency verification, authoritative
         MetricCatalog resolution, OUTPUT INSERTED.CycleId insertion, and bounded
         dead-letter queue replay.
"""

import logging
import time
from typing import Any, Dict, Optional, Set, Tuple

from config.redaction import mask_connection_secrets
from persistence.metric_catalog import CatalogState, MetricCatalog
from persistence.queue_manager import QueueManager
from persistence.retry_handler import RetryHandler
from persistence.transaction_manager import DatabaseConnectionError, TransactionManager
from validation.validation_models import (
    ValidatedReading,
    compute_canonical_fingerprint,
    normalize_datetime2_3,
)

logger = logging.getLogger(__name__)


class HostNotFoundError(RuntimeError):
    """Raised when the specified host is not found or is inactive in dbo.Host."""


class VMHostPowerViolationError(RuntimeError):
    """Raised when attempting to persist PowerReading rows for a VM host."""


class PayloadConflictError(ValueError):
    """Raised when an existing cycle for (HostId, CollectedAtUtc) has a conflicting payload."""


class RetryableMetricCatalogError(RuntimeError):
    """Raised when MetricCatalog cannot be loaded/refreshed or a MetricCode cannot be resolved."""


MetricResolutionError = RetryableMetricCatalogError


class HostResolver:
    """Resolves active dbo.Host rows by HostName with a bounded in-memory TTL cache."""

    def __init__(self, ttl_seconds: float = 300.0):
        self.ttl_seconds = ttl_seconds
        self.cache: Dict[str, Tuple[int, str, float]] = {}

    def resolve(self, cursor: Any, host_name: str) -> Tuple[int, str]:
        now = time.time()
        cached = self.cache.get(host_name)
        if cached is not None:
            c_id, c_type, cached_at = cached
            if (now - cached_at) <= self.ttl_seconds:
                return c_id, c_type

        query = "SELECT HostId, HostType FROM dbo.Host WHERE HostName = ? AND IsActive = 1;"
        cursor.execute(query, (host_name,))
        row = cursor.fetchone()
        if not row:
            self.cache.pop(host_name, None)
            raise HostNotFoundError(f"Host '{host_name}' was not found or is inactive in dbo.Host.")

        host_id = int(row[0])
        host_type = str(row[1]).strip()
        self.cache[host_name] = (host_id, host_type, now)
        return host_id, host_type

    def evict(self, host_name: str) -> None:
        """Evict cached host metadata after a failed transaction."""
        self.cache.pop(host_name, None)


class CycleIdempotencyChecker:
    """Verifies whether (HostId, CollectedAtUtc) already exists and validates SHA-256 payload fidelity."""

    def check_existing_cycle(
        self,
        cursor: Any,
        host_id: int,
        reading: ValidatedReading,
        db_host_type: str = "Physical",
    ) -> Optional[int]:
        query = (
            "SELECT CycleId, CollectedAtUtc, Status, IntervalSeconds, AgentVersion, ErrorMessage "
            "FROM dbo.CollectionCycle WHERE HostId = ? AND CollectedAtUtc = ?;"
        )
        col_at_norm = normalize_datetime2_3(reading.collected_at).replace(tzinfo=None)
        cursor.execute(query, (host_id, col_at_norm))
        row = cursor.fetchone()
        if not row:
            return None

        existing_cycle_id = int(row[0])
        existing_collected_at = row[1] if row[1] is not None else col_at_norm
        existing_status = str(row[2]).strip()
        existing_interval = int(row[3])
        existing_version = str(row[4]).strip() if row[4] is not None else ""
        existing_error_msg = str(row[5]).strip() if row[5] is not None else None

        host_query = "SELECT HostName, HostType FROM dbo.Host WHERE HostId = ?;"
        cursor.execute(host_query, (host_id,))
        h_row = cursor.fetchone()
        if h_row and len(h_row) >= 2 and h_row[0] is not None:
            db_host_name = str(h_row[0]).strip()
            db_host_type = str(h_row[1]).strip()
        else:
            db_host_name = reading.host_name

        meas_query = (
            "SELECT m.MetricCode, me.InstanceName, me.MetricValue, me.Quality "
            "FROM dbo.Measurement me "
            "LEFT JOIN dbo.MetricDefinition m ON m.MetricId = me.MetricId "
            "WHERE me.CycleId = ?;"
        )
        cursor.execute(meas_query, (existing_cycle_id,))
        db_meas = [
            {
                "metric_code": str(r[0]),
                "instance_name": str(r[1]) if r[1] is not None else "",
                "metric_value": r[2],
                "quality": str(r[3]),
            }
            for r in cursor.fetchall()
        ]

        temp_query = (
            "SELECT SensorName, ComponentType, TemperatureC, Quality "
            "FROM dbo.TemperatureReading "
            "WHERE CycleId = ?;"
        )
        cursor.execute(temp_query, (existing_cycle_id,))
        db_temps = [
            {
                "sensor_name": str(r[0]),
                "component_type": str(r[1]),
                "temperature_c": r[2],
                "quality": str(r[3]),
            }
            for r in cursor.fetchall()
        ]

        pwr_query = (
            "SELECT PowerScope, TelemetrySource, CalculationMethod, ModelVersion, ModelParameters, "
            "PowerWatts, EnergyWh, IntervalSeconds, ActualDurationSeconds, Quality "
            "FROM dbo.PowerReading "
            "WHERE CycleId = ?;"
        )
        cursor.execute(pwr_query, (existing_cycle_id,))
        db_pwrs = [
            {
                "power_scope": str(r[0]),
                "telemetry_source": str(r[1]),
                "calculation_method": str(r[2]),
                "model_version": str(r[3]) if r[3] is not None else None,
                "model_parameters": r[4],
                "power_watts": r[5],
                "energy_wh": r[6],
                "interval_seconds": int(r[7]),
                "actual_duration_seconds": r[8],
                "quality": str(r[9]),
            }
            for r in cursor.fetchall()
        ]

        db_fingerprint = compute_canonical_fingerprint(
            host_name=db_host_name,
            host_type=db_host_type,
            collected_at=existing_collected_at,
            interval_seconds=existing_interval,
            agent_version=existing_version,
            cycle_status=existing_status,
            cycle_error_message=existing_error_msg,
            measurements=db_meas,
            temperatures=db_temps,
            power_readings=db_pwrs,
        )

        incoming_fingerprint = reading.compute_fingerprint()
        if db_fingerprint != incoming_fingerprint:
            raise PayloadConflictError(
                f"Payload conflict detected for HostId={host_id} CollectedAtUtc={reading.collected_at}: "
                f"existing CycleId={existing_cycle_id} database payload fingerprint ({db_fingerprint}) "
                f"does not match incoming batch payload fingerprint ({incoming_fingerprint})."
            )

        return existing_cycle_id


class SQLServerWriter:
    """Transactional persistence coordinator for SmartMiniDataCenter monitoring data."""

    def __init__(
        self,
        transaction_manager: TransactionManager,
        metric_catalog: Optional[MetricCatalog] = None,
        retry_handler: Optional[RetryHandler] = None,
        queue_manager: Optional[QueueManager] = None,
        host_cache_ttl_seconds: float = 300.0,
    ):
        self.tx_mgr = transaction_manager
        self.catalog = metric_catalog or MetricCatalog()
        self.retry_handler = retry_handler or RetryHandler()
        self.queue_mgr = queue_manager or QueueManager()
        self.host_cache_ttl_seconds = host_cache_ttl_seconds
        self._host_resolver = HostResolver(ttl_seconds=host_cache_ttl_seconds)
        self._idempotency_checker = CycleIdempotencyChecker()
        self._poison_run_ids: Set[str] = set()
        self.last_connection_error: Optional[str] = None

    def _resolve_host(self, cursor: Any, host_name: str) -> Tuple[int, str]:
        return self._host_resolver.resolve(cursor, host_name)

    def _check_existing_cycle(
        self,
        cursor: Any,
        host_id: int,
        reading: ValidatedReading,
        db_host_type: str = "Physical",
    ) -> Optional[int]:
        return self._idempotency_checker.check_existing_cycle(cursor, host_id, reading, db_host_type)

    def _resolve_authoritative_metric_ids(
        self,
        cursor: Any,
        reading: ValidatedReading,
    ) -> Dict[str, int]:
        resolved_metric_ids: Dict[str, int] = {}
        if not reading.measurements:
            return resolved_metric_ids

        if self.catalog.state == CatalogState.COLD_SEED_FALLBACK:
            refreshed = self.catalog.refresh_from_database(cursor)
            if not refreshed or self.catalog.state == CatalogState.COLD_SEED_FALLBACK:
                raise RetryableMetricCatalogError(
                    "MetricCatalog is uninitialized (cold start) and database load failed. "
                    "Refusing to use guessed or synthetic MetricId values. "
                    "Blocking all INSERT operations and preserving batch in DLQ for retry."
                )

        if self.catalog.is_stale():
            refreshed = self.catalog.refresh_from_database(cursor)
            if not refreshed:
                raise RetryableMetricCatalogError(
                    "MetricCatalog refresh from database failed while cache is stale. "
                    "Refusing to use stale or guessed MetricId values after failed refresh. "
                    "Blocking all INSERT operations and preserving batch in DLQ for retry."
                )

        for m in reading.measurements:
            m_id = self.catalog.get_metric_id(m.metric_code)
            if m_id is None:
                self.catalog.refresh_from_database(cursor)
                m_id = self.catalog.get_metric_id(m.metric_code)
                if m_id is None:
                    raise RetryableMetricCatalogError(
                        f"Cannot persist measurement: MetricCode '{m.metric_code}' cannot be resolved "
                        f"to an authoritative database MetricId. Guessed/synthetic IDs are strictly prohibited. "
                        f"Blocking all INSERT operations and preserving batch in DLQ for retry."
                    )
            resolved_metric_ids[m.metric_code] = m_id

        return resolved_metric_ids

    def _insert_batch_atomic(self, cursor: Any, reading: ValidatedReading) -> int:
        """Execute atomic insertion sequence inside an active transaction."""
        host_id, db_host_type = self._resolve_host(cursor, reading.host_name)
        if db_host_type != reading.host_type:
            logger.warning(
                "HostType mismatch for '%s': DB reports '%s', batch reports '%s'. Using DB HostType '%s'.",
                reading.host_name, db_host_type, reading.host_type, db_host_type,
            )

        existing_cycle_id = self._check_existing_cycle(cursor, host_id, reading, db_host_type)
        if existing_cycle_id is not None:
            logger.info(
                "Idempotency notice: Cycle for HostId=%d CollectedAtUtc=%s already exists with identical payload (CycleId=%d); skipping duplicate insertion.",
                host_id, reading.collected_at, existing_cycle_id,
            )
            return existing_cycle_id

        resolved_metric_ids = self._resolve_authoritative_metric_ids(cursor, reading)

        err_msg = reading.telemetry_error_message
        if err_msg is not None and len(err_msg) > 1000:
            err_msg = err_msg[:997] + "..."

        cycle_query = """
            INSERT INTO dbo.CollectionCycle (HostId, CollectedAtUtc, IntervalSeconds, Status, AgentVersion, ErrorMessage)
            OUTPUT INSERTED.CycleId
            VALUES (?, ?, ?, ?, ?, ?);
        """
        col_at_norm = normalize_datetime2_3(reading.collected_at).replace(tzinfo=None)
        cursor.execute(
            cycle_query,
            (
                host_id,
                col_at_norm,
                reading.interval_seconds,
                reading.cycle_status,
                reading.agent_version,
                err_msg,
            ),
        )

        identity_row = cursor.fetchone()
        if not identity_row or identity_row[0] is None:
            raise RuntimeError("Failed to retrieve OUTPUT INSERTED.CycleId after CollectionCycle insert.")
        cycle_id = int(identity_row[0])

        measurement_query = """
            INSERT INTO dbo.Measurement (CycleId, MetricId, InstanceName, MetricValue, Quality)
            VALUES (?, ?, ?, ?, ?);
        """
        for m in reading.measurements:
            m_id = resolved_metric_ids[m.metric_code]
            m_val = m.metric_value if (m.quality == "OK" and m.metric_value is not None) else None
            instance = m.instance_name if m.instance_name is not None else ""
            cursor.execute(measurement_query, (cycle_id, m_id, instance, m_val, m.quality))

        temp_query = """
            INSERT INTO dbo.TemperatureReading (CycleId, SensorName, ComponentType, TemperatureC, Quality)
            VALUES (?, ?, ?, ?, ?);
        """
        for t in reading.temperatures:
            t_val = t.temperature_celsius if (t.quality == "OK" and t.temperature_celsius is not None) else None
            cursor.execute(temp_query, (cycle_id, t.sensor_name, t.component_type, t_val, t.quality))

        if db_host_type == "Physical":
            power_query = """
                INSERT INTO dbo.PowerReading (
                    CycleId, HostId, PowerScope, TelemetrySource, CalculationMethod,
                    ModelVersion, ModelParameters, PowerWatts, EnergyWh,
                    IntervalSeconds, ActualDurationSeconds, Quality
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
            """
            for p in reading.power_readings:
                p_watts = p.power_watts if (p.quality == "OK" and p.power_watts is not None) else None
                e_wh = p.energy_wh if (p.quality == "OK" and p.energy_wh is not None) else None
                act_dur = (
                    p.actual_duration_seconds
                    if (p.quality == "OK" and p.actual_duration_seconds is not None)
                    else None
                )
                model_ver = (
                    p.model_version.strip()
                    if (isinstance(p.model_version, str) and p.model_version.strip())
                    else None
                )
                cursor.execute(
                    power_query,
                    (
                        cycle_id,
                        host_id,
                        p.power_scope,
                        p.telemetry_source,
                        p.calculation_method,
                        model_ver,
                        p.model_parameters_json,
                        p_watts,
                        e_wh,
                        p.interval_seconds,
                        act_dur,
                        p.quality,
                    ),
                )
        elif reading.power_readings:
            raise VMHostPowerViolationError(
                f"Host '{reading.host_name}' is a VM: inserting PowerReading rows violates TR_PowerReading_PhysicalOnly."
            )

        return cycle_id

    def enqueue_offline(self, reading: ValidatedReading, failure_reason: str) -> None:
        """Queue reading directly to DLQ without attempting a doomed SQL connection."""
        safe_err = mask_connection_secrets(failure_reason)
        self.queue_mgr.enqueue_failed_batch(reading, failure_reason=safe_err)

    def persist_reading(self, reading: ValidatedReading) -> Optional[int]:
        """Persist a ValidatedReading batch to SQL Server with retry and DLQ routing."""
        self.last_connection_error = None

        def _execute_tx() -> int:
            with self.tx_mgr.transaction() as cursor:
                return self._insert_batch_atomic(cursor, reading)

        try:
            cycle_id = self.retry_handler.execute(_execute_tx)
            logger.info("Successfully persisted batch run_id=%s as CycleId=%d.", reading.run_id, cycle_id)
            return cycle_id
        except Exception as exc:
            self._host_resolver.evict(reading.host_name)
            safe_err = mask_connection_secrets(f"{type(exc).__name__}: {exc}")
            if isinstance(exc, DatabaseConnectionError):
                self.last_connection_error = safe_err
            logger.error(
                "Failed to persist batch run_id=%s to database (%s); routing to dead-letter queue.",
                reading.run_id, safe_err,
            )
            self.queue_mgr.enqueue_failed_batch(reading, failure_reason=safe_err)
            return None

    @staticmethod
    def _is_poison_replay_error(exc: Exception) -> bool:
        if isinstance(exc, (PayloadConflictError, VMHostPowerViolationError)):
            return True
        if isinstance(exc, (DatabaseConnectionError, HostNotFoundError, RetryableMetricCatalogError)):
            return False
        return RetryHandler.is_permanent_sql_error(exc)

    def replay_queued_batches(self, max_batches: Optional[int] = 50) -> int:
        """Drain up to max_batches pending DLQ batches per call in FIFO order without poison starvation."""
        pending = self.queue_mgr.load_pending_batches()
        if not pending:
            return 0

        limit = max_batches if (max_batches is not None and max_batches > 0) else len(pending)
        logger.info("Starting dead-letter replay (limit=%d, queued=%d)...", limit, len(pending))

        replayed_run_ids: Set[str] = set()
        missing_hosts: Set[str] = set()
        attempted = 0

        for batch in pending:
            if attempted >= limit:
                break
            if batch.run_id in self._poison_run_ids:
                continue
            if batch.host_name in missing_hosts:
                continue

            attempted += 1
            try:
                def _execute_single() -> int:
                    with self.tx_mgr.transaction() as cursor:
                        return self._insert_batch_atomic(cursor, batch)

                cycle_id = self.retry_handler.execute(_execute_single)
                replayed_run_ids.add(batch.run_id)
                logger.info("Successfully replayed queued batch run_id=%s as CycleId=%d.", batch.run_id, cycle_id)
            except DatabaseConnectionError as exc:
                self._host_resolver.evict(batch.host_name)
                logger.warning(
                    "SQL Server unavailable during DLQ replay (%s); deferring remaining %d batch(es).",
                    mask_connection_secrets(str(exc)), len(pending),
                )
                break
            except HostNotFoundError as exc:
                self._host_resolver.evict(batch.host_name)
                missing_hosts.add(batch.host_name)
                logger.warning("Host '%s' missing/inactive during DLQ replay; skipping host for this pass (%s).", batch.host_name, exc)
            except Exception as exc:
                self._host_resolver.evict(batch.host_name)
                if self._is_poison_replay_error(exc):
                    self._poison_run_ids.add(batch.run_id)
                    safe_reason = mask_connection_secrets(f"{type(exc).__name__}: {exc}")
                    logger.error(
                        "Poison DLQ batch run_id=%s detected (%s); retaining in DLQ and skipping future replay.",
                        batch.run_id, safe_reason,
                    )
                else:
                    logger.warning("Replay attempt failed for batch run_id=%s (%s); retaining in queue.", batch.run_id, exc)

        if replayed_run_ids:
            self.queue_mgr.acknowledge_replayed_batches(replayed_run_ids)

        return len(replayed_run_ids)
