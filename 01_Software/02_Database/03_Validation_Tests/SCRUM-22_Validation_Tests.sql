
/*
=============================================================
 SCRUM-22 - Validation Tests
 Project: Smart Mini Data Center
 Database: SmartMiniDataCenter
 Baseline: SCRUM-21
 Migration: SCRUM-22_Metric_Validation.sql

 PURPOSE:
 1. Test minimum and maximum boundaries.
 2. Test valid and invalid measurements.
 3. Test MISSING and INVALID quality states.
 4. Test rejection of out-of-range values.
 5. Test multi-row INSERT validation.
 6. Test UPDATE validation.
 7. Test historical metric range protection.

 IMPORTANT:
 - Run only on Development/Test database.
 - Run SCRUM-21 first.
 - Run SCRUM-22_Metric_Validation.sql first.
 - Test records are deleted after successful execution.
=============================================================
*/

USE SmartMiniDataCenter;
GO

SET NOCOUNT ON;
SET XACT_ABORT OFF;

-------------------------------------------------------------
-- 1. TEST CONFIGURATION
-------------------------------------------------------------

DECLARE @TestHostId INT;
DECLARE @MetricId INT;

DECLARE @MinValid DECIMAL(20,4);
DECLARE @MaxValid DECIMAL(20,4);

DECLARE @TestCycleId BIGINT;
DECLARE @TestTime DATETIME2(3);

DECLARE @CaughtError INT;

SELECT TOP (1)
    @TestHostId = HostId
FROM dbo.Host
WHERE IsActive = 1
ORDER BY HostId;

SELECT
    @MetricId = MetricId,
    @MinValid = MinValid,
    @MaxValid = MaxValid
FROM dbo.MetricDefinition
WHERE MetricCode = 'CPU_PERCENT';

IF @TestHostId IS NULL
    THROW 52101, 'No active Host found for testing.', 1;

IF @MetricId IS NULL
    THROW 52102, 'CPU_PERCENT metric was not found.', 1;

IF @MinValid IS NULL OR @MaxValid IS NULL
    THROW 52103, 'CPU_PERCENT requires MinValid and MaxValid.', 1;

IF @MinValid >= @MaxValid
    THROW 52104, 'Invalid CPU_PERCENT range.', 1;

IF NOT EXISTS
(
    SELECT 1
    FROM sys.triggers
    WHERE name = N'TR_Measurement_ValidateMetricRange'
      AND is_disabled = 0
)
    THROW 52105, 'Measurement validation trigger is missing or disabled.', 1;

IF NOT EXISTS
(
    SELECT 1
    FROM sys.triggers
    WHERE name = N'TR_MetricDefinition_ProtectRangeChange'
      AND is_disabled = 0
)
    THROW 52106, 'Metric range protection trigger is missing or disabled.', 1;

PRINT 'TEST CONFIGURATION PASSED.';

-------------------------------------------------------------
-- 2. CREATE TEST COLLECTION CYCLE
-------------------------------------------------------------

BEGIN TRY

    BEGIN TRANSACTION;

    SET @TestTime = SYSUTCDATETIME();

    INSERT INTO dbo.CollectionCycle
    (
        HostId,
        CollectedAtUtc,
        IntervalSeconds,
        Status,
        AgentVersion
    )
    VALUES
    (
        @TestHostId,
        @TestTime,
        5,
        'OK',
        'SCRUM-22-test'
    );

    SET @TestCycleId = CONVERT(BIGINT, SCOPE_IDENTITY());

    IF @TestCycleId IS NULL
        THROW 52107, 'Failed to create test CollectionCycle.', 1;

    COMMIT TRANSACTION;

END TRY
BEGIN CATCH

    IF XACT_STATE() <> 0
        ROLLBACK TRANSACTION;

    THROW;

END CATCH;

-------------------------------------------------------------
-- 3. TEST VALID VALUES
-------------------------------------------------------------

