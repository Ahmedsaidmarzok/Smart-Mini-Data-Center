"""
Project Name: SmartMiniDataCenter
File Name: proxmox_client.py
Related SCRUM ID: SCRUM-23
Purpose: Lightweight, read-only Proxmox VE REST API client using PVEAPIToken authentication.
Main Responsibilities:
    - Authenticate requests with Proxmox VE read-only API tokens (PVEAPIToken header).
    - Query node runtime status (/nodes/{node}/status) and active storage (/nodes/{node}/storage).
    - Query QEMU VM runtime status (/nodes/{node}/qemu/{vmid}/status/current).
    - Query optional QEMU Guest Agent filesystem telemetry (/nodes/{node}/qemu/{vmid}/agent/get-fsinfo).
    - Mask sensitive token secrets in string representations and error logs.
Related Modules or Dependencies:
    - logging, urllib3, typing, requests
Related SCRUM Tickets:
    - SCRUM-23 (Metric Collection): Telemetry source for Physical Proxmox host and VMs 100/101/102.
    - SCRUM-24 (SQL Server Persistence): Provides raw telemetry fed into validation and SQL writer.
"""

import logging
from typing import Any, Dict, List, Optional, Union

import requests
from requests.packages import urllib3  # type: ignore[attr-defined]

from config.redaction import mask_connection_secrets

logger = logging.getLogger(__name__)


class ProxmoxAPIError(RuntimeError):
    """Raised when a Proxmox VE REST API request fails or returns unexpected structure."""
    pass


class ProxmoxAPIClient:
    """Thread-safe HTTP client for querying read-only Proxmox VE 8.x/9.x REST endpoints."""

    def __init__(
        self,
        host: str,
        port: int = 8006,
        token_id: str = "",
        token_secret: str = "",
        verify_ssl: Union[bool, str] = False,
        timeout_seconds: float = 5.0,
    ):
        if not host or not host.strip():
            raise ValueError("PROXMOX_HOST must not be empty.")
        if not token_id or not token_id.strip():
            raise ValueError("PROXMOX_TOKEN_ID must not be empty.")
        if not token_secret or not token_secret.strip():
            raise ValueError("PROXMOX_TOKEN_SECRET must not be empty.")

        self.host = host.strip()
        self.port = int(port)
        self.token_id = token_id.strip()
        self._token_secret = token_secret.strip()
        self.verify_ssl = verify_ssl
        self.timeout_seconds = float(timeout_seconds)
        self.base_url = f"https://{self.host}:{self.port}/api2/json"

        if self.verify_ssl is False:
            urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)
            logger.debug("ProxmoxAPIClient configured with TLS verification disabled for '%s'.", self.host)

        self._session = requests.Session()
        self._session.headers.update(
            {
                "Authorization": f"PVEAPIToken={self.token_id}={self._token_secret}",
                "Accept": "application/json",
            }
        )

    def __repr__(self) -> str:
        return (
            f"ProxmoxAPIClient(host='{self.host}', port={self.port}, "
            f"token_id='{self.token_id}', token_secret='***MASKED***', "
            f"verify_ssl={self.verify_ssl!r})"
        )

    def close(self) -> None:
        """Close the underlying HTTP session."""
        try:
            self._session.close()
        except Exception:
            pass

    def _get(self, path: str) -> Any:
        """Execute HTTP GET against /api2/json{path} and return payload['data']."""
        url = f"{self.base_url}/{path.lstrip('/')}"
        try:
            resp = self._session.get(
                url,
                verify=self.verify_ssl,
                timeout=self.timeout_seconds,
            )
            resp.raise_for_status()
            payload = resp.json()
            if not isinstance(payload, dict) or "data" not in payload:
                raise ProxmoxAPIError(f"Malformed Proxmox JSON payload from '{path}'.")
            return payload["data"]
        except ProxmoxAPIError:
            raise
        except Exception as e:
            safe_msg = mask_connection_secrets(str(e), extra_secrets=(self._token_secret,))
            raise ProxmoxAPIError(f"Proxmox API GET '{path}' failed: {safe_msg}") from e

    def get_node_status(self, node: str) -> Dict[str, Any]:
        """Fetch /nodes/{node}/status runtime metrics (cpu, memory, rootfs, uptime)."""
        data = self._get(f"nodes/{node}/status")
        if not isinstance(data, dict):
            raise ProxmoxAPIError(f"Expected dict from /nodes/{node}/status, got {type(data).__name__}.")
        return data

    def get_node_storage(self, node: str) -> List[Dict[str, Any]]:
        """Fetch /nodes/{node}/storage storage pools list."""
        data = self._get(f"nodes/{node}/storage")
        if not isinstance(data, list):
            raise ProxmoxAPIError(f"Expected list from /nodes/{node}/storage, got {type(data).__name__}.")
        return data

    def get_vm_status(self, node: str, vmid: int) -> Dict[str, Any]:
        """Fetch /nodes/{node}/qemu/{vmid}/status/current runtime status."""
        data = self._get(f"nodes/{node}/qemu/{vmid}/status/current")
        if not isinstance(data, dict):
            raise ProxmoxAPIError(f"Expected dict from /nodes/{node}/qemu/{vmid}/status/current.")
        return data

    def get_vm_fsinfo(self, node: str, vmid: int) -> Optional[List[Dict[str, Any]]]:
        """
        Query optional QEMU Guest Agent filesystem usage (/nodes/{node}/qemu/{vmid}/agent/get-fsinfo).
        Returns None cleanly when QEMU Guest Agent is disabled, not running, or unsupported.
        """
        try:
            data = self._get(f"nodes/{node}/qemu/{vmid}/agent/get-fsinfo")
            if isinstance(data, dict) and isinstance(data.get("result"), list):
                return data["result"]
            if isinstance(data, list):
                return data
            return None
        except ProxmoxAPIError as e:
            logger.debug("QEMU Guest Agent get-fsinfo unavailable for VM %d on node '%s': %s", vmid, node, e)
            return None
