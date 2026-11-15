# AI Review Package — Stage 4: SCRUM-24 SQL Server Persistence Layer
**Project:** Smart Mini Data Center (SmartMiniDC)  
**Database:** `SmartMiniDataCenter`  
**Sprint:** 2  
**Ticket:** SCRUM-24 (SQL Server Persistence, Transaction Management & Dead-Letter Queue)  
**Date:** 2026-11-15  
**Execution Mode:** Greenfield Implementation from Scratch  
**Status:** IMPLEMENTED AND TESTED (76/76 Automated Tests Passing Across Sprint 2)  
**Database Mode:** Strictly Mock / Test Fixtures (Zero live connections, zero migrations executed)

---

## 1. Executive Summary & Review Intent
This review package is prepared for independent engineering audit. It details the complete implementation of **SCRUM-24 (SQL Server Persistence Engine)**, which persists `ValidatedReading` batches produced by SCRUM-25 into Microsoft SQL Server.

### Key Architectural Enforcements:
1. **Resolution of PM Validation Concerns:**
   - **CPU Estimation Parameters:** Explicitly sourced from environment variables `SMDC_POWER_IDLE_WATTS` and `SMDC_POWER_MAX_WATTS` ($0 < P_{idle} < P_{max}$). If unconfigured or invalid, estimated telemetry strictly remains `Quality = 'MISSING'` with `NULL` power and energy. No default or fabricated parameters exist.
   - **TOTAL_ESTIMATED Whole-Host Model:** Enforced by `SCRUM-25_Power_Validation.py` to require explicitly documented whole-host model parameters (`system_idle_watts`, `system_max_watts` and `model_version`). Without them, the reading is rejected as `MISSING`.
   - **MetricDefinition Catalog Lifecycle:** `SCRUM-24_Metric_Catalog.py` queries `dbo.MetricDefinition` as authoritative source, caches metadata with configurable TTL (default 300s), provides stale-while-revalidate resilience on connection loss, and falls back to baseline seeded catalog on cold start.
2. **Transactional Integrity & Insertion Sequence:**
   - Insertion sequence: `dbo.CollectionCycle` $\rightarrow$ `dbo.Measurement` $\rightarrow$ `dbo.TemperatureReading` $\rightarrow$ `dbo.PowerReading` within one atomic transaction (`autocommit=False`).
   - Retrieves `CycleId` via `SELECT SCOPE_IDENTITY();`.
   - If any step fails, the entire transaction is rolled back immediately (`connection.rollback()`).
3. **Physical Host Restriction (`TR_PowerReading_PhysicalOnly`):**
   - The writer strictly enforces that `dbo.PowerReading` rows are ONLY inserted when `db_host_type == 'Physical'`. If power telemetry is present for a VM host, persistence is blocked with `VMHostPowerViolationError` and rolled back.
4. **Zero vs NULL Preservation:**
   - Exact `0.0` values (e.g. `NET_SENT_BYTES = 0.0`) are inserted as `0.0` (NOT NULL).
   - Missing or invalid metrics/temperatures/power are inserted as Python `None` (SQL `NULL`).
5. **Transient Error Handling & Bounded Retries:**
   - `SCRUM-24_Retry_Handler.py` classifies SQL Server errors:
     - Transient (retryable): Deadlocks (1205), query timeouts (-2/258/HYT00), network link failures (08S01).
     - Permanent (non-retryable): Constraint violations (2627, 2601, 547), syntax/type errors.
   - Bounded retries (default 3) with exponential backoff and random jitter.
6. **Dead-Letter Queue & Idempotent Recovery:**
   - `SCRUM-24_Queue_Manager.py` appends failed batches to `failed_batches.jsonl` with atomic `fsync`.
   - Prevents duplicate queuing via `run_id` indexing.
   - `SQLServerWriter.replay_queued_batches()` performs safe replay: checks existing `(HostId, CollectedAtUtc)` cycles to ensure idempotency, persisting unrecorded cycles and acknowledging processed records.

---

## 2. File Inventory & Status

### 2.1 Persistence Package Modules (`01_Software/01_Monitoring_Agent/persistence/`)

