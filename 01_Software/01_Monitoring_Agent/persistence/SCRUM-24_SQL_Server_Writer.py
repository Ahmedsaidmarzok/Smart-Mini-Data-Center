"""
Project Name: SmartMiniDataCenter
File Name: SCRUM-24_SQL_Server_Writer.py
Related SCRUM ID: SCRUM-24
Purpose: High-level persistence coordinator executing transactional insertions, retries, and queue management.
Main Responsibilities:
    - Coordinate atomic transactional insertion of CollectionCycle, Measurement, TemperatureReading, and PowerReading.
    - Enforce host-type validation and strictly forbid PowerReading insertion for VM hosts.
    - Resolve MetricId lookups via MetricCatalog with automatic refresh on cache miss.
    - Enforce idempotency on batch replay by checking existing (HostId, CollectedAtUtc) cycles.
    - Route failed batches to QueueManager dead-letter storage with bounded RetryHandler retries.
    - Provide replay recovery pipeline draining queued batches when the database recovers.
Related Modules or Dependencies:
    - logging, typing, decimal, datetime, validation.SCRUM-25_Validation_Models, persistence.*
Related SCRUM Tickets:
    - SCRUM-23 (Metric Collection): Upstream cycle initiator.
    - SCRUM-25 (Validation Engine): Provides validated batch input container.
    - SCRUM-26 (Test Fixtures): Provides mocked database environments and persistence test suites.
"""

from datetime import datetime
from decimal import Decimal
import logging
from typing import Any, Dict, List, Optional, Set, Tuple

from validation.SCRUM_25_Validation_Models import (
    ValidatedReading,
    ValidatedMeasurement,
    ValidatedTemperature,
    ValidatedPowerReading,
    compute_canonical_fingerprint,
    normalize_datetime2_3,
)
from persistence.SCRUM_24_Metric_Catalog import MetricCatalog, CatalogState
from persistence.SCRUM_24_Transaction_Manager import TransactionManager
from persistence.SCRUM_24_Retry_Handler import RetryHandler
from persistence.SCRUM_24_Queue_Manager import QueueManager

logger = logging.getLogger(__name__)


class HostNotFoundError(RuntimeError):
    """Raised when the specified host is not found or is inactive in dbo.Host."""
    pass


class VMHostPowerViolationError(RuntimeError):
    """Raised when attempting to persist PowerReading rows for a VM host."""
    pass


class PayloadConflictError(ValueError):
    """Raised when an existing cycle for (HostId, CollectedAtUtc) has a conflicting payload."""
    pass


class RetryableMetricCatalogError(RuntimeError):
    """
    Raised when MetricCatalog cannot be loaded at startup or refreshed from database,
    or when a MetricCode cannot be authoritatively resolved to a database MetricId.
    Indicates that the batch must not be inserted with stale or guessed IDs and must
    be preserved in the Dead Letter Queue (DLQ) until SQL Server becomes available again.
    """
    pass


MetricResolutionError = RetryableMetricCatalogError


