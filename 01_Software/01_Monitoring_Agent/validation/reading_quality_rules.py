"""
Project Name: SmartMiniDataCenter
File Name: reading_quality_rules.py
Related SCRUM ID: SCRUM-25
Purpose: Authoritative definitions of quality states, bounds, matrix combinations, and tolerances.
Main Responsibilities:
    - Define allowed Quality enumerations per database table.
    - Define closed (PowerScope, TelemetrySource, CalculationMethod) mapping matrix.
    - Define numerical boundary constants and decimal precision rules.
    - Provide utility functions for finite float and decimal conversion.
Related Modules or Dependencies:
    - math, decimal, typing
Related SCRUM Tickets:
    - SCRUM-23 (Metric Collection): Upstream raw data producer.
    - SCRUM-24 (SQL Server Persistence): Enforces database CHECK constraints on persisted data.
    - SCRUM-26 (Test Fixtures): Tests valid and invalid quality transitions.
"""

import math
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from typing import Dict, Optional, Set, Tuple

# Database Quality Enumerations
MEASUREMENT_QUALITIES: Set[str] = {"OK", "MISSING", "INVALID"}
TEMPERATURE_QUALITIES: Set[str] = {"OK", "MISSING", "INVALID", "UNSUPPORTED"}
POWER_QUALITIES: Set[str] = {"OK", "MISSING", "INVALID"}  # UNSUPPORTED strictly forbidden in PowerReading

# Database Scope & Source Enumerations
COMPONENT_TYPES: Set[str] = {"CPU", "GPU", "DISK", "MOTHERBOARD", "OTHER"}
POWER_SCOPES: Set[str] = {"CPU_PACKAGE", "GPU", "CPU_ESTIMATED", "TOTAL_ESTIMATED"}
TELEMETRY_SOURCES: Set[str] = {"HARDWARE_SENSOR", "MODEL_ESTIMATE"}

# Approved Closed Power Matrix (PowerScope, TelemetrySource -> Set[CalculationMethod])
APPROVED_POWER_MATRIX: Dict[Tuple[str, str], Set[str]] = {
    ("CPU_PACKAGE", "HARDWARE_SENSOR"): {"INTEL_RAPL_POWERCAP", "AMD_RAPL_MSR"},
    ("GPU", "HARDWARE_SENSOR"): {"NVIDIA_NVML_DIRECT"},
    ("CPU_ESTIMATED", "MODEL_ESTIMATE"): {"CPU_LINEAR_MODEL_V1"},
    ("TOTAL_ESTIMATED", "MODEL_ESTIMATE"): {"HOST_LINEAR_SYSTEM_V1"},
}

# Mathematical verification tolerance for: EnergyWh == PowerWatts * duration / 3600
POWER_ENERGY_TOLERANCE_WH: float = 0.0005

# Temperature valid physical bounds in Celsius (CHECK: >= -40.00 AND <= 150.00)
TEMP_MIN_CELSIUS: float = -40.00
TEMP_MAX_CELSIUS: float = 150.00

# SQL Server DECIMAL(p, s) maximum absolute magnitudes
DECIMAL_20_4_MAX: Decimal = Decimal("9999999999999999.9999")
DECIMAL_16_4_MAX: Decimal = Decimal("999999999999.9999")
DECIMAL_18_8_MAX: Decimal = Decimal("9999999999.99999999")


def is_valid_finite_number(val: Optional[float]) -> bool:
    """Check if value is a non-None, finite floating-point number (not NaN, +Inf, -Inf)."""
    if val is None:
        return False
    try:
        return math.isfinite(val)
    except (TypeError, ValueError):
        return False


def to_decimal(val: Optional[float], decimal_places: int) -> Optional[Decimal]:
    """
    Safely convert a finite float to a quantised Decimal with exact precision.
    Returns None if val is None, not finite, or overflows Python Decimal precision.
    """
    if not is_valid_finite_number(val):
        return None
    fmt = "0." + "0" * decimal_places if decimal_places > 0 else "0"
    try:
        return Decimal(str(val)).quantize(Decimal(fmt), rounding=ROUND_HALF_UP)
    except (InvalidOperation, ValueError):
        return None
