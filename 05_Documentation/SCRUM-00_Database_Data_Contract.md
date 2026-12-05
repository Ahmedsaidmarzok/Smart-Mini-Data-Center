# SCRUM-00 — Database Architecture and Data Contract
**Project:** Smart Mini Data Center (SmartMiniDC)  
**Database:** `SmartMiniDataCenter`  
**Sprint:** 2  
**Version:** 2.0 (Post-Stage 1 PM Approval)  
**Date:** 2026-11-15  
**Author:** Senior Software Engineer & Database Architect  
**Status:** APPROVED BY PM — AUTHORITATIVE IMPLEMENTATION SPECIFICATION  
**Authority:** SQL Server schema scripts and verified catalog definitions take precedence over ERD illustrations.

---

## 1. Sources of Truth and Priority

1. Approved database schema (`01_Approved_Schema/SCRUM-21_Initial_Database.sql`)
2. Approved sprint migrations (`02_Sprint_Migrations/`):
   - `SCRUM-22_Metric_Validation.sql` (Metric ranges and triggers)
   - `SCRUM-23_Temperature_Reading_Migration.sql` (dbo.TemperatureReading with strict catalog verification)
   - `SCRUM-23_PowerReading_Scope_And_Semantics_Migration.sql` (Consolidated PowerReading column renaming, PowerScope, TelemetrySource, ActualDurationSeconds, and matrix constraints)
   - `SCRUM-23_GPU_MetricDefinition_Seed.sql` (MetricDefinition GPU seeds with provenance tracking)
3. Jira ticket requirements and acceptance criteria (SCRUM-23, SCRUM-24, SCRUM-25, SCRUM-26).
4. Project architecture and engineering guidelines from the Sprint 2 Master Prompt.

---

## 2. Canonical Database Schema (Post-Approved Migrations)

### 2.1 dbo.Host
Represents monitored physical hosts and guest virtual machines.

| Column | SQL Type | Nullable | Constraints & Defaults | Notes |
|---|---|---|---|---|
| `HostId` | `int IDENTITY(1,1)` | NO | PK | Surrogate primary key |
| `HostName` | `nvarchar(128)` | NO | `UQ_Host_HostName` | Unique host identifier |
| `HostType` | `varchar(16)` | NO | `CHECK (HostType IN ('Physical', 'VM'))` | Discriminator |
| `ParentHostId` | `int` | YES | `FK_Host_ParentHost` → `dbo.Host(HostId)` | NULL for Physical, required for VM |
| `OperatingSystem` | `nvarchar(128)` | YES | NULL | OS platform and release |
| `CPUModel` | `nvarchar(128)` | YES | NULL | Processor branding |
| `CPUCoreCount` | `int` | YES | `CHECK (CPUCoreCount IS NULL OR CPUCoreCount > 0)` | Physical or vCPU count |
| `TotalRAMGB` | `decimal(12,3)` | YES | `CHECK (TotalRAMGB IS NULL OR TotalRAMGB > 0)` | Total physical/allocated RAM |
| `IPAddress` | `varchar(45)` | YES | NULL | Primary IPv4/IPv6 address |
| `IsActive` | `bit` | NO | `DEFAULT (1)` | Active monitoring flag |
| `CreatedAtUtc` | `datetime2(3)` | NO | `DEFAULT (SYSUTCDATETIME())` | Creation timestamp |

**Triggers:**
- `TR_Host_PhysicalParent`: Enforces Physical hosts have `ParentHostId IS NULL` and VMs have `ParentHostId IS NOT NULL` pointing to a Physical host.
- `TR_Host_ProtectPowerReadings`: Prevents reclassifying a Physical host as VM if rows exist in `dbo.PowerReading`.

---

### 2.2 dbo.CollectionCycle
Represents an individual 5-second monitoring cycle for a given host.

| Column | SQL Type | Nullable | Constraints & Defaults | Notes |
|---|---|---|---|---|
| `CycleId` | `bigint IDENTITY(1,1)` | NO | PK | Monotonic cycle identifier |
| `HostId` | `int` | NO | `FK_CollectionCycle_Host` → `dbo.Host(HostId)` | Monitored host reference |
| `CollectedAtUtc` | `datetime2(3)` | NO | None | Timestamp of metrics collection |
| `IntervalSeconds` | `int` | NO | `DEFAULT (5)`, `CHECK (IntervalSeconds = 5)` | Fixed 5-second polling interval |
| `Status` | `varchar(16)` | NO | `CHECK (Status IN ('OK', 'PARTIAL', 'ERROR'))` | Cycle aggregate health |
| `AgentVersion` | `varchar(40)` | YES | NULL | Python agent semantic version |
| `ErrorMessage` | `nvarchar(1000)` | YES | NULL | Diagnostic failure detail |
| `InsertedAtUtc` | `datetime2(3)` | NO | `DEFAULT (SYSUTCDATETIME())` | Ingestion timestamp |

