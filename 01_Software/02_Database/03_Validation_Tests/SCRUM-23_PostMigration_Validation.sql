USE SmartMiniDataCenter;
GO

PRINT '==================================================';
PRINT 'POST-MIGRATION VERIFICATION DIAGNOSTIC';
PRINT '==================================================';

-- 1. Verify PowerReading Columns: PowerWatts, EnergyWh, ActualDurationSeconds, PowerScope, TelemetrySource, ModelVersion (nullable), Quality
SELECT
    c.name AS ColName,
    t.name AS TypName,
    c.precision,
    c.scale,
    c.is_nullable
FROM sys.columns c
JOIN sys.types t ON c.user_type_id = t.user_type_id
WHERE c.object_id = OBJECT_ID(N'dbo.PowerReading')
  AND c.name IN ('PowerWatts', 'EnergyWh', 'ActualDurationSeconds', 'PowerScope', 'TelemetrySource', 'ModelVersion', 'Quality');

-- 2. Verify Composite Unique Constraint UQ_PowerReading_CycleScope
SELECT
    kc.name AS ConstraintName,
    c.name AS ColName,
    ic.key_ordinal
FROM sys.key_constraints kc
JOIN sys.index_columns ic ON kc.parent_object_id = ic.object_id AND kc.unique_index_id = ic.index_id
JOIN sys.columns c ON ic.object_id = c.object_id AND ic.column_id = c.column_id
WHERE kc.parent_object_id = OBJECT_ID(N'dbo.PowerReading')
  AND kc.name = 'UQ_PowerReading_CycleScope'
ORDER BY ic.key_ordinal;

-- 3. Verify Check Constraints on PowerReading
SELECT name, definition
FROM sys.check_constraints
WHERE parent_object_id = OBJECT_ID(N'dbo.PowerReading');

-- 4. Verify TemperatureReading 6 Columns & Constraints
SELECT
    c.name AS ColName,
    t.name AS TypName,
    c.precision,
    c.scale,
    c.is_nullable,
    c.is_identity
FROM sys.columns c
JOIN sys.types t ON c.user_type_id = t.user_type_id
WHERE c.object_id = OBJECT_ID(N'dbo.TemperatureReading');

-- 5. Verify MetricDefinition GPU Seed Rows & Provenance Records
SELECT md.MetricId, md.MetricCode, md.DisplayName, p.MigrationId, p.SeededAtUtc
FROM dbo.MetricDefinition md
LEFT JOIN dbo.SchemaMigrationProvenance p ON md.MetricId = p.RecordKeyId
WHERE md.MetricCode IN ('GPU_PERCENT', 'GPU_MEM_PERCENT');
GO
