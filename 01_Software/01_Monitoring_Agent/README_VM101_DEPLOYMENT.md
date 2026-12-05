# Smart Mini Data Center — Offline Deployment Guide (`app-server` / VM 101)

This guide covers deploying and operating the **Smart Mini Data Center Monitoring Agent** on **`app-server` (VM 101 — `192.168.10.101`)**, running **Ubuntu Server `26.04.1 LTS` (100% offline)** with **Python `3.14.4`** under Linux user **`marzouq_shebl_67`**.

---

## 1. Production Infrastructure & `dbo.Host` Mapping

| Node / VM | IP Address | `dbo.Host.HostName` | `HostType` | Telemetry Source | Notes |
|---|---|---|---|---|---|
| Proxmox VE `9.2.2` Node | `192.168.10.250:8006` | `pve` | `Physical` | Proxmox REST API (`/api2/json`) + Python Linear Power Estimation | Self-signed TLS (`PROXMOX_VERIFY_SSL=false`); software-estimated power (`CPU_LINEAR_MODEL_V1`) |
| VM 100 — Monitor Server | `<ADD_IF_NEEDED>` | `Monitor-server` | `VM` | Proxmox REST API (optional QEMU Guest Agent FS) | Ubuntu Desktop; zero `PowerReading` rows |
| VM 101 — Application Server | `192.168.10.101` | `app-server` | `VM` | Local `psutil` (`7.1.0`) + Proxmox API check (merged into 1 cycle) | Ubuntu Server `26.04.1 LTS` (offline), Python `3.14.4`, user `marzouq_shebl_67` |
| VM 102 — Database Server | `192.168.10.104:1433` | `db-server` | `VM` | Proxmox REST API (optional QEMU Guest Agent FS) | Hosts SQL Server database `SmartMiniDataCenter` |

> [!IMPORTANT]
> `app-server` (`192.168.10.101`) has **no internet access**. Do **not** run `apt` or online `pip install`. Rely strictly on Python `3.14.4` stdlib, `ODBC Driver 18 for SQL Server`, and the pre-installed packages (`pyodbc 5.3.0`, `psutil 7.1.0`, `requests 2.32.5`, `python-dotenv`).

---

## 2. Step 1 — Prepare SQL Server on `db-server` (`192.168.10.104`)

1. Execute the database scripts in the exact order documented in `02_Database/MIGRATION_EXECUTION_ORDER.md`:
   1. `01_Approved_Schema/SCRUM-21_Initial_Database.sql` *(creates/verifies `SmartMiniDataCenter` and seeds `pve`, `Monitor-server`, `app-server`, `db-server`)*
   2. `02_Sprint_Migrations/SCRUM-22_Metric_Validation.sql`
   3. `02_Sprint_Migrations/SCRUM-23_Temperature_Reading_Migration.sql`
   4. `02_Sprint_Migrations/SCRUM-23_PowerReading_Scope_And_Semantics_Migration.sql`
   5. `02_Sprint_Migrations/SCRUM-23_GPU_MetricDefinition_Seed.sql`
   6. `03_Validation_Tests/SCRUM-23_PostMigration_Validation.sql`

   *(Note: If an earlier run seeded legacy names `physical-host-01` / `vm-01..03`, re-running `SCRUM-21_Initial_Database.sql` safely inserts `pve`, `Monitor-server`, `app-server`, and `db-server`; you may optionally set `IsActive = 0` on unused legacy host rows.)*

2. Create or verify the SQL Server Authentication login/user for `app-server` (replace `<DB_PASSWORD>`):

```sql
USE [master];
GO
IF NOT EXISTS (SELECT 1 FROM sys.server_principals WHERE name = N'smdc_agent')
BEGIN
    CREATE LOGIN [smdc_agent] WITH PASSWORD = N'<DB_PASSWORD>', CHECK_POLICY = ON;
END;
GO

USE [SmartMiniDataCenter];
GO
IF NOT EXISTS (SELECT 1 FROM sys.database_principals WHERE name = N'smdc_agent')
BEGIN
    CREATE USER [smdc_agent] FOR LOGIN [smdc_agent];
END;
ALTER ROLE [db_datareader] ADD MEMBER [smdc_agent];
ALTER ROLE [db_datawriter] ADD MEMBER [smdc_agent];
GO
```