class SQLServerWriter:
    """Transactional persistence coordinator for SmartMiniDC monitoring data."""

    def __init__(
        self,
        transaction_manager: TransactionManager,
        metric_catalog: Optional[MetricCatalog] = None,
        retry_handler: Optional[RetryHandler] = None,
        queue_manager: Optional[QueueManager] = None,
    ):
        self.tx_mgr = transaction_manager
        self.catalog = metric_catalog or MetricCatalog()
        self.retry_handler = retry_handler or RetryHandler()
        self.queue_mgr = queue_manager or QueueManager()
        self._host_cache: Dict[str, Tuple[int, str]] = {}

    def _resolve_host(self, cursor: Any, host_name: str) -> Tuple[int, str]:
        """Query dbo.Host for HostId and HostType by HostName."""
        if host_name in self._host_cache:
            return self._host_cache[host_name]

        query = "SELECT HostId, HostType FROM dbo.Host WHERE HostName = ? AND IsActive = 1;"
        cursor.execute(query, (host_name,))
        row = cursor.fetchone()
        if not row:
            raise HostNotFoundError(f"Host '{host_name}' was not found or is inactive in dbo.Host.")

        host_id = int(row[0])
        host_type = str(row[1]).strip()
        self._host_cache[host_name] = (host_id, host_type)
        return host_id, host_type

    def _check_existing_cycle(
        self,
        cursor: Any,
        host_id: int,
        reading: ValidatedReading,
        db_host_type: str = "Physical",
    ) -> Optional[int]:
        """
        Check if a cycle already exists for (HostId, CollectedAtUtc).
        If exists and complete payload matches (identical SHA-256 fingerprint),
        returns existing CycleId (idempotent replay).
        If exists and payload differs in any measurement, temperature, power reading,
        status, interval, or agent version, raises PayloadConflictError.
        """
        query = (
            "SELECT CycleId, CollectedAtUtc, Status, IntervalSeconds, AgentVersion, ErrorMessage "
            "FROM dbo.CollectionCycle WHERE HostId = ? AND CollectedAtUtc = ?;"
        )
        col_at_norm = normalize_datetime2_3(reading.collected_at)
        cursor.execute(query, (host_id, col_at_norm))
        row = cursor.fetchone()
        if not row:
            return None

        existing_cycle_id = int(row[0])
        if len(row) >= 6:
            existing_collected_at = row[1] if row[1] is not None else col_at_norm
            existing_status = str(row[2]).strip()
            existing_interval = int(row[3])
            existing_version = str(row[4]).strip() if row[4] is not None else ""
            existing_error_msg = str(row[5]).strip() if row[5] is not None else None
        else:
            existing_collected_at = col_at_norm
            existing_status = str(row[1]).strip()
            existing_interval = int(row[2])
            existing_version = str(row[3]).strip() if row[3] is not None else ""
            existing_error_msg = str(row[4]).strip() if (len(row) > 4 and row[4] is not None) else None

        # Verify authoritative Host identity from dbo.Host
        host_query = "SELECT HostName, HostType FROM dbo.Host WHERE HostId = ?;"
        cursor.execute(host_query, (host_id,))
        h_row = cursor.fetchone()
        if h_row and len(h_row) >= 2 and isinstance(h_row[0], str) and not h_row[0].isdigit():
            db_host_name = h_row[0].strip()
            db_host_type = str(h_row[1]).strip()
        else:
            db_host_name = reading.host_name

        # Fetch child measurements from database
        meas_query = (
            "SELECT m.MetricCode, me.InstanceName, me.MetricValue, me.Quality "
            "FROM dbo.Measurement me "
            "LEFT JOIN dbo.MetricDefinition m ON m.MetricId = me.MetricId "
            "WHERE me.CycleId = ?;"
        )
        cursor.execute(meas_query, (existing_cycle_id,))
        meas_rows = cursor.fetchall()
        db_meas = [
            {
                "metric_code": str(r[0]),
                "instance_name": str(r[1]) if r[1] is not None else "",
                "metric_value": r[2],
                "quality": str(r[3]),
            }
            for r in meas_rows
        ]

        # Fetch child temperatures from database
        temp_query = (
            "SELECT SensorName, ComponentType, TemperatureC, Quality "
            "FROM dbo.TemperatureReading "
            "WHERE CycleId = ?;"
        )
        cursor.execute(temp_query, (existing_cycle_id,))
        temp_rows = cursor.fetchall()
        db_temps = [
            {
                "sensor_name": str(r[0]),
                "component_type": str(r[1]),
                "temperature_c": r[2],
                "quality": str(r[3]),
            }
            for r in temp_rows
        ]

        # Fetch child power readings from database
        pwr_query = (
            "SELECT PowerScope, TelemetrySource, CalculationMethod, ModelVersion, ModelParameters, "
            "PowerWatts, EnergyWh, IntervalSeconds, ActualDurationSeconds, Quality "
            "FROM dbo.PowerReading "
            "WHERE CycleId = ?;"
        )
        cursor.execute(pwr_query, (existing_cycle_id,))
        pwr_rows = cursor.fetchall()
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
            for r in pwr_rows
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

    def _insert_batch_atomic(self, cursor: Any, reading: ValidatedReading) -> int:
        """
        Execute atomic insertion sequence inside an active transaction.
        Returns the created or existing CycleId.
        """
        # 1. Resolve Host
        host_id, db_host_type = self._resolve_host(cursor, reading.host_name)
        if db_host_type != reading.host_type:
            logger.warning(
                "HostType mismatch for '%s': DB reports '%s', batch reports '%s'. Using DB HostType '%s'.",
                reading.host_name, db_host_type, reading.host_type, db_host_type
            )

        # 2. Idempotency Check: check if cycle already exists (identical vs conflicting payload)
        existing_cycle_id = self._check_existing_cycle(cursor, host_id, reading, db_host_type)
        if existing_cycle_id is not None:
            logger.info(
                "Idempotency notice: Cycle for HostId=%d CollectedAtUtc=%s already exists with identical payload (CycleId=%d); skipping duplicate insertion.",
                host_id, reading.collected_at, existing_cycle_id
            )
            return existing_cycle_id

        # 3. Authoritative MetricCatalog Resolution & Validation (BEFORE any INSERT operation)
        # CRITICAL ARCHITECTURAL GUARANTEE:
        # - Remove every assumption that SQL Server MetricId values are always sequential or fixed at 1-7.
        # - Never generate, substitute, or use synthetic/fallback MetricId values.
        # - If catalog cannot be loaded at startup or refreshed later:
        #     * Block ALL INSERT operations for the affected batch (including dbo.CollectionCycle).
        #     * Do not use stale or guessed IDs after a failed refresh.
        #     * Preserve the complete batch in DLQ for retry.
        #     * Raise RetryableMetricCatalogError.
        resolved_metric_ids: Dict[str, int] = {}
        if reading.measurements:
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
                    # Attempt immediate refresh in case metric definition was seeded recently
                    self.catalog.refresh_from_database(cursor)
                    m_id = self.catalog.get_metric_id(m.metric_code)
                    if m_id is None:
                        raise RetryableMetricCatalogError(
                            f"Cannot persist measurement: MetricCode '{m.metric_code}' cannot be resolved "
                            f"to an authoritative database MetricId. Guessed/synthetic IDs are strictly prohibited. "
                            f"Blocking all INSERT operations and preserving batch in DLQ for retry."
                        )
                resolved_metric_ids[m.metric_code] = m_id

        # 4. Insert dbo.CollectionCycle (using SQL Server datetime2(3) normalized timestamp)
        cycle_query = """
            INSERT INTO dbo.CollectionCycle (HostId, CollectedAtUtc, IntervalSeconds, Status, AgentVersion, ErrorMessage)
            VALUES (?, ?, ?, ?, ?, ?);
        """
        col_at_norm = normalize_datetime2_3(reading.collected_at)
        cursor.execute(
            cycle_query,
            (
                host_id,
                col_at_norm,
                reading.interval_seconds,
                reading.cycle_status,
                reading.agent_version,
                reading.cycle_error_message,
            ),
        )

        # Retrieve SCOPE_IDENTITY()
        cursor.execute("SELECT SCOPE_IDENTITY();")
        identity_row = cursor.fetchone()
        if not identity_row or identity_row[0] is None:
            raise RuntimeError("Failed to retrieve SCOPE_IDENTITY() after CollectionCycle insert.")
        cycle_id = int(identity_row[0])

        # 5. Insert dbo.Measurement using authoritative pre-resolved MetricId
        measurement_query = """
            INSERT INTO dbo.Measurement (CycleId, MetricId, InstanceName, MetricValue, Quality)
            VALUES (?, ?, ?, ?, ?);
        """
        for m in reading.measurements:
            m_id = resolved_metric_ids[m.metric_code]
            # Preserve exact Decimal parameter or pass None
            m_val = m.metric_value if (m.quality == "OK" and m.metric_value is not None) else None
            instance = m.instance_name if m.instance_name is not None else ""

            cursor.execute(
                measurement_query,
                (cycle_id, m_id, instance, m_val, m.quality),
            )

        # 6. Insert dbo.TemperatureReading
        temp_query = """
            INSERT INTO dbo.TemperatureReading (CycleId, SensorName, ComponentType, TemperatureC, Quality)
            VALUES (?, ?, ?, ?, ?);
        """
        for t in reading.temperatures:
            t_val = t.temperature_celsius if (t.quality == "OK" and t.temperature_celsius is not None) else None
            cursor.execute(
                temp_query,
                (cycle_id, t.sensor_name, t.component_type, t_val, t.quality),
            )

        # 7. Insert dbo.PowerReading (Physical Hosts Only)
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
                act_dur = p.actual_duration_seconds if p.actual_duration_seconds is not None else None

                cursor.execute(
                    power_query,
                    (
                        cycle_id,
                        host_id,
                        p.power_scope,
                        p.telemetry_source,
                        p.calculation_method,
                        p.model_version,
                        p.model_parameters_json,
                        p_watts,
                        e_wh,
                        p.interval_seconds,
                        act_dur,
                        p.quality,
                    ),
                )
        else:
            # If VM host had power readings, reject to strictly prevent TR_PowerReading_PhysicalOnly violation
            if reading.power_readings:
                raise VMHostPowerViolationError(
                    f"Host '{reading.host_name}' is a VM: inserting PowerReading rows violates TR_PowerReading_PhysicalOnly."
                )

        return cycle_id

    def persist_reading(self, reading: ValidatedReading) -> Optional[int]:
        """
        Persist a ValidatedReading batch to SQL Server with retry and dead-letter queue routing.
        :param reading: ValidatedReading batch.
        :return: CycleId if successfully persisted; None if enqueued to dead-letter storage.
        """
        def _execute_tx():
            with self.tx_mgr.transaction() as cursor:
                return self._insert_batch_atomic(cursor, reading)

        try:
            cycle_id = self.retry_handler.execute(_execute_tx)
            logger.info("Successfully persisted batch run_id=%s as CycleId=%d.", reading.run_id, cycle_id)
            return cycle_id
        except Exception as e:
            logger.error("Failed to persist batch run_id=%s to database (%s); routing to dead-letter queue.", reading.run_id, e)
            self.queue_mgr.enqueue_failed_batch(reading, failure_reason=f"{type(e).__name__}: {e}")
            return None

    def replay_queued_batches(self) -> int:
        """
        Drain pending batches from the dead-letter queue and attempt persistence.
        :return: Count of successfully replayed batches.
        """
        pending = self.queue_mgr.load_pending_batches()
        if not pending:
            return 0

        logger.info("Starting dead-letter replay for %d queued batches...", len(pending))
        replayed_run_ids: Set[str] = set()

        for batch in pending:
            try:
                def _execute_single():
                    with self.tx_mgr.transaction() as cursor:
                        return self._insert_batch_atomic(cursor, batch)

                cycle_id = self.retry_handler.execute(_execute_single)
                replayed_run_ids.add(batch.run_id)
                logger.info("Successfully replayed queued batch run_id=%s as CycleId=%d.", batch.run_id, cycle_id)
            except Exception as e:
                logger.warning("Replay attempt failed for batch run_id=%s (%s); retaining in queue.", batch.run_id, e)

        if replayed_run_ids:
            self.queue_mgr.acknowledge_replayed_batches(replayed_run_ids)

        return len(replayed_run_ids)
