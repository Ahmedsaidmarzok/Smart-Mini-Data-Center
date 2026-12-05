# SmartMiniDataCenter — Database Migration Execution Order & Column Audit

**Database Name:** `SmartMiniDataCenter`  
**SQL Engine:** Microsoft SQL Server 2019+  
**Last Updated:** 2026-12-05  

---

## 1. Authoritative Script Execution Order (Fresh or Existing Database)

Execute scripts in SSMS or `sqlcmd` in the exact order below:

1. **Approved Baseline Schema (Creates DB, 5 Core Tables, Host & Metric Seeds)**
   - [`01_Approved_Schema/SCRUM-21_Initial_Database.sql`](01_Approved_Schema/SCRUM-21_Initial_Database.sql)
   - *Note:* Guarded with `IF OBJECT_ID IS NULL`, `IF NOT EXISTS`, and `COL_LENGTH` checks so it is safe to run on both fresh and already-migrated `SmartMiniDataCenter` databases.

2. **Metric Range Validation Triggers**
   - [`02_Sprint_Migrations/SCRUM-22_Metric_Validation.sql`](02_Sprint_Migrations/SCRUM-22_Metric_Validation.sql)
   - *(Optional dev/test verification immediately after Step 2)*: [`03_Validation_Tests/SCRUM-22_Validation_Tests.sql`](03_Validation_Tests/SCRUM-22_Validation_Tests.sql)

3. **Sprint 2 — Preflight Diagnostic (Read-Only Check Before Sprint 2 Migrations)**
   - [`03_Validation_Tests/SCRUM-23_Preflight_Validation.sql`](03_Validation_Tests/SCRUM-23_Preflight_Validation.sql)
   - *Note:* If `dbo.TemperatureReading` does not yet exist before Step 4, Section 5 of Preflight returns 0 rows cleanly.

4. **Sprint 2 — Temperature Telemetry Table (Idempotent & Schema-Verifying)**
   - [`02_Sprint_Migrations/SCRUM-23_Temperature_Reading_Migration.sql`](02_Sprint_Migrations/SCRUM-23_Temperature_Reading_Migration.sql)
   - *(Note: Validates 100% of catalog metadata if `dbo.TemperatureReading` already exists and preserves existing rows untouched.)*

5. **Sprint 2 — PowerReading Canonical Schema & Scope/ModelVersion Migration (Idempotent)**
   - [`02_Sprint_Migrations/SCRUM-23_PowerReading_Scope_And_Semantics_Migration.sql`](02_Sprint_Migrations/SCRUM-23_PowerReading_Scope_And_Semantics_Migration.sql)
   - Renames `EstimatedPowerWatts` -> `PowerWatts` and `EstimatedEnergyWh` -> `EnergyWh`; adds `ActualDurationSeconds`, `PowerScope`, `TelemetrySource`; alters `ModelVersion` to `VARCHAR(40) NULL`; migrates `'ESTIMATED'` -> `'OK'`; replaces `UQ_PowerReading_Cycle` with `UQ_PowerReading_CycleScope`.

6. **Sprint 2 — GPU Metric Definitions Seed (Idempotent & Provenance-Tracked)**
   - [`02_Sprint_Migrations/SCRUM-23_GPU_MetricDefinition_Seed.sql`](02_Sprint_Migrations/SCRUM-23_GPU_MetricDefinition_Seed.sql)

7. **Sprint 2 — Post-Migration Verification (Read-Only Check)**
   - [`03_Validation_Tests/SCRUM-23_PostMigration_Validation.sql`](03_Validation_Tests/SCRUM-23_PostMigration_Validation.sql)

8. **Host Name Registration Alignment Before Running the Python Agent**
   - `SCRUM-21` seeds `pve` (`Physical`, `192.168.10.250`), `Monitor-server` (`VM`, VM 100), `app-server` (`VM`, VM 101, `192.168.10.101`), and `db-server` (`VM`, VM 102, `192.168.10.104`).
   - Set `AGENT_HOST_NAME=app-server`, `PROXMOX_PHYSICAL_HOST_NAME=pve`, and `PROXMOX_VM_TARGETS=100:Monitor-server,101:app-server,102:db-server` in `.env` so [`sql_server_writer.py`](../01_Monitoring_Agent/persistence/sql_server_writer.py) resolves `HostId` cleanly without `HostNotFoundError`.

---

## 2. Reverse Order for Emergency Rollback

If rolling back Sprint 2 (only possible if no `HARDWARE_SENSOR`, multi-scope, NULL-`ModelVersion`, or GPU `Measurement` rows violate data-preservation guards):
1. [`02_Sprint_Migrations/SCRUM-23_Rollback_GPU_MetricDefinition_Seed.sql`](02_Sprint_Migrations/SCRUM-23_Rollback_GPU_MetricDefinition_Seed.sql)
2. [`02_Sprint_Migrations/SCRUM-23_Rollback_PowerReading_Scope_And_Semantics.sql`](02_Sprint_Migrations/SCRUM-23_Rollback_PowerReading_Scope_And_Semantics.sql)
3. [`02_Sprint_Migrations/SCRUM-23_Rollback_Temperature_Reading.sql`](02_Sprint_Migrations/SCRUM-23_Rollback_Temperature_Reading.sql)

---

## 3. Audit of PowerReading Column References Across Active SQL Scripts

| SQL Script | Columns Referenced | Purpose & Status |
|---|---|---|
| `01_Approved_Schema/SCRUM-21_Initial_Database.sql` | `EstimatedPowerWatts`, `EstimatedEnergyWh`, `PowerWatts`, `EnergyWh`, `ModelVersion` (`NOT NULL`) | Baseline DDL & `COL_LENGTH`-guarded index/validation check. Safe on fresh or post-migration DB. |
| `02_Sprint_Migrations/SCRUM-23_PowerReading_Scope_And_Semantics_Migration.sql` | `EstimatedPowerWatts`, `EstimatedEnergyWh`, `PowerWatts`, `EnergyWh`, `PowerScope`, `TelemetrySource`, `ActualDurationSeconds`, `ModelVersion` | Safely handles transition from legacy to canonical columns using `COL_LENGTH` + `EXEC sp_executesql` + idempotent `sys.columns.is_nullable` checks. |
| `02_Sprint_Migrations/SCRUM-23_Rollback_PowerReading_Scope_And_Semantics.sql` | `PowerScope`, `TelemetrySource`, `ActualDurationSeconds`, `PowerWatts`, `EnergyWh`, `EstimatedPowerWatts`, `EstimatedEnergyWh`, `ModelVersion` | Safely reverts canonical columns back to legacy columns using `COL_LENGTH`, NULL `ModelVersion` blocker, and `EXEC sp_executesql`. |
| `03_Validation_Tests/SCRUM-23_Preflight_Validation.sql` | `ModelVersion` | Safe pre-migration inspection (`sys.columns` / `CalculationMethod` / `ModelVersion`). |
| `03_Validation_Tests/SCRUM-23_PostMigration_Validation.sql` | `PowerWatts`, `EnergyWh`, `ActualDurationSeconds`, `PowerScope`, `TelemetrySource`, `ModelVersion` | Verifies final post-migration schema (including `ModelVersion` `is_nullable = 1`). |
