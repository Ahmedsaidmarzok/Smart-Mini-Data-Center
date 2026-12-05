"""
Project Name: SmartMiniDataCenter
File Name: build_usb_bundle.py
Purpose: Reproducible offline USB deployment packager assembling clean source code,
         active SQL Server migrations, and deployment documentation into
         06_Deployment/SmartMiniDataCenter_Agent_USB/ (ignored by Git).
Usage:
    python 06_Deployment/build_usb_bundle.py
"""

from pathlib import Path
import shutil

REPO_ROOT = Path(__file__).resolve().parent.parent
USB_ROOT = REPO_ROOT / "06_Deployment" / "SmartMiniDataCenter_Agent_USB"

SKIP_DIRS = {
    "__pycache__",
    ".pytest_cache",
    ".venv",
    "venv",
    ".git",
    ".vs",
    "node_modules",
    "dlq",
    "08_Backups",
    "archive",
    "EGX Scope",
}
SKIP_EXTS = {".pyc", ".pyo", ".bak", ".jsonl", ".sqlite", ".db", ".slnx", ".tmp", ".swp"}
SKIP_NAMES = {".env"}


def copy_clean_tree(src: Path, dst: Path) -> None:
    """Recursively copy src -> dst while skipping caches, virtualenvs, secrets, and archives."""
    for item in sorted(src.iterdir()):
        if item.is_dir():
            if item.name in SKIP_DIRS:
                continue
            target_dir = dst / item.name
            target_dir.mkdir(parents=True, exist_ok=True)
            copy_clean_tree(item, target_dir)
        elif item.is_file():
            if item.name in SKIP_NAMES or item.suffix.lower() in SKIP_EXTS:
                continue
            dst.mkdir(parents=True, exist_ok=True)
            shutil.copy2(item, dst / item.name)


def build_usb_bundle() -> Path:
    if USB_ROOT.exists():
        shutil.rmtree(USB_ROOT)
    USB_ROOT.mkdir(parents=True, exist_ok=True)

    # 1. Monitoring Agent (PEP 8 snake_case modules + .env.example + README + tests)
    agent_src = REPO_ROOT / "01_Software" / "01_Monitoring_Agent"
    agent_dst = USB_ROOT / "01_Monitoring_Agent"
    copy_clean_tree(agent_src, agent_dst)
    (agent_dst / "pytest.ini").write_text(
        "[pytest]\ntestpaths = tests\npython_files = test_*.py *_test.py\npythonpath = .\n",
        encoding="utf-8",
    )

    # 2. Active SQL Server schema & sprint migrations
    db_src = REPO_ROOT / "01_Software" / "02_Database"
    db_dst = USB_ROOT / "02_Database"
    copy_clean_tree(db_src, db_dst)

    # 3. Authoritative database & telemetry data contract (excludes 05_Documentation/archive/)
    doc_src = REPO_ROOT / "05_Documentation" / "SCRUM-00_Database_Data_Contract.md"
    if doc_src.is_file():
        doc_dst = USB_ROOT / "05_Documentation"
        doc_dst.mkdir(parents=True, exist_ok=True)
        shutil.copy2(doc_src, doc_dst / doc_src.name)

    # 4. Top-level USB bundle overview
    (USB_ROOT / "README_USB_PACKAGE.md").write_text(
        "# Smart Mini Data Center — Offline USB Deployment Bundle (`app-server` / VM 101)\n\n"
        "Target Environment:\n"
        "- `app-server` (VM 101, `192.168.10.101`) — Ubuntu Server `26.04.1 LTS` (offline), Python `3.14.4`, user `marzouq_shebl_67`.\n"
        "- `db-server` (VM 102, `192.168.10.104:1433`) — SQL Server database `SmartMiniDataCenter`.\n"
        "- `pve` (`192.168.10.250:8006`) — Proxmox VE `9.2.2`.\n\n"
        "Contents:\n"
        "- `01_Monitoring_Agent/` — Python Monitoring Agent (`main.py`, `.env.example`, `requirements.txt`, "
        "`README_VM101_DEPLOYMENT.md`, `collectors/`, `config/`, `models/`, `persistence/`, `services/`, `validation/`, `tests/`).\n"
        "- `02_Database/` — Active SQL Server initial schema, migrations, validation scripts, and `MIGRATION_EXECUTION_ORDER.md`.\n"
        "- `05_Documentation/SCRUM-00_Database_Data_Contract.md` — Authoritative telemetry & schema data contract.\n\n"
        "Follow **`01_Monitoring_Agent/README_VM101_DEPLOYMENT.md`** on `app-server`.\n",
        encoding="utf-8",
    )

    # 5. Strict post-build audit
    all_items = sorted(USB_ROOT.rglob("*"))
    violations = [
        str(p)
        for p in all_items
        if p.name in SKIP_DIRS or p.name in SKIP_NAMES or p.suffix.lower() in SKIP_EXTS or "EGX Scope" in str(p)
    ]
    if violations:
        raise RuntimeError(f"Forbidden items found in USB package: {violations}")

    files = [p.relative_to(USB_ROOT).as_posix() for p in all_items if p.is_file()]
    print(f"Built clean USB bundle at '{USB_ROOT}' ({len(files)} files, 0 forbidden items).")
    return USB_ROOT


if __name__ == "__main__":
    build_usb_bundle()
