"""
Project Name: SmartMiniDataCenter
File Name: protocols.py
Purpose: Clean Architecture port interfaces (typing.Protocol) decoupling application
         orchestration (services/) from concrete pyodbc and HTTP adapters.
"""

from datetime import datetime
from typing import Any, ContextManager, Dict, Optional, Protocol

from models.collected_sample import CollectedSample


class LocalCycleServiceProtocol(Protocol):
    """Port for collecting OS-level telemetry on the local host."""

    def execute_cycle(self, collected_at: Optional[datetime] = None) -> CollectedSample: ...


class TargetCollectorProtocol(Protocol):
    """Port for polling telemetry of a remote physical node or virtual machine."""

    host_name: str

    def collect(self, collected_at: Optional[datetime] = None) -> CollectedSample: ...


class VMTargetCollectorProtocol(TargetCollectorProtocol, Protocol):
    """Port for polling telemetry of a Proxmox virtual machine identified by VMID."""

    vmid: int


class ValidationEngineProtocol(Protocol):
    """Port for validating raw CollectedSample cycles against catalog bounds."""

    def sync_metric_rules(self, authoritative_rules: Dict[str, Any]) -> None: ...

    def validate_cycle(self, sample: CollectedSample) -> Any: ...


class TransactionProviderProtocol(Protocol):
    """Port exposing transactional cursor scope for catalog refreshes."""

    def transaction(self) -> ContextManager[Any]: ...


class MetricCatalogProtocol(Protocol):
    """Port for reading and refreshing cached MetricDefinition rules."""

    def is_stale(self) -> bool: ...

    def refresh_from_database(self, cursor: Any) -> bool: ...

    def get_validation_rules(self) -> Dict[str, Any]: ...


class PersistenceWriterProtocol(Protocol):
    """Port for persisting validated telemetry cycles and replaying queued batches."""

    catalog: MetricCatalogProtocol
    tx_mgr: TransactionProviderProtocol

    def persist_reading(self, reading: Any) -> Optional[int]: ...

    def replay_queued_batches(self, max_batches: Optional[int] = None) -> int: ...


class ClosableProtocol(Protocol):
    """Port for releasing underlying transport sessions cleanly."""

    def close(self) -> None: ...
