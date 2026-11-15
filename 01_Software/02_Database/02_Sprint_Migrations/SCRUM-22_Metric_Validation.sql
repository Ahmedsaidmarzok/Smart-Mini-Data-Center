
/*
=============================================================
 SCRUM-22 - Metric Range Validation
 Project: Smart Mini Data Center
 Database: SmartMiniDataCenter
 Baseline: Approved SCRUM-21
 Developer: Ahmed Said - Revised Version

 PURPOSE:
 1. Validate Measurement.MetricValue against MinValid/MaxValid.
 2. Preserve the approved Quality model:
      OK, MISSING, INVALID
 3. Prevent metric range changes from invalidating
    existing OK measurements.
 4. Preserve the approved SCRUM-21 database structure.

 IMPORTANT:
 - Run after SCRUM-21.
 - Run first on Development Database.
 - Behavioral tests are stored in a separate file.
 - Requires SQL Server 2019 or later.
=============================================================
*/

-------------------------------------------------------------
-- 1. DATABASE VALIDATION
-------------------------------------------------------------

IF DB_ID(N'SmartMiniDataCenter') IS NULL
BEGIN
    ;THROW 52000,
        'SmartMiniDataCenter does not exist. Run SCRUM-21 first.',
        1;
END;
GO

USE SmartMiniDataCenter;
GO

-------------------------------------------------------------
-- 2. PREFLIGHT VALIDATION
-------------------------------------------------------------

IF OBJECT_ID(N'dbo.Host', N'U') IS NULL
    THROW 52001, 'Missing table dbo.Host.', 1;

IF OBJECT_ID(N'dbo.CollectionCycle', N'U') IS NULL
    THROW 52002, 'Missing table dbo.CollectionCycle.', 1;

IF OBJECT_ID(N'dbo.MetricDefinition', N'U') IS NULL
    THROW 52003, 'Missing table dbo.MetricDefinition.', 1;

IF OBJECT_ID(N'dbo.Measurement', N'U') IS NULL
    THROW 52004, 'Missing table dbo.Measurement.', 1;

IF OBJECT_ID(N'dbo.PowerReading', N'U') IS NULL
    THROW 52005, 'Missing table dbo.PowerReading.', 1;

-- MetricDefinition columns
IF COL_LENGTH(N'dbo.MetricDefinition', N'MetricId') IS NULL
    THROW 52006, 'Missing MetricDefinition.MetricId.', 1;

IF COL_LENGTH(N'dbo.MetricDefinition', N'MinValid') IS NULL
    THROW 52007, 'Missing MetricDefinition.MinValid.', 1;

IF COL_LENGTH(N'dbo.MetricDefinition', N'MaxValid') IS NULL
    THROW 52008, 'Missing MetricDefinition.MaxValid.', 1;

-- Measurement columns
IF COL_LENGTH(N'dbo.Measurement', N'MetricId') IS NULL
    THROW 52009, 'Missing Measurement.MetricId.', 1;

IF COL_LENGTH(N'dbo.Measurement', N'MetricValue') IS NULL
    THROW 52010, 'Missing Measurement.MetricValue.', 1;

IF COL_LENGTH(N'dbo.Measurement', N'Quality') IS NULL
    THROW 52011, 'Missing Measurement.Quality.', 1;

GO

-------------------------------------------------------------
-- 3. CHECK EXISTING DATA
-------------------------------------------------------------

IF EXISTS
(
    SELECT 1
    FROM dbo.Measurement AS x
    INNER JOIN dbo.MetricDefinition AS m
        ON m.MetricId = x.MetricId
    WHERE x.Quality = 'OK'
      AND x.MetricValue IS NOT NULL
      AND
      (
          (m.MinValid IS NOT NULL
           AND x.MetricValue < m.MinValid)

          OR

          (m.MaxValid IS NOT NULL
           AND x.MetricValue > m.MaxValid)
      )
)
BEGIN
    ;THROW 52012,
        'Existing OK measurements are outside their configured metric ranges. Clean or reclassify the data before applying SCRUM-22.',
        1;
END;
GO

-------------------------------------------------------------
-- 4. MEASUREMENT RANGE VALIDATION TRIGGER
-------------------------------------------------------------

CREATE OR ALTER TRIGGER dbo.TR_Measurement_ValidateMetricRange
ON dbo.Measurement
AFTER INSERT, UPDATE
AS
BEGIN
    SET NOCOUNT ON;

    IF EXISTS
    (
        SELECT 1
        FROM inserted AS i
        INNER JOIN dbo.MetricDefinition AS m
            ON m.MetricId = i.MetricId
        WHERE i.Quality = 'OK'
          AND i.MetricValue IS NOT NULL
          AND
          (
              (m.MinValid IS NOT NULL
               AND i.MetricValue < m.MinValid)

              OR

              (m.MaxValid IS NOT NULL
               AND i.MetricValue > m.MaxValid)
          )
    )
    BEGIN
        ;THROW 52013,
            'Measurement rejected: MetricValue is outside MinValid/MaxValid.',
            1;
    END;
END;
GO

-------------------------------------------------------------
-- 5. METRIC RANGE CHANGE PROTECTION TRIGGER
-------------------------------------------------------------

CREATE OR ALTER TRIGGER dbo.TR_MetricDefinition_ProtectRangeChange
ON dbo.MetricDefinition
AFTER UPDATE
AS
BEGIN
    SET NOCOUNT ON;

    -- Continue only when a range column is part of the UPDATE.
    IF NOT (UPDATE(MinValid) OR UPDATE(MaxValid))
        RETURN;

    IF EXISTS
    (
        SELECT 1
        FROM inserted AS m
        INNER JOIN dbo.Measurement AS x
            ON x.MetricId = m.MetricId
        WHERE x.Quality = 'OK'
          AND x.MetricValue IS NOT NULL
          AND
          (
              (m.MinValid IS NOT NULL
               AND x.MetricValue < m.MinValid)

              OR

              (m.MaxValid IS NOT NULL
               AND x.MetricValue > m.MaxValid)
          )
    )
    BEGIN
        ;THROW 52014,
            'Metric range update rejected: Existing OK measurements would become invalid.',
            1;
    END;
END;
GO

-------------------------------------------------------------
-- 6. VERIFICATION - TRIGGERS
-------------------------------------------------------------

SELECT
    tr.name AS TriggerName,
    OBJECT_NAME(tr.parent_id) AS ParentTable,
    tr.is_disabled AS IsDisabled
FROM sys.triggers AS tr
WHERE tr.name IN
(
    N'TR_Measurement_ValidateMetricRange',
    N'TR_MetricDefinition_ProtectRangeChange'
)
ORDER BY tr.name;
GO

-------------------------------------------------------------
-- 7. VERIFICATION - INVALID HISTORICAL READINGS
-------------------------------------------------------------

SELECT
    COUNT(*) AS OutOfRangeOkMeasurementCount
FROM dbo.Measurement AS x
INNER JOIN dbo.MetricDefinition AS m
    ON m.MetricId = x.MetricId
WHERE x.Quality = 'OK'
  AND x.MetricValue IS NOT NULL
  AND
  (
      (m.MinValid IS NOT NULL
       AND x.MetricValue < m.MinValid)

      OR

      (m.MaxValid IS NOT NULL
       AND x.MetricValue > m.MaxValid)
  );
GO

-------------------------------------------------------------
-- END OF SCRUM-22 MIGRATION
-------------------------------------------------------------
