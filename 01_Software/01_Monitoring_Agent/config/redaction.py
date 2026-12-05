"""
Project Name: SmartMiniDataCenter
File Name: redaction.py
Purpose: Centralized credential and token secret redaction helpers for logs,
         string representations, dead-letter queue payloads, and CLI summaries.
"""

import re
from typing import Optional, Sequence

_SECRET_KV_PATTERN = re.compile(r"(?i)(pwd|password)\s*=\s*[^;]*")
_PVE_TOKEN_PATTERN = re.compile(r"(PVEAPIToken\s*=\s*[^=\s]+\s*=\s*)([^\s,;\"']+)")


def mask_secret_value(value: Optional[str]) -> Optional[str]:
    """Return '***MASKED***' for non-empty secret strings while preserving None and ''."""
    if value is None:
        return None
    if not value:
        return ""
    return "***MASKED***"


def mask_connection_secrets(
    text: str,
    extra_secrets: Sequence[Optional[str]] = (),
) -> str:
    """Mask ODBC PWD/Password parameters, PVEAPIToken secrets, and any explicit secret values."""
    masked = _SECRET_KV_PATTERN.sub(lambda m: f"{m.group(1)}=***MASKED***", text)
    masked = _PVE_TOKEN_PATTERN.sub(r"\1***MASKED***", masked)
    for secret in extra_secrets:
        if secret:
            masked = masked.replace(secret, "***MASKED***")
    return masked
