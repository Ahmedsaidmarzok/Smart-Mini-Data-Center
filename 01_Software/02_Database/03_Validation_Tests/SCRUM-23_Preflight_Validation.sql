USE SmartMiniDataCenter;
GO

PRINT '==================================================';
PRINT 'PREFLIGHT SCHEMA AND DATA DIAGNOSTIC';
PRINT '==================================================';

-- 1. PowerReading Columns and Definitions
SELECT
    c.name AS ColName,
    t.name AS TypeName,
    c.precision,
    c.scale,
    c.is_nullable
FROM sys.columns c
JOIN sys.types t ON c.user_type_id = t.user_type_id
WHERE c.object_id = OBJECT_ID(N'dbo.PowerReading')
ORDER BY c.column_id;

-- 2. PowerReading Check Constraints & Definitions
SELECT name, definition
FROM sys.check_constraints
WHERE parent_object_id = OBJECT_ID(N'dbo.PowerReading');

-- 3. PowerReading Existing Data Scope Classification Check
SELECT
    CalculationMethod,
    ModelVersion,
    Quality,
    COUNT(*) AS [RowCount]
FROM dbo.PowerReading
GROUP BY CalculationMethod, ModelVersion, Quality;

-- 4. Check for unclassifiable or ambiguous methods
SELECT PowerReadingId, CycleId, CalculationMethod
FROM dbo.PowerReading
WHERE CalculationMethod IS NULL
   OR CalculationMethod NOT IN (
       'CPU_LINEAR_MODEL_V1',
       'INTEL_RAPL_POWERCAP',
       'AMD_RAPL_MSR',
       'NVIDIA_NVML_DIRECT',
       'HOST_LINEAR_SYSTEM_V1'
   );

-- 5. TemperatureReading Full Structure Check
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

-- 6. MetricDefinition GPU Metrics Metadata Check
SELECT MetricId, MetricCode, DisplayName, Category, Unit, ValueType, MinValid, MaxValid, Source, IsActive
FROM dbo.MetricDefinition
WHERE MetricCode IN ('GPU_PERCENT', 'GPU_MEM_PERCENT');
GO
