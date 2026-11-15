
USE SmartMiniDataCenter;
GO

IF OBJECT_ID(N'dbo.TemperatureReading', N'U') IS NULL
BEGIN
    CREATE TABLE dbo.TemperatureReading
    (
        TemperatureReadingId BIGINT IDENTITY(1,1) PRIMARY KEY,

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
            CHECK (ComponentType IN
            ('CPU', 'GPU', 'DISK', 'MOTHERBOARD', 'OTHER')),

        CONSTRAINT CK_TemperatureReading_Quality
            CHECK (Quality IN
            ('OK', 'MISSING', 'INVALID', 'UNSUPPORTED')),

        CONSTRAINT CK_TemperatureReading_Value
            CHECK
            (
                (Quality = 'OK' AND TemperatureC IS NOT NULL)
                OR
                (Quality <> 'OK' AND TemperatureC IS NULL)
            )
    );
END;
GO
