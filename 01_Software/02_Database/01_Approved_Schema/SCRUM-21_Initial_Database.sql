/*
    SCRUM-21 - Smart Mini Data Center
    SQL Server 2019+

    Tables:
      1. Host
      2. CollectionCycle
      3. MetricDefinition
      4. Measurement
      5. PowerReading

    Power values are model estimates, not physical sensor readings.
*/

IF DB_ID(N'SmartMiniDataCenter') IS NULL
    CREATE DATABASE SmartMiniDataCenter;
GO

USE SmartMiniDataCenter;
GO


/* =========================================================
   HOST
   Contains physical hosts and virtual machines.
   ========================================================= */

IF OBJECT_ID(N'dbo.Host', N'U') IS NULL
BEGIN
    CREATE TABLE dbo.Host
    (
        HostId int IDENTITY(1,1) NOT NULL
            CONSTRAINT PK_Host PRIMARY KEY,

        HostName nvarchar(128) NOT NULL,
        HostType varchar(16) NOT NULL,
        ParentHostId int NULL,

        OperatingSystem nvarchar(128) NULL,
        CPUModel nvarchar(128) NULL,
        CPUCoreCount int NULL,
        TotalRAMGB decimal(12,3) NULL,
        IPAddress varchar(45) NULL,

        IsActive bit NOT NULL
            CONSTRAINT DF_Host_IsActive DEFAULT (1),

        CreatedAtUtc datetime2(3) NOT NULL
            CONSTRAINT DF_Host_CreatedAtUtc
            DEFAULT SYSUTCDATETIME(),

        CONSTRAINT UQ_Host_HostName
            UNIQUE (HostName),

        CONSTRAINT FK_Host_ParentHost
            FOREIGN KEY (ParentHostId)
            REFERENCES dbo.Host(HostId),

        CONSTRAINT CK_Host_HostType
            CHECK (HostType IN ('Physical', 'VM')),

        CONSTRAINT CK_Host_Parent
            CHECK
            (
                (HostType = 'Physical' AND ParentHostId IS NULL)
                OR
                (HostType = 'VM' AND ParentHostId IS NOT NULL)
            ),

        CONSTRAINT CK_Host_CPUCoreCount
            CHECK
            (
                CPUCoreCount IS NULL
                OR CPUCoreCount > 0
            ),

        CONSTRAINT CK_Host_TotalRAMGB
            CHECK
            (
                TotalRAMGB IS NULL
                OR TotalRAMGB > 0
            )
    );
END;
GO


/* Ensure that a VM belongs to a physical host. */

CREATE OR ALTER TRIGGER dbo.TR_Host_PhysicalParent
ON dbo.Host
AFTER INSERT, UPDATE
AS
BEGIN
    SET NOCOUNT ON;

    IF EXISTS
    (
        SELECT 1
        FROM dbo.Host AS ChildHost
        INNER JOIN dbo.Host AS ParentHost
            WITH (UPDLOCK, HOLDLOCK)
            ON ParentHost.HostId = ChildHost.ParentHostId
        WHERE ParentHost.HostType <> 'Physical'
    )
    BEGIN
        THROW 51001,
              'VM parent must be a Physical Host.',
              1;
    END;
END;
GO


/* =========================================================
   COLLECTION CYCLE
   One collection cycle per host and timestamp.
   ========================================================= */

IF OBJECT_ID(N'dbo.CollectionCycle', N'U') IS NULL
BEGIN
    CREATE TABLE dbo.CollectionCycle
    (
        CycleId bigint IDENTITY(1,1) NOT NULL
            CONSTRAINT PK_CollectionCycle PRIMARY KEY,

        HostId int NOT NULL,
        CollectedAtUtc datetime2(3) NOT NULL,

        IntervalSeconds int NOT NULL
            CONSTRAINT DF_CollectionCycle_IntervalSeconds
            DEFAULT (5),

        Status varchar(16) NOT NULL,
        AgentVersion varchar(40) NULL,
        ErrorMessage nvarchar(1000) NULL,

        InsertedAtUtc datetime2(3) NOT NULL
            CONSTRAINT DF_CollectionCycle_InsertedAtUtc
            DEFAULT SYSUTCDATETIME(),

        CONSTRAINT FK_CollectionCycle_Host
            FOREIGN KEY (HostId)
            REFERENCES dbo.Host(HostId),

        CONSTRAINT UQ_CollectionCycle_HostTime
            UNIQUE (HostId, CollectedAtUtc),

        CONSTRAINT UQ_CollectionCycle_CycleHost
            UNIQUE (CycleId, HostId),

        CONSTRAINT CK_CollectionCycle_IntervalSeconds
            CHECK (IntervalSeconds = 5),

        CONSTRAINT CK_CollectionCycle_Status
            CHECK
            (
                Status IN ('OK', 'PARTIAL', 'ERROR')
            )
    );