3. Confirm TCP `1433` on `db-server` (`192.168.10.104`) allows connections from `app-server` (`192.168.10.101`):

```bash
sudo ufw allow from 192.168.10.101 to any port 1433 proto tcp
```

---

## 3. Step 2 — Create Read-Only Proxmox API Token (`192.168.10.250:8006`)

1. Open `https://192.168.10.250:8006`.
2. Under **Datacenter -> Permissions -> Users**, ensure user `monitoring@pve` exists.
3. Under **Datacenter -> Permissions -> API Tokens**, add token `smdc-agent` for `monitoring@pve` (uncheck **Privilege Separation**, or grant `PVEAuditor` directly to the token on `/`) and record the secret.
4. Under **Datacenter -> Permissions -> Add -> API Token Permission**, assign role `PVEAuditor` on path `/` to `monitoring@pve!smdc-agent`.

---

## 4. Step 3 — Verify Offline Runtime on `app-server` (`192.168.10.101`)

Log in as `marzouq_shebl_67` on `app-server` and confirm the pre-installed environment without network access:

```bash
hostname
# Expected: app-server

python3 --version
# Expected: Python 3.14.4

odbcinst -q -d
# Expected output includes: [ODBC Driver 18 for SQL Server]

python3 -c "import pyodbc, psutil, requests, dotenv; print('pyodbc:', pyodbc.version, '| psutil:', psutil.__version__, '| requests:', requests.__version__)"
# Expected: pyodbc: 5.3.0 | psutil: 7.1.0 | requests: 2.32.5
```

*(If those packages are installed inside an existing virtual environment on `app-server`, substitute that `.venv/bin/python3` path in the commands and `systemd` unit below. If creating a new `.venv` offline from system packages, always pass `--system-site-packages`: `python3 -m venv --system-site-packages /opt/smart-mini-datacenter/agent/.venv`.)*

---

## 5. Step 4 — Copy Agent Package from USB to `/opt/smart-mini-datacenter/agent`

```bash
sudo mkdir -p /opt/smart-mini-datacenter/agent
sudo cp -r /mnt/usb/SmartMiniDataCenter_Agent_USB/01_Monitoring_Agent/. /opt/smart-mini-datacenter/agent/
sudo chown -R marzouq_shebl_67:marzouq_shebl_67 /opt/smart-mini-datacenter
cd /opt/smart-mini-datacenter/agent
```

Optional offline virtual environment inheriting pre-installed site packages:

```bash
python3 -m venv --system-site-packages /opt/smart-mini-datacenter/agent/.venv
/opt/smart-mini-datacenter/agent/.venv/bin/python -c "import pyodbc, psutil, requests, dotenv; print('OK')"
```

---

## 6. Step 5 — Configure `.env` on `app-server`

```bash
cd /opt/smart-mini-datacenter/agent
cp .env.example .env
chmod 600 .env
nano .env
```

Verify key values in `.env`:

```env
SQL_SERVER_HOST=192.168.10.104
SQL_SERVER_PORT=1433
SQL_SERVER_DATABASE=SmartMiniDataCenter
SQL_SERVER_AUTH_MODE=SQL_AUTH
SQL_SERVER_USERNAME=smdc_agent
SQL_SERVER_PASSWORD=<DB_PASSWORD>
SQL_SERVER_DRIVER=ODBC Driver 18 for SQL Server
SQL_SERVER_ENCRYPT=yes
SQL_SERVER_TRUST_SERVER_CERTIFICATE=yes

PROXMOX_HOST=192.168.10.250
PROXMOX_PORT=8006
PROXMOX_NODE=pve
PROXMOX_TOKEN_ID=monitoring@pve!smdc-agent
PROXMOX_TOKEN_SECRET=<PROXMOX_TOKEN_SECRET>
PROXMOX_VERIFY_SSL=false
PROXMOX_TIMEOUT_SECONDS=2.0

PROXMOX_PHYSICAL_HOST_NAME=pve
PROXMOX_VM_TARGETS=100:Monitor-server,101:app-server,102:db-server

AGENT_HOST_NAME=app-server
APP_SERVER_HOST_NAME=app-server
SMDC_HOST_NAME=app-server
SMDC_HOST_TYPE=VM
COLLECTION_INTERVAL_SECONDS=5

SMDC_ENABLE_ESTIMATION=true
SMDC_POWER_IDLE_WATTS=45.0
SMDC_POWER_MAX_WATTS=185.0
SMDC_POWER_MODEL_VERSION=1.0
SMDC_ENABLE_RAPL=false
SMDC_ENABLE_NVML=false
SMDC_FAILED_QUEUE_PATH=dlq/failed_batches.jsonl
```

