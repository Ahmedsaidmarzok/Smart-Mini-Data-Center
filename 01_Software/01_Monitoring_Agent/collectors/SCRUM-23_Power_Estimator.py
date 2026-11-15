"""
Project Name: SmartMiniDataCenter
File Name: SCRUM-23_Power_Estimator.py
Related SCRUM ID: SCRUM-23
Purpose: Configurable CPU linear power estimation model based on utilization percentage.
Main Responsibilities:
    - Estimate CPU electrical power using formula: P = P_idle + (cpu_percent / 100) * (P_max - P_idle).
    - Compute estimated energy consumption over nominal interval (5s).
    - Validate model parameters strictly: 0 < P_idle < P_max.
    - Return MISSING with diagnostic error detail if parameters are not configured or invalid.
    - Never invent model parameters or fabricate readings.
Related Modules or Dependencies:
    - math, json, logging, typing, models.SCRUM-23_Collected_Sample
Related SCRUM Tickets:
    - SCRUM-25 (Validation Engine): Enforces estimation bounds and model parameter schema.
    - SCRUM-24 (SQL Server Persistence): Maps sample to dbo.PowerReading with ModelVersion and ModelParameters.
    - SCRUM-26 (Test Fixtures): Provides test harnesses for linear model estimations.
"""

import json
import logging
import math
from typing import Dict, Optional

from models.SCRUM_23_Collected_Sample import PowerTelemetrySample

logger = logging.getLogger(__name__)


class CPUPowerEstimator:
    """Linear model estimator for CPU power and energy consumption."""

    def __init__(
        self,
        idle_watts: Optional[float] = None,
        max_watts: Optional[float] = None,
        model_version: str = "1.0",
        interval_seconds: int = 5,
    ):
        self.idle_watts = idle_watts
        self.max_watts = max_watts
        self.model_version = model_version
        self.interval_seconds = interval_seconds

    def is_configured(self) -> bool:
        """Check if model parameters are present, positive, and ordered."""
        return (
            self.idle_watts is not None
            and self.max_watts is not None
            and math.isfinite(self.idle_watts)
            and math.isfinite(self.max_watts)
            and self.idle_watts > 0
            and self.max_watts > self.idle_watts
        )

    def estimate(self, cpu_percent: Optional[float]) -> PowerTelemetrySample:
        """
        Estimate CPU power in Watts and energy in Wh from CPU utilization percentage.
        :param cpu_percent: Measured CPU utilization (0.0 to 100.0).
        :return: PowerTelemetrySample with scope='CPU_ESTIMATED', source='MODEL_ESTIMATE'.
        """
        scope = "CPU_ESTIMATED"
        source = "MODEL_ESTIMATE"
        method = "CPU_LINEAR_MODEL_V1"

        if not self.is_configured():
            return PowerTelemetrySample(
                power_scope=scope,
                telemetry_source=source,
                calculation_method=method,
                raw_watts=None,
                raw_energy_wh=None,
                actual_duration_seconds=float(self.interval_seconds),
                model_version=self.model_version,
                model_parameters=None,
                collection_status="MISSING",
                error_detail="Power estimation parameters not configured or invalid (idle_watts, max_watts).",
            )

        if cpu_percent is None or not math.isfinite(cpu_percent):
            return PowerTelemetrySample(
                power_scope=scope,
                telemetry_source=source,
                calculation_method=method,
                raw_watts=None,
                raw_energy_wh=None,
                actual_duration_seconds=float(self.interval_seconds),
                model_version=self.model_version,
                model_parameters={
                    "idle_watts": self.idle_watts,
                    "max_watts": self.max_watts,
                    "model": method,
                },
                collection_status="MISSING",
                error_detail="Cannot compute estimate: CPU_PERCENT reading is None or non-finite.",
            )

        # Clamping negative or overflow values safely for estimation
        norm_cpu = max(0.0, min(100.0, cpu_percent))
        fraction = norm_cpu / 100.0
        watts = self.idle_watts + fraction * (self.max_watts - self.idle_watts)
        energy_wh = watts * (float(self.interval_seconds) / 3600.0)

        params: Dict[str, any] = {
            "idle_watts": self.idle_watts,
            "max_watts": self.max_watts,
            "model": method,
        }

        return PowerTelemetrySample(
            power_scope=scope,
            telemetry_source=source,
            calculation_method=method,
            raw_watts=float(watts),
            raw_energy_wh=float(energy_wh),
            actual_duration_seconds=float(self.interval_seconds),
            model_version=self.model_version,
            model_parameters=params,
            collection_status="COLLECTED",
            error_detail=None,
        )