BEGIN TRY

    BEGIN TRANSACTION;

    -- Test 1: Minimum boundary

    INSERT INTO dbo.Measurement
    (
        CycleId, MetricId, InstanceName, MetricValue, Quality
    )
    VALUES
    (
        @TestCycleId, @MetricId,
        N'test-min', @MinValid, 'OK'
    );

    IF @@ROWCOUNT <> 1
        THROW 52108, 'Minimum boundary test failed.', 1;

    PRINT 'PASS: Minimum boundary accepted.';

    -- Test 2: Maximum boundary

    INSERT INTO dbo.Measurement
    (
        CycleId, MetricId, InstanceName, MetricValue, Quality
    )
    VALUES
    (
        @TestCycleId, @MetricId,
        N'test-max', @MaxValid, 'OK'
    );

    IF @@ROWCOUNT <> 1
        THROW 52109, 'Maximum boundary test failed.', 1;

    PRINT 'PASS: Maximum boundary accepted.';

    -- Test 3: Middle value

    INSERT INTO dbo.Measurement
    (
        CycleId, MetricId, InstanceName, MetricValue, Quality
    )
    VALUES
    (
        @TestCycleId, @MetricId,
        N'test-middle',
        (@MinValid + @MaxValid) / 2,
        'OK'
    );

    IF @@ROWCOUNT <> 1
        THROW 52110, 'Middle value test failed.', 1;

    PRINT 'PASS: Middle value accepted.';

    -- Test 4: MISSING with NULL

    INSERT INTO dbo.Measurement
    (
        CycleId, MetricId, InstanceName, MetricValue, Quality
    )
    VALUES
    (
        @TestCycleId, @MetricId,
        N'test-missing', NULL, 'MISSING'
    );

    IF @@ROWCOUNT <> 1
        THROW 52111, 'MISSING test failed.', 1;

    PRINT 'PASS: MISSING with NULL accepted.';

    -- Test 5: INVALID with NULL

    INSERT INTO dbo.Measurement
    (
        CycleId, MetricId, InstanceName, MetricValue, Quality
    )
    VALUES
    (
        @TestCycleId, @MetricId,
        N'test-invalid', NULL, 'INVALID'
    );

    IF @@ROWCOUNT <> 1
        THROW 52112, 'INVALID test failed.', 1;

    PRINT 'PASS: INVALID with NULL accepted.';

    COMMIT TRANSACTION;

END TRY
BEGIN CATCH

    IF XACT_STATE() <> 0
        ROLLBACK TRANSACTION;

    THROW;

END CATCH;

-------------------------------------------------------------
-- 4. TEST BELOW-MINIMUM REJECTION
-------------------------------------------------------------

BEGIN TRY

    BEGIN TRANSACTION;

    INSERT INTO dbo.Measurement
    (
        CycleId, MetricId, InstanceName, MetricValue, Quality
    )
    VALUES
    (
        @TestCycleId, @MetricId,
        N'test-below-min',
        @MinValid - 1,
        'OK'
    );

    -- Reaching here means the invalid value was accepted.
    THROW 52113, 'FAIL: Below-minimum value was accepted.', 1;

END TRY
BEGIN CATCH

    SET @CaughtError = ERROR_NUMBER();

    IF XACT_STATE() <> 0
        ROLLBACK TRANSACTION;

    IF @CaughtError = 52013
        PRINT 'PASS: Below-minimum value rejected.';
    ELSE
        THROW;

END CATCH;

-------------------------------------------------------------
-- 5. TEST ABOVE-MAXIMUM REJECTION
-------------------------------------------------------------

BEGIN TRY

    BEGIN TRANSACTION;

    INSERT INTO dbo.Measurement
    (
        CycleId, MetricId, InstanceName, MetricValue, Quality
    )
    VALUES
    (
        @TestCycleId, @MetricId,
        N'test-above-max',
        @MaxValid + 1,
        'OK'
    );

    THROW 52114, 'FAIL: Above-maximum value was accepted.', 1;

END TRY
BEGIN CATCH

    SET @CaughtError = ERROR_NUMBER();

    IF XACT_STATE() <> 0
        ROLLBACK TRANSACTION;

    IF @CaughtError = 52013
        PRINT 'PASS: Above-maximum value rejected.';
    ELSE
        THROW;

END CATCH;

