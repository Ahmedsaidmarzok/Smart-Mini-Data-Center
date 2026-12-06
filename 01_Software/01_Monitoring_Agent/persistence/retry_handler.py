"""
Project Name: SmartMiniDataCenter
File Name: retry_handler.py
Related SCRUM ID: SCRUM-24
Purpose: SQL Server exception classifier and exponential backoff retry handler for transient database errors.
Main Responsibilities:
    - Inspect database exceptions to classify errors into transient (retryable) vs permanent (non-retryable).
    - Handle SQL Server deadlocks (1205), query timeouts (-2/258/HYT00), and link failures (08S01).
    - Immediately abort retry loops on permanent constraint violations (2627, 2601, 547).
    - Provide bounded exponential backoff retry orchestration with jitter.
Related Modules or Dependencies:
    - time, random, logging, typing
Related SCRUM Tickets:
    - SCRUM-23 (Metric Collection): Upstream cycle scheduler.
    - SCRUM-25 (Validation Engine): Provides validated telemetry batches.
    - SCRUM-26 (Test Fixtures): Simulates transient and permanent database exceptions.
"""

import logging
import random
import time
from typing import Callable, Optional, Set, TypeVar

logger = logging.getLogger(__name__)

T = TypeVar("T")

# SQL Server error numbers that represent transient conditions
TRANSIENT_SQL_SERVER_ERRORS: Set[int] = {
    1205,   # Deadlock victim
    -2,     # Client query timeout
    258,    # Query timeout expired
    233,    # Connection initialized but server closed pipe
    10054,  # Connection reset by peer
    4060,   # Database currently unavailable / in failover
    10928,  # Resource limit reached
    10929,  # Resource governance throttle
}

# ODBC SQLSTATE codes that represent transient conditions
TRANSIENT_SQLSTATES: Set[str] = {
    "08S01",  # Communication link failure
    "40001",  # Serialization failure / transaction deadlock
    "HYT00",  # Timeout expired
    "HYT01",  # Connection timeout expired
}

# Permanent SQL Server errors that MUST NOT be retried
PERMANENT_SQL_SERVER_ERRORS: Set[int] = {
    2627,   # Violation of UNIQUE/PRIMARY KEY constraint
    2601,   # Cannot insert duplicate key row in object with unique index
    547,    # CHECK or FOREIGN KEY constraint violation
    207,    # Invalid column name
    208,    # Invalid object name
    245,    # Conversion failed when converting syntax
    2628,   # String or binary data would be truncated (SQL Server 2019+)
    8114,   # Error converting data type
    8115,   # Arithmetic overflow error converting expression to data type
    8152,   # String or binary data would be truncated
    51002,  # TR_PowerReading_PhysicalOnly
    52013,  # TR_Measurement_ValidateMetricRange
}


class RetryHandler:
    """Bounded retry policy with exponential backoff for transient SQL Server operations."""

    def __init__(
        self,
        max_retries: int = 3,
        base_delay_seconds: float = 0.5,
        max_delay_seconds: float = 5.0,
        backoff_factor: float = 2.0,
        jitter: bool = True,
    ):
        self.max_retries = max_retries
        self.base_delay = base_delay_seconds
        self.max_delay = max_delay_seconds
        self.backoff_factor = backoff_factor
        self.jitter = jitter

    @staticmethod
    def is_permanent_sql_error(exc: Exception) -> bool:
        """Return True if exc is an explicit non-retryable SQL integrity/schema error."""
        args = getattr(exc, "args", ())
        exc_str = str(exc)

        if args and isinstance(args[0], str):
            sqlstate = args[0].strip()
            if sqlstate in ("23000", "42000", "42S02", "42S22"):
                return True

        for perm_code in PERMANENT_SQL_SERVER_ERRORS:
            if f"[{perm_code}]" in exc_str or f"Error {perm_code}" in exc_str:
                return True

        return False

    @staticmethod
    def is_transient(exc: Exception) -> bool:
        """
        Determine whether an exception represents a transient, retryable database condition.
        DatabaseConnectionError fails fast so unreachable SQL Server routes directly to DLQ.
        """
        if type(exc).__name__ == "DatabaseConnectionError":
            return False

        args = getattr(exc, "args", ())
        exc_str = str(exc)

        if args and isinstance(args[0], str):
            sqlstate = args[0].strip()
            if sqlstate in TRANSIENT_SQLSTATES:
                return True
            if sqlstate in ("23000", "42000", "42S02", "42S22"):
                return False

        for perm_code in PERMANENT_SQL_SERVER_ERRORS:
            if f"[{perm_code}]" in exc_str or f"Error {perm_code}" in exc_str:
                return False

        for trans_code in TRANSIENT_SQL_SERVER_ERRORS:
            if f"[{trans_code}]" in exc_str or f"Error {trans_code}" in exc_str:
                return True

        lower_msg = exc_str.lower()
        if any(term in lower_msg for term in ("deadlock", "timeout expired", "communication link failure", "forcibly closed")):
            return True

        return False

    def calculate_delay(self, attempt: int) -> float:
        """Calculate exponential backoff delay with optional random jitter."""
        delay = self.base_delay * (self.backoff_factor ** attempt)
        delay = min(delay, self.max_delay)
        if self.jitter:
            delay = delay * (0.5 + random.random() * 0.5)
        return delay

    def execute(self, operation: Callable[..., T], *args, **kwargs) -> T:
        """
        Execute an operation with bounded retries on transient errors.
        Permanent errors or exhaustion of retries re-raise the exception.
        """
        last_exception: Optional[Exception] = None

        for attempt in range(self.max_retries + 1):
            try:
                return operation(*args, **kwargs)
            except Exception as e:
                last_exception = e
                if not self.is_transient(e):
                    logger.error("Permanent SQL failure encountered (attempt %d/%d): %s", attempt + 1, self.max_retries + 1, e)
                    raise

                if attempt >= self.max_retries:
                    logger.error("Exhausted all %d retries on transient SQL error: %s", self.max_retries, e)
                    raise

                sleep_time = self.calculate_delay(attempt)
                logger.warning(
                    "Transient SQL error on attempt %d/%d (%s). Retrying in %.2fs...",
                    attempt + 1, self.max_retries + 1, e, sleep_time
                )
                time.sleep(sleep_time)

        if last_exception is not None:
            raise last_exception
        raise RuntimeError("Retry loop exited abnormally.")
