"""
Project Name: SmartMiniDataCenter
File Name: queue_manager.py
Related SCRUM ID: SCRUM-24
Purpose: Reliable failed-batch dead-letter queue storage, deduplication, and replay recovery manager.
Main Responsibilities:
    - Persist failed ValidatedReading batches to an append-only JSONL file (failed_batches.jsonl).
    - Prevent duplicate queuing and duplicate replays using run_id idempotency tracking.
    - Provide thread-safe, atomic file writes with immediate flush and sync.
    - Load and deserialize queued batches back into ValidatedReading objects for replay.
    - Purge or archive successfully replayed batches without data loss.
Related Modules or Dependencies:
    - json, os, threading, datetime, decimal, pathlib, validation.validation_models
Related SCRUM Tickets:
    - SCRUM-23 (Metric Collection): Correlation run_id generator.
    - SCRUM-25 (Validation Engine): Producer of ValidatedReading batches.
    - SCRUM-26 (Test Fixtures): Simulates network drops and queue recovery.
"""

from datetime import datetime, timezone
from decimal import Decimal
import json
import logging
import os
from pathlib import Path
import threading
from typing import Any, Dict, List, Set

from validation.validation_models import (
    ValidatedReading,
    ValidatedMeasurement,
    ValidatedTemperature,
    ValidatedPowerReading,
)

logger = logging.getLogger(__name__)


def _decimal_default(obj: Any) -> Any:
    """JSON serializer helper for Decimal and datetime objects."""
    if isinstance(obj, Decimal):
        return str(obj)
    if isinstance(obj, datetime):
        return obj.isoformat()
    raise TypeError(f"Object of type {obj.__class__.__name__} is not JSON serializable")


