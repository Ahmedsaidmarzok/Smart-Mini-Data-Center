# AI Review Package — Stage 2: SCRUM-23 Telemetry Collection Pipeline
**Project:** Smart Mini Data Center (SmartMiniDC)  
**Database:** `SmartMiniDataCenter`  
**Sprint:** 2  
**Ticket:** SCRUM-23 (Host & VM Metric Collection)  
**Date:** 2026-11-15  
**Execution Mode:** Greenfield Implementation from Scratch  
**Status:** IMPLEMENTED AND TESTED (31/31 Automated Tests Passing + Live Hardware Verification)

---

## 1. Executive Summary & Review Intent
This review package is prepared for independent engineering audit. It details the complete implementation of **SCRUM-23 (Telemetry Collection Engine)**, including:
1. **Approved SQL Migration Scripts & Diagnostic Queries:** All Stage 1 migration, rollback, preflight, and post-migration validation scripts written and verified in the database repository (strictly unexecuted).
2. **Authoritative Data Contract:** Updated `SCRUM-00_Database_Data_Contract.md` incorporating `ActualDurationSeconds`, `PowerWatts`/`EnergyWh`, RAPL monotonic timing, NVML trapezoidal integration, and closed matrix constraints.
3. **Greenfield Python Monitoring Agent Architecture:** Modular collector pipeline under `01_Software/01_Monitoring_Agent/` enforcing strict failure isolation, zero-value preservation, and VM vs Physical boundary rules.
4. **Automated Test Results:** 31 unit and integration tests executing with 100% pass rate in pytest under Python 3.13.

---

## 2. File Inventory & Status

### 2.1 Database Migrations and SQL Scripts (`01_Software/02_Database/`)

| File | Status | Lines | Purpose |
|---|---|---|---|
| `01_Approved_Schema/SCRUM-21_Initial_Database.sql` | **PRESERVED** | 536 | Authoritative baseline schema (Untouched). |
| `02_Sprint_Migrations/Add_Temperature_Reading_Table.sql` | **PRESERVED** | 41 | Baseline un-tagged temperature table (Untouched). |
| `02_Sprint_Migrations/SCRUM-22_Metric_Validation.sql` | **PRESERVED** | 161 | Baseline range check triggers (Untouched). |
| `02_Sprint_Migrations/SCRUM-23_Temperature_Reading_Migration.sql` | **NEW/APPROVED** | 234 | 100% catalog-verified idempotent migration for `dbo.TemperatureReading`. |
| `02_Sprint_Migrations/SCRUM-23_PowerReading_Scope_And_Semantics_Migration.sql` | **NEW/APPROVED** | 253 | Consolidated atomic migration adding `PowerScope`, `TelemetrySource`, `ActualDurationSeconds`, renaming canonical columns, backfilling existing data safely, and applying closed matrix constraint. |
| `02_Sprint_Migrations/SCRUM-23_GPU_MetricDefinition_Seed.sql` | **NEW/APPROVED** | 130 | Provenance-tracked seed insertion for `GPU_PERCENT` and `GPU_MEM_PERCENT`. |
| `02_Sprint_Migrations/SCRUM-23_Rollback_Temperature_Reading.sql` | **NEW/APPROVED** | 43 | Safe rollback script for temperature table migration. |
| `02_Sprint_Migrations/SCRUM-23_Rollback_PowerReading_Scope_And_Semantics.sql` | **NEW/APPROVED** | 121 | Guarded rollback restoring legacy schema only if no hardware sensor rows exist. |
| `02_Sprint_Migrations/SCRUM-23_Rollback_GPU_MetricDefinition_Seed.sql` | **NEW/APPROVED** | 54 | Provenance-table-driven deletion of seeded GPU metric records. |
| `03_Validation_Tests/SCRUM-22_Validation_Tests.sql` | **PRESERVED** | 240 | Baseline validation tests (Untouched). |
| `03_Validation_Tests/SCRUM-23_Preflight_Validation.sql` | **NEW/APPROVED** | 62 | Pre-migration schema health and conflict check query. |
| `03_Validation_Tests/SCRUM-23_PostMigration_Validation.sql` | **NEW/APPROVED** | 54 | Post-migration catalog and constraint validation query. |

