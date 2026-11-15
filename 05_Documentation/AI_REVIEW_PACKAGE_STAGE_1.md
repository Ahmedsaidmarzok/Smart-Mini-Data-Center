# AI Review Package — Stage 1
# Database Architecture and Data Contract Verification

**Stage:** 1 — Database and Data Contract Verification  
**Project:** Smart Mini Data Center (SmartMiniDC)  
**Date:** 2026-11-15  
**Tickets Involved:** SCRUM-00 (project-level), informs SCRUM-23, SCRUM-24, SCRUM-25, SCRUM-26  
**Status:** Complete — awaiting PM approval of 4 items before SCRUM-23 begins

---

## 1. Files Inspected

| File | Size | Purpose |
|------|------|---------|
| `SCRUM-21_Initial_Database.sql` | 20,794 B | Approved schema: 5 tables, 3 triggers, 4 indexes, seed data |
| `SCRUM-22_Metric_Validation.sql` | 6,265 B | Metric range validation triggers |
| `Add_Temperature_Reading_Table.sql` | 1,184 B | Temperature table — UNTAGGED |
| `SCRUM-22_Validation_Tests.sql` | 10,232 B | 11-scenario validation test suite |
| ERD image (uploaded by PM) | — | Conceptual diagram |

---

## 2. Files Created

| File | Location | Purpose |
|------|----------|---------|
| `SCRUM-00_Database_Data_Contract.md` | `05_Documentation/` | Main Stage 1 deliverable |
| `AI_REVIEW_PACKAGE_STAGE_1.md` | `05_Documentation/` | This file |

---

## 3. Files Modified

**None.** No workspace files were modified in Stage 1.

---

## 4. Original Problems Discovered

### P1 — ERD column `QualityStatus` (int) vs SQL `Quality` (varchar)
- **Impact:** Code written against ERD column names would fail.
- **Resolution:** SQL is authoritative. All code will use `Quality varchar(16)`.

### P2 — ERD omits `CalculationMethod`, `ModelVersion`, `EstimatedEnergyWh` from PowerReading
- **Impact:** These are NOT NULL in SQL — a writer built from the ERD would miss required fields.
- **Resolution:** Documented all PowerReading columns from SQL source.

### P3 — PowerReading.Quality cannot store `DIRECT_TELEMETRY` (GAP-1)
- **Impact:** Cannot distinguish direct hardware readings (RAPL, NVML) from model estimates.
- **Classification:** Schema gap — requires migration.
- **Proposed fix:** Add 'DIRECT_TELEMETRY' to CK_PowerReading_Quality CHECK constraint.

### P4 — PowerReading.UQ(CycleId) allows only one power reading per cycle (GAP-2)
- **Impact:** Cannot separately store CPU package power and GPU power for the same cycle.
- **Classification:** Schema gap — requires migration.
- **Proposed fix:** Add `PowerScope varchar(32)`, change UQ to `(CycleId, PowerScope)`.

### P5 — No MetricDefinition seed rows for GPU utilization or GPU memory (GAP-3)
- **Impact:** GPU_PERCENT and GPU_MEM_PERCENT cannot be inserted into dbo.Measurement.
- **Classification:** Missing seed data — requires PM approval of new MetricDefinition rows.
- **GPU temperature:** Covered by TemperatureReading (ComponentType = 'GPU') — no new code needed.
- **GPU power:** Covered by PowerReading (pending GAP-2 migration) — no new code needed.

### P6 — TemperatureReading migration is untagged (GAP-4)
- **Impact:** Cannot use the table until migration is formally tagged and applied.
- **Classification:** Process gap — not a schema design problem.
- **Action:** Tagged copy prepared as `SCRUM-23_Temperature_Reading_Migration.sql`. Not applied.

---

## 5. Important Code Decisions

### D1 — `run_id` is NOT stored in the database
`run_id` is a UUID4 generated once per collection cycle in Python. It is used for log correlation within a single run. It is NOT a database column. Database idempotency relies on the approved unique constraints: `UQ_CollectionCycle_HostTime`, `UQ_Measurement_CycleMetricInstance`, etc.

### D2 — IntervalSeconds = 5 is fixed by DB CHECK constraint
The collection agent must always use a 5-second interval. This is not configurable per cycle because the DB enforces `IntervalSeconds = 5` and will reject any other value.

### D3 — InstanceName distinguishes per-disk and per-NIC rows
- CPU % and RAM % use `InstanceName = ''` (empty string).
- Disk % uses `InstanceName = mount_point_path` (e.g., `'C:'`, `'/'`).
- Network bytes use `InstanceName = nic_name` (e.g., `'eth0'`, `'Ethernet'`).
This is the approved per-interface (Option B) and per-mount (Option A) implementation.

### D4 — Power column name acknowledged as semantic imperfection
`EstimatedPowerWatts` is the existing column name. For direct hardware readings, `CalculationMethod` and `Quality = 'DIRECT_TELEMETRY'` carry the semantic distinction. Renaming the column was deferred to avoid a larger migration.

