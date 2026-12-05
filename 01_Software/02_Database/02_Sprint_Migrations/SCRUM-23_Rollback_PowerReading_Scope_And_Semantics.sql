/*
=============================================================
 ROLLBACK SCRIPT
 File:     SCRUM-23_Rollback_PowerReading_Scope_And_Semantics.sql
 Target:   dbo.PowerReading
 Safety:   Comprehensive Scope Preservation & Data Falsification Blockers
=============================================================
*/

USE SmartMiniDataCenter;
GO

SET NOCOUNT ON;
SET XACT_ABORT ON;

BEGIN TRANSACTION;

-- Guard 1: Direct Hardware Telemetry Preservation Blocker (RB-01)
IF COL_LENGTH(N'dbo.PowerReading', N'TelemetrySource') IS NOT NULL
BEGIN
    EXEC sp_executesql N'
    IF EXISTS (SELECT 1 FROM dbo.PowerReading WHERE TelemetrySource = ''HARDWARE_SENSOR'')
    BEGIN
        ;THROW 53291, ''Rollback Aborted (RB-01): TelemetrySource = HARDWARE_SENSOR records exist. Converting direct hardware readings to legacy ESTIMATED constitutes data falsification.'', 1;
    END;
    ';
END;

-- Guard 2: Non-Representable Subsystem Scope Blocker (RB-02)
-- Legacy schema represents WHOLE-HOST power only. CPU_PACKAGE, GPU, and CPU_ESTIMATED cannot be represented.
IF COL_LENGTH(N'dbo.PowerReading', N'PowerScope') IS NOT NULL
BEGIN
    EXEC sp_executesql N'
    IF EXISTS (
        SELECT 1 FROM dbo.PowerReading
        WHERE PowerScope IN (''CPU_PACKAGE'', ''GPU'', ''CPU_ESTIMATED'')
    )
    BEGIN
        ;THROW 53292, ''Rollback Aborted (RB-02): Records with PowerScope IN (CPU_PACKAGE, GPU, CPU_ESTIMATED) exist. Subsystem rail telemetry cannot be semantically represented in legacy whole-host schema.'', 1;
    END;
    ';
END;

-- Guard 3: Multi-Scope Uniqueness Blocker (RB-03)
IF EXISTS (
    SELECT CycleId, COUNT(*)
    FROM dbo.PowerReading
    GROUP BY CycleId
    HAVING COUNT(*) > 1
)
BEGIN
    ;THROW 53293, 'Rollback Aborted (RB-03): Multiple power readings exist for a single CycleId. Reverting to UQ_PowerReading_Cycle would cause data loss.', 1;
END;

-- Guard 4: NULL ModelVersion Blocker (RB-04)
IF EXISTS (SELECT 1 FROM dbo.PowerReading WHERE ModelVersion IS NULL)
BEGIN
    ;THROW 53294, 'Rollback Aborted (RB-04): Records with NULL ModelVersion exist. Reverting ModelVersion to NOT NULL would lose or falsify metadata.', 1;
END;

-- 1. Restore legacy single-cycle unique constraint
IF EXISTS (SELECT 1 FROM sys.key_constraints WHERE parent_object_id = OBJECT_ID(N'dbo.PowerReading') AND name = N'UQ_PowerReading_CycleScope')
BEGIN
    ALTER TABLE dbo.PowerReading DROP CONSTRAINT UQ_PowerReading_CycleScope;
END;

IF NOT EXISTS (SELECT 1 FROM sys.key_constraints WHERE parent_object_id = OBJECT_ID(N'dbo.PowerReading') AND name = N'UQ_PowerReading_Cycle')
BEGIN
    ALTER TABLE dbo.PowerReading ADD CONSTRAINT UQ_PowerReading_Cycle UNIQUE (CycleId);
    PRINT 'Restored legacy constraint UQ_PowerReading_Cycle.';
END;

-- 2. Drop Dimensions and Constraints
IF EXISTS (SELECT 1 FROM sys.check_constraints WHERE parent_object_id = OBJECT_ID(N'dbo.PowerReading') AND name = N'CK_PowerReading_ScopeSourceMatrix')
BEGIN
    ALTER TABLE dbo.PowerReading DROP CONSTRAINT CK_PowerReading_ScopeSourceMatrix;
END;

IF COL_LENGTH(N'dbo.PowerReading', N'PowerScope') IS NOT NULL
    ALTER TABLE dbo.PowerReading DROP COLUMN PowerScope;

