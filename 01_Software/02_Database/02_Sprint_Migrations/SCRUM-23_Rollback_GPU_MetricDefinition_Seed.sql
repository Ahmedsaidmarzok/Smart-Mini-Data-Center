/*
=============================================================
 ROLLBACK SCRIPT
 File:     SCRUM-23_Rollback_GPU_MetricDefinition_Seed.sql
 Target:   dbo.MetricDefinition
 Safety:   Deletes ONLY Records Recorded in SchemaMigrationProvenance
=============================================================
*/

USE SmartMiniDataCenter;
GO

SET NOCOUNT ON;
SET XACT_ABORT ON;

BEGIN TRANSACTION;

-- Guard 1: Verify tracking table exists
IF OBJECT_ID(N'dbo.SchemaMigrationProvenance', N'U') IS NULL
BEGIN
    PRINT 'NOTICE: dbo.SchemaMigrationProvenance does not exist. No rows were seeded by this migration. Nothing to rollback.';
    COMMIT TRANSACTION;
    RETURN;
END;

-- Guard 2: Foreign Key Reference Blocker (RB-04)
-- Abort if any row in dbo.Measurement references the exact MetricId values seeded by this migration
IF EXISTS (
    SELECT 1 FROM dbo.Measurement m
    JOIN dbo.SchemaMigrationProvenance p ON m.MetricId = p.RecordKeyId
    WHERE p.MigrationId = 'SCRUM-23_GPU_MetricDefinition_Seed'
      AND p.TableName = 'dbo.MetricDefinition'
)
BEGIN
    ;THROW 53391, 'Rollback Aborted (RB-04): Measurement records reference GPU metrics seeded by this migration. Deletion blocked to preserve foreign key integrity.', 1;
END;

-- Delete ONLY the exact MetricId values proven to have been inserted by this migration
DELETE md
FROM dbo.MetricDefinition md
JOIN dbo.SchemaMigrationProvenance p ON md.MetricId = p.RecordKeyId
WHERE p.MigrationId = 'SCRUM-23_GPU_MetricDefinition_Seed'
  AND p.TableName = 'dbo.MetricDefinition';

DECLARE @DeletedRows INT = @@ROWCOUNT;

-- Remove provenance records
DELETE FROM dbo.SchemaMigrationProvenance
WHERE MigrationId = 'SCRUM-23_GPU_MetricDefinition_Seed'
  AND TableName = 'dbo.MetricDefinition';

COMMIT TRANSACTION;
PRINT 'ROLLBACK COMPLETE: Safely removed ' + CAST(@DeletedRows AS VARCHAR) + ' seeded rows from dbo.MetricDefinition. Pre-existing rows untouched.';
GO
