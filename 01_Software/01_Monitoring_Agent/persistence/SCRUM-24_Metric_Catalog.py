"""
Project Name: SmartMiniDataCenter
File Name: SCRUM-24_Metric_Catalog.py
Related SCRUM ID: SCRUM-24
Purpose: Thread-safe authoritative MetricDefinition catalog caching and lifecycle manager.
Main Responsibilities:
    - Query SQL Server dbo.MetricDefinition for active metrics, bounds, and IDs.
    - Cache metric metadata in-memory with a configurable Time-To-Live (TTL).
    - Provide stale-while-revalidate resilience when SQL Server is temporarily unavailable.
    - Fall back to authoritative seeded catalog rules on cold start if database is unreachable.
    - Enforce maximum permitted cache age and raise MetricCatalogExpiredError when exceeded.
    - Provide explicit state transparency (AUTHORITATIVE_FRESH, AUTHORITATIVE_STALE, COLD_SEED_FALLBACK, EXPIRED).
Related Modules or Dependencies:
    - time, logging, typing, decimal, threading, validation.SCRUM-25_Metric_Validator
Related SCRUM Tickets:
    - SCRUM-23 (Metric Collection): Validates collected metrics against catalog.
    - SCRUM-25 (Validation Engine): Consumes authoritative MinValid/MaxValid bounds.
    - SCRUM-26 (Test Fixtures): Provides mocked catalog state for tests.
"""

from dataclasses import dataclass
from decimal import Decimal
from enum import Enum
import logging
import threading
import time
from typing import Any, Dict, Optional

from validation.SCRUM_25_Metric_Validator import MetricRule, SEEDED_METRIC_RULES

logger = logging.getLogger(__name__)


class CatalogState(str, Enum):
    COLD_SEED_FALLBACK = "COLD_SEED_FALLBACK"
    AUTHORITATIVE_FRESH = "AUTHORITATIVE_FRESH"
    AUTHORITATIVE_STALE = "AUTHORITATIVE_STALE"
    EXPIRED = "EXPIRED"


class MetricCatalogExpiredError(RuntimeError):
    """Raised when MetricCatalog cache age exceeds max permitted stale duration without DB refresh."""
    pass


class MetricDefinitionConflictError(ValueError):
    """Raised when MetricDefinition records contain conflicting or corrupted definitions."""
    pass


@dataclass(frozen=True)
class MetricDefinitionRecord:
    """Immutable representation of a cached dbo.MetricDefinition row."""
    metric_id: Optional[int]
    metric_code: str
    display_name: str
    category: str
    unit: str
    value_type: str
    min_valid: Optional[float]
    max_valid: Optional[float]
    is_active: bool = True


