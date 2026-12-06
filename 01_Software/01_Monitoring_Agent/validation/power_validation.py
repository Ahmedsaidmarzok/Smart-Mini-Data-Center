"""
Project Name: SmartMiniDataCenter
File Name: power_validation.py
Related SCRUM ID: SCRUM-25
Purpose: Power and energy telemetry validation enforcing closed matrix, duration, and mathematical formulas.
Main Responsibilities:
    - Enforce the closed database CHECK constraint matrix (PowerScope, TelemetrySource, CalculationMethod).
    - Validate actual monotonic duration bounds (> 0) and non-negative power/energy.
    - Verify mathematical consistency: EnergyWh == PowerWatts * duration / 3600 within tolerance.
    - Enforce strict database quality states: 'OK', 'MISSING', 'INVALID' (never 'UNSUPPORTED').
    - Map samples to ValidatedPowerReading dataclasses with quantized Decimals.
Related Modules or Dependencies:
    - json, logging, typing, decimal, models.collected_sample, validation.validation_models
Related SCRUM Tickets:
    - SCRUM-23 (Metric Collection): Upstream power telemetry collector and estimator.
    - SCRUM-24 (SQL Server Persistence): Enforces TR_PowerReading_PhysicalOnly and CK_PowerReading_ScopeSourceMatrix.
    - SCRUM-26 (Test Fixtures): Tests power validation boundary and error cases.
"""

from decimal import Decimal
import json
import logging
from typing import Optional

from models.collected_sample import PowerTelemetrySample
from validation.validation_models import ValidatedPowerReading
from validation.reading_quality_rules import (
    APPROVED_POWER_MATRIX,
    DECIMAL_16_4_MAX,
    DECIMAL_18_8_MAX,
    POWER_ENERGY_TOLERANCE_WH,
    is_valid_finite_number,
    to_decimal,
)

logger = logging.getLogger(__name__)