END;
GO


/* =========================================================
   METRIC DEFINITION
   Defines supported monitoring metrics.
   ========================================================= */

IF OBJECT_ID(N'dbo.MetricDefinition', N'U') IS NULL
BEGIN
    CREATE TABLE dbo.MetricDefinition
    (
        MetricId int IDENTITY(1,1) NOT NULL
            CONSTRAINT PK_MetricDefinition PRIMARY KEY,

        MetricCode varchar(64) NOT NULL,
        DisplayName nvarchar(128) NOT NULL,
        Category varchar(40) NOT NULL,
        Unit varchar(32) NOT NULL,
        ValueType varchar(24) NOT NULL,

        MinValid decimal(20,4) NULL,
        MaxValid decimal(20,4) NULL,

        Source varchar(64) NULL,

        IsActive bit NOT NULL
            CONSTRAINT DF_MetricDefinition_IsActive
            DEFAULT (1),

        CONSTRAINT UQ_MetricDefinition_MetricCode
            UNIQUE (MetricCode),

        CONSTRAINT CK_MetricDefinition_Range
            CHECK
            (
                MinValid IS NULL
                OR MaxValid IS NULL
                OR MinValid <= MaxValid
            ),

        CONSTRAINT CK_MetricDefinition_ValueType
            CHECK
            (
                ValueType IN ('DECIMAL', 'COUNTER')
            )
    );
END;
GO


/* =========================================================
   MEASUREMENT
   Stores metric values collected during each cycle.
   ========================================================= */

IF OBJECT_ID(N'dbo.Measurement', N'U') IS NULL
BEGIN
    CREATE TABLE dbo.Measurement
    (
        MeasurementId bigint IDENTITY(1,1) NOT NULL
            CONSTRAINT PK_Measurement PRIMARY KEY,

        CycleId bigint NOT NULL,
        MetricId int NOT NULL,

        InstanceName nvarchar(128) NOT NULL
            CONSTRAINT DF_Measurement_InstanceName
            DEFAULT (N''),

        MetricValue decimal(20,4) NULL,
        Quality varchar(16) NOT NULL,

        CONSTRAINT FK_Measurement_CollectionCycle
            FOREIGN KEY (CycleId)
            REFERENCES dbo.CollectionCycle(CycleId),

        CONSTRAINT FK_Measurement_MetricDefinition
            FOREIGN KEY (MetricId)
            REFERENCES dbo.MetricDefinition(MetricId),

        CONSTRAINT UQ_Measurement_CycleMetricInstance
            UNIQUE (CycleId, MetricId, InstanceName),

        CONSTRAINT CK_Measurement_Quality
            CHECK
            (
                Quality IN ('OK', 'MISSING', 'INVALID')
            ),

        CONSTRAINT CK_Measurement_ValueQuality
            CHECK
            (
                (
                    Quality = 'OK'
                    AND MetricValue IS NOT NULL
                )
                OR
                (
                    Quality IN ('MISSING', 'INVALID')
                    AND MetricValue IS NULL
                )
            )
    );
END;
GO


/* =========================================================
   POWER READING
   Stores estimated power for physical hosts only.
   ========================================================= */

