/*
=============================================================
 MIGRATION SCRIPT
 File:     SCRUM-23_PowerReading_Scope_And_Semantics_Migration.sql
 Ticket:   SCRUM-23 / SCRUM-24 / Sprint 2 Database Integration
 Target:   dbo.PowerReading
 Engine:   Microsoft SQL Server 2019+
 Database: SmartMiniDataCenter
 Mode:     Complete Partial-State Handling / Non-Destructive Backfill / Canonical Columns
=============================================================
*/

IF DB_ID(N'SmartMiniDataCenter') IS NULL
BEGIN
    ;THROW 53200, 'Migration Error: Target database [SmartMiniDataCenter] does not exist. Aborting.', 1;
END;
GO

USE SmartMiniDataCenter;
GO

SET NOCOUNT ON;
SET XACT_ABORT ON;

BEGIN TRANSACTION;

-- 1. Preflight Verification of Target Table
IF OBJECT_ID(N'dbo.PowerReading', N'U') IS NULL
BEGIN
    ;THROW 53201, 'Preflight Failed: Table dbo.PowerReading does not exist.', 1;
END;

-- 2. State PS-04 Collision Check: Abort if both old and new columns coexist
IF (COL_LENGTH(N'dbo.PowerReading', N'EstimatedPowerWatts') IS NOT NULL AND COL_LENGTH(N'dbo.PowerReading', N'PowerWatts') IS NOT NULL)
   OR (COL_LENGTH(N'dbo.PowerReading', N'EstimatedEnergyWh') IS NOT NULL AND COL_LENGTH(N'dbo.PowerReading', N'EnergyWh') IS NOT NULL)
BEGIN
    ;THROW 53210, 'Collision Error (PS-04): Both legacy and canonical power columns exist simultaneously. Aborting.', 1;
END;

-- 3. Verify Existing Data Validity BEFORE any schema modifications
IF EXISTS (
    SELECT 1 FROM dbo.PowerReading
    WHERE Quality = 'OK' AND (
        (COL_LENGTH(N'dbo.PowerReading', N'PowerWatts') IS NOT NULL AND (PowerWatts IS NULL OR PowerWatts < 0))
        OR (COL_LENGTH(N'dbo.PowerReading', N'EstimatedPowerWatts') IS NOT NULL AND (EstimatedPowerWatts IS NULL OR EstimatedPowerWatts < 0))
    )
)
BEGIN
    ;THROW 53216, 'Preflight Data Validation Failed: Existing rows violate non-negative power rules.', 1;
END;

-- 4. Safe Column Rename Sequence (States PS-01 & PS-03)
IF COL_LENGTH(N'dbo.PowerReading', N'EstimatedPowerWatts') IS NOT NULL
   AND COL_LENGTH(N'dbo.PowerReading', N'PowerWatts') IS NULL
BEGIN
    -- Drop legacy value check constraint scoped by parent_object_id
    DECLARE @OldValConstraint NVARCHAR(256);
    SELECT @OldValConstraint = name
    FROM sys.check_constraints
    WHERE parent_object_id = OBJECT_ID(N'dbo.PowerReading') AND name = N'CK_PowerReading_Values';

    IF @OldValConstraint IS NOT NULL
    BEGIN
        ALTER TABLE dbo.PowerReading DROP CONSTRAINT CK_PowerReading_Values;
        PRINT 'Dropped legacy constraint CK_PowerReading_Values for column rename.';
    END;

    EXEC sp_rename 'dbo.PowerReading.EstimatedPowerWatts', 'PowerWatts', 'COLUMN';
    PRINT 'Renamed column: EstimatedPowerWatts -> PowerWatts.';
END;

IF COL_LENGTH(N'dbo.PowerReading', N'EstimatedEnergyWh') IS NOT NULL
   AND COL_LENGTH(N'dbo.PowerReading', N'EnergyWh') IS NULL
BEGIN
    EXEC sp_rename 'dbo.PowerReading.EstimatedEnergyWh', 'EnergyWh', 'COLUMN';
    PRINT 'Renamed column: EstimatedEnergyWh -> EnergyWh.';
END;

-- 5. Add ActualDurationSeconds Column if Missing (Resolves RAPL timing issue)
IF COL_LENGTH(N'dbo.PowerReading', N'ActualDurationSeconds') IS NULL
BEGIN
    ALTER TABLE dbo.PowerReading
    ADD ActualDurationSeconds DECIMAL(7,4) NULL;
    PRINT 'Added column ActualDurationSeconds (decimal(7,4)).';
END;

-- 6. Add Dimension Columns if Missing (Nullable initially for safe inspection)
IF COL_LENGTH(N'dbo.PowerReading', N'PowerScope') IS NULL
BEGIN
    ALTER TABLE dbo.PowerReading ADD PowerScope VARCHAR(32) NULL;
    PRINT 'Added nullable column PowerScope.';
END;

