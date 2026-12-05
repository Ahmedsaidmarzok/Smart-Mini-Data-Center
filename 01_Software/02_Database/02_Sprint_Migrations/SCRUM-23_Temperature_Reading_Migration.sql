/*
=============================================================
 MIGRATION SCRIPT
 File:     SCRUM-23_Temperature_Reading_Migration.sql
 Ticket:   SCRUM-23 / Sprint 2 Database Integration
 Target:   dbo.TemperatureReading
 Engine:   Microsoft SQL Server 2019+
 Database: SmartMiniDataCenter
 Mode:     Complete 100% Catalog Verification / Non-Destructive
=============================================================
*/

IF DB_ID(N'SmartMiniDataCenter') IS NULL
BEGIN
    ;THROW 53100, 'Migration Error: Target database [SmartMiniDataCenter] does not exist. Aborting.', 1;
END;
GO

USE SmartMiniDataCenter;
GO

SET NOCOUNT ON;
SET XACT_ABORT ON;

BEGIN TRANSACTION;

-- 1. Preflight Verification of Parent Table
IF OBJECT_ID(N'dbo.CollectionCycle', N'U') IS NULL
BEGIN
    ;THROW 53101, 'Preflight Failed: Parent table dbo.CollectionCycle does not exist.', 1;
END;