IF OBJECT_ID(N'dbo.PowerReading', N'U') IS NULL
BEGIN
    CREATE TABLE dbo.PowerReading
    (
        PowerReadingId bigint IDENTITY(1,1) NOT NULL
            CONSTRAINT PK_PowerReading PRIMARY KEY,

        CycleId bigint NOT NULL,
        HostId int NOT NULL,

        HostType varchar(16) NOT NULL
            CONSTRAINT DF_PowerReading_HostType
            DEFAULT ('Physical'),

        CalculationMethod varchar(64) NOT NULL,
        ModelVersion varchar(40) NOT NULL,
        ModelParameters nvarchar(1000) NULL,

        IntervalSeconds int NOT NULL
            CONSTRAINT DF_PowerReading_IntervalSeconds
            DEFAULT (5),

        EstimatedPowerWatts decimal(16,4) NULL,
        EstimatedEnergyWh decimal(18,8) NULL,

        Quality varchar(16) NOT NULL,

        CONSTRAINT FK_PowerReading_CycleHost
            FOREIGN KEY (CycleId, HostId)
            REFERENCES dbo.CollectionCycle(CycleId, HostId),

        CONSTRAINT FK_PowerReading_Host
            FOREIGN KEY (HostId)
            REFERENCES dbo.Host(HostId),

        CONSTRAINT UQ_PowerReading_Cycle
            UNIQUE (CycleId),

        CONSTRAINT CK_PowerReading_HostType
            CHECK (HostType = 'Physical'),

        CONSTRAINT CK_PowerReading_IntervalSeconds
            CHECK (IntervalSeconds = 5),

        CONSTRAINT CK_PowerReading_Quality
            CHECK
            (
                Quality IN ('ESTIMATED', 'MISSING', 'INVALID')
            ),

        CONSTRAINT CK_PowerReading_Values
            CHECK
            (
                (
                    Quality = 'ESTIMATED'
                    AND EstimatedPowerWatts IS NOT NULL
                    AND EstimatedPowerWatts >= 0
                    AND EstimatedEnergyWh IS NOT NULL
                    AND EstimatedEnergyWh >= 0
                )
                OR
                (
                    Quality IN ('MISSING', 'INVALID')
                    AND EstimatedPowerWatts IS NULL
                    AND EstimatedEnergyWh IS NULL
                )
            )
    );
END;
GO


/* Verify that a power-reading host is physically a Physical host. */

CREATE OR ALTER TRIGGER dbo.TR_PowerReading_PhysicalOnly
ON dbo.PowerReading
AFTER INSERT, UPDATE
AS
BEGIN
    SET NOCOUNT ON;

    IF EXISTS
    (
        SELECT 1
        FROM inserted AS NewPowerReading
        INNER JOIN dbo.Host AS HostRecord
            WITH (UPDLOCK, HOLDLOCK)
            ON HostRecord.HostId = NewPowerReading.HostId
        WHERE HostRecord.HostType <> 'Physical'
    )
    BEGIN
        THROW 51002,
              'PowerReading is allowed for Physical Hosts only.',
              1;
    END;
END;
GO


/* Prevent a physical host with power readings from becoming a VM. */

CREATE OR ALTER TRIGGER dbo.TR_Host_ProtectPowerReadings
ON dbo.Host
AFTER UPDATE
AS
BEGIN
    SET NOCOUNT ON;

    IF EXISTS
    (
        SELECT 1
        FROM inserted AS UpdatedHost
        INNER JOIN dbo.PowerReading AS PowerRecord
            ON PowerRecord.HostId = UpdatedHost.HostId
        WHERE UpdatedHost.HostType <> 'Physical'
    )
    BEGIN
        THROW 51003,
              'Cannot change a Host with PowerReadings to VM.',
              1;
    END;
END;
GO


/* =========================================================
   INDEXES
   ========================================================= */

IF NOT EXISTS
(
    SELECT 1
    FROM sys.indexes
    WHERE object_id = OBJECT_ID(N'dbo.Host')
      AND name = N'IX_Host_Parent'
)
BEGIN
    CREATE INDEX IX_Host_Parent
        ON dbo.Host(ParentHostId)
        WHERE ParentHostId IS NOT NULL;
END;
GO


IF NOT EXISTS
(
    SELECT 1
    FROM sys.indexes
    WHERE object_id = OBJECT_ID(N'dbo.CollectionCycle')
      AND name = N'IX_CollectionCycle_Recent'
)
BEGIN
    CREATE INDEX IX_CollectionCycle_Recent
        ON dbo.CollectionCycle(CollectedAtUtc DESC, HostId)
        INCLUDE (Status);
END;
GO