IF COL_LENGTH(N'dbo.PowerReading', N'TelemetrySource') IS NOT NULL
    ALTER TABLE dbo.PowerReading DROP COLUMN TelemetrySource;

IF COL_LENGTH(N'dbo.PowerReading', N'ActualDurationSeconds') IS NOT NULL
BEGIN
    IF EXISTS (SELECT 1 FROM sys.check_constraints WHERE parent_object_id = OBJECT_ID(N'dbo.PowerReading') AND name = N'CK_PowerReading_Values')
        ALTER TABLE dbo.PowerReading DROP CONSTRAINT CK_PowerReading_Values;
    ALTER TABLE dbo.PowerReading DROP COLUMN ActualDurationSeconds;
END;

-- Restore ModelVersion NOT NULL only when nullable and verified NULL-free
IF EXISTS (
    SELECT 1
    FROM sys.columns
    WHERE object_id = OBJECT_ID(N'dbo.PowerReading')
      AND name = N'ModelVersion'
      AND is_nullable = 1
)
BEGIN
    EXEC sp_executesql N'ALTER TABLE dbo.PowerReading ALTER COLUMN ModelVersion VARCHAR(40) NOT NULL;';
    PRINT 'Restored column ModelVersion to VARCHAR(40) NOT NULL.';
END;

-- 3. Revert Canonical Column Names back to Legacy
IF COL_LENGTH(N'dbo.PowerReading', N'PowerWatts') IS NOT NULL
   AND COL_LENGTH(N'dbo.PowerReading', N'EstimatedPowerWatts') IS NULL
BEGIN
    IF EXISTS (SELECT 1 FROM sys.check_constraints WHERE parent_object_id = OBJECT_ID(N'dbo.PowerReading') AND name = N'CK_PowerReading_Values')
        ALTER TABLE dbo.PowerReading DROP CONSTRAINT CK_PowerReading_Values;

    EXEC sp_rename 'dbo.PowerReading.PowerWatts', 'EstimatedPowerWatts', 'COLUMN';
    PRINT 'Reverted column: PowerWatts -> EstimatedPowerWatts.';
END;

IF COL_LENGTH(N'dbo.PowerReading', N'EnergyWh') IS NOT NULL
   AND COL_LENGTH(N'dbo.PowerReading', N'EstimatedEnergyWh') IS NULL
BEGIN
    EXEC sp_rename 'dbo.PowerReading.EnergyWh', 'EstimatedEnergyWh', 'COLUMN';
    PRINT 'Reverted column: EnergyWh -> EstimatedEnergyWh.';
END;

-- 4. Restore Legacy Quality and Values Check Constraints (dynamic SQL avoids Msg 207 after sp_rename)
IF EXISTS (SELECT 1 FROM sys.check_constraints WHERE parent_object_id = OBJECT_ID(N'dbo.PowerReading') AND name = N'CK_PowerReading_Quality')
    ALTER TABLE dbo.PowerReading DROP CONSTRAINT CK_PowerReading_Quality;

IF EXISTS (SELECT 1 FROM dbo.PowerReading WHERE Quality = 'OK')
    UPDATE dbo.PowerReading SET Quality = 'ESTIMATED' WHERE Quality = 'OK';

ALTER TABLE dbo.PowerReading
ADD CONSTRAINT CK_PowerReading_Quality
    CHECK (Quality IN ('ESTIMATED', 'MISSING', 'INVALID'));

IF EXISTS (SELECT 1 FROM sys.check_constraints WHERE parent_object_id = OBJECT_ID(N'dbo.PowerReading') AND name = N'CK_PowerReading_Values')
    ALTER TABLE dbo.PowerReading DROP CONSTRAINT CK_PowerReading_Values;

EXEC sp_executesql N'
ALTER TABLE dbo.PowerReading
ADD CONSTRAINT CK_PowerReading_Values
    CHECK
    (
        (
            Quality = ''ESTIMATED''
            AND EstimatedPowerWatts IS NOT NULL
            AND EstimatedPowerWatts >= 0
            AND EstimatedEnergyWh IS NOT NULL
            AND EstimatedEnergyWh >= 0
        )
        OR
        (
            Quality IN (''MISSING'', ''INVALID'')
            AND EstimatedPowerWatts IS NULL
            AND EstimatedEnergyWh IS NULL
        )
    );
';

COMMIT TRANSACTION;
PRINT 'ROLLBACK COMPLETE: Reverted dbo.PowerReading safely to SCRUM-21 single-estimate schema.';
GO