This generates the exact ODBC Driver 18 connection string:
`DRIVER={ODBC Driver 18 for SQL Server};SERVER=192.168.10.104,1433;DATABASE=SmartMiniDataCenter;UID=smdc_agent;PWD=<DB_PASSWORD>;Encrypt=yes;TrustServerCertificate=yes;`

---

## 7. Step 6 — Validate Config, Connectivity & Single Cycle

```bash
cd /opt/smart-mini-datacenter/agent

# 1. Validate .env (must exit 0 with "status": "READY" and masked secrets)
/opt/smart-mini-datacenter/agent/.venv/bin/python main.py --check-config

# 2. Verify live SQL Server connection via pyodbc 5.3.0 + ODBC Driver 18
/opt/smart-mini-datacenter/agent/.venv/bin/python -c "
from config import load_config_from_env, resolve_sql_connection_string
import pyodbc
cfg = load_config_from_env(env_file='.env')
with pyodbc.connect(resolve_sql_connection_string(cfg), timeout=5) as conn:
    cur = conn.cursor()
    cur.execute('SELECT HostId, HostName, HostType FROM dbo.Host WHERE IsActive = 1 ORDER BY HostId;')
    print('Active dbo.Host rows:', cur.fetchall())
"

# 3. Execute one full collection + SQL persistence cycle
/opt/smart-mini-datacenter/agent/.venv/bin/python main.py --once --log-level INFO
```

Verify stored rows on `db-server` (`192.168.10.104`):

```sql
USE [SmartMiniDataCenter];
GO

SELECT TOP (12) c.CycleId, h.HostName, h.HostType, c.CollectedAtUtc, c.Status, c.ErrorMessage
FROM dbo.CollectionCycle AS c
INNER JOIN dbo.Host AS h ON h.HostId = c.HostId
ORDER BY c.CycleId DESC;

SELECT TOP (25) m.MeasurementId, h.HostName, md.MetricCode, m.InstanceName, m.MetricValue, m.Quality
FROM dbo.Measurement AS m
INNER JOIN dbo.CollectionCycle AS c ON c.CycleId = m.CycleId
INNER JOIN dbo.Host AS h ON h.HostId = c.HostId
INNER JOIN dbo.MetricDefinition AS md ON md.MetricId = m.MetricId
ORDER BY m.MeasurementId DESC;

-- Only 'pve' (Physical) should appear in dbo.PowerReading
SELECT TOP (10) p.PowerReadingId, h.HostName, p.PowerScope, p.CalculationMethod, p.PowerWatts, p.EnergyWh, p.Quality
FROM dbo.PowerReading AS p
INNER JOIN dbo.Host AS h ON h.HostId = p.HostId
ORDER BY p.PowerReadingId DESC;
```

---

## 8. Step 7 — Install & Enable `systemd` Service (`marzouq_shebl_67`)

Create `/etc/systemd/system/smdc-agent.service`:

```ini
[Unit]
Description=Smart Mini Data Center Monitoring Agent (app-server)
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
User=marzouq_shebl_67
Group=marzouq_shebl_67
WorkingDirectory=/opt/smart-mini-datacenter/agent
Environment=PYTHONUNBUFFERED=1
ExecStart=/opt/smart-mini-datacenter/agent/.venv/bin/python /opt/smart-mini-datacenter/agent/main.py --env-file /opt/smart-mini-datacenter/agent/.env
Restart=always
RestartSec=5
KillSignal=SIGTERM
TimeoutStopSec=15
StandardOutput=journal
StandardError=journal

[Install]
WantedBy=multi-user.target
```

Enable and monitor:

```bash
sudo systemctl daemon-reload
sudo systemctl enable --now smdc-agent
sudo systemctl status smdc-agent
journalctl -u smdc-agent -f
```
