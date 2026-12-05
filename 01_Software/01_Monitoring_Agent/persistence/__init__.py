"""SQL Server persistence, catalog, retry, dead-letter queue, and ODBC connection exports."""

from persistence.connection_string import (
    build_sql_connection_string,
    quote_odbc_value,
    resolve_sql_connection_string,
)
from persistence.metric_catalog import (
    CatalogState,
    MetricCatalog,
    MetricCatalogExpiredError,
    MetricDefinitionConflictError,
    MetricDefinitionRecord,
)
from persistence.queue_manager import QueueManager
from persistence.retry_handler import RetryHandler
from persistence.sql_server_writer import (
    CycleIdempotencyChecker,
    HostNotFoundError,
    HostResolver,
    MetricResolutionError,
    PayloadConflictError,
    RetryableMetricCatalogError,
    SQLServerWriter,
    VMHostPowerViolationError,
)
from persistence.transaction_manager import DatabaseConnectionError, TransactionManager

__all__ = [
    "CatalogState",
    "CycleIdempotencyChecker",
    "DatabaseConnectionError",
    "HostNotFoundError",
    "HostResolver",
    "MetricCatalog",
    "MetricCatalogExpiredError",
    "MetricDefinitionConflictError",
    "MetricDefinitionRecord",
    "MetricResolutionError",
    "PayloadConflictError",
    "QueueManager",
    "RetryHandler",
    "RetryableMetricCatalogError",
    "SQLServerWriter",
    "TransactionManager",
    "VMHostPowerViolationError",
    "build_sql_connection_string",
    "quote_odbc_value",
    "resolve_sql_connection_string",
]