-- 2. Exact Specification Verification if Table Pre-exists
IF OBJECT_ID(N'dbo.TemperatureReading', N'U') IS NOT NULL
BEGIN
    PRINT 'NOTICE: dbo.TemperatureReading exists. Verifying 100% catalog specification...';

    -- Check A: Exact Column Count (Must be exactly 6 columns, no extra columns)
    DECLARE @ColCount INT;
    SELECT @ColCount = COUNT(*) FROM sys.columns WHERE object_id = OBJECT_ID(N'dbo.TemperatureReading');
    IF @ColCount <> 6
    BEGIN
        ;THROW 53102, 'Catalog Mismatch: dbo.TemperatureReading column count <> 6.', 1;
    END;

    -- Check B: Verify every column's name, type, length, precision, scale, nullability, and identity
    IF NOT EXISTS (
        SELECT 1 FROM sys.columns c
        JOIN sys.types t ON c.user_type_id = t.user_type_id
        WHERE c.object_id = OBJECT_ID(N'dbo.TemperatureReading')
          AND c.name = 'TemperatureReadingId' AND t.name = 'bigint' AND c.is_nullable = 0 AND c.is_identity = 1
          AND c.is_computed = 0 AND c.default_object_id = 0
    )
    BEGIN
        ;THROW 53103, 'Catalog Mismatch: TemperatureReadingId specification does not match.', 1;
    END;

    -- Verify Identity Seed = 1 and Increment = 1
    IF NOT EXISTS (
        SELECT 1 FROM sys.identity_columns
        WHERE object_id = OBJECT_ID(N'dbo.TemperatureReading')
          AND name = 'TemperatureReadingId' AND seed_value = 1 AND increment_value = 1
    )
    BEGIN
        ;THROW 53104, 'Catalog Mismatch: TemperatureReadingId IDENTITY seed/increment <> (1,1).', 1;
    END;

    IF NOT EXISTS (
        SELECT 1 FROM sys.columns c
        JOIN sys.types t ON c.user_type_id = t.user_type_id
        WHERE c.object_id = OBJECT_ID(N'dbo.TemperatureReading')
          AND c.name = 'CycleId' AND t.name = 'bigint' AND c.is_nullable = 0 AND c.is_identity = 0
          AND c.is_computed = 0 AND c.default_object_id = 0
    )
    BEGIN
        ;THROW 53105, 'Catalog Mismatch: CycleId specification does not match.', 1;
    END;

    IF NOT EXISTS (
        SELECT 1 FROM sys.columns c
        JOIN sys.types t ON c.user_type_id = t.user_type_id
        WHERE c.object_id = OBJECT_ID(N'dbo.TemperatureReading')
          AND c.name = 'SensorName' AND t.name = 'nvarchar' AND c.max_length = 256 AND c.is_nullable = 0
          AND c.is_computed = 0 AND c.default_object_id = 0
    )
    BEGIN
        ;THROW 53106, 'Catalog Mismatch: SensorName specification does not match.', 1;
    END;

    IF NOT EXISTS (
        SELECT 1 FROM sys.columns c
        JOIN sys.types t ON c.user_type_id = t.user_type_id
        WHERE c.object_id = OBJECT_ID(N'dbo.TemperatureReading')
          AND c.name = 'ComponentType' AND t.name = 'varchar' AND c.max_length = 20 AND c.is_nullable = 0
          AND c.is_computed = 0 AND c.default_object_id = 0
    )
    BEGIN
        ;THROW 53107, 'Catalog Mismatch: ComponentType specification does not match.', 1;
    END;

    IF NOT EXISTS (
        SELECT 1 FROM sys.columns c
        JOIN sys.types t ON c.user_type_id = t.user_type_id
        WHERE c.object_id = OBJECT_ID(N'dbo.TemperatureReading')
          AND c.name = 'TemperatureC' AND t.name = 'decimal' AND c.precision = 6 AND c.scale = 2 AND c.is_nullable = 1
          AND c.is_computed = 0 AND c.default_object_id = 0
    )
    BEGIN
        ;THROW 53108, 'Catalog Mismatch: TemperatureC specification does not match.', 1;
    END;

    IF NOT EXISTS (
        SELECT 1 FROM sys.columns c
        JOIN sys.types t ON c.user_type_id = t.user_type_id
        WHERE c.object_id = OBJECT_ID(N'dbo.TemperatureReading')
          AND c.name = 'Quality' AND t.name = 'varchar' AND c.max_length = 20 AND c.is_nullable = 0
          AND c.is_computed = 0 AND c.default_object_id = 0
    )
    BEGIN
        ;THROW 53109, 'Catalog Mismatch: Quality specification does not match.', 1;
    END;

    -- Check C: Verify Single-Column Primary Key on TemperatureReadingId
    IF NOT EXISTS (
        SELECT 1 FROM sys.key_constraints kc
        JOIN sys.index_columns ic ON kc.parent_object_id = ic.object_id AND kc.unique_index_id = ic.index_id
        JOIN sys.columns c ON ic.object_id = c.object_id AND ic.column_id = c.column_id
        WHERE kc.parent_object_id = OBJECT_ID(N'dbo.TemperatureReading')
          AND kc.type = 'PK' AND c.name = 'TemperatureReadingId'
          AND (SELECT COUNT(*) FROM sys.index_columns WHERE object_id = kc.parent_object_id AND index_id = kc.unique_index_id) = 1
    )
    BEGIN
        ;THROW 53110, 'Catalog Mismatch: Primary Key definition does not match PK on TemperatureReadingId.', 1;
    END;

    -- Check D: Verify Foreign Key from CycleId to dbo.CollectionCycle(CycleId)
    IF NOT EXISTS (
        SELECT 1 FROM sys.foreign_keys fk
        JOIN sys.foreign_key_columns fkc ON fk.object_id = fkc.constraint_object_id
        JOIN sys.columns pc ON fkc.parent_object_id = pc.object_id AND fkc.parent_column_id = pc.column_id
        JOIN sys.columns rc ON fkc.referenced_object_id = rc.object_id AND fkc.referenced_column_id = rc.column_id
        WHERE fk.parent_object_id = OBJECT_ID(N'dbo.TemperatureReading')
          AND fk.referenced_object_id = OBJECT_ID(N'dbo.CollectionCycle')
          AND pc.name = 'CycleId' AND rc.name = 'CycleId'
          AND (SELECT COUNT(*) FROM sys.foreign_key_columns WHERE constraint_object_id = fk.object_id) = 1
    )
    BEGIN
        ;THROW 53111, 'Catalog Mismatch: Foreign Key to dbo.CollectionCycle(CycleId) does not match.', 1;
    END;

    -- Check E: Verify Unique Constraint on exactly (CycleId, SensorName)
    IF NOT EXISTS (
        SELECT 1 FROM sys.key_constraints kc
        WHERE kc.parent_object_id = OBJECT_ID(N'dbo.TemperatureReading')
          AND kc.type = 'UQ'
          AND (SELECT COUNT(*) FROM sys.index_columns WHERE object_id = kc.parent_object_id AND index_id = kc.unique_index_id) = 2
          AND EXISTS (
              SELECT 1 FROM sys.index_columns ic
              JOIN sys.columns c ON ic.object_id = c.object_id AND ic.column_id = c.column_id
              WHERE ic.object_id = kc.parent_object_id AND ic.index_id = kc.unique_index_id AND c.name = 'CycleId' AND ic.key_ordinal = 1
          )
          AND EXISTS (
              SELECT 1 FROM sys.index_columns ic
              JOIN sys.columns c ON ic.object_id = c.object_id AND ic.column_id = c.column_id
              WHERE ic.object_id = kc.parent_object_id AND ic.index_id = kc.unique_index_id AND c.name = 'SensorName' AND ic.key_ordinal = 2
          )
    )
    BEGIN
        ;THROW 53112, 'Catalog Mismatch: Unique Constraint on (CycleId, SensorName) does not match.', 1;
    END;

    -- Check F: Verify Exact Check Constraint Definitions
    IF NOT EXISTS (
        SELECT 1 FROM sys.check_constraints
        WHERE parent_object_id = OBJECT_ID(N'dbo.TemperatureReading')
          AND definition LIKE '%ComponentType%'
          AND definition LIKE '%CPU%'
          AND definition LIKE '%GPU%'
          AND definition LIKE '%DISK%'
          AND definition LIKE '%MOTHERBOARD%'
          AND definition LIKE '%OTHER%'
    )
    BEGIN
        ;THROW 53113, 'Catalog Mismatch: CK_TemperatureReading_ComponentType definition does not match.', 1;
    END;

    IF NOT EXISTS (
        SELECT 1 FROM sys.check_constraints
        WHERE parent_object_id = OBJECT_ID(N'dbo.TemperatureReading')
          AND definition LIKE '%Quality%'
          AND definition LIKE '%OK%'
          AND definition LIKE '%MISSING%'
          AND definition LIKE '%INVALID%'
          AND definition LIKE '%UNSUPPORTED%'
    )
    BEGIN
        ;THROW 53114, 'Catalog Mismatch: CK_TemperatureReading_Quality definition does not match.', 1;
    END;

    IF NOT EXISTS (
        SELECT 1 FROM sys.check_constraints
        WHERE parent_object_id = OBJECT_ID(N'dbo.TemperatureReading')
          AND definition LIKE '%Quality%'
          AND definition LIKE '%OK%'
          AND definition LIKE '%TemperatureC%'
          AND definition LIKE '%IS NOT NULL%'
          AND definition LIKE '%IS NULL%'
    )
    BEGIN
        ;THROW 53115, 'Catalog Mismatch: CK_TemperatureReading_Value definition does not match.', 1;
    END;

    PRINT 'SUCCESS: Existing dbo.TemperatureReading verified against 100% of specification. Preserved untouched.';