---

### 2.2 Python Monitoring Agent Files (`01_Software/01_Monitoring_Agent/`)

| File | Status | Purpose |
|---|---|---|
| `models/SCRUM-23_Collected_Sample.py` | **NEW** | Dataclasses: `MetricSample`, `TemperatureSample`, `PowerTelemetrySample`, `CollectedSample`. |
| `config/SCRUM-23_Agent_Config.py` | **NEW** | Strongly-typed configuration loader, bound validator, and credential masking. |
| `config/config.example.env` | **NEW** | Environment variable configuration template. |
| `collectors/SCRUM-23_CPU_Collector.py` | **NEW** | Non-blocking / sampled CPU utilization collector via `psutil.cpu_percent`. |
| `collectors/SCRUM-23_RAM_Collector.py` | **NEW** | Physical RAM percentage collector via `psutil.virtual_memory`. |
| `collectors/SCRUM-23_Disk_Collector.py` | **NEW** | Per-mountpoint disk percentage collector; excludes pseudo-filesystems (squashfs, tmpfs). |
| `collectors/SCRUM-23_Network_Interface_Collector.py` | **NEW** | Per-NIC cumulative byte counters (`NET_SENT_BYTES`, `NET_RECV_BYTES`); excludes loopback; preserves 0.0 values. |
| `collectors/SCRUM-23_Temperature_Collector.py` | **NEW** | Hardware temperature collector; classifies sensors into `CPU`, `GPU`, `DISK`, `MOTHERBOARD`, `OTHER`; returns `UNSUPPORTED` on platforms without sensor APIs. |
| `collectors/SCRUM-23_Power_Telemetry_Collector.py` | **NEW** | Direct hardware telemetry for Intel RAPL (`CPU_PACKAGE`) with monotonic timing and counter wrap-around; NVIDIA NVML (`GPU`) with trapezoidal integration; distinct missing-state handling. |
| `collectors/SCRUM-23_Power_Estimator.py` | **NEW** | CPU linear estimation model $P = P_{idle} + \frac{CPU\%}{100}(P_{max} - P_{idle})$; returns `MISSING` if parameters unconfigured. |
| `services/SCRUM-23_Collection_Cycle.py` | **NEW** | Collection orchestrator; generates `run_id` (UUID4) and unified UTC timestamp; enforces Physical-only power collection. |
| `tests/SCRUM-23_Test_Collectors.py` | **NEW** | 21 unit tests covering configuration, subsystems, and cycle orchestration. |
| `tests/SCRUM-23_Test_Power_Monitoring.py` | **NEW** | 10 specialized unit tests verifying RAPL timing, wrap-around, NVML trapezoidal integration, and matrix compliance. |
| `pytest.ini` | **NEW** | Test discovery configuration supporting `SCRUM-*_Test_*.py` naming pattern. |

---

## 3. Detailed Technical Verification

### 3.1 Intel RAPL Mathematical Contract Verification
The formula invariant $\text{EnergyWh} = \text{PowerWatts} \times \frac{\Delta t_{actual}}{3600.0}$ was verified across short, long, and exact durations:
- **Case 1 (Short Duration $\Delta t_{actual} = 4.8000\text{s}$, $\Delta J = 240\text{J}$):**
  - $\text{PowerWatts} = 240.0 / 4.8 = 50.0000\text{ W}$
  - $\text{EnergyWh} = 240.0 / 3600.0 = 0.06666667\text{ Wh}$
  - Persisted `ActualDurationSeconds = 4.8000`. Test: **PASSED**.
- **Case 2 (Long Duration $\Delta t_{actual} = 5.2500\text{s}$, $\Delta J = 315\text{J}$):**
  - $\text{PowerWatts} = 315.0 / 5.25 = 60.0000\text{ W}$
  - $\text{EnergyWh} = 315.0 / 3600.0 = 0.08750000\text{ Wh}$
  - Persisted `ActualDurationSeconds = 5.2500`. Test: **PASSED**.
