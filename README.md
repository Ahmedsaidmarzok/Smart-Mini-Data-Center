# Smart Mini Data Center

An on-premises infrastructure telemetry, power modeling, and cost monitoring platform built on a physical **Proxmox VE 9.2.2** hypervisor and Ubuntu virtual machines.

> **Deployment Note:** This system operates on an isolated local LAN (`192.168.10.0/24`) with an offline application server VM. There is no public live demo URL; live operational state is documented below via production screenshots and verifiable schema/agent artifacts.

---

## 1. Overview

Small on-premises server rooms and edge deployments often lack hardware smart PDUs, leaving engineering teams without visibility into real-time power draw or per-workload electricity cost. At the same time, hypervisor-only monitoring misses guest OS filesystem and network interface details, while guest-only agents miss host-level energy consumption.

**Smart Mini Data Center** addresses both operational health and energy cost visibility across a virtualized 4-node cluster:

- **Infrastructure Simulation:** Runs on a physical Proxmox VE host (`pve`) managing three Ubuntu VMs: `Monitor-server` (CasaOS and operational monitoring), `app-server` (offline Python telemetry agent), and `db-server` (Microsoft SQL Server).
- **High-Frequency Pipeline:** A Python monitoring agent collects hypervisor REST API metrics and local OS `psutil` counters every **5 seconds**, validates readings against strict database contracts, and persists atomic batches to SQL Server (`SmartMiniDataCenter`).
- **Operational & Financial Visibility:** SQL Server reporting views normalize UTC telemetry into local Cairo time and expose rolling time windows to **Power BI** via **DirectQuery**, tracking live server utilization alongside watt draw and projected monthly electricity cost (EGP).

---

## 2. System Architecture & Data Flow

### Infrastructure & Telemetry Pipeline

```mermaid
flowchart LR
    subgraph PVE["Proxmox VE 9.2.2 Physical Host (pve - 192.168.10.250)"]
        API["Proxmox REST API (/api2/json)"]
        PWR["Linear CPU Power Model (CPU_LINEAR_MODEL_V1)"]

        subgraph VM100["VM 100: Monitor-server (Ubuntu)"]
            CASA["CasaOS & Monitoring UI"]
        end

        subgraph VM101["VM 101: app-server (Ubuntu 26.04.1 LTS - Offline)"]
            PSUTIL["Local OS Counters (psutil)"]
            AGENT["Python Monitoring Agent (5s Cycle)"]
            DLQ["Local Dead-Letter Queue (failed_batches.jsonl)"]
        end

        subgraph VM102["VM 102: db-server (Ubuntu - 192.168.10.104:1433)"]
            SQLDB[("SQL Server: SmartMiniDataCenter")]
            VIEWS["SQL Reporting Views (Cairo Time & Rolling Windows)"]
        end
    end

    PBI["Power BI Desktop (DirectQuery - 5s Auto-Refresh)"]

    API -->|"HTTPS 8006 (PVEAuditor Token)"| AGENT
    PWR --> AGENT
    PSUTIL --> AGENT
    AGENT <-->|"Outage Buffering & FIFO Replay"| DLQ
    AGENT -->|"pyodbc / ODBC Driver 18 (TCP 1433)"| SQLDB
    SQLDB --> VIEWS
    VIEWS -->|"DirectQuery over LAN"| PBI
```

### 3-Tier Automated Data Cleaning Pipeline

```mermaid
flowchart TD
    T1["Tier 1: Python Telemetry Agent (app-server)"]
    T1_DETAIL["Exclude pseudo-filesystems (squashfs, tmpfs, overlay, proc, sysfs)
Exclude loopback and virtual bridges (lo, docker0, veth)
Merge local psutil with Proxmox API without host/timestamp collisions
Reject NaN/Inf, clamp minor CPU burst (>100% to 100%), verify SHA-256 idempotency"]

    T2["Tier 2: SQL Server Engine & Reporting Views (db-server)"]
    T2_DETAIL["Enforce CHECK constraints, catalog MinValid/MaxValid triggers, and Physical-only power rules
Convert CollectedAtUtc (UTC) to Africa/Cairo local timestamps
Apply rolling time windows (e.g., last 10 minutes) to bound DirectQuery scan cost"]

    T3["Tier 3: Power BI Semantic Model & DAX"]
    T3_DETAIL["Handle NULL VM power rows via proportional guest CPU power allocation
Calculate projected monthly electricity cost from local tariff (EGP/kWh)
Convert cumulative network byte counters to MB and apply display bounds checks"]

    T1 --> T1_DETAIL --> T2 --> T2_DETAIL --> T3 --> T3_DETAIL
```