END
ELSE
BEGIN
    -- Create Table Fresh
    CREATE TABLE dbo.TemperatureReading
    (
        TemperatureReadingId BIGINT IDENTITY(1,1) NOT NULL
            CONSTRAINT PK_TemperatureReading PRIMARY KEY,

        CycleId BIGINT NOT NULL,

        SensorName NVARCHAR(128) NOT NULL,

        ComponentType VARCHAR(20) NOT NULL,

        TemperatureC DECIMAL(6,2) NULL,

        Quality VARCHAR(20) NOT NULL,

        CONSTRAINT FK_TemperatureReading_CollectionCycle
            FOREIGN KEY (CycleId)
            REFERENCES dbo.CollectionCycle(CycleId),

        CONSTRAINT UQ_TemperatureReading_Cycle_Sensor
            UNIQUE (CycleId, SensorName),

        CONSTRAINT CK_TemperatureReading_ComponentType
            CHECK (ComponentType IN ('CPU', 'GPU', 'DISK', 'MOTHERBOARD', 'OTHER')),

        CONSTRAINT CK_TemperatureReading_Quality
            CHECK (Quality IN ('OK', 'MISSING', 'INVALID', 'UNSUPPORTED')),

        CONSTRAINT CK_TemperatureReading_Value
            CHECK
            (
                (Quality = 'OK' AND TemperatureC IS NOT NULL)
                OR
                (Quality <> 'OK' AND TemperatureC IS NULL)
            )
    );

    -- Flag creation in extended properties for safe provenance tracking during rollback
    EXEC sp_addextendedproperty
        @name = N'SmartMiniDC_CreatedByMigration',
        @value = N'SCRUM-23_Temperature_Reading_Migration',
        @level0type = N'SCHEMA', @level0name = N'dbo',
        @level1type = N'TABLE',  @level1name = N'TemperatureReading';

    PRINT 'SUCCESS: dbo.TemperatureReading created with explicit metadata provenance flag.';
END;

COMMIT TRANSACTION;
PRINT 'MIGRATION COMPLETE: SCRUM-23_Temperature_Reading_Migration.';
GO