IF NOT EXISTS
(
    SELECT 1
    FROM sys.indexes
    WHERE object_id = OBJECT_ID(N'dbo.Measurement')
      AND name = N'IX_Measurement_Metric'
)
BEGIN
    CREATE INDEX IX_Measurement_Metric
        ON dbo.Measurement(MetricId, CycleId)
        INCLUDE (MetricValue, Quality);
END;
GO


IF NOT EXISTS
(
    SELECT 1
    FROM sys.indexes
    WHERE object_id = OBJECT_ID(N'dbo.PowerReading')
      AND name = N'IX_PowerReading_HostCycle'
)
BEGIN
    IF COL_LENGTH(N'dbo.PowerReading', N'EstimatedPowerWatts') IS NOT NULL
    BEGIN
        EXEC sp_executesql N'
            CREATE INDEX IX_PowerReading_HostCycle
                ON dbo.PowerReading(HostId, CycleId)
                INCLUDE (EstimatedPowerWatts, EstimatedEnergyWh);
        ';
    END
    ELSE IF COL_LENGTH(N'dbo.PowerReading', N'PowerWatts') IS NOT NULL
    BEGIN
        EXEC sp_executesql N'
            CREATE INDEX IX_PowerReading_HostCycle
                ON dbo.PowerReading(HostId, CycleId)
                INCLUDE (PowerWatts, EnergyWh);
        ';
    END;
END;
GO


/* =========================================================
   HOST SEED DATA
   Aligns with Proxmox VE 9.2.2 node 'pve' and VMs 100/101/102:
     - pve             (Physical, 192.168.10.250)
     - Monitor-server  (VM 100, Ubuntu Desktop)
     - app-server      (VM 101, Ubuntu Server 26.04.1 LTS, 192.168.10.101)
     - db-server       (VM 102, Ubuntu Server, 192.168.10.104)
   ========================================================= */

IF NOT EXISTS
(
    SELECT 1
    FROM dbo.Host
    WHERE HostName = N'pve'
)
BEGIN
    INSERT INTO dbo.Host
    (
        HostName,
        HostType,
        OperatingSystem,
        CPUModel,
        CPUCoreCount,
        TotalRAMGB,
        IPAddress
    )
    VALUES
    (
        N'pve',
        'Physical',
        N'Proxmox VE 9.2.2',
        N'Proxmox Physical Host CPU',
        8,
        32.000,
        '192.168.10.250'
    );
END;
GO


DECLARE @PhysicalHostId int =
(
    SELECT HostId
    FROM dbo.Host
    WHERE HostName = N'pve'
);

IF EXISTS
(
    SELECT 1
    FROM dbo.Host
    WHERE HostName = N'pve'
      AND HostType <> 'Physical'
)
BEGIN
    THROW 51004,
          'Seed host name pve exists but is not Physical.',
          1;
END;


IF NOT EXISTS
(
    SELECT 1 FROM dbo.Host WHERE HostName = N'Monitor-server'
)
BEGIN
    INSERT INTO dbo.Host
    (
        HostName,
        HostType,
        ParentHostId,
        OperatingSystem,
        CPUCoreCount,
        TotalRAMGB,
        IPAddress
    )
    VALUES
    (
        N'Monitor-server',
        'VM',
        @PhysicalHostId,
        N'Ubuntu Desktop',
        2,
        4.000,
        NULL
    );
END;


IF NOT EXISTS
(
    SELECT 1 FROM dbo.Host WHERE HostName = N'app-server'
)
BEGIN
    INSERT INTO dbo.Host
    (
        HostName,
        HostType,
        ParentHostId,
        OperatingSystem,
        CPUCoreCount,
        TotalRAMGB,
        IPAddress
    )
    VALUES
    (
        N'app-server',
        'VM',
        @PhysicalHostId,
        N'Ubuntu Server 26.04.1 LTS',
        2,
        4.000,
        '192.168.10.101'
    );
END;


IF NOT EXISTS
(
    SELECT 1 FROM dbo.Host WHERE HostName = N'db-server'
)
BEGIN
    INSERT INTO dbo.Host
    (
        HostName,
        HostType,
        ParentHostId,
        OperatingSystem,
        CPUCoreCount,
        TotalRAMGB,
        IPAddress
    )
    VALUES
    (
        N'db-server',
        'VM',
        @PhysicalHostId,
        N'Ubuntu Server',
        2,
        4.000,
        '192.168.10.104'
    );