class PowerTelemetryValidator:
    """Validator for direct hardware and estimated power readings."""

    def validate_power_reading(self, sample: PowerTelemetrySample) -> ValidatedPowerReading:
        """
        Validate an individual PowerTelemetrySample against database constraints and mathematical rules.
        :param sample: Raw PowerTelemetrySample.
        :return: ValidatedPowerReading with assigned Quality ('OK', 'MISSING', 'INVALID').
        """
        scope = sample.power_scope
        source = sample.telemetry_source
        method = sample.calculation_method

        # Normalize ModelVersion without fabricating default strings (None -> SQL NULL, blank -> None)
        norm_model_version: Optional[str] = (
            sample.model_version.strip()
            if isinstance(sample.model_version, str) and sample.model_version.strip()
            else None
        )

        # Serialize model parameters to JSON string if present
        model_params_json: Optional[str] = None
        if sample.model_parameters is not None:
            try:
                model_params_json = json.dumps(sample.model_parameters, sort_keys=True)
            except Exception as ex:
                logger.warning("Could not serialize model_parameters to JSON: %s", ex)

        # 0. Schema field length guards (ModelVersion varchar(40), ModelParameters nvarchar(1000))
        if norm_model_version is not None and len(norm_model_version) > 40:
            return ValidatedPowerReading(
                power_scope=scope,
                telemetry_source=source,
                calculation_method=method,
                power_watts=None,
                energy_wh=None,
                actual_duration_seconds=None,
                interval_seconds=5,
                model_version=norm_model_version[:40],
                model_parameters_json=model_params_json,
                quality="INVALID",
                error_message="ModelVersion exceeds maximum SQL length of 40 characters.",
                raw_sample=sample,
            )

        if model_params_json is not None and len(model_params_json) > 1000:
            return ValidatedPowerReading(
                power_scope=scope,
                telemetry_source=source,
                calculation_method=method,
                power_watts=None,
                energy_wh=None,
                actual_duration_seconds=None,
                interval_seconds=5,
                model_version=norm_model_version,
                model_parameters_json=None,
                quality="INVALID",
                error_message="ModelParameters JSON exceeds maximum SQL length of 1000 characters.",
                raw_sample=sample,
            )

        # 1. Closed matrix check: (PowerScope, TelemetrySource) must be approved
        matrix_key = (scope, source)
        if matrix_key not in APPROVED_POWER_MATRIX:
            return ValidatedPowerReading(
                power_scope=scope,
                telemetry_source=source,
                calculation_method=method,
                power_watts=None,
                energy_wh=None,
                actual_duration_seconds=None,
                interval_seconds=5,
                model_version=norm_model_version,
                model_parameters_json=model_params_json,
                quality="INVALID",
                error_message=f"Disallowed Scope/Source combination: {matrix_key} not in approved matrix.",
                raw_sample=sample,
            )

        # 2. Calculation method check
        allowed_methods = APPROVED_POWER_MATRIX[matrix_key]
        if method not in allowed_methods:
            return ValidatedPowerReading(
                power_scope=scope,
                telemetry_source=source,
                calculation_method=method,
                power_watts=None,
                energy_wh=None,
                actual_duration_seconds=None,
                interval_seconds=5,
                model_version=norm_model_version,
                model_parameters_json=model_params_json,
                quality="INVALID",
                error_message=f"Method '{method}' is not approved for matrix combination {matrix_key}.",
                raw_sample=sample,
            )

        # 2a. Explicit Whole-Host Model Check for TOTAL_ESTIMATED (PM Requirement A.2)
        if scope == "TOTAL_ESTIMATED":
            if not sample.model_parameters or not norm_model_version:
                return ValidatedPowerReading(
                    power_scope=scope,
                    telemetry_source=source,
                    calculation_method=method,
                    power_watts=None,
                    energy_wh=None,
                    actual_duration_seconds=None,
                    interval_seconds=5,
                    model_version=norm_model_version,
                    model_parameters_json=model_params_json,
                    quality="MISSING",
                    error_message="TOTAL_ESTIMATED requires explicitly configured and documented whole-host estimation model parameters.",
                    raw_sample=sample,
                )

        # 3. Upstream collection error check
        if sample.collection_status == "ERROR":
            return ValidatedPowerReading(
                power_scope=scope,
                telemetry_source=source,
                calculation_method=method,
                power_watts=None,
                energy_wh=None,
                actual_duration_seconds=None,
                interval_seconds=5,
                model_version=norm_model_version,
                model_parameters_json=model_params_json,
                quality="INVALID",
                error_message=sample.error_detail or "Upstream power collection reported ERROR.",
                raw_sample=sample,
            )

        # 4. Missing reading check (or UNSUPPORTED normalized to MISSING per PM decision #3)
        if sample.collection_status in ("MISSING", "UNSUPPORTED") or sample.raw_watts is None:
            return ValidatedPowerReading(
                power_scope=scope,
                telemetry_source=source,
                calculation_method=method,
                power_watts=None,
                energy_wh=None,
                actual_duration_seconds=None,
                interval_seconds=5,
                model_version=norm_model_version,
                model_parameters_json=model_params_json,
                quality="MISSING",
                error_message=sample.error_detail or "Power telemetry is missing or unavailable.",
                raw_sample=sample,
            )

        watts = sample.raw_watts
        energy_wh = sample.raw_energy_wh
        duration = sample.actual_duration_seconds if sample.actual_duration_seconds is not None else 5.0

        # 5. Finite number checks
        if not is_valid_finite_number(watts) or watts < 0.0:
            return ValidatedPowerReading(
                power_scope=scope,
                telemetry_source=source,
                calculation_method=method,
                power_watts=None,
                energy_wh=None,
                actual_duration_seconds=None,
                interval_seconds=5,
                model_version=norm_model_version,
                model_parameters_json=model_params_json,
                quality="INVALID",
                error_message=f"PowerWatts value is non-finite or negative: {watts}",
                raw_sample=sample,
            )

        if not is_valid_finite_number(energy_wh) or (energy_wh is not None and energy_wh < 0.0):
            return ValidatedPowerReading(
                power_scope=scope,
                telemetry_source=source,
                calculation_method=method,
                power_watts=None,
                energy_wh=None,
                actual_duration_seconds=None,
                interval_seconds=5,
                model_version=norm_model_version,
                model_parameters_json=model_params_json,
                quality="INVALID",
                error_message=f"EnergyWh value is non-finite or negative: {energy_wh}",
                raw_sample=sample,
            )

        if not is_valid_finite_number(duration) or duration <= 0.0:
            return ValidatedPowerReading(
                power_scope=scope,
                telemetry_source=source,
                calculation_method=method,
                power_watts=None,
                energy_wh=None,
                actual_duration_seconds=None,
                interval_seconds=5,
                model_version=norm_model_version,
                model_parameters_json=model_params_json,
                quality="INVALID",
                error_message=f"Duration seconds must be strictly positive and finite: {duration}",
                raw_sample=sample,
            )

        if duration > 999.9999:
            return ValidatedPowerReading(
                power_scope=scope,
                telemetry_source=source,
                calculation_method=method,
                power_watts=None,
                energy_wh=None,
                actual_duration_seconds=None,
                interval_seconds=5,
                model_version=norm_model_version,
                model_parameters_json=model_params_json,
                quality="INVALID",
                error_message=f"Duration seconds exceeds SQL DECIMAL(7,4) upper bound (999.9999): {duration}",
                raw_sample=sample,
            )

        # 6. Mathematical formula verification: EnergyWh == PowerWatts * duration / 3600
        expected_energy_wh = watts * (duration / 3600.0)
        if energy_wh is not None:
            energy_discrepancy = abs(energy_wh - expected_energy_wh)
            if energy_discrepancy > POWER_ENERGY_TOLERANCE_WH:
                return ValidatedPowerReading(
                    power_scope=scope,
                    telemetry_source=source,
                    calculation_method=method,
                    power_watts=None,
                    energy_wh=None,
                    actual_duration_seconds=None,
                    interval_seconds=5,
                    model_version=norm_model_version,
                    model_parameters_json=model_params_json,
                    quality="INVALID",
                    error_message=(
                        f"Mathematical formula violation: EnergyWh ({energy_wh:.8f}) differs from "
                        f"PowerWatts * duration / 3600 ({expected_energy_wh:.8f}) by {energy_discrepancy:.6f} Wh."
                    ),
                    raw_sample=sample,
                )
        else:
            # If energy_wh was omitted, compute it from the formula
            energy_wh = expected_energy_wh

        # 7. Quantization and SQL DECIMAL(16,4) / DECIMAL(18,8) overflow checks
        dec_watts = to_decimal(watts, decimal_places=4)          # decimal(16,4)
        dec_energy = to_decimal(energy_wh, decimal_places=8)      # decimal(18,8)
        dec_duration = to_decimal(duration, decimal_places=4)    # decimal(7,4)

        if dec_watts is None or abs(dec_watts) > DECIMAL_16_4_MAX:
            return ValidatedPowerReading(
                power_scope=scope,
                telemetry_source=source,
                calculation_method=method,
                power_watts=None,
                energy_wh=None,
                actual_duration_seconds=None,
                interval_seconds=5,
                model_version=norm_model_version,
                model_parameters_json=model_params_json,
                quality="INVALID",
                error_message=f"PowerWatts ({watts}) exceeds SQL DECIMAL(16,4) bounds.",
                raw_sample=sample,
            )

        if dec_energy is None or abs(dec_energy) > DECIMAL_18_8_MAX:
            return ValidatedPowerReading(
                power_scope=scope,
                telemetry_source=source,
                calculation_method=method,
                power_watts=None,
                energy_wh=None,
                actual_duration_seconds=None,
                interval_seconds=5,
                model_version=norm_model_version,
                model_parameters_json=model_params_json,
                quality="INVALID",
                error_message=f"EnergyWh ({energy_wh}) exceeds SQL DECIMAL(18,8) bounds.",
                raw_sample=sample,
            )

        return ValidatedPowerReading(
            power_scope=scope,
            telemetry_source=source,
            calculation_method=method,
            power_watts=dec_watts,
            energy_wh=dec_energy,
            interval_seconds=5,
            actual_duration_seconds=dec_duration,
            model_version=norm_model_version,
            model_parameters_json=model_params_json,
            quality="OK",
            error_message=None,
            raw_sample=sample,
        )