### Cluster Node & Service Roles

| Node / Service | Hostname (`dbo.Host`) | IP / Endpoint | Host Type | Role & Telemetry Responsibility |
|---|---|---|---|---|
| Proxmox VE Host | `pve` | `192.168.10.250:8006` | `Physical` | Hypervisor node; polled via Proxmox REST API and modeled for physical power draw (`45 W` idle to `185 W` max) |
| VM 100 | `Monitor-server` | Local LAN (DHCP/Static) | `VM` | Ubuntu host running CasaOS for container/service supervision; monitored via Proxmox API |
| VM 101 | `app-server` | `192.168.10.101` | `VM` | Offline Ubuntu Server `26.04.1 LTS` running the Python `3.14.4` telemetry agent (`smdc-agent.service`); merges local `psutil` and Proxmox metrics |
| VM 102 | `db-server` | `192.168.10.104:1433` | `VM` | Ubuntu Server hosting Microsoft SQL Server (`SmartMiniDataCenter` relational schema, triggers, and analytical views) |
| Analytics Client | — | Local LAN Workstation | Client | Runs Power BI Desktop connected to `db-server` in DirectQuery mode with 5-second page refresh |

---

## 3. Key Engineering Highlights

### Real-Time 5-Second Telemetry & Outage Resilience
- **Deterministic 5-Second Cycles:** `MonitoringAgentRunner` (`01_Software/01_Monitoring_Agent/services/agent_runner.py`) schedules fixed 5-second collection loops (enforced at the database level by `CK_CollectionCycle_IntervalSeconds`) using monotonic clock accounting and NTP backward-step protection.
- **Transactional Persistence & Dead-Letter Replay:** `SQLServerWriter` (`01_Software/01_Monitoring_Agent/persistence/sql_server_writer.py`) writes each host cycle atomically using `OUTPUT INSERTED.CycleId`, exponential-backoff retries (`RetryHandler`), and an on-disk JSONL dead-letter queue (`QueueManager`). If `db-server` becomes unreachable, batches stream to disk and replay in bounded FIFO passes (up to 25 batches/cycle) upon recovery without poison-message starvation.
- **SHA-256 Payload Idempotency:** Before inserting a replayed `(HostId, CollectedAtUtc)` cycle, `CycleIdempotencyChecker` reconstructs the stored database payload and compares canonical SHA-256 fingerprints—skipping exact duplicates and flagging conflicting payloads.

### Power Modeling & Electricity Cost Tracking
- **Physical Host Power Estimation:** `CPUPowerEstimator` (`01_Software/01_Monitoring_Agent/collectors/power_estimator.py`) models physical host power consumption using linear CPU scaling:
  $$P_{\text{watts}} = P_{\text{idle}} + \left(\frac{\text{CPU}\%}{100}\right) \times (P_{\text{max}} - P_{\text{idle}}), \quad E_{\text{Wh}} = P_{\text{watts}} \times \frac{\Delta t}{3600}$$
- **Hardware Sensor Extensibility & Anti-Double-Counting:** `dbo.PowerReading` enforces a closed `(PowerScope, TelemetrySource)` matrix (`CK_PowerReading_ScopeSourceMatrix`) supporting `CPU_ESTIMATED`, `TOTAL_ESTIMATED`, Intel RAPL (`CPU_PACKAGE`), and NVIDIA NVML (`GPU`) without summing overlapping scopes.
- **Tariff-Based Cost Attribution:** Database trigger `TR_PowerReading_PhysicalOnly` prevents storing fabricated power rows for VMs. Downstream DAX measures distribute physical watt draw across active VMs proportionally by CPU utilization and compute real-time monthly cost projections in EGP.