-------------------------------------------------------------
-- 6. TEST UPDATE VALIDATION
-------------------------------------------------------------

BEGIN TRY

    BEGIN TRANSACTION;

    UPDATE dbo.Measurement
    SET MetricValue = @MaxValid + 1
    WHERE CycleId = @TestCycleId
      AND MetricId = @MetricId
      AND InstanceName = N'test-middle';

    THROW 52115, 'FAIL: Invalid UPDATE was accepted.', 1;

END TRY
BEGIN CATCH

    SET @CaughtError = ERROR_NUMBER();

    IF XACT_STATE() <> 0
        ROLLBACK TRANSACTION;

    IF @CaughtError = 52013
        PRINT 'PASS: Invalid UPDATE rejected.';
    ELSE
        THROW;

END CATCH;

-------------------------------------------------------------
-- 7. TEST MULTI-ROW INSERT
-------------------------------------------------------------

BEGIN TRY

    BEGIN TRANSACTION;

    INSERT INTO dbo.Measurement
    (
        CycleId, MetricId, InstanceName, MetricValue, Quality
    )
    VALUES
    (
        @TestCycleId, @MetricId,
        N'test-multi-valid',
        @MinValid,
        'OK'
    ),
    (
        @TestCycleId, @MetricId,
        N'test-multi-invalid',
        @MaxValid + 1,
        'OK'
    );

    THROW 52116, 'FAIL: Multi-row INSERT accepted an invalid value.', 1;

END TRY
BEGIN CATCH

    SET @CaughtError = ERROR_NUMBER();

    IF XACT_STATE() <> 0
        ROLLBACK TRANSACTION;

    IF @CaughtError = 52013
        PRINT 'PASS: Multi-row INSERT rejected.';

    ELSE
        THROW;

END CATCH;

-- Confirm the failed multi-row INSERT left no records.

IF EXISTS
(
    SELECT 1
    FROM dbo.Measurement
    WHERE CycleId = @TestCycleId
      AND InstanceName IN
      (
          N'test-multi-valid',
          N'test-multi-invalid'
      )
)
    THROW 52117, 'Multi-row INSERT rollback verification failed.', 1;

PRINT 'PASS: Multi-row INSERT left no records.';

-------------------------------------------------------------
-- 8. TEST HISTORICAL RANGE PROTECTION
-------------------------------------------------------------

BEGIN TRY

    BEGIN TRANSACTION;

    UPDATE dbo.MetricDefinition
    SET MaxValid = @MinValid
    WHERE MetricId = @MetricId;

    THROW 52118, 'FAIL: Historical range protection did not work.', 1;

END TRY
BEGIN CATCH

    SET @CaughtError = ERROR_NUMBER();

    IF XACT_STATE() <> 0
        ROLLBACK TRANSACTION;

    IF @CaughtError = 52014
        PRINT 'PASS: Historical range change rejected.';
    ELSE
        THROW;

END CATCH;

-- Confirm original range is preserved.

IF NOT EXISTS
(
    SELECT 1
    FROM dbo.MetricDefinition
    WHERE MetricId = @MetricId
      AND MaxValid = @MaxValid
)
    THROW 52119, 'Original metric range was unexpectedly changed.', 1;

PRINT 'PASS: Original metric range preserved.';

-------------------------------------------------------------
-- 9. CLEANUP TEST DATA
-------------------------------------------------------------

BEGIN TRY

    BEGIN TRANSACTION;

    DELETE FROM dbo.Measurement
    WHERE CycleId = @TestCycleId;

    DELETE FROM dbo.CollectionCycle
    WHERE CycleId = @TestCycleId;

    COMMIT TRANSACTION;

    PRINT 'PASS: Test data cleaned successfully.';

END TRY
BEGIN CATCH

    IF XACT_STATE() <> 0
        ROLLBACK TRANSACTION;

    THROW;

END CATCH;

-------------------------------------------------------------
-- 10. FINAL RESULT
-------------------------------------------------------------

PRINT '=============================================';
PRINT 'ALL SCRUM-22 VALIDATION TESTS PASSED.';
PRINT 'Test records have been removed.';
PRINT '=============================================';
GO