### D5 — Zero is always OK when in range
A value of 0.0 that passes range checks (`MinValid <= 0 <= MaxValid`) must produce `Quality = 'OK'` with `MetricValue = 0`. It must never become MISSING or INVALID.

### D6 — Canonical MetricCodes are fixed strings
The five seeded codes (`CPU_PERCENT`, `RAM_PERCENT`, `DISK_PERCENT`, `NET_SENT_BYTES`, `NET_RECV_BYTES`) must match the database seed exactly. These are `varchar` values — case-sensitive matching applies.

---

## 6. Database Assumptions

| Assumption | Basis | Risk |
|-----------|-------|------|
| `IntervalSeconds` = 5 is permanent for Sprint 2 | DB CHECK constraint | None — enforced |
| Hosts are pre-registered (not auto-created by agent) | Seed data exists | Low |
| MetricDefinition rows are pre-seeded (not inserted by agent) | Seed data exists | Low |
| `TemperatureReading` table does not currently exist in production DB | No tagged migration applied | Medium — table must be created before use |

---

## 7. Proposed Migrations (NOT applied — PM approval required)

### Migration 1: DIRECT_TELEMETRY quality value
- **SQL:** `DROP CONSTRAINT CK_PowerReading_Quality; ADD CONSTRAINT CK_PowerReading_Quality CHECK (Quality IN ('DIRECT_TELEMETRY', 'ESTIMATED', 'MISSING', 'INVALID'))`
- **Risk:** Low. Non-destructive. Existing rows unaffected.
- **Rollback:** Reverse the ALTER.

### Migration 2: PowerScope column for multi-source power
- **SQL:** `ADD PowerScope varchar(32) NOT NULL DEFAULT 'TOTAL_ESTIMATED'; DROP CONSTRAINT UQ_PowerReading_Cycle; ADD CONSTRAINT UQ_PowerReading_CycleScope UNIQUE (CycleId, PowerScope)`
- **Risk:** Low. Existing rows get default value 'TOTAL_ESTIMATED'. Fully backwards-compatible.
- **Rollback:** Drop column, restore original UQ.

### Migration 3: GPU MetricDefinition seed
- **SQL:** Idempotent `IF NOT EXISTS` inserts for `GPU_PERCENT` and `GPU_MEM_PERCENT`.
- **Risk:** Very low. Idempotent. Rollback by deleting the rows.

### Migration 4: Tag and apply TemperatureReading
- **SQL:** Existing `Add_Temperature_Reading_Table.sql` promoted to `SCRUM-23_Temperature_Reading_Migration.sql`.
- **Risk:** Low. Table creation is idempotent (`IF OBJECT_ID IS NULL`). Rollback by `DROP TABLE dbo.TemperatureReading`.

---

## 8. Tests Executed

**None.** Stage 1 is inspection and documentation only. No code was written or executed.

---

## 9. Unresolved Issues

| ID | Issue | Blocking? |
|----|-------|-----------|
| GAP-1 | PowerReading.Quality cannot store DIRECT_TELEMETRY | Yes — for RAPL/NVML power |
| GAP-2 | PowerReading cannot store CPU and GPU power separately | Yes — for multi-source power |
| GAP-3 | GPU_PERCENT and GPU_MEM_PERCENT not seeded | Yes — for GPU utilization |
| GAP-4 | TemperatureReading migration not formally applied | Yes — for temperature collection |

---

## 10. Questions for Independent Review

1. Are the two proposed PowerReading migrations (GAP-1, GAP-2) the smallest safe changes, or is there a less invasive approach that still preserves measurement provenance?

2. Is the `PowerScope` vocabulary (`CPU_PACKAGE`, `GPU`, `CPU_ESTIMATED`, `TOTAL_ESTIMATED`) appropriate and complete for a university monitoring project of this scale?

3. The column name `EstimatedPowerWatts` will be used for direct hardware readings when `Quality = 'DIRECT_TELEMETRY'`. Is this semantic inconsistency acceptable given the acknowledged limitation, or should a column rename be proposed?

4. Should `run_id` be stored in `CollectionCycle` as an additional (nullable) correlation field, or is the current approach (in-Python only) sufficient?

5. The TemperatureReading table does not have a `HostId` column — host is derived through `CycleId → CollectionCycle → HostId`. Is this join pattern acceptable for query performance at the expected data volume?

---

## 11. Next Steps (pending PM approval)

1. PM approves D1–D4 (or modifies them).
2. Approved migration SQL scripts are executed against the development database.
3. SCRUM-23 implementation begins with:
   - `SCRUM-23_CPU_Collector.py`
   - `SCRUM-23_RAM_Collector.py`
   - `SCRUM-23_Disk_Collector.py`
   - `SCRUM-23_Network_Interface_Collector.py`
   - `SCRUM-23_Temperature_Collector.py`
   - `SCRUM-23_Power_Telemetry_Collector.py`
   - `SCRUM-23_Power_Estimator.py`
   - `SCRUM-23_Collection_Cycle.py` (orchestrator)
   - `SCRUM-23_Collected_Sample.py` (shared data models)