**Unique Constraints:**
- `UQ_CollectionCycle_HostTime`: `(HostId, CollectedAtUtc)`
- `UQ_CollectionCycle_CycleHost`: `(CycleId, HostId)` (Required foreign-key target for composite child relationships)

---

### 2.3 dbo.MetricDefinition
Lookup catalog defining system performance metrics and validation boundaries.

| Column | SQL Type | Nullable | Constraints & Defaults | Notes |
|---|---|---|---|---|
| `MetricId` | `int IDENTITY(1,1)` | NO | PK | Metric catalog ID |
| `MetricCode` | `varchar(64)` | NO | `UQ_MetricDefinition_MetricCode` | Unique business code |
| `DisplayName` | `nvarchar(128)` | NO | None | Human-readable label |
| `Category` | `varchar(40)` | NO | None | Subsystem category (`CPU`, `RAM`, `DISK`, `NETWORK`, `GPU`) |
| `Unit` | `varchar(32)` | NO | None | Unit (`%`, `bytes`, etc.) |
| `ValueType` | `varchar(24)` | NO | `CHECK (ValueType IN ('DECIMAL', 'COUNTER'))` | Metric measurement type |
| `MinValid` | `decimal(20,4)` | YES | NULL | Lower range bound |
| `MaxValid` | `decimal(20,4)` | YES | NULL | Upper range bound |
| `Source` | `varchar(64)` | YES | NULL | Origin of metric (`Python psutil`, `nvidia-ml-py`, etc.) |
| `IsActive` | `bit` | NO | `DEFAULT (1)` | Active collection flag |

**Seeded Metric Definitions:**
- `CPU_PERCENT`: DECIMAL, Unit: `%`, Range: [0.0000, 100.0000]
- `RAM_PERCENT`: DECIMAL, Unit: `%`, Range: [0.0000, 100.0000]
- `DISK_PERCENT`: DECIMAL, Unit: `%`, Range: [0.0000, 100.0000]
- `NET_SENT_BYTES`: COUNTER, Unit: `bytes`, Range: [0.0000, NULL]
- `NET_RECV_BYTES`: COUNTER, Unit: `bytes`, Range: [0.0000, NULL]
- `GPU_PERCENT` (Sprint 2 Seed): DECIMAL, Unit: `%`, Range: [0.0000, 100.0000]
- `GPU_MEM_PERCENT` (Sprint 2 Seed): DECIMAL, Unit: `%`, Range: [0.0000, 100.0000]

---

### 2.4 dbo.Measurement
Stores individual subsystem metric readings per cycle.

| Column | SQL Type | Nullable | Constraints & Defaults | Notes |
|---|---|---|---|---|
| `MeasurementId` | `bigint IDENTITY(1,1)` | NO | PK | Surrogate primary key |
| `CycleId` | `bigint` | NO | `FK_Measurement_CollectionCycle` → `dbo.CollectionCycle(CycleId)` | Cycle reference |
| `MetricId` | `int` | NO | `FK_Measurement_MetricDefinition` → `dbo.MetricDefinition(MetricId)` | Metric catalog reference |
| `InstanceName` | `nvarchar(128)` | NO | `DEFAULT (N'')` | Subsystem instance (mount point, NIC name) |
| `MetricValue` | `decimal(20,4)` | YES | NULL | Value (NULL when MISSING or INVALID) |
| `Quality` | `varchar(16)` | NO | `CHECK (Quality IN ('OK', 'MISSING', 'INVALID'))` | Measurement validity |

**Unique Constraint:**
- `UQ_Measurement_CycleMetricInstance`: `(CycleId, MetricId, InstanceName)`

**Triggers:**
- `TR_Measurement_ValidateMetricRange`: Validates `MetricValue` against `MinValid`/`MaxValid` when `Quality = 'OK'`.
- `TR_MetricDefinition_ProtectRangeChange`: Prevents updates to `MinValid`/`MaxValid` that would invalidate historical readings.

---

### 2.5 dbo.PowerReading (Approved Post-Migration Schema)
Stores power and energy telemetry for Physical hosts only. Supports multiple concurrent readings per cycle partitioned by `PowerScope`.

