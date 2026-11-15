"""
Project Name: SmartMiniDataCenter
File Name: SCRUM-24_Transaction_Manager.py
Related SCRUM ID: SCRUM-24
Purpose: Connection and transaction context manager providing atomic execution, commit, and rollback guarantees.
Main Responsibilities:
    - Manage SQL Server connection lifecycle via pyodbc or mock connection factories.
    - Guarantee atomic transactions with autocommit=False.
    - Provide context manager wrapping operations: automatic commit on success, rollback on failure.
    - Prevent credential leaks in logs and representations.
    - Ensure connections and cursors are cleanly closed on termination.
Related Modules or Dependencies:
    - contextlib, logging, typing, pyodbc (optional runtime)
Related SCRUM Tickets:
    - SCRUM-23 (Metric Collection): Upstream cycle metadata.
    - SCRUM-25 (Validation Engine): Provides validated batch inputs.
    - SCRUM-26 (Test Fixtures): Provides mock database connection fixtures.
"""

from contextlib import contextmanager
import logging
from typing import Any, Callable, Generator, Optional

logger = logging.getLogger(__name__)


class DatabaseConnectionError(RuntimeError):
    """Raised when establishing a connection to SQL Server fails."""
    pass


class TransactionManager:
    """Manages transactional boundaries and connection lifecycles for SQL Server."""

    def __init__(
        self,
        connection_string: Optional[str] = None,
        connection_factory: Optional[Callable[[], Any]] = None,
        timeout: int = 15,
        login_timeout: int = 15,
    ):
        self._connection_string = connection_string
        self._connection_factory = connection_factory
        self.timeout = timeout
        self.login_timeout = login_timeout

    def get_connection(self) -> Any:
        """
        Obtain a live or mocked database connection.
        If a custom connection_factory is provided, calls it; otherwise imports pyodbc.
        """
        if self._connection_factory is not None:
            return self._connection_factory()

        if not self._connection_string:
            raise DatabaseConnectionError("No connection string or connection factory configured.")

        try:
            import pyodbc
            conn = pyodbc.connect(
                self._connection_string,
                autocommit=False,
                timeout=self.timeout,
                login_timeout=self.login_timeout,
            )
            return conn
        except ImportError:
            raise DatabaseConnectionError("pyodbc is not installed and no mock connection factory was provided.")
        except Exception as e:
            raise DatabaseConnectionError(f"Failed to connect to SQL Server: {str(e)}")

    @contextmanager
    def transaction(self) -> Generator[Any, None, None]:
        """
        Context manager providing atomic transaction execution.
        Yields an active database cursor.
        Commits on successful completion; rolls back completely on any exception.
        """
        conn = self.get_connection()
        cursor = conn.cursor()
        try:
            yield cursor
            conn.commit()
            logger.debug("Transaction committed successfully.")
        except Exception as e:
            logger.error("Transaction failed with exception (%s); executing rollback.", e)
            try:
                conn.rollback()
            except Exception as rb_ex:
                logger.error("Error during transaction rollback: %s", rb_ex)
            raise
        finally:
            try:
                cursor.close()
            except Exception:
                pass
            try:
                conn.close()
            except Exception:
                pass