| File Path | Purpose | Lines |
|---|---|---|
| [`persistence/SCRUM-24_Metric_Catalog.py`](file:///c:/download/SmartMiniDataCenter/01_Software/01_Monitoring_Agent/persistence/SCRUM-24_Metric_Catalog.py) | Authoritative `dbo.MetricDefinition` cache with TTL, stale-while-revalidate, and cold-start fallback. | 148 |
| [`persistence/SCRUM-24_Retry_Handler.py`](file:///c:/download/SmartMiniDataCenter/01_Software/01_Monitoring_Agent/persistence/SCRUM-24_Retry_Handler.py) | SQL Server exception classifier (1205, HYT00, 2627, 547) and exponential backoff retry handler. | 134 |
| [`persistence/SCRUM-24_Queue_Manager.py`](file:///c:/download/SmartMiniDataCenter/01_Software/01_Monitoring_Agent/persistence/SCRUM-24_Queue_Manager.py) | Dead-letter queue manager appending to `failed_batches.jsonl`, deduplicating, and acknowledging replays. | 225 |
| [`persistence/SCRUM-24_Transaction_Manager.py`](file:///c:/download/SmartMiniDataCenter/01_Software/01_Monitoring_Agent/persistence/SCRUM-24_Transaction_Manager.py) | Connection and atomic transaction context manager guaranteeing automatic commit and rollback. | 82 |
| [`persistence/SCRUM-24_SQL_Server_Writer.py`](file:///c:/download/SmartMiniDataCenter/01_Software/01_Monitoring_Agent/persistence/SCRUM-24_SQL_Server_Writer.py) | Master transactional writer coordinating sequence, host check, idempotency, retries, and queue routing. | 254 |
| [`persistence/__init__.py`](file:///c:/download/SmartMiniDataCenter/01_Software/01_Monitoring_Agent/persistence/__init__.py) | Package initialization exposing clean interfaces and registering hyphenated modules in `sys.modules`. | 47 |

---

### 2.2 Persistence Test Suite (`01_Software/01_Monitoring_Agent/tests/`)

| File Path | Description | Test Count |
|---|---|---|
| [`tests/SCRUM-24_Test_Persistence.py`](file:///c:/download/SmartMiniDataCenter/01_Software/01_Monitoring_Agent/tests/SCRUM-24_Test_Persistence.py) | Unit tests verifying transactional commit, rollback at each stage, zero vs NULL preservation, VM power rejection, transient retry, idempotency, and dead-letter replay. | 12 tests |

---

## 3. Automated Test Execution Summary

The entire suite of 76 tests across Sprint 2 was executed via `pytest`:

```
============================= test session starts =============================
platform win32 -- Python 3.13.7, pytest-9.1.1, pluggy-1.7.0
rootdir: C:\download\SmartMiniDataCenter
configfile: pytest.ini
testpaths: 01_Software/01_Monitoring_Agent/tests
plugins: anyio-4.15.1
collected 76 items

01_Software/01_Monitoring_Agent/tests/SCRUM-23_Test_Collectors.py (21 tests) ............. PASSED [ 27%]
01_Software/01_Monitoring_Agent/tests/SCRUM-23_Test_Power_Monitoring.py (10 tests) ........ PASSED [ 40%]
01_Software/01_Monitoring_Agent/tests/SCRUM-24_Test_Persistence.py (12 tests) ............. PASSED [ 56%]
01_Software/01_Monitoring_Agent/tests/SCRUM-25_Test_Validation_Edge_Cases.py (7 tests) ... PASSED [ 64%]
01_Software/01_Monitoring_Agent/tests/SCRUM-25_Test_Validation_Engine.py (26 tests) ....... PASSED [100%]

============================= 76 passed in 0.27s ==============================
```

### Key Persistence Test Validations:
1. **Complete Successful Insert:** Validated full sequence (`Host` lookup $\rightarrow$ `CollectionCycle` $\rightarrow$ `Measurement` $\rightarrow$ `TemperatureReading` $\rightarrow$ `PowerReading`) with parameterized `?` queries and clean transaction commit.
2. **Stage Rollbacks:** Verified that an injected error on `Measurement` or `PowerReading` triggers `connection.rollback()`, leaving zero partial data committed.
3. **Zero vs NULL Preservation:** Proved that `NET_SENT_BYTES = 0.0000` is passed as `0.0` (NOT NULL), while missing metrics (`DISK_PERCENT`) are passed as Python `None` (SQL `NULL`).
4. **VM Host Power Rejection:** Confirmed that attempting to insert power records for a VM host triggers `VMHostPowerViolationError`, rolls back the transaction, and stores the batch in `failed_batches.jsonl`.
5. **Transient Retries:** Verified that SQL Server deadlock (1205) is detected, retried with exponential backoff, and succeeds without queueing.
6. **Idempotent Replay:** Demonstrated that replaying a pre-existing cycle detects the existing `(HostId, CollectedAtUtc)` row and avoids duplicate insertions.
7. **Dead-Letter Recovery:** Verified that `failed_batches.jsonl` batches are safely loaded, replayed to the database, and acknowledged from the queue file without data loss.

---

## 4. Readiness for Stage 5 (SCRUM-26 Test Fixtures & System Integration)
With SCRUM-23 (Collection), SCRUM-25 (Validation), and SCRUM-24 (Persistence) complete and verified:
- **Stage 5 Objective:** Build reusable test fixtures, mock data generators, and end-to-end integration test harnesses covering all failure scenarios, hardware permutations, and recovery pipelines under `01_Software/01_Monitoring_Agent/tests/fixtures/`.
