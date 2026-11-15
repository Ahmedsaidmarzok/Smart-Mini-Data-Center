/*
=============================================================
 ROLLBACK SCRIPT
 File:     SCRUM-23_Rollback_Temperature_Reading.sql
 Target:   dbo.TemperatureReading
 Safety:   Drops Table ONLY if Created by Migration AND Empty
=============================================================
*/

USE SmartMiniDataCenter;
GO

SET NOCOUNT ON;
SET XACT_ABORT ON;

BEGIN TRANSACTION;

IF OBJECT_ID(N'dbo.TemperatureReading', N'U') IS NOT NULL
BEGIN
    -- Guard 1: Populated Telemetry Blocker (RB-03)
    IF EXISTS (SELECT 1 FROM dbo.TemperatureReading)
    BEGIN
        ;THROW 53191, 'Rollback Aborted (RB-03): dbo.TemperatureReading contains telemetry rows. Dropping table blocked to prevent telemetry loss.', 1;
    END;

    -- Guard 2: Pre-existing Table Blocker (RB-05)
    -- Verify the table possesses the explicit migration creation extended property
    IF NOT EXISTS (
        SELECT 1 FROM sys.extended_properties
        WHERE major_id = OBJECT_ID(N'dbo.TemperatureReading')
          AND name = N'SmartMiniDC_CreatedByMigration'
          AND value = N'SCRUM-23_Temperature_Reading_Migration'
    )
    BEGIN
        ;THROW 53192, 'Rollback Aborted (RB-05): dbo.TemperatureReading was not created by this migration or lacks the creation flag. Table preserved.', 1;
    END;

    DROP TABLE dbo.TemperatureReading;
    PRINT 'ROLLBACK COMPLETE: Safely dropped empty table dbo.TemperatureReading created by migration.';
END;

COMMIT TRANSACTION;
GO
