# Smart Mini Data Center

University Engineering Project simulating a virtualized mini data center on **Proxmox VE 9.2.2** with real-time OS/hypervisor telemetry, software-modeled physical host power estimation, and **Microsoft SQL Server** persistence.

---

## Infrastructure Overview

| Node / VM | IP Address | Hostname (`dbo.Host`) | OS / Role |
|---|---|---|---|
| Proxmox VE Host | `192.168.10.250:8006` | `pve` | Physical hypervisor node (polled via Proxmox REST API + linear CPU power estimation) |
| VM 100 | `<ADD_IF_NEEDED>` | `Monitor-server` | Ubuntu Desktop — Data Analysis & Dashboard workstation |
| VM 101 | `192.168.10.101` | `app-server` | Ubuntu Server 26.04.1 LTS (offline) — Runs the Python 3.14.4 Monitoring Agent (`marzouq_shebl_67`) |
| VM 102 | `192.168.10.104:1433` | `db-server` | Ubuntu Server — Hosts SQL Server (`SmartMiniDataCenter`) |

---

## Key Project Locations & Documentation

- **Python Monitoring Agent:** [`01_Software/01_Monitoring_Agent/`](01_Software/01_Monitoring_Agent/)
  - Offline Deployment Guide (`app-server`): [`01_Software/01_Monitoring_Agent/README_VM101_DEPLOYMENT.md`](01_Software/01_Monitoring_Agent/README_VM101_DEPLOYMENT.md)
  - Environment Template: [`01_Software/01_Monitoring_Agent/.env.example`](01_Software/01_Monitoring_Agent/.env.example)
- **SQL Server Schema & Migrations:** [`01_Software/02_Database/`](01_Software/02_Database/)
  - Authoritative Migration Order: [`01_Software/02_Database/MIGRATION_EXECUTION_ORDER.md`](01_Software/02_Database/MIGRATION_EXECUTION_ORDER.md)
- **Database & Telemetry Data Contract:** [`05_Documentation/SCRUM-00_Database_Data_Contract.md`](05_Documentation/SCRUM-00_Database_Data_Contract.md)
- **Reproducible Offline USB Packager:** [`06_Deployment/build_usb_bundle.py`](06_Deployment/build_usb_bundle.py)

---

## Quick Verification Commands

```bash
# Run offline unit and integration test suite
python -m pytest -v

# Validate .env configuration without exposing secrets
python 01_Software/01_Monitoring_Agent/main.py --env-file 01_Software/01_Monitoring_Agent/.env.example --check-config

# Build clean USB deployment bundle into 06_Deployment/SmartMiniDataCenter_Agent_USB/
python 06_Deployment/build_usb_bundle.py
```