### 3-Tier Automated Data Cleaning
- **Tier 1 (Python Agent):** Filters virtual filesystems (`DiskCollector`) and loopback/container NICs (`NetworkInterfaceCollector`); avoids reporting Proxmox's placeholder `disk: 0` as `0%` usage when QEMU Guest Agent `fsinfo` is absent (`ProxmoxVMCollector`); reconciles `app-server` local `psutil` readings with hypervisor readings in a single cycle; preserves true `0.0` measurements while encoding unavailable sensors explicitly as `NULL` with `Quality = 'MISSING'` or `'UNSUPPORTED'`.
- **Tier 2 (SQL Server Schema & Views):** Enforces metric range limits dynamically against `dbo.MetricDefinition` (`TR_Measurement_ValidateMetricRange`), protects historical validity on catalog updates (`TR_MetricDefinition_ProtectRangeChange`), converts UTC timestamps to Cairo local time, and restricts DirectQuery queries to rolling time windows.
- **Tier 3 (Power BI / DAX):** Resolves `NULL` VM power readings via proportional CPU estimation, converts raw byte counters into megabytes, computes per-device and cluster-wide EGP electricity cost, and applies visual boundary checks.

---

## 4. Tech Stack

| Layer | Technologies |
|---|---|
| Virtualization & OS | Proxmox VE 9.2.2, QEMU/KVM, Ubuntu Server 26.04.1 LTS, Ubuntu Desktop, CasaOS, `systemd` |
| Telemetry Agent | Python 3.14 (compatible with Python 3.10+), `psutil` 7.1.0, `requests` 2.32.5, `pyodbc` 5.3.0, `python-dotenv` |
| Database & Storage | Microsoft SQL Server (2019+ compatible), T-SQL DDL/Triggers/Views, Microsoft ODBC Driver 18 for SQL Server, JSONL Dead-Letter Queue |
| Analytics & BI | Microsoft Power BI Desktop (DirectQuery mode, DAX measures) |
| Testing & Tooling | `pytest` (14 test modules with deterministic clock, fake hardware providers, and mock SQL Server), `build_usb_bundle.py` offline packager |
| Project Management | Jira (Scrum workflow across 4 sub-teams), Git |

---

## 5. Repository Structure

```text
SmartMiniDataCenter/
├── 01_Software/
│   ├── 01_Monitoring_Agent/                 # Production Python telemetry agent
│   │   ├── collectors/                      # Proxmox REST API, CPU, RAM, Disk, NIC, Temperature, and Power collectors
│   │   ├── config/                          # Immutable AgentConfig, .env loader, readiness checks, and secret redaction
│   │   ├── models/                          # Typed telemetry sample dataclasses and Protocol ports
│   │   ├── persistence/                     # ODBC 18 connection builder, TransactionManager, MetricCatalog, RetryHandler, DLQ, SQLServerWriter
│   │   ├── services/                        # 5-second MonitoringAgentRunner scheduler, VM merge logic, and CollectionCycleService
│   │   ├── validation/                      # Range, quality-state, temperature, power-matrix, and SHA-256 fingerprint validators
│   │   ├── tests/                           # Offline unit, outage-recovery, DLQ, idempotency, and integration test suite
│   │   ├── .env.example                     # Sanitized environment template with placeholder secrets
│   │   ├── main.py                          # CLI composition root (--check-config, --once, --max-cycles)
│   │   ├── README_VM101_DEPLOYMENT.md       # Step-by-step offline deployment runbook for app-server (VM 101)
│   │   └── requirements.txt                 # Pinned Python runtime dependencies
│   ├── 02_Database/                         # Authoritative SQL Server schema and migrations
│   │   ├── 01_Approved_Schema/              # SCRUM-21 baseline database, 5 core tables, triggers, indexes, and host/metric seeds
│   │   ├── 02_Sprint_Migrations/            # SCRUM-22 range triggers, SCRUM-23 temperature/power-scope/GPU migrations & rollbacks
│   │   ├── 03_Validation_Tests/             # Preflight, trigger validation, and post-migration verification SQL scripts
│   │   └── MIGRATION_EXECUTION_ORDER.md     # Exact SQL execution sequence and rollback order
│   ├── 03_Backend_API/                      # Reserved sub-team directory scaffold for REST API extensions
│   └── 04_Dashboard/                        # Reserved sub-team directory scaffold for custom web dashboard assets
├── 02_Hardware/                             # Hardware sub-team workspace scaffold (inventory, specs, power measurement)
├── 03_Network/                              # Networking sub-team workspace scaffold (IP plan, topology, VM config)
├── 04_Data_Analysis/                        # Data Analysis sub-team workspace scaffold (preprocessing, EDA, reports)
├── 05_Documentation/
│   └── SCRUM-00_Database_Data_Contract.md   # Authoritative schema specification, power math formulas, and quality rules
├── 06_Deployment/
│   └── build_usb_bundle.py                  # Reproducible offline USB deployment bundle builder for air-gapped VM 101
├── docs/
│   ├── dashboard.png                        # Live Power BI DirectQuery cluster monitoring screenshot
│   ├── SmartMiniDataCenter_ERD.png          # Post-migration relational database Entity-Relationship Diagram
│   └── schema.dbml                          # Canonical DBML schema definition (7 tables, 61 columns)
├── .gitattributes                           # Line-ending normalization rules
├── .gitignore                               # Exclusions for .env secrets, DLQ logs, caches, virtualenvs, and .dacpac builds
└── pytest.ini                               # Pytest discovery configuration targeting 01_Software/01_Monitoring_Agent/tests
```