IF COL_LENGTH(N'dbo.PowerReading', N'TelemetrySource') IS NULL
BEGIN
    ALTER TABLE dbo.PowerReading ADD TelemetrySource VARCHAR(32) NULL;
    PRINT 'Added nullable column TelemetrySource.';
END;

-- 7. Non-Destructive Backfill with Strict Pre-Validation & Conflict Detection
IF EXISTS (SELECT 1 FROM dbo.PowerReading WHERE PowerScope IS NULL OR TelemetrySource IS NULL)
BEGIN
    PRINT 'Unclassified records detected. Executing strict deterministic non-destructive backfill...';

    -- Guard A: Reject NULL, empty, or unapproved CalculationMethod values
    IF EXISTS (
        SELECT 1 FROM dbo.PowerReading
        WHERE (PowerScope IS NULL OR TelemetrySource IS NULL)
          AND (CalculationMethod IS NULL OR CalculationMethod NOT IN (
              'CPU_LINEAR_MODEL_V1',
              'INTEL_RAPL_POWERCAP',
              'AMD_RAPL_MSR',
              'NVIDIA_NVML_DIRECT',
              'HOST_LINEAR_SYSTEM_V1'
          ))
    )
    BEGIN
        ;THROW 53222, 'Backfill Aborted: Found PowerReading rows with NULL or unrecognized CalculationMethod.', 1;
    END;

    -- Guard B: Check for conflicting non-NULL dimensions before updating
    IF EXISTS (
        SELECT 1 FROM dbo.PowerReading
        WHERE (
            (CalculationMethod = 'CPU_LINEAR_MODEL_V1'  AND ((PowerScope IS NOT NULL AND PowerScope <> 'CPU_ESTIMATED')  OR (TelemetrySource IS NOT NULL AND TelemetrySource <> 'MODEL_ESTIMATE'))) OR
            (CalculationMethod = 'INTEL_RAPL_POWERCAP'   AND ((PowerScope IS NOT NULL AND PowerScope <> 'CPU_PACKAGE')    OR (TelemetrySource IS NOT NULL AND TelemetrySource <> 'HARDWARE_SENSOR'))) OR
            (CalculationMethod = 'AMD_RAPL_MSR'          AND ((PowerScope IS NOT NULL AND PowerScope <> 'CPU_PACKAGE')    OR (TelemetrySource IS NOT NULL AND TelemetrySource <> 'HARDWARE_SENSOR'))) OR
            (CalculationMethod = 'NVIDIA_NVML_DIRECT'    AND ((PowerScope IS NOT NULL AND PowerScope <> 'GPU')            OR (TelemetrySource IS NOT NULL AND TelemetrySource <> 'HARDWARE_SENSOR'))) OR
            (CalculationMethod = 'HOST_LINEAR_SYSTEM_V1' AND ((PowerScope IS NOT NULL AND PowerScope <> 'TOTAL_ESTIMATED')OR (TelemetrySource IS NOT NULL AND TelemetrySource <> 'MODEL_ESTIMATE')))
        )
    )
    BEGIN
        ;THROW 53221, 'Backfill Aborted: Existing non-NULL PowerScope or TelemetrySource conflicts with CalculationMethod.', 1;
    END;

    -- Safe Updates: Populate only when matching or NULL
    UPDATE dbo.PowerReading
    SET PowerScope = 'CPU_ESTIMATED', TelemetrySource = 'MODEL_ESTIMATE'
    WHERE CalculationMethod = 'CPU_LINEAR_MODEL_V1' AND (PowerScope IS NULL OR TelemetrySource IS NULL);

    UPDATE dbo.PowerReading
    SET PowerScope = 'CPU_PACKAGE', TelemetrySource = 'HARDWARE_SENSOR'
    WHERE CalculationMethod IN ('INTEL_RAPL_POWERCAP', 'AMD_RAPL_MSR') AND (PowerScope IS NULL OR TelemetrySource IS NULL);

    UPDATE dbo.PowerReading
    SET PowerScope = 'GPU', TelemetrySource = 'HARDWARE_SENSOR'
    WHERE CalculationMethod = 'NVIDIA_NVML_DIRECT' AND (PowerScope IS NULL OR TelemetrySource IS NULL);

    UPDATE dbo.PowerReading
    SET PowerScope = 'TOTAL_ESTIMATED', TelemetrySource = 'MODEL_ESTIMATE'
    WHERE CalculationMethod = 'HOST_LINEAR_SYSTEM_V1' AND (PowerScope IS NULL OR TelemetrySource IS NULL);

    -- Ensure no rows remained unclassified
    IF EXISTS (SELECT 1 FROM dbo.PowerReading WHERE PowerScope IS NULL OR TelemetrySource IS NULL)
    BEGIN
        ;THROW 53223, 'Backfill Failed: One or more rows could not be deterministically classified.', 1;
    END;

    PRINT 'SUCCESS: Backfill completed deterministically without overwriting valid data.';
END;