class MetricCatalog:
    """Authoritative caching resolver for dbo.MetricDefinition."""

    def __init__(self, ttl_seconds: float = 300.0, max_stale_age_seconds: float = 3600.0):
        self.ttl_seconds = ttl_seconds
        self.max_stale_age_seconds = max_stale_age_seconds
        self._lock = threading.Lock()
        self._last_refresh_time: float = 0.0
        self._cache_by_code: Dict[str, MetricDefinitionRecord] = {}
        self._cache_by_id: Dict[int, MetricDefinitionRecord] = {}
        self._state: CatalogState = CatalogState.COLD_SEED_FALLBACK

        # Pre-seed cold cache with domain validation rules (MetricId remains None until DB load)
        self._initialize_cold_fallback()

    def _initialize_cold_fallback(self):
        """
        Initialize cold-start fallback cache from authoritative domain rules.
        CRITICAL ARCHITECTURAL GUARANTEE:
        Only domain validation rules (MinValid, MaxValid, ValueType) are known offline.
        Surrogate primary key MetricId is strictly NOT known until loaded from SQL Server.
        Guessed or synthetic MetricId values are NEVER generated.
        """
        baseline_seed_map = {
            "CPU_PERCENT": ("CPU", "%", "DECIMAL", 0.0, 100.0),
            "RAM_PERCENT": ("RAM", "%", "DECIMAL", 0.0, 100.0),
            "DISK_PERCENT": ("DISK", "%", "DECIMAL", 0.0, 100.0),
            "NET_SENT_BYTES": ("NETWORK", "Bytes", "COUNTER", 0.0, None),
            "NET_RECV_BYTES": ("NETWORK", "Bytes", "COUNTER", 0.0, None),
            "GPU_PERCENT": ("GPU", "%", "DECIMAL", 0.0, 100.0),
            "GPU_MEM_PERCENT": ("GPU", "%", "DECIMAL", 0.0, 100.0),
        }
        for code, (cat, unit, v_type, min_v, max_v) in baseline_seed_map.items():
            record = MetricDefinitionRecord(
                metric_id=None,  # Strictly None before authoritative SQL Server load!
                metric_code=code,
                display_name=code,
                category=cat,
                unit=unit,
                value_type=v_type,
                min_valid=min_v,
                max_valid=max_v,
                is_active=True,
            )
            self._cache_by_code[code] = record
        self._state = CatalogState.COLD_SEED_FALLBACK

    @property
    def state(self) -> CatalogState:
        """Return the current catalog state with explicit staleness calculation."""
        with self._lock:
            if self._state == CatalogState.COLD_SEED_FALLBACK:
                return CatalogState.COLD_SEED_FALLBACK
            age = time.time() - self._last_refresh_time
            if age > self.max_stale_age_seconds:
                return CatalogState.EXPIRED
            if age > self.ttl_seconds:
                return CatalogState.AUTHORITATIVE_STALE
            return CatalogState.AUTHORITATIVE_FRESH

    def is_stale(self) -> bool:
        """Check if the in-memory cache has exceeded its TTL or is running on cold fallback."""
        with self._lock:
            if self._state == CatalogState.COLD_SEED_FALLBACK:
                return True
            return (time.time() - self._last_refresh_time) > self.ttl_seconds

    def refresh_from_database(self, cursor: Any) -> bool:
        """
        Query SQL Server dbo.MetricDefinition and refresh local cache.
        :param cursor: Active database cursor.
        :return: True if refresh succeeded, False otherwise.
        """
        query = """
            SELECT MetricId, MetricCode, DisplayName, Category, Unit, ValueType, MinValid, MaxValid, IsActive
            FROM dbo.MetricDefinition
            WHERE IsActive = 1;
        """
        try:
            cursor.execute(query)
            rows = cursor.fetchall()
            if not rows:
                logger.warning("dbo.MetricDefinition returned 0 active rows; retaining existing cache.")
                return False

            new_by_code: Dict[str, MetricDefinitionRecord] = {}
            new_by_id: Dict[int, MetricDefinitionRecord] = {}

            for row in rows:
                if len(row) < 9:
                    raise MetricDefinitionConflictError(f"Incomplete MetricDefinition row received: {row}")

                m_id = int(row[0])
                code = str(row[1]).strip()

                if code in new_by_code:
                    raise MetricDefinitionConflictError(f"Duplicate MetricCode '{code}' discovered in dbo.MetricDefinition.")

                min_v = float(row[6]) if row[6] is not None else None
                max_v = float(row[7]) if row[7] is not None else None

                if min_v is not None and max_v is not None and min_v > max_v:
                    raise MetricDefinitionConflictError(f"Metric '{code}' has invalid bounds: MinValid ({min_v}) > MaxValid ({max_v}).")

                record = MetricDefinitionRecord(
                    metric_id=m_id,
                    metric_code=code,
                    display_name=str(row[2]),
                    category=str(row[3]),
                    unit=str(row[4]),
                    value_type=str(row[5]),
                    min_valid=min_v,
                    max_valid=max_v,
                    is_active=bool(row[8]),
                )
                new_by_code[code] = record
                new_by_id[m_id] = record

            with self._lock:
                self._cache_by_code = new_by_code
                self._cache_by_id = new_by_id
                self._last_refresh_time = time.time()
                self._state = CatalogState.AUTHORITATIVE_FRESH

            logger.info("Successfully refreshed MetricCatalog from SQL Server (%d active metrics).", len(new_by_code))
            return True

        except Exception as e:
            logger.warning("Failed to refresh MetricCatalog from database (%s); using fallback/stale cache.", e)
            return False

    def get_metric_id(self, metric_code: str) -> Optional[int]:
        """
        Look up the authoritative MetricId for a given MetricCode.
        Returns None if catalog has not yet been loaded from SQL Server (cold start),
        preventing ingestion with synthetic or guessed IDs.
        """
        curr_state = self.state
        if curr_state == CatalogState.EXPIRED:
            raise MetricCatalogExpiredError(
                f"MetricCatalog cache age ({time.time() - self._last_refresh_time:.1f}s) exceeded "
                f"maximum allowed stale threshold ({self.max_stale_age_seconds}s) without database connectivity."
            )
        if curr_state == CatalogState.COLD_SEED_FALLBACK:
            # Strictly NEVER generate or substitute synthetic MetricId values before database load!
            return None

        with self._lock:
            record = self._cache_by_code.get(metric_code)
            return record.metric_id if record else None

    def get_metric_record(self, metric_code: str) -> Optional[MetricDefinitionRecord]:
        """Look up full MetricDefinitionRecord for a given MetricCode."""
        with self._lock:
            return self._cache_by_code.get(metric_code)

    def get_validation_rules(self) -> Dict[str, MetricRule]:
        """Export current cached bounds as validation MetricRule dictionary."""
        with self._lock:
            rules: Dict[str, MetricRule] = {}
            for code, rec in self._cache_by_code.items():
                rules[code] = MetricRule(
                    value_type=rec.value_type,
                    min_valid=rec.min_valid,
                    max_valid=rec.max_valid,
                )
            return rules
