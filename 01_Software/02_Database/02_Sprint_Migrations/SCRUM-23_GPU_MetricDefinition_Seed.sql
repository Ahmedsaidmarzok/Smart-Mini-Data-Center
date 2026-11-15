/*
=============================================================
 SEED SCRIPT
 File:     SCRUM-23_GPU_MetricDefinition_Seed.sql
 Ticket:   SCRUM-23 / SCRUM-24 / Sprint 2 Database Integration
 Target:   dbo.MetricDefinition
 Engine:   Microsoft SQL Server 2019+
 Database: SmartMiniDataCenter
 Mode:     Exact Metadata Validation / Provenance-Tracked Insert
=============================================================
*/

IF DB_ID(N'SmartMiniDataCenter') IS NULL
BEGIN
    ;THROW 53300, 'Migration Error: Target database [SmartMiniDataCenter] does not exist. Aborting.', 1;
END;
GO

USE SmartMiniDataCenter;
GO

SET NOCOUNT ON;
SET XACT_ABORT ON;

BEGIN TRANSACTION;

-- 1. Preflight Verification of MetricDefinition Table
IF OBJECT_ID(N'dbo.MetricDefinition', N'U') IS NULL
BEGIN
    ;THROW 53301, 'Preflight Failed: Table dbo.MetricDefinition does not exist.', 1;
END;

-- 2. Create Provenance Tracking Table if not exists
IF OBJECT_ID(N'dbo.SchemaMigrationProvenance', N'U') IS NULL
BEGIN
    CREATE TABLE dbo.SchemaMigrationProvenance
    (
        ProvenanceId INT IDENTITY(1,1) PRIMARY KEY,
        MigrationId VARCHAR(100) NOT NULL,
        TableName VARCHAR(128) NOT NULL,
        RecordKeyId INT NOT NULL,
        KeyColumn VARCHAR(64) NOT NULL,
        SeededAtUtc DATETIME2(3) NOT NULL DEFAULT SYSUTCDATETIME()
    );
    PRINT 'Created tracking table dbo.SchemaMigrationProvenance.';
END;

-- 3. Validate and Seed GPU_PERCENT
IF EXISTS (SELECT 1 FROM dbo.MetricDefinition WHERE MetricCode = 'GPU_PERCENT')
BEGIN
    -- Verify every approved metadata field exactly
    IF NOT EXISTS (
        SELECT 1 FROM dbo.MetricDefinition
        WHERE MetricCode = 'GPU_PERCENT'
          AND DisplayName = N'GPU Utilization'
          AND Category = 'GPU'
          AND Unit = '%'
          AND ValueType = 'DECIMAL'
          AND MinValid = 0.0000
          AND MaxValid = 100.0000
          AND Source = 'nvidia-ml-py'
          AND IsActive = 1
    )
    BEGIN
        ;THROW 53302, 'Metadata Conflict: Pre-existing GPU_PERCENT row has conflicting metadata fields. Aborting.', 1;
    END;
    PRINT 'NOTICE: Metric GPU_PERCENT exists with exact approved metadata. Preserved unchanged without provenance record.';
END
ELSE
BEGIN
    INSERT INTO dbo.MetricDefinition
    (
        MetricCode, DisplayName, Category, Unit, ValueType, MinValid, MaxValid, Source, IsActive
    )
    VALUES
    (
        'GPU_PERCENT', N'GPU Utilization', 'GPU', '%', 'DECIMAL', 0.0000, 100.0000, 'nvidia-ml-py', 1
    );

    DECLARE @NewGpuPercentId INT = SCOPE_IDENTITY();

    INSERT INTO dbo.SchemaMigrationProvenance (MigrationId, TableName, RecordKeyId, KeyColumn)
    VALUES ('SCRUM-23_GPU_MetricDefinition_Seed', 'dbo.MetricDefinition', @NewGpuPercentId, 'MetricId');

    PRINT 'SUCCESS: Seeded metric GPU_PERCENT (MetricId ' + CAST(@NewGpuPercentId AS VARCHAR) + ') and logged provenance.';
END;

-- 4. Validate and Seed GPU_MEM_PERCENT
IF EXISTS (SELECT 1 FROM dbo.MetricDefinition WHERE MetricCode = 'GPU_MEM_PERCENT')
BEGIN
    -- Verify every approved metadata field exactly
    IF NOT EXISTS (
        SELECT 1 FROM dbo.MetricDefinition
        WHERE MetricCode = 'GPU_MEM_PERCENT'
          AND DisplayName = N'GPU Memory Usage'
          AND Category = 'GPU'
          AND Unit = '%'
          AND ValueType = 'DECIMAL'
          AND MinValid = 0.0000
          AND MaxValid = 100.0000
          AND Source = 'nvidia-ml-py'
          AND IsActive = 1
    )
    BEGIN
        ;THROW 53303, 'Metadata Conflict: Pre-existing GPU_MEM_PERCENT row has conflicting metadata fields. Aborting.', 1;
    END;
    PRINT 'NOTICE: Metric GPU_MEM_PERCENT exists with exact approved metadata. Preserved unchanged without provenance record.';
END
ELSE
BEGIN
    INSERT INTO dbo.MetricDefinition
    (
        MetricCode, DisplayName, Category, Unit, ValueType, MinValid, MaxValid, Source, IsActive
    )
    VALUES
    (
        'GPU_MEM_PERCENT', N'GPU Memory Usage', 'GPU', '%', 'DECIMAL', 0.0000, 100.0000, 'nvidia-ml-py', 1
    );

    DECLARE @NewGpuMemId INT = SCOPE_IDENTITY();

    INSERT INTO dbo.SchemaMigrationProvenance (MigrationId, TableName, RecordKeyId, KeyColumn)
    VALUES ('SCRUM-23_GPU_MetricDefinition_Seed', 'dbo.MetricDefinition', @NewGpuMemId, 'MetricId');

    PRINT 'SUCCESS: Seeded metric GPU_MEM_PERCENT (MetricId ' + CAST(@NewGpuMemId AS VARCHAR) + ') and logged provenance.';
END;

COMMIT TRANSACTION;
PRINT 'MIGRATION COMPLETE: SCRUM-23_GPU_MetricDefinition_Seed.';
GO