END;
GO


/* =========================================================
   METRIC SEED DATA
   ========================================================= */

IF NOT EXISTS
(
    SELECT 1
    FROM dbo.MetricDefinition
    WHERE MetricCode = 'CPU_PERCENT'
)
BEGIN
    INSERT INTO dbo.MetricDefinition
    (
        MetricCode,
        DisplayName,
        Category,
        Unit,
        ValueType,
        MinValid,
        MaxValid,
        Source
    )
    VALUES
    (
        'CPU_PERCENT',
        N'CPU Usage',
        'CPU',
        '%',
        'DECIMAL',
        0,
        100,
        'Python psutil'
    );
END;


IF NOT EXISTS
(
    SELECT 1
    FROM dbo.MetricDefinition
    WHERE MetricCode = 'RAM_PERCENT'
)
BEGIN
    INSERT INTO dbo.MetricDefinition
    (
        MetricCode,
        DisplayName,
        Category,
        Unit,
        ValueType,
        MinValid,
        MaxValid,
        Source
    )
    VALUES
    (
        'RAM_PERCENT',
        N'RAM Usage',
        'RAM',
        '%',
        'DECIMAL',
        0,
        100,
        'Python psutil'
    );
END;


IF NOT EXISTS
(
    SELECT 1
    FROM dbo.MetricDefinition
    WHERE MetricCode = 'DISK_PERCENT'
)
BEGIN
    INSERT INTO dbo.MetricDefinition
    (
        MetricCode,
        DisplayName,
        Category,
        Unit,
        ValueType,
        MinValid,
        MaxValid,
        Source
    )
    VALUES
    (
        'DISK_PERCENT',
        N'Disk Usage',
        'DISK',
        '%',
        'DECIMAL',
        0,
        100,
        'Python psutil'
    );
END;


IF NOT EXISTS
(
    SELECT 1
    FROM dbo.MetricDefinition
    WHERE MetricCode = 'NET_SENT_BYTES'
)
BEGIN
    INSERT INTO dbo.MetricDefinition
    (
        MetricCode,
        DisplayName,
        Category,
        Unit,
        ValueType,
        MinValid,
        Source
    )
    VALUES
    (
        'NET_SENT_BYTES',
        N'Network Bytes Sent',
        'NETWORK',
        'bytes',
        'COUNTER',
        0,
        'Python psutil'
    );
END;


IF NOT EXISTS
(
    SELECT 1
    FROM dbo.MetricDefinition
    WHERE MetricCode = 'NET_RECV_BYTES'
)
BEGIN
    INSERT INTO dbo.MetricDefinition
    (
        MetricCode,
        DisplayName,
        Category,
        Unit,
        ValueType,
        MinValid,
        Source
    )
    VALUES
    (
        'NET_RECV_BYTES',
        N'Network Bytes Received',
        'NETWORK',
        'bytes',
        'COUNTER',
        0,
        'Python psutil'
    );
END;
GO


/* =========================================================
   VALIDATION QUERIES
   ========================================================= */

SELECT
    HostId,
    HostName,
    HostType,
    ParentHostId
FROM dbo.Host
ORDER BY HostId;


/* Expected inventory count: 4 */

SELECT COUNT(*) AS InventoryCount
FROM dbo.Host
WHERE HostName IN
(
    N'pve',
    N'Monitor-server',
    N'app-server',
    N'db-server'
);


/* Number of cycles per host */

SELECT
    HostRecord.HostName,
    COUNT(CollectionRecord.CycleId) AS CycleCount
FROM dbo.Host AS HostRecord
LEFT JOIN dbo.CollectionCycle AS CollectionRecord
    ON CollectionRecord.HostId = HostRecord.HostId
GROUP BY HostRecord.HostName;


/* Latest measurements */

SELECT TOP (40)
    HostRecord.HostName,
    CollectionRecord.CollectedAtUtc,
    MetricRecord.MetricCode,
    MeasurementRecord.MetricValue,
    MeasurementRecord.Quality
FROM dbo.Measurement AS MeasurementRecord
INNER JOIN dbo.CollectionCycle AS CollectionRecord
    ON CollectionRecord.CycleId = MeasurementRecord.CycleId