---

## 6. Setup & Local Deployment

### Prerequisites
- **Hypervisor & VMs:** Proxmox VE 9.x physical node (`pve`) and Ubuntu VMs reachable over local LAN, with a read-only Proxmox API token assigned the `PVEAuditor` role on `/`.
- **Database Server (`db-server`):** Microsoft SQL Server 2019 or newer listening on TCP `1433`.
- **Application Server (`app-server`):** Python 3.10+ (tested on Python `3.14.4`), Microsoft `ODBC Driver 18 for SQL Server`, and Python packages listed in `01_Software/01_Monitoring_Agent/requirements.txt`.
- **Analytics Workstation:** Microsoft Power BI Desktop with network access to `db-server:1433`.

### 1. Database Schema & Views Setup
Execute the SQL scripts on `db-server` via SSMS or `sqlcmd` in the exact order defined in [`01_Software/02_Database/MIGRATION_EXECUTION_ORDER.md`](01_Software/02_Database/MIGRATION_EXECUTION_ORDER.md):

1. `01_Software/02_Database/01_Approved_Schema/SCRUM-21_Initial_Database.sql` *(creates `SmartMiniDataCenter` and seeds `pve`, `Monitor-server`, `app-server`, `db-server`, and core metrics)*
2. `01_Software/02_Database/02_Sprint_Migrations/SCRUM-22_Metric_Validation.sql`
3. `01_Software/02_Database/03_Validation_Tests/SCRUM-23_Preflight_Validation.sql`
4. `01_Software/02_Database/02_Sprint_Migrations/SCRUM-23_Temperature_Reading_Migration.sql`
5. `01_Software/02_Database/02_Sprint_Migrations/SCRUM-23_PowerReading_Scope_And_Semantics_Migration.sql`
6. `01_Software/02_Database/02_Sprint_Migrations/SCRUM-23_GPU_MetricDefinition_Seed.sql`
7. `01_Software/02_Database/03_Validation_Tests/SCRUM-23_PostMigration_Validation.sql`

Create a least-privilege SQL Server login (`db_datareader`, `db_datawriter`) for the monitoring agent as shown in [`01_Software/01_Monitoring_Agent/README_VM101_DEPLOYMENT.md`](01_Software/01_Monitoring_Agent/README_VM101_DEPLOYMENT.md). Configure analytical SQL views on `SmartMiniDataCenter` to project `CollectedAtUtc` into `Africa/Cairo` local time and filter rolling windows for Power BI DirectQuery consumption.