-- 8. Enforce NOT NULL on Dimensions
ALTER TABLE dbo.PowerReading ALTER COLUMN PowerScope VARCHAR(32) NOT NULL;
ALTER TABLE dbo.PowerReading ALTER COLUMN TelemetrySource VARCHAR(32) NOT NULL;

-- 9. Apply Closed Matrix Check Constraint (scoped by parent_object_id)
IF EXISTS (SELECT 1 FROM sys.check_constraints WHERE parent_object_id = OBJECT_ID(N'dbo.PowerReading') AND name = N'CK_PowerReading_ScopeSourceMatrix')
BEGIN
    ALTER TABLE dbo.PowerReading DROP CONSTRAINT CK_PowerReading_ScopeSourceMatrix;
END;

ALTER TABLE dbo.PowerReading
ADD CONSTRAINT CK_PowerReading_ScopeSourceMatrix
    CHECK (
        (PowerScope = 'CPU_PACKAGE'    AND TelemetrySource = 'HARDWARE_SENSOR') OR
        (PowerScope = 'GPU'            AND TelemetrySource = 'HARDWARE_SENSOR') OR
        (PowerScope = 'CPU_ESTIMATED'  AND TelemetrySource = 'MODEL_ESTIMATE')  OR
        (PowerScope = 'TOTAL_ESTIMATED' AND TelemetrySource = 'MODEL_ESTIMATE')
    );
PRINT 'Applied constraint CK_PowerReading_ScopeSourceMatrix.';

-- 10. Update Quality Constraints & Canonical Quality Alignment
IF EXISTS (SELECT 1 FROM sys.check_constraints WHERE parent_object_id = OBJECT_ID(N'dbo.PowerReading') AND name = N'CK_PowerReading_Quality')
BEGIN
    ALTER TABLE dbo.PowerReading DROP CONSTRAINT CK_PowerReading_Quality;
END;

-- Migrate legacy 'ESTIMATED' strings to canonical 'OK'
UPDATE dbo.PowerReading
SET Quality = 'OK'
WHERE Quality = 'ESTIMATED';

ALTER TABLE dbo.PowerReading
ADD CONSTRAINT CK_PowerReading_Quality
    CHECK (Quality IN ('OK', 'MISSING', 'INVALID'));
PRINT 'Applied canonical constraint CK_PowerReading_Quality.';

-- 11. Apply Canonical Values Check Constraint (aligned with PowerWatts/EnergyWh)
IF EXISTS (SELECT 1 FROM sys.check_constraints WHERE parent_object_id = OBJECT_ID(N'dbo.PowerReading') AND name = N'CK_PowerReading_Values')
BEGIN
    ALTER TABLE dbo.PowerReading DROP CONSTRAINT CK_PowerReading_Values;
END;

ALTER TABLE dbo.PowerReading
ADD CONSTRAINT CK_PowerReading_Values
    CHECK
    (
        (
            Quality = 'OK'
            AND PowerWatts IS NOT NULL
            AND PowerWatts >= 0
            AND EnergyWh IS NOT NULL
            AND EnergyWh >= 0
            AND (ActualDurationSeconds IS NULL OR ActualDurationSeconds > 0)
        )
        OR
        (
            Quality IN ('MISSING', 'INVALID')
            AND PowerWatts IS NULL
            AND EnergyWh IS NULL
        )
    );
PRINT 'Applied canonical constraint CK_PowerReading_Values.';

-- 12. Safe Transition of Unique Constraint (CycleId -> (CycleId, PowerScope))
-- Check for duplicate (CycleId, PowerScope) combinations
IF EXISTS (
    SELECT CycleId, PowerScope, COUNT(*)
    FROM dbo.PowerReading
    GROUP BY CycleId, PowerScope
    HAVING COUNT(*) > 1
)
BEGIN
    ;THROW 53212, 'Conflict Detected (PS-09): Duplicate (CycleId, PowerScope) records exist. Aborting unique constraint creation.', 1;
END;

IF EXISTS (SELECT 1 FROM sys.key_constraints WHERE parent_object_id = OBJECT_ID(N'dbo.PowerReading') AND name = N'UQ_PowerReading_Cycle')
BEGIN
    ALTER TABLE dbo.PowerReading DROP CONSTRAINT UQ_PowerReading_Cycle;
    PRINT 'Dropped legacy constraint UQ_PowerReading_Cycle.';
END;

IF NOT EXISTS (SELECT 1 FROM sys.key_constraints WHERE parent_object_id = OBJECT_ID(N'dbo.PowerReading') AND name = N'UQ_PowerReading_CycleScope')
BEGIN
    ALTER TABLE dbo.PowerReading
    ADD CONSTRAINT UQ_PowerReading_CycleScope
        UNIQUE (CycleId, PowerScope);
    PRINT 'SUCCESS: Created composite unique constraint UQ_PowerReading_CycleScope.';
END;

COMMIT TRANSACTION;
PRINT 'MIGRATION COMPLETE: SCRUM-23_PowerReading_Scope_And_Semantics_Migration.';
GO