| Column | SQL Type | Nullable | Constraints & Defaults | Notes |
|---|---|---|---|---|
| `PowerReadingId` | `bigint IDENTITY(1,1)` | NO | PK | Surrogate primary key |
| `CycleId` | `bigint` | NO | `FK_PowerReading_CycleHost` → `dbo.CollectionCycle(CycleId, HostId)` | Cycle reference |
| `HostId` | `int` | NO | `FK_PowerReading_Host` → `dbo.Host(HostId)`, `FK_PowerReading_CycleHost` | Physical host reference |
| `HostType` | `varchar(16)` | NO | `DEFAULT ('Physical')`, `CHECK (HostType = 'Physical')` | Fixed physical discriminator |
| `PowerScope` | `varchar(32)` | NO | None | Measurement boundary (`CPU_PACKAGE`, `GPU`, `CPU_ESTIMATED`, `TOTAL_ESTIMATED`) |
| `TelemetrySource` | `varchar(32)` | NO | None | Method category (`HARDWARE_SENSOR`, `MODEL_ESTIMATE`) |
| `CalculationMethod` | `varchar(64)` | NO | None | Exact method name |
| `ModelVersion` | `varchar(40)` | YES | NULL (altered from SCRUM-21 NOT NULL by SCRUM-23 migration) | Model version for estimates; `NULL` for direct hardware sensors |
| `ModelParameters` | `nvarchar(1000)` | YES | NULL | Serialized JSON parameters (NULL for hardware sensors) |
| `PowerWatts` | `decimal(16,4)` | YES | `CHECK` via `CK_PowerReading_Values` (>= 0 iff `OK`) | Canonical average power in Watts |
| `EnergyWh` | `decimal(18,8)` | YES | `CHECK` via `CK_PowerReading_Values` (>= 0 iff `OK`) | Canonical energy consumed in Wh |
| `IntervalSeconds` | `int` | NO | `DEFAULT (5)`, `CHECK (IntervalSeconds = 5)` | Nominal sampling cycle interval |
| `ActualDurationSeconds` | `decimal(7,4)` | YES | `CHECK (ActualDurationSeconds IS NULL OR ActualDurationSeconds > 0)` when `OK` | Actual monotonic elapsed time between hardware counter reads (<= 999.9999) |
| `Quality` | `varchar(16)` | NO | `CHECK (Quality IN ('OK', 'MISSING', 'INVALID'))` | Data quality status |

**Unique Constraint:**
- `UQ_PowerReading_CycleScope`: `(CycleId, PowerScope)` (Replaces legacy `UQ_PowerReading_Cycle(CycleId)`)

**Closed Matrix CHECK Constraint (`CK_PowerReading_ScopeSourceMatrix`):**
```sql
(PowerScope = 'CPU_PACKAGE'    AND TelemetrySource = 'HARDWARE_SENSOR') OR
(PowerScope = 'GPU'            AND TelemetrySource = 'HARDWARE_SENSOR') OR
(PowerScope = 'CPU_ESTIMATED'  AND TelemetrySource = 'MODEL_ESTIMATE')  OR
(PowerScope = 'TOTAL_ESTIMATED' AND TelemetrySource = 'MODEL_ESTIMATE')
```

**Triggers:**
- `TR_PowerReading_PhysicalOnly`: Enforces that `HostId` must belong to a host with `HostType = 'Physical'`.

---

### 2.6 dbo.TemperatureReading
Stores component temperature readings per cycle.

| Column | SQL Type | Nullable | Constraints & Defaults | Notes |
|---|---|---|---|---|
| `TemperatureReadingId` | `bigint IDENTITY(1,1)` | NO | PK | Surrogate primary key |
| `CycleId` | `bigint` | NO | `FK_TemperatureReading_CollectionCycle` → `dbo.CollectionCycle(CycleId)` | Cycle reference |
| `SensorName` | `nvarchar(128)` | NO | None | Hardware sensor identifier |
| `ComponentType` | `varchar(20)` | NO | `CHECK (ComponentType IN ('CPU', 'GPU', 'DISK', 'MOTHERBOARD', 'OTHER'))` | Component category |
| `TemperatureC` | `decimal(6,2)` | YES | Non-NULL iff `Quality = 'OK'`; range `[-40.00, 150.00]` validated in Python (`SCRUM-25`) | Temperature in Celsius |
| `Quality` | `varchar(20)` | NO | `CHECK (Quality IN ('OK', 'MISSING', 'INVALID', 'UNSUPPORTED'))` | Reading validity |

**Unique Constraint:**
- `UQ_TemperatureReading_Cycle_Sensor`: `(CycleId, SensorName)`

---

## 2.7 Authoritative Migration Execution Order
See [`01_Software/02_Database/MIGRATION_EXECUTION_ORDER.md`](../01_Software/02_Database/MIGRATION_EXECUTION_ORDER.md) for the exact step-by-step execution sequence, validation scripts, obsolete script warnings, and rollback ordering.

---

## 3. Power and Energy Mathematical Contract