### 2. Environment Configuration
Copy the template to `.env` inside `01_Software/01_Monitoring_Agent/` and replace the `CHANGE_ME_*` placeholders:

```bash
cp 01_Software/01_Monitoring_Agent/.env.example 01_Software/01_Monitoring_Agent/.env
chmod 600 01_Software/01_Monitoring_Agent/.env
```

Key settings in `.env`:

```ini
SQL_SERVER_HOST=192.168.10.104
SQL_SERVER_PORT=1433
SQL_SERVER_DATABASE=SmartMiniDataCenter
SQL_SERVER_AUTH_MODE=SQL_AUTH
SQL_SERVER_USERNAME=smdc_agent
SQL_SERVER_PASSWORD=<YOUR_SQL_PASSWORD>

PROXMOX_HOST=192.168.10.250
PROXMOX_PORT=8006
PROXMOX_NODE=pve
PROXMOX_TOKEN_ID=monitoring@pve!smdc-agent
PROXMOX_TOKEN_SECRET=<YOUR_PROXMOX_TOKEN_SECRET>
PROXMOX_VERIFY_SSL=false
PROXMOX_PHYSICAL_HOST_NAME=pve
PROXMOX_VM_TARGETS=100:Monitor-server,101:app-server,102:db-server

AGENT_HOST_NAME=app-server
SMDC_HOST_TYPE=VM
COLLECTION_INTERVAL_SECONDS=5
SMDC_ENABLE_ESTIMATION=true
SMDC_POWER_IDLE_WATTS=45.0
SMDC_POWER_MAX_WATTS=185.0
```

Validate configuration readiness (masks all secrets in JSON output):

```bash
python 01_Software/01_Monitoring_Agent/main.py --env-file 01_Software/01_Monitoring_Agent/.env --check-config
```

### 3. Running the Telemetry Agent & Tests

```bash
# Run the offline unit and integration test suite
python -m pytest -v

# Execute a single collection, validation, and SQL persistence cycle
python 01_Software/01_Monitoring_Agent/main.py --once --log-level INFO

# Start continuous 5-second telemetry streaming
python 01_Software/01_Monitoring_Agent/main.py

# Optional: build a clean offline USB deployment bundle for air-gapped transfer to VM 101
python 06_Deployment/build_usb_bundle.py
```

For production daemon deployment under `systemd` (`smdc-agent.service`), follow [`01_Software/01_Monitoring_Agent/README_VM101_DEPLOYMENT.md`](01_Software/01_Monitoring_Agent/README_VM101_DEPLOYMENT.md).

### 4. Power BI DirectQuery Connection
1. Open **Power BI Desktop** on a workstation connected to the `192.168.10.0/24` LAN.
2. Select **Get Data -> SQL Server**, enter server `192.168.10.104,1433` and database `SmartMiniDataCenter`, and choose **DirectQuery** as the Data Connectivity mode.
3. Select the time-windowed reporting views and `dbo.Host` metadata, apply DAX measures for proportional VM power estimation and EGP electricity tariff calculation, and enable **Page Refresh** at a **5-second** interval.

---

## 7. Dashboard & Schema Preview

### Live Power BI DirectQuery Dashboard
Real-time cluster telemetry across all 4 monitored nodes (`pve`, `app-server`, `db-server`, `Monitor-server`) running in DirectQuery mode with 5-second auto-refresh and live electricity cost estimation (`2.10 EGP/kWh`):

![Smart Mini Data Center Power BI DirectQuery Dashboard](docs/dashboard.png)

### Relational Database Schema (ERD)
Post-migration entity-relationship schema of `SmartMiniDataCenter` across all 7 tables and 61 columns defined in [`01_Software/02_Database/`](01_Software/02_Database/) (see [`docs/schema.dbml`](docs/schema.dbml) and [`05_Documentation/SCRUM-00_Database_Data_Contract.md`](05_Documentation/SCRUM-00_Database_Data_Contract.md) for constraints and triggers):

![SmartMiniDataCenter Database ERD](docs/SmartMiniDataCenter_ERD.png)