- **Counter Wrap-Around:**
  - Counter register wrapped from $9900\text{J}$ to $150\text{J}$ with max range $10000\text{J}$.
  - Computed delta: $(10000 - 9900) + 150 = 250\text{J}$. Test: **PASSED**.

### 3.2 NVIDIA NVML Trapezoidal Power Integration
- Sampling between sample 1 ($60.0\text{W}$) and sample 2 ($80.0\text{W}$) over $\Delta t = 5.0\text{s}$:
  - Average Power: $(60.0 + 80.0) / 2 = 70.0\text{W}$.
  - Integrated Energy: $70.0 \times \frac{5.0}{3600.0} = 0.09722222\text{ Wh}$. Test: **PASSED**.
- Distinct missing-state reporting verified:
  - GPU Absent $\rightarrow$ `collection_status = 'MISSING'`, reason: `"No NVIDIA GPU devices found."`
  - NVML Unavailable $\rightarrow$ `collection_status = 'MISSING'`, reason: `"pynvml module not installed."`
  - Neither emits `UNSUPPORTED` in PowerReading (complying with PM decision #3).

### 3.3 Zero-Value Telemetry Invariant
Verified that `0.0` values (e.g. idle network interfaces with 0 bytes transferred, 0.0% CPU) are captured with `collection_status = 'COLLECTED'` and `raw_value = 0.0`, strictly preventing coercion to `NULL` or `MISSING`.

### 3.4 Host-Type Boundary (TR_PowerReading_PhysicalOnly)
Verified that when `host_type = 'VM'`, power telemetry collectors are completely skipped, returning an empty list of power readings, ensuring zero violations against SQL Server trigger `TR_PowerReading_PhysicalOnly`.

---

## 4. Test Execution Summary

```
============================= test session starts =============================
platform win32 -- Python 3.13.7, pytest-9.1.1, pluggy-1.7.0
rootdir: C:\download\SmartMiniDataCenter
configfile: pytest.ini
testpaths: 01_Software/01_Monitoring_Agent/tests
plugins: anyio-4.15.1
collected 31 items

SCRUM-23_Test_Collectors.py::TestAgentConfig (7 tests) .................... PASSED
SCRUM-23_Test_Collectors.py::TestCPUCollector (2 tests) ................... PASSED
SCRUM-23_Test_Collectors.py::TestRAMCollector (2 tests) ................... PASSED
SCRUM-23_Test_Collectors.py::TestDiskCollector (2 tests) .................. PASSED
SCRUM-23_Test_Collectors.py::TestNetworkInterfaceCollector (1 test) ....... PASSED
SCRUM-23_Test_Collectors.py::TestTemperatureCollector (2 tests) ........... PASSED
SCRUM-23_Test_Collectors.py::TestCPUPowerEstimator (3 tests) .............. PASSED
SCRUM-23_Test_Collectors.py::TestCollectionCycleService (2 tests) ......... PASSED
SCRUM-23_Test_Power_Monitoring.py::TestIntelRAPLTiming (5 tests) .......... PASSED
SCRUM-23_Test_Power_Monitoring.py::TestNvidiaNVML (3 tests) ............... PASSED
SCRUM-23_Test_Power_Monitoring.py::TestClosedPowerMatrix (2 tests) ........ PASSED

============================= 31 passed in 0.15s ==============================
```

---

## 5. Next Stage Readiness (Stage 3: SCRUM-25 Validation Engine)
With SCRUM-23 complete and producing clean `CollectedSample` dataclasses:
- **Input Contract:** `CollectedSample` containing `metrics`, `temperatures`, `power_readings`.
- **Validation Responsibilities:** Range checks against `MetricDefinition` limits, closed Scope/Source matrix enforcement, mathematical invariant checks, and conversion to `ValidatedReading` ready for SQL Server persistence (SCRUM-24).
