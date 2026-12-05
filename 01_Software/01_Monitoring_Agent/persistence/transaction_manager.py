"""
Project Name: SmartMiniDataCenter
File Name: transaction_manager.py
Purpose: Connection and transaction context manager providing atomic execution,
         commit, rollback, and credential-redacted error reporting.
"""

from contextlib import contextmanager
import logging
from typing import Any, Callable, Generator, Optional

from config.redaction import mask_connection_secrets

logger = logging.getLogger(__name__)


class DatabaseConnectionError(RuntimeError):
    """Raised when establishing a connection to SQL Server fails."""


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

    def __repr__(self) -> str:
        conn_display = "***MASKED***" if self._connection_string else None
        return (
            f"TransactionManager(connection_string={conn_display}, "
            f"has_factory={self._connection_factory is not None}, "
            f"timeout={self.timeout}, login_timeout={self.login_timeout})"
        )

    def get_connection(self) -> Any:
        """Obtain a live pyodbc connection or custom connection_factory connection."""
        if self._connection_factory is not None:
            return self._connection_factory()

        if not self._connection_string:
            raise DatabaseConnectionError("No connection string or connection factory configured.")

        try:
            import pyodbc

            return pyodbc.connect(
                self._connection_string,
                autocommit=False,
                timeout=self.timeout,
                login_timeout=self.login_timeout,
            )
        except ImportError as exc:
            raise DatabaseConnectionError(
                "pyodbc is not installed and no mock connection factory was provided."
            ) from exc
        except Exception as exc:
            raise DatabaseConnectionError(
                f"Failed to connect to SQL Server: {mask_connection_secrets(str(exc))}"
            ) from exc

    @contextmanager
    def transaction(self) -> Generator[Any, None, None]:
        """Yield an active cursor; commit on success or roll back completely on exception."""
        conn = self.get_connection()
        cursor = conn.cursor()
        try:
            yield cursor
            conn.commit()
            logger.debug("Transaction committed successfully.")
        except Exception as exc:
            logger.error("Transaction failed with exception (%s); executing rollback.", exc)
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