class QueueManager:
    """
    Dead-letter queue manager for unpersisted telemetry batches.

    Concurrency restriction:
        Thread safety is enforced via threading.Lock for multi-threaded operation within a
        single agent process. Cross-process file locking (e.g. msvcrt/fcntl) is intentionally omitted
        as the monitoring agent runs as a single dedicated daemon per host.
    """

    def __init__(self, queue_file_path: str = "failed_batches.jsonl"):
        self.queue_path = Path(queue_file_path)
        self.poison_path = self.queue_path.with_name(f"{self.queue_path.stem}.poison.jsonl")
        self._lock = threading.Lock()
        self._queued_run_ids: Set[str] = set()

        # Initialize index from existing file if present
        self._index_existing_queue()

    def _index_existing_queue(self):
        """Index existing run_ids in the queue file to avoid duplicate appends."""
        if not self.queue_path.exists():
            return
        try:
            with open(self.queue_path, "r", encoding="utf-8") as f:
                for line in f:
                    line_str = line.strip()
                    if line_str:
                        try:
                            data = json.loads(line_str)
                            run_id = data.get("run_id")
                            if run_id:
                                self._queued_run_ids.add(run_id)
                        except json.JSONDecodeError:
                            continue
        except Exception as e:
            logger.warning("Could not pre-index queue file '%s': %s", self.queue_path, e)

    def enqueue_failed_batch(self, reading: ValidatedReading, failure_reason: str) -> bool:
        """
        Atomically append a failed ValidatedReading to the dead-letter queue.
        :param reading: The ValidatedReading batch that failed persistence.
        :param failure_reason: Diagnostic reason for persistence failure.
        :return: True if queued, False if already in queue.
        """
        with self._lock:
            if reading.run_id in self._queued_run_ids:
                logger.info("Batch run_id=%s is already queued in dead-letter storage; skipping duplicate append.", reading.run_id)
                return False

            payload = {
                "run_id": reading.run_id,
                "host_name": reading.host_name,
                "host_type": reading.host_type,
                "collected_at": reading.collected_at.isoformat(),
                "interval_seconds": reading.interval_seconds,
                "agent_version": reading.agent_version,
                "cycle_status": reading.cycle_status,
                "cycle_error_message": reading.cycle_error_message,
                "failure_reason": failure_reason,
                "queued_at": datetime.now(timezone.utc).isoformat(),
                "measurements": [
                    {
                        "metric_code": m.metric_code,
                        "instance_name": m.instance_name,
                        "metric_value": str(m.metric_value) if m.metric_value is not None else None,
                        "quality": m.quality,
                        "error_message": m.error_message,
                    }
                    for m in reading.measurements
                ],
                "temperatures": [
                    {
                        "sensor_name": t.sensor_name,
                        "component_type": t.component_type,
                        "temperature_celsius": str(t.temperature_celsius) if t.temperature_celsius is not None else None,
                        "quality": t.quality,
                        "error_message": t.error_message,
                    }
                    for t in reading.temperatures
                ],
                "power_readings": [
                    {
                        "power_scope": p.power_scope,
                        "telemetry_source": p.telemetry_source,
                        "calculation_method": p.calculation_method,
                        "power_watts": str(p.power_watts) if p.power_watts is not None else None,
                        "energy_wh": str(p.energy_wh) if p.energy_wh is not None else None,
                        "actual_duration_seconds": str(p.actual_duration_seconds) if p.actual_duration_seconds is not None else None,
                        "interval_seconds": p.interval_seconds,
                        "model_version": p.model_version,
                        "model_parameters_json": p.model_parameters_json,
                        "quality": p.quality,
                        "error_message": p.error_message,
                    }
                    for p in reading.power_readings
                ],
            }

            self.queue_path.parent.mkdir(parents=True, exist_ok=True)
            with open(self.queue_path, "a", encoding="utf-8") as f:
                f.write(json.dumps(payload, default=_decimal_default) + "\n")
                f.flush()
                os.fsync(f.fileno())

            self._queued_run_ids.add(reading.run_id)
            logger.warning("Enqueued failed batch run_id=%s to '%s' (Reason: %s)", reading.run_id, self.queue_path, failure_reason)
            return True

    def get_pending_count(self) -> int:
        """Return the count of un-replayed batches currently in the queue."""
        with self._lock:
            return len(self._queued_run_ids)

    def load_pending_batches(self) -> List[ValidatedReading]:
        """
        Load and deserialize all pending batches from the dead-letter queue.
        Preserves and reports any corrupted or unparseable lines rather than silently dropping them.
        :return: List of ValidatedReading objects.
        """
        batches: List[ValidatedReading] = []
        if not self.queue_path.exists():
            return batches

        with self._lock:
            with open(self.queue_path, "r", encoding="utf-8") as f:
                for line_no, line in enumerate(f, start=1):
                    line_str = line.strip()
                    if not line_str:
                        continue
                    try:
                        data = json.loads(line_str)
                        collected_at = datetime.fromisoformat(data["collected_at"])

                        measurements = [
                            ValidatedMeasurement(
                                metric_code=m["metric_code"],
                                instance_name=m["instance_name"],
                                metric_value=Decimal(m["metric_value"]) if m["metric_value"] is not None else None,
                                quality=m["quality"],
                                error_message=m.get("error_message"),
                            )
                            for m in data.get("measurements", [])
                        ]

                        temperatures = [
                            ValidatedTemperature(
                                sensor_name=t["sensor_name"],
                                component_type=t["component_type"],
                                temperature_celsius=Decimal(t["temperature_celsius"]) if t["temperature_celsius"] is not None else None,
                                quality=t["quality"],
                                error_message=t.get("error_message"),
                            )
                            for t in data.get("temperatures", [])
                        ]

                        power_readings = [
                            ValidatedPowerReading(
                                power_scope=p["power_scope"],
                                telemetry_source=p["telemetry_source"],
                                calculation_method=p["calculation_method"],
                                power_watts=Decimal(p["power_watts"]) if p["power_watts"] is not None else None,
                                energy_wh=Decimal(p["energy_wh"]) if p["energy_wh"] is not None else None,
                                actual_duration_seconds=Decimal(p["actual_duration_seconds"]) if p.get("actual_duration_seconds") is not None else None,
                                interval_seconds=int(p.get("interval_seconds", 5)),
                                model_version=p.get("model_version"),
                                model_parameters_json=p.get("model_parameters_json"),
                                quality=p["quality"],
                                error_message=p.get("error_message"),
                            )
                            for p in data.get("power_readings", [])
                        ]

                        batch = ValidatedReading(
                            run_id=data["run_id"],
                            host_name=data["host_name"],
                            host_type=data["host_type"],
                            collected_at=collected_at,
                            interval_seconds=int(data.get("interval_seconds", 5)),
                            agent_version=data.get("agent_version", "1.0.0"),
                            cycle_status=data.get("cycle_status", "ERROR"),
                            cycle_error_message=data.get("cycle_error_message") or data.get("failure_reason"),
                            measurements=measurements,
                            temperatures=temperatures,
                            power_readings=power_readings,
                            failure_reason=data.get("failure_reason"),
                        )
                        batch._telemetry_error_message = data.get("cycle_error_message")
                        batches.append(batch)
                    except Exception as e:
                        logger.error(
                            "Actionable DLQ corruption notice: line %d in '%s' is corrupted and cannot be deserialized: %s (Error: %s)",
                            line_no, self.queue_path, line_str, e
                        )

        return batches

    def _rewrite_queue_excluding_unlocked(self, run_ids_to_remove: Set[str]) -> Set[str]:
        """Rewrite queue_path excluding run_ids_to_remove while preserving corrupted lines."""
        temp_path = self.queue_path.with_suffix(".tmp")
        remaining_ids: Set[str] = set()

        with open(self.queue_path, "r", encoding="utf-8") as in_f, open(temp_path, "w", encoding="utf-8") as out_f:
            for line_no, line in enumerate(in_f, start=1):
                line_str = line.strip()
                if not line_str:
                    continue
                try:
                    data = json.loads(line_str)
                    r_id = data.get("run_id")
                    if r_id in run_ids_to_remove:
                        continue
                    out_f.write(line_str + "\n")
                    if r_id:
                        remaining_ids.add(r_id)
                except json.JSONDecodeError as jde:
                    logger.error(
                        "Preserving corrupted line %d during queue rewrite in '%s': %s (Error: %s)",
                        line_no, self.queue_path, line_str, jde,
                    )
                    out_f.write(line_str + "\n")

            out_f.flush()
            os.fsync(out_f.fileno())

        os.replace(temp_path, self.queue_path)
        self._queued_run_ids = remaining_ids
        return remaining_ids

    def acknowledge_replayed_batches(self, successfully_replayed_run_ids: Set[str]):
        """
        Rewrite queue file retaining only un-replayed batches.
        Preserves corrupted lines and un-replayed batches to prevent data loss.
        """
        if not successfully_replayed_run_ids or not self.queue_path.exists():
            return

        with self._lock:
            remaining_ids = self._rewrite_queue_excluding_unlocked(successfully_replayed_run_ids)
            logger.info(
                "Acknowledged %d replayed batches; %d batches remain in queue.",
                len(successfully_replayed_run_ids), len(remaining_ids),
            )

    def quarantine_poison_batches(self, poison_reasons: Dict[str, str]) -> int:
        """
        Move permanently un-replayable batches to a sidecar .poison.jsonl file so they
        never starve valid FIFO batches behind them, while preserving full audit data.
        """
        if not poison_reasons or not self.queue_path.exists():
            return 0

        with self._lock:
            quarantined_count = 0
            self.poison_path.parent.mkdir(parents=True, exist_ok=True)
            with open(self.queue_path, "r", encoding="utf-8") as in_f, open(self.poison_path, "a", encoding="utf-8") as poison_f:
                for line in in_f:
                    line_str = line.strip()
                    if not line_str:
                        continue
                    try:
                        data = json.loads(line_str)
                    except json.JSONDecodeError:
                        continue
                    r_id = data.get("run_id")
                    if r_id in poison_reasons:
                        data["poison_reason"] = poison_reasons[r_id]
                        data["quarantined_at"] = datetime.now(timezone.utc).isoformat()
                        poison_f.write(json.dumps(data, default=_decimal_default) + "\n")
                        quarantined_count += 1
                poison_f.flush()
                os.fsync(poison_f.fileno())

            if quarantined_count > 0:
                remaining_ids = self._rewrite_queue_excluding_unlocked(set(poison_reasons.keys()))
                logger.error(
                    "Quarantined %d poison batch(es) to '%s'; %d batches remain in active queue.",
                    quarantined_count, self.poison_path, len(remaining_ids),
                )
            return quarantined_count