INNER JOIN dbo.Host AS HostRecord
    ON HostRecord.HostId = CollectionRecord.HostId
INNER JOIN dbo.MetricDefinition AS MetricRecord
    ON MetricRecord.MetricId = MeasurementRecord.MetricId
ORDER BY CollectionRecord.CollectedAtUtc DESC;


/* Expected result: 0 */

SELECT COUNT(*) AS InvalidPowerHostCount
FROM dbo.PowerReading AS PowerRecord
INNER JOIN dbo.Host AS HostRecord
    ON HostRecord.HostId = PowerRecord.HostId
WHERE HostRecord.HostType <> 'Physical';


/* Expected result: 0 */

SELECT COUNT(*) AS WrongPowerCycleCount
FROM dbo.PowerReading AS PowerRecord
INNER JOIN dbo.CollectionCycle AS CollectionRecord
    ON CollectionRecord.CycleId = PowerRecord.CycleId
WHERE CollectionRecord.HostId <> PowerRecord.HostId;


/* Expected result: 0 */

SELECT COUNT(*) AS InvalidNullQualityCount
FROM dbo.Measurement
WHERE
    (Quality <> 'OK' AND MetricValue IS NOT NULL)
    OR
    (Quality = 'OK' AND MetricValue IS NULL);


/* Expected result: 0 */

SELECT COUNT(*) AS DuplicateCycleCount
FROM
(
    SELECT
        HostId,
        CollectedAtUtc
    FROM dbo.CollectionCycle
    GROUP BY
        HostId,
        CollectedAtUtc
    HAVING COUNT(*) > 1
) AS DuplicateCycles;


/* Expected gap: approximately 5,000 milliseconds */

SELECT
    HostRecord.HostName,
    CollectionRecord.CollectedAtUtc,
    DATEDIFF_BIG
    (
        millisecond,
        LAG(CollectionRecord.CollectedAtUtc)
            OVER
            (
                PARTITION BY CollectionRecord.HostId
                ORDER BY CollectionRecord.CollectedAtUtc
            ),
        CollectionRecord.CollectedAtUtc
    ) AS GapMilliseconds
FROM dbo.CollectionCycle AS CollectionRecord
INNER JOIN dbo.Host AS HostRecord
    ON HostRecord.HostId = CollectionRecord.HostId
ORDER BY
    HostRecord.HostName,
    CollectionRecord.CollectedAtUtc;


/* Expected result: 0 */

SELECT COUNT(*) AS BadMetricRangeCount
FROM dbo.Measurement AS MeasurementRecord
INNER JOIN dbo.MetricDefinition AS MetricRecord
    ON MetricRecord.MetricId = MeasurementRecord.MetricId
WHERE MeasurementRecord.MetricValue IS NOT NULL
  AND
  (
      (
          MetricRecord.MinValid IS NOT NULL
          AND MeasurementRecord.MetricValue < MetricRecord.MinValid
      )
      OR
      (
          MetricRecord.MaxValid IS NOT NULL
          AND MeasurementRecord.MetricValue > MetricRecord.MaxValid
      )
  );


/*
    Energy in Wh:
    watts * interval seconds / 3600
    Expected result: 0
    Safe on both pre-migration (EstimatedPowerWatts/EstimatedEnergyWh)
    and post-migration (PowerWatts/EnergyWh) schemas.
*/

IF COL_LENGTH(N'dbo.PowerReading', N'EstimatedPowerWatts') IS NOT NULL
BEGIN
    EXEC sp_executesql N'
        SELECT COUNT(*) AS BadEnergyEstimateCount
        FROM dbo.PowerReading
        WHERE Quality = ''ESTIMATED''
          AND ABS(EstimatedEnergyWh - (EstimatedPowerWatts * IntervalSeconds / 3600.0)) > 0.00001;
    ';
END
ELSE IF COL_LENGTH(N'dbo.PowerReading', N'PowerWatts') IS NOT NULL
BEGIN
    EXEC sp_executesql N'
        SELECT COUNT(*) AS BadEnergyEstimateCount
        FROM dbo.PowerReading
        WHERE Quality = ''OK''
          AND TelemetrySource = ''MODEL_ESTIMATE''
          AND ABS(EnergyWh - (PowerWatts * IntervalSeconds / 3600.0)) > 0.00001;
    ';
END;
GO
