"""
Project Name: SmartMiniDataCenter
File Name: connection_string.py
Purpose: Microsoft ODBC Driver 18 connection string construction and validation
         for SQL Server on Linux/Windows without hardcoding localhost.
"""

from typing import TYPE_CHECKING, Optional

from config.agent_config import ConfigurationError

if TYPE_CHECKING:
    from config.agent_config import AgentConfig


def quote_odbc_value(value: str) -> str:
    """Wrap ODBC values containing special delimiter characters in braces per Microsoft ODBC rules."""
    if any(ch in value for ch in (";", "{", "}")):
        return "{" + value.replace("}", "}}") + "}"
    return value


def build_sql_connection_string(
    host: str,
    database: str,
    auth_mode: str = "SQL_AUTH",
    username: Optional[str] = None,
    password: Optional[str] = None,
    port: Optional[int] = 1433,
    driver: str = "ODBC Driver 18 for SQL Server",
    encrypt: str = "yes",
    trust_server_certificate: str = "yes",
) -> str:
    """Build a parameterized pyodbc connection string for SQL Server (`SERVER=host,port`)."""
    clean_host = (host or "").strip()
    clean_db = (database or "").strip()
    clean_driver = (driver or "").strip()
    if not clean_host:
        raise ConfigurationError("SQL_SERVER_HOST must not be empty when building SQL connection string.")
    if not clean_db:
        raise ConfigurationError("SQL_SERVER_DATABASE must not be empty.")
    if not clean_driver:
        raise ConfigurationError("SQL_SERVER_DRIVER must not be empty.")
    for label, field_val in (("host", clean_host), ("database", clean_db), ("driver", clean_driver)):
        if ";" in field_val:
            raise ConfigurationError(f"SQL Server {label} must not contain ';'.")

    driver_expr = (
        clean_driver
        if (clean_driver.startswith("{") and clean_driver.endswith("}"))
        else f"{{{clean_driver}}}"
    )
    if (
        port is not None
        and port > 0
        and "," not in clean_host
        and "\\" not in clean_host
        and "(localdb)" not in clean_host.lower()
    ):
        server_expr = f"{clean_host},{port}"
    else:
        server_expr = clean_host

    parts = [
        f"DRIVER={driver_expr}",
        f"SERVER={server_expr}",
        f"DATABASE={clean_db}",
    ]

    normalized_auth = (auth_mode or "SQL_AUTH").strip().upper()
    if normalized_auth in ("SQL_AUTH", "SQL", "SQLSERVER"):
        if not username or not username.strip():
            raise ConfigurationError("SQL_SERVER_USERNAME is required when SQL_SERVER_AUTH_MODE=SQL_AUTH.")
        if password is None or password == "":
            raise ConfigurationError("SQL_SERVER_PASSWORD is required when SQL_SERVER_AUTH_MODE=SQL_AUTH.")
        parts.append(f"UID={quote_odbc_value(username.strip())}")
        parts.append(f"PWD={quote_odbc_value(password)}")
    elif normalized_auth in ("WINDOWS_AUTH", "WINDOWS", "TRUSTED"):
        parts.append("Trusted_Connection=yes")
    else:
        raise ConfigurationError(
            f"Unsupported SQL_SERVER_AUTH_MODE {auth_mode!r}; expected 'SQL_AUTH' or 'WINDOWS_AUTH'."
        )

    if encrypt and encrypt.strip():
        parts.append(f"Encrypt={encrypt.strip()}")
    if trust_server_certificate and trust_server_certificate.strip():
        parts.append(f"TrustServerCertificate={trust_server_certificate.strip()}")

    return ";".join(parts) + ";"


def resolve_sql_connection_string(config: "AgentConfig") -> Optional[str]:
    """Return explicit connection string or assemble one from structured SQL Server settings."""
    if config.sql_connection_string and config.sql_connection_string.strip():
        return config.sql_connection_string.strip()
    if config.sql_server_host and config.sql_server_host.strip():
        return build_sql_connection_string(
            host=config.sql_server_host,
            database=config.sql_server_database,
            auth_mode=config.sql_server_auth_mode,
            username=config.sql_server_username,
            password=config.sql_server_password,
            port=config.sql_server_port,
            driver=config.sql_server_driver,
            encrypt=config.sql_server_encrypt,
            trust_server_certificate=config.sql_server_trust_server_certificate,
        )
    return None
