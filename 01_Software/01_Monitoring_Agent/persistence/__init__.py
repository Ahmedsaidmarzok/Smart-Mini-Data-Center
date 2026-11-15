"""Package persistence initialization for Monitoring Agent."""

import sys
from pathlib import Path
import importlib.util

def _load_module(module_name: str, file_name: str):
    file_path = Path(__file__).parent / file_name
    spec = importlib.util.spec_from_file_location(module_name, file_path)
    if spec is None or spec.loader is None:
        raise ImportError(f"Could not load {file_name} from {file_path}")
    mod = importlib.util.module_from_spec(spec)

    # Register both unqualified and package-qualified names
    sys.modules[module_name] = mod
    sys.modules[f"{__name__}.{module_name}"] = mod

    spec.loader.exec_module(mod)
    return mod

_catalog_mod = _load_module("SCRUM_24_Metric_Catalog", "SCRUM-24_Metric_Catalog.py")
_retry_mod = _load_module("SCRUM_24_Retry_Handler", "SCRUM-24_Retry_Handler.py")
_queue_mod = _load_module("SCRUM_24_Queue_Manager", "SCRUM-24_Queue_Manager.py")
_tx_mod = _load_module("SCRUM_24_Transaction_Manager", "SCRUM-24_Transaction_Manager.py")
_writer_mod = _load_module("SCRUM_24_SQL_Server_Writer", "SCRUM-24_SQL_Server_Writer.py")

MetricCatalog = _catalog_mod.MetricCatalog
MetricDefinitionRecord = _catalog_mod.MetricDefinitionRecord
CatalogState = _catalog_mod.CatalogState
MetricCatalogExpiredError = _catalog_mod.MetricCatalogExpiredError
MetricDefinitionConflictError = _catalog_mod.MetricDefinitionConflictError
RetryHandler = _retry_mod.RetryHandler
QueueManager = _queue_mod.QueueManager
TransactionManager = _tx_mod.TransactionManager
DatabaseConnectionError = _tx_mod.DatabaseConnectionError
SQLServerWriter = _writer_mod.SQLServerWriter
HostNotFoundError = _writer_mod.HostNotFoundError
VMHostPowerViolationError = _writer_mod.VMHostPowerViolationError
PayloadConflictError = _writer_mod.PayloadConflictError
RetryableMetricCatalogError = _writer_mod.RetryableMetricCatalogError
MetricResolutionError = _writer_mod.MetricResolutionError

__all__ = [
    "MetricCatalog",
    "MetricDefinitionRecord",
    "CatalogState",
    "MetricCatalogExpiredError",
    "MetricDefinitionConflictError",
    "RetryHandler",
    "QueueManager",
    "TransactionManager",
    "DatabaseConnectionError",
    "SQLServerWriter",
    "HostNotFoundError",
    "VMHostPowerViolationError",
    "PayloadConflictError",
    "RetryableMetricCatalogError",
    "MetricResolutionError",
]