### 3.1 Intel RAPL (Running Average Power Limit)
- **Scope:** `CPU_PACKAGE`
- **Source:** `HARDWARE_SENSOR`
- **Method:** `INTEL_RAPL_POWERCAP`
- **Telemetry Origin:** Linux sysfs `/sys/class/powercap/intel-rapl/intel-rapl:0/energy_uj`
- **Mathematical Formula:**
  - Let $J_k$ be the energy counter reading in Joules at monotonic time $\tau_k$.
  - Energy counter delta: $\Delta J = J_k - J_{k-1}$ (Joules).
  - Actual elapsed monotonic time: $\Delta t_{actual} = \tau_k - \tau_{k-1}$ (seconds).
  - Counter wrap-around rule: If $\Delta J < 0$, $\Delta J = (J_{max} - J_{k-1}) + J_k$, where $J_{max}$ is derived from `max_energy_range_uj`.
  - True average power:
    $$\text{PowerWatts} = \frac{\Delta J}{\Delta t_{actual}}$$
  - Total energy consumed:
    $$\text{EnergyWh} = \frac{\Delta J}{3600.0}$$
  - Persisted fields: `PowerWatts`, `EnergyWh`, `ActualDurationSeconds = \Delta t_{actual}`, `IntervalSeconds = 5`.

### 3.2 NVIDIA GPU NVML Direct Telemetry
- **Scope:** `GPU`
- **Source:** `HARDWARE_SENSOR`
- **Method:** `NVIDIA_NVML_DIRECT`
- **Telemetry Origin:** NVML API call `nvmlDeviceGetPowerUsage(device)` returning milliwatts.
- **Instantaneous Power:** $P(t) = \text{milliwatts} / 1000.0$ (Watts).
- **Energy Integration:** Numerical trapezoidal integration across $N$ power samples taken during the 5-second cycle:
  $$\text{EnergyWh} = \left( \sum_{i=1}^{N-1} \frac{P(t_{i}) + P(t_{i+1})}{2} \times \frac{t_{i+1} - t_i}{3600.0} \right)$$
- If single-sample measurement is used, average power is $P_k$ and $\text{EnergyWh} = P_k \times \frac{\Delta t_{actual}}{3600.0}$.

### 3.3 Linear CPU Power Estimation
- **Scope:** `CPU_ESTIMATED`
- **Source:** `MODEL_ESTIMATE`
- **Method:** `CPU_LINEAR_MODEL_V1`
- **Formula:**
  $$\text{PowerWatts} = P_{idle} + \left(\frac{\text{CPU\_PERCENT}}{100.0}\right) \times (P_{max} - P_{idle})$$
- **Energy:**
  $$\text{EnergyWh} = \text{PowerWatts} \times \frac{\text{IntervalSeconds}}{3600.0}$$
- **Config Constraints:** $0 < P_{idle} < P_{max}$. If configuration is missing or invalid, do not invent parameters; set `Quality = 'MISSING'`, `PowerWatts = NULL`, `EnergyWh = NULL`.

### 3.4 Anti-Double-Counting Rule
`PowerScope` separates component boundaries. Applications and queries MUST NEVER execute `SUM(PowerWatts)` across all records for a cycle without filtering by `PowerScope`.
- `CPU_PACKAGE`: Subsystem boundary (CPU Package).
- `GPU`: Subsystem boundary (Discrete GPU).
- `CPU_ESTIMATED`: Subsystem estimate (Alternative estimate for CPU).
- `TOTAL_ESTIMATED`: Entire host system boundary.

Summing `CPU_PACKAGE + TOTAL_ESTIMATED` or `CPU_PACKAGE + CPU_ESTIMATED` is double counting.

---

## 4. Reading Quality Rules

| Quality Status | Allowed Tables | Value Requirement | Meaning |
|---|---|---|---|
| `OK` | All | Value MUST be NOT NULL, finite, and within valid range | Valid measured or estimated telemetry |
| `MISSING` | All | Value MUST be NULL | Hardware, sensor, or configuration unavailable |
| `INVALID` | All | Value MUST be NULL | Reading failed physical range or mathematical invariant |
| `UNSUPPORTED` | `TemperatureReading` only | Value MUST be NULL | Operating system or hardware lacks temperature sensor capability |

**Strict Zero-Value Rule:**
`0.0` is a valid reading (e.g. `NET_SENT_BYTES = 0`, `CPU_PERCENT = 0.0`). It MUST NEVER be coerced to `NULL` or marked `MISSING`.
Telemetric absence MUST be stored as `NULL` with `Quality = 'MISSING'`.
Fabricated values (mocking, faking, guessing) are strictly forbidden in production pipelines.

---

## 5. Correlating Telemetry in Python (run_id)
- Each collection cycle in Python generates a `run_id = str(uuid.uuid4())`.
- `run_id` is an in-memory correlation identifier for logging, tracing, and queuing.
- `run_id` is NOT persisted to the database schema. The database uses monotonic integer/bigint identity keys (`HostId`, `CycleId`, `MeasurementId`).
