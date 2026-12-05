"""
Project Name: SmartMiniDataCenter
File Name: test_agent_deployment_and_proxmox.py
Purpose: Offline unit and mocked integration tests covering Proxmox VE client/collectors,
         python-dotenv & ODBC Driver 18 SQL_AUTH config (192.168.10.104,1433 / AGENT_HOST_NAME=app-server),
         OUTPUT INSERTED.CycleId identity retrieval, pre-validation MetricCatalog tx_mgr sync,
         bounded DLQ replay cap, NetworkInterfaceCollector 'lo' boundary fix, duplicate temperature
         disambiguation, unified credential redaction, uncertain-commit replay, Composition Root
         build_agent_runner() + Protocol-decoupled MonitoringAgentRunner, and CLI checks.
"""

from datetime import datetime, timezone
import json
from pathlib import Path
import threading
import time
from unittest.mock import MagicMock, patch

import pytest

from collectors import (
    CPUPowerEstimator,
    NetworkInterfaceCollector,
    ProxmoxAPIClient,
    ProxmoxAPIError,
    ProxmoxNodeCollector,
    ProxmoxVMCollector,
    TemperatureCollector,
)
from config import (
    AgentConfig,
    ConfigurationError,
    load_config_from_env,
    load_dotenv_file,
    parse_vm_targets,
    safe_config_summary,
    validate_deployment_readiness,
)
import main as agent_cli
from models import (
    CollectedSample,
    MetricSample,
    PowerTelemetrySample,
    TemperatureSample,
)
from persistence import (
    DatabaseConnectionError,
    MetricCatalog,
    QueueManager,
    RetryHandler,
    SQLServerWriter,
    TransactionManager,
    build_sql_connection_string,
    resolve_sql_connection_string,
)
from services import (
    CollectionCycleService,
    merge_app_server_and_proxmox_vm,
)
from tests.fixtures import MockSQLServerDatabase
from validation import TelemetryValidationEngine


# ---------------------------------------------------------------------------
# 1. Proxmox Client & Collectors Tests
# ---------------------------------------------------------------------------
def test_proxmox_client_auth_header_and_secret_masking():
    client = ProxmoxAPIClient(
        host="192.168.10.250",
        port=8006,
        token_id="monitoring@pve!smdc-agent",
        token_secret="super-secret-token-xyz",
        verify_ssl=False,
    )
    try:
        assert client._session.headers["Authorization"] == "PVEAPIToken=monitoring@pve!smdc-agent=super-secret-token-xyz"
        assert "super-secret-token-xyz" not in repr(client)

        with patch.object(
            client._session,
            "get",
            side_effect=RuntimeError("Request failed with secret super-secret-token-xyz"),
        ):
            with pytest.raises(ProxmoxAPIError) as exc_info:
                client.get_node_status("pve")
            assert "super-secret-token-xyz" not in str(exc_info.value)
            assert "***MASKED***" in str(exc_info.value)
    finally:
        client.close()


def test_proxmox_node_collector_collects_metrics_and_software_power():
    mock_client = MagicMock(spec=ProxmoxAPIClient)
    mock_client.get_node_status.return_value = {
        "cpu": 0.35,
        "memory": {"used": 8 * 1024**3, "total": 32 * 1024**3},
        "rootfs": {"used": 20 * 1024**3, "total": 100 * 1024**3},
    }
    mock_client.get_node_storage.return_value = [
        {"storage": "local", "active": 1, "enabled": 1, "used": 10, "total": 100},
        {"storage": "local-lvm", "active": 1, "enabled": 1, "used": 250, "total": 1000},
        {"storage": "iso-offline", "active": 0, "enabled": 1, "used": 5, "total": 10},
    ]

    estimator = CPUPowerEstimator(idle_watts=45.0, max_watts=185.0, model_version="1.0", interval_seconds=5)
    collector = ProxmoxNodeCollector(
        client=mock_client,
        node_name="pve",
        host_name="pve",
        power_estimator=estimator,
    )

    sample = collector.collect(collected_at=datetime(2026, 12, 1, 10, 0, 0, tzinfo=timezone.utc))
    assert sample.host_name == "pve"
    assert sample.host_type == "Physical"

    by_key = {(m.metric_code, m.instance_name): m for m in sample.metrics}
    assert by_key[("CPU_PERCENT", "")].raw_value == pytest.approx(35.0)
    assert by_key[("RAM_PERCENT", "")].raw_value == pytest.approx(25.0)
    assert by_key[("DISK_PERCENT", "/")].raw_value == pytest.approx(20.0)
    assert by_key[("DISK_PERCENT", "storage:local")].raw_value == pytest.approx(10.0)
    assert by_key[("DISK_PERCENT", "storage:local-lvm")].raw_value == pytest.approx(25.0)
    assert ("DISK_PERCENT", "storage:iso-offline") not in by_key

    assert len(sample.power_readings) == 1
    pwr = sample.power_readings[0]
    assert pwr.power_scope == "CPU_ESTIMATED"
    assert pwr.telemetry_source == "MODEL_ESTIMATE"
    assert pwr.calculation_method == "CPU_LINEAR_MODEL_V1"
    assert pwr.raw_watts == pytest.approx(45.0 + 0.35 * (185.0 - 45.0))
    assert sample.temperatures[0].collection_status == "UNSUPPORTED"


def test_proxmox_vm_collector_running_with_guest_agent_vs_no_guest_agent_vs_stopped():
    mock_client = MagicMock(spec=ProxmoxAPIClient)

    mock_client.get_vm_status.return_value = {
        "status": "running",
        "cpu": 0.20,
        "mem": 2 * 1024**3,
        "maxmem": 8 * 1024**3,
        "disk": 0,
        "netout": 1048576,
        "netin": 2097152,
    }
    mock_client.get_vm_fsinfo.return_value = None

    vm_col = ProxmoxVMCollector(mock_client, "pve", 100, "Monitor-server")
    sample_no_agent = vm_col.collect()
    by_key = {(m.metric_code, m.instance_name): m for m in sample_no_agent.metrics}
    assert by_key[("CPU_PERCENT", "")].raw_value == pytest.approx(20.0)
    assert by_key[("RAM_PERCENT", "")].raw_value == pytest.approx(25.0)
    assert by_key[("NET_SENT_BYTES", "proxmox_net")].raw_value == pytest.approx(1048576.0)
    assert by_key[("NET_RECV_BYTES", "proxmox_net")].raw_value == pytest.approx(2097152.0)
    assert by_key[("DISK_PERCENT", "/")].collection_status == "MISSING"
    assert by_key[("DISK_PERCENT", "/")].raw_value is None
    assert sample_no_agent.power_readings == []

    mock_client.get_vm_fsinfo.return_value = [
        {"mountpoint": "/", "used-bytes": 15 * 1024**3, "total-bytes": 50 * 1024**3},
    ]
    sample_with_agent = vm_col.collect()
    by_key_agent = {(m.metric_code, m.instance_name): m for m in sample_with_agent.metrics}
    assert by_key_agent[("DISK_PERCENT", "/")].collection_status == "COLLECTED"
    assert by_key_agent[("DISK_PERCENT", "/")].raw_value == pytest.approx(30.0)
    assert sample_with_agent.power_readings == []

    mock_client.get_vm_status.return_value = {"status": "stopped"}
    stopped_sample = vm_col.collect()
    assert all(m.collection_status == "MISSING" and m.raw_value is None for m in stopped_sample.metrics)
    assert stopped_sample.power_readings == []


# ---------------------------------------------------------------------------
# 2. Config, python-dotenv, ODBC Driver 18 SQL_AUTH, and Secret Redaction
# ---------------------------------------------------------------------------
def test_dotenv_sql_auth_odbc18_and_agent_host_name_parsing(tmp_path: Path):
    env_file = tmp_path / ".env"
    env_file.write_text(
        "\n".join([
            "# Production app-server test env",
            "SQL_SERVER_HOST=192.168.10.104",
            "SQL_SERVER_PORT=1433",
            "SQL_SERVER_DATABASE=SmartMiniDataCenter",
            "SQL_SERVER_AUTH_MODE=SQL_AUTH",
            "SQL_SERVER_USERNAME=smdc_agent",
            "SQL_SERVER_PASSWORD=StrongDbPass99",
            "PROXMOX_HOST=192.168.10.250",
            "PROXMOX_PORT=8006",
            "PROXMOX_NODE=pve",
            "PROXMOX_TOKEN_ID=monitoring@pve!smdc-agent",
            "PROXMOX_TOKEN_SECRET=SecretPveTok42",
            "PROXMOX_VERIFY_SSL=false",
            "PROXMOX_PHYSICAL_HOST_NAME=pve",
            "PROXMOX_VM_TARGETS=100:Monitor-server,101:app-server,102:db-server",
            "AGENT_HOST_NAME=app-server",
            "SMDC_HOST_TYPE=VM",
            "COLLECTION_INTERVAL_SECONDS=5",
        ]),
        encoding="utf-8",
    )

    loaded = load_dotenv_file(str(env_file))
    cfg = load_config_from_env(env_dict=loaded)

    assert cfg.host_name == "app-server"
    assert cfg.app_server_host_name == "app-server"
    assert cfg.host_type == "VM"
    assert cfg.collection_interval == 5
    assert cfg.enable_rapl is False
    assert cfg.enable_nvml is False
    assert cfg.enable_estimation is True
    assert cfg.proxmox_enabled is True
    assert cfg.proxmox_physical_host_name == "pve"
    assert cfg.proxmox_vm_targets == ((100, "Monitor-server"), (101, "app-server"), (102, "db-server"))

    conn_str = resolve_sql_connection_string(cfg)
    assert conn_str == (
        "DRIVER={ODBC Driver 18 for SQL Server};"
        "SERVER=192.168.10.104,1433;"
        "DATABASE=SmartMiniDataCenter;"
        "UID=smdc_agent;"
        "PWD=StrongDbPass99;"
        "Encrypt=yes;"
        "TrustServerCertificate=yes;"
    )

    assert "StrongDbPass99" not in repr(cfg)
    assert "SecretPveTok42" not in repr(cfg)
    summary_json = json.dumps(safe_config_summary(cfg))
    assert "StrongDbPass99" not in summary_json
    assert "SecretPveTok42" not in summary_json
    assert validate_deployment_readiness(cfg) == []

    fake_dotenv = MagicMock()
    fake_dotenv.dotenv_values.return_value = {"\ufeffAGENT_HOST_NAME": "app-server", "SQL_SERVER_HOST": "192.168.10.104"}
    with patch.dict("sys.modules", {"dotenv": fake_dotenv}):
        parsed_via_lib = load_dotenv_file(str(env_file), override=True)
    fake_dotenv.dotenv_values.assert_called_once_with(str(env_file), encoding="utf-8-sig")
    fake_dotenv.load_dotenv.assert_called_once_with(dotenv_path=str(env_file), override=True, encoding="utf-8-sig")
    assert parsed_via_lib["AGENT_HOST_NAME"] == "app-server"


def test_windows_auth_and_invalid_vm_targets():
    conn = build_sql_connection_string(
        host="db-server\\SQLEXPRESS",
        database="SmartMiniDataCenter",
        auth_mode="WINDOWS_AUTH",
    )
    assert "SERVER=db-server\\SQLEXPRESS;" in conn
    assert "Trusted_Connection=yes;" in conn

    assert parse_vm_targets(None) == ((100, "Monitor-server"), (101, "app-server"), (102, "db-server"))
    with pytest.raises(ConfigurationError):
        parse_vm_targets("100:Monitor-server,bad_entry")


# ---------------------------------------------------------------------------
# 3. Collector, Validation & Persistence Fixes (Shared MockSQLServerDatabase)
# ---------------------------------------------------------------------------
def test_network_collector_preserves_windows_local_area_connection():
    Stat = MagicMock()
    io_counters = {
        "Local Area Connection": Stat(bytes_sent=500, bytes_recv=900),
        "lo": Stat(bytes_sent=100, bytes_recv=100),
        "Loopback Pseudo-Interface 1": Stat(bytes_sent=50, bytes_recv=50),
        "veth99abc": Stat(bytes_sent=10, bytes_recv=10),
    }
    collector = NetworkInterfaceCollector(excluded_interfaces=["lo", "loopback", "docker0", "veth"])
    with patch("psutil.net_io_counters", return_value=io_counters):
        samples = collector.collect()

    instances = {(s.metric_code, s.instance_name) for s in samples}
    assert ("NET_SENT_BYTES", "Local Area Connection") in instances
    assert ("NET_RECV_BYTES", "Local Area Connection") in instances
    assert ("NET_SENT_BYTES", "lo") not in instances
    assert ("NET_SENT_BYTES", "Loopback Pseudo-Interface 1") not in instances
    assert ("NET_SENT_BYTES", "veth99abc") not in instances


def test_temperature_collector_disambiguates_duplicate_labels():
    Sensor = type("shwtemp", (), {})
    s1 = Sensor()
    s1.label, s1.current = "Core", 51.0
    s2 = Sensor()
    s2.label, s2.current = "Core", 53.0

    collector = TemperatureCollector()
    with patch("psutil.sensors_temperatures", return_value={"coretemp": [s1, s2]}, create=True):
        temps = collector.collect()

    names = [t.sensor_name for t in temps]
    assert len(names) == 2
    assert len(set(names)) == 2


def test_transaction_manager_masks_password_in_repr_and_errors():
    conn_str = "DRIVER={ODBC Driver 18 for SQL Server};SERVER=192.168.10.104,1433;UID=smdc_agent;PWD=UltraSecret99!;Encrypt=yes;"
    tx = TransactionManager(connection_string=conn_str)
    assert "UltraSecret99!" not in repr(tx)
    assert "***MASKED***" in repr(tx)

    fake_pyodbc = MagicMock()
    fake_pyodbc.connect.side_effect = RuntimeError("ODBC failure on PWD=UltraSecret99!; SERVER=bad")
    with patch.dict("sys.modules", {"pyodbc": fake_pyodbc}):
        with pytest.raises(DatabaseConnectionError) as exc_info:
            with tx.transaction():
                pass
    assert "UltraSecret99!" not in str(exc_info.value)


def test_unsupported_sensors_keep_ok_cycle_and_dlq_replay_is_idempotent(tmp_path: Path):
    db = MockSQLServerDatabase()
    db.fail_on_connect = True
    dlq_path = tmp_path / "dlq.jsonl"
    tx = TransactionManager(connection_factory=db.connect)
    catalog = MetricCatalog()
    retry = RetryHandler(max_retries=0, base_delay_seconds=0.0, jitter=False)
    queue = QueueManager(queue_file_path=str(dlq_path))
    writer = SQLServerWriter(tx, catalog, retry, queue)
    engine = TelemetryValidationEngine()

    ts = datetime(2026, 12, 5, 14, 0, 0, 123456, tzinfo=timezone.utc)
    sample = CollectedSample(
        run_id="run-1",
        host_name="pve",
        host_type="Physical",
        collected_at=ts,
        metrics=[
            MetricSample("CPU_PERCENT", "", 40.0, "COLLECTED"),
            MetricSample("RAM_PERCENT", "", 55.0, "COLLECTED"),
            MetricSample("DISK_PERCENT", "/", 30.0, "COLLECTED"),
        ],
        temperatures=[
            TemperatureSample("PROXMOX_NODE_TEMP", "CPU", None, "UNSUPPORTED", "No API sensors"),
        ],
        power_readings=[
            PowerTelemetrySample("CPU_ESTIMATED", "MODEL_ESTIMATE", "CPU_LINEAR_MODEL_V1", 101.0, 0.14, 5.0, "1.0", {"idle_watts": 45.0, "max_watts": 185.0}, "COLLECTED"),
            PowerTelemetrySample("CPU_PACKAGE", "HARDWARE_SENSOR", "INTEL_RAPL_POWERCAP", None, None, None, "hw", None, "MISSING", "No RAPL on VM"),
        ],
    )

    reading = engine.validate_cycle(sample)
    assert reading.cycle_status == "OK"
    assert reading.telemetry_error_message is None

    cid = writer.persist_reading(reading)
    assert cid is None
    assert queue.get_pending_count() == 1

    pending = queue.load_pending_batches()
    assert len(pending) == 1
    assert pending[0].cycle_status == "OK"
    assert pending[0].telemetry_error_message is None

    db.fail_on_connect = False
    db.drop_connection_after_commit = True
    replayed_first = writer.replay_queued_batches()
    assert replayed_first == 0
    assert len(db.collection_cycles) == 1
    committed_cycle = next(iter(db.collection_cycles.values()))
    assert committed_cycle["ErrorMessage"] is None
    assert queue.get_pending_count() == 1

    db.drop_connection_after_commit = False
    replayed_second = writer.replay_queued_batches()
    assert replayed_second == 1
    assert queue.get_pending_count() == 0
    assert len(db.collection_cycles) == 1


def test_replay_queued_batches_respects_max_batches_cap(tmp_path: Path):
    db = MockSQLServerDatabase()
    tx = TransactionManager(connection_factory=db.connect)
    catalog = MetricCatalog()
    retry = RetryHandler(max_retries=0, base_delay_seconds=0.0, jitter=False)
    queue = QueueManager(queue_file_path=str(tmp_path / "capped_dlq.jsonl"))
    writer = SQLServerWriter(tx, catalog, retry, queue)
    engine = TelemetryValidationEngine()

    for idx in range(4):
        sample = CollectedSample(
            run_id=f"cap-{idx}",
            host_name="app-server",
            host_type="VM",
            collected_at=datetime(2026, 12, 6, 12, 0, idx * 5, tzinfo=timezone.utc),
            metrics=[MetricSample("CPU_PERCENT", "", 20.0 + idx, "COLLECTED")],
        )
        queue.enqueue_failed_batch(engine.validate_cycle(sample), failure_reason="offline")

    assert queue.get_pending_count() == 4
    replayed = writer.replay_queued_batches(max_batches=2)
    assert replayed == 2
    assert queue.get_pending_count() == 2

    replayed_rest = writer.replay_queued_batches(max_batches=2)
    assert replayed_rest == 2
    assert queue.get_pending_count() == 0


def test_runner_pre_validation_catalog_sync_uses_real_tx_mgr_on_first_cycle(tmp_path: Path):
    db = MockSQLServerDatabase()
    db.metric_definitions[1] = ("CPU_PERCENT", "CPU", "%", "DECIMAL", 0.0, 50.0, 1)
    tx = TransactionManager(connection_factory=db.connect)
    catalog = MetricCatalog()
    retry = RetryHandler(max_retries=1, base_delay_seconds=0.0, jitter=False)
    queue = QueueManager(queue_file_path=str(tmp_path / "c1_dlq.jsonl"))
    writer = SQLServerWriter(tx, catalog, retry, queue)

    cfg = AgentConfig(host_name="app-server", host_type="VM", proxmox_enabled=False)
    mock_local = MagicMock(spec=CollectionCycleService)
    mock_local.execute_cycle.return_value = CollectedSample(
        run_id="c1-cycle-1",
        host_name="app-server",
        host_type="VM",
        collected_at=datetime(2026, 12, 6, 12, 0, 0, tzinfo=timezone.utc),
        metrics=[
            MetricSample("CPU_PERCENT", "", 75.0, "COLLECTED"),
            MetricSample("RAM_PERCENT", "", 40.0, "COLLECTED"),
        ],
    )

    runner = agent_cli.build_agent_runner(config=cfg, local_service=mock_local, sql_writer=writer)
    outcomes = runner.run_once()
    assert len(outcomes) == 1
    assert outcomes[0].cycle_id is not None
    assert outcomes[0].cycle_status == "PARTIAL"


# ---------------------------------------------------------------------------
# 4. Composition Root & Runner Orchestration, app-server Merge & Shutdown
# ---------------------------------------------------------------------------
def test_runner_orchestrates_all_hosts_merges_app_server_and_persists(tmp_path: Path):
    db = MockSQLServerDatabase()
    tx = TransactionManager(connection_factory=db.connect)
    catalog = MetricCatalog()
    retry = RetryHandler(max_retries=1, base_delay_seconds=0.0, jitter=False)
    queue = QueueManager(queue_file_path=str(tmp_path / "runner_dlq.jsonl"))
    writer = SQLServerWriter(tx, catalog, retry, queue)

    cfg = AgentConfig(
        host_name="app-server",
        host_type="VM",
        collection_interval=5,
        power_idle_watts=45.0,
        power_max_watts=185.0,
        proxmox_enabled=True,
        proxmox_host="192.168.10.250",
        proxmox_node="pve",
        proxmox_token_id="monitoring@pve!smdc-agent",
        proxmox_token_secret="tok",
        proxmox_physical_host_name="pve",
        proxmox_vm_targets=((100, "Monitor-server"), (101, "app-server"), (102, "db-server")),
        app_server_host_name="app-server",
        failed_queue_path=str(queue.queue_path),
    )

    mock_client = MagicMock(spec=ProxmoxAPIClient)
    mock_client.get_node_status.return_value = {
        "cpu": 0.25,
        "memory": {"used": 4, "total": 16},
        "rootfs": {"used": 10, "total": 100},
    }
    mock_client.get_node_storage.return_value = []
    mock_client.get_vm_status.side_effect = lambda _node, vmid: {
        "status": "running",
        "cpu": 0.12 if vmid != 102 else 0.18,
        "mem": 200,
        "maxmem": 1000,
        "netout": 1000 * vmid,
        "netin": 2000 * vmid,
    }
    mock_client.get_vm_fsinfo.return_value = None

    local_sample = CollectedSample(
        run_id="local-app-server",
        host_name="app-server",
        host_type="VM",
        collected_at=datetime(2026, 12, 5, 15, 0, 0, tzinfo=timezone.utc),
        metrics=[
            MetricSample("CPU_PERCENT", "", 15.0, "COLLECTED"),
            MetricSample("RAM_PERCENT", "", 40.0, "COLLECTED"),
            MetricSample("DISK_PERCENT", "/", 28.0, "COLLECTED"),
            MetricSample("NET_SENT_BYTES", "ens18", 9999.0, "COLLECTED"),
            MetricSample("NET_RECV_BYTES", "ens18", 8888.0, "COLLECTED"),
        ],
    )
    mock_local = MagicMock(spec=CollectionCycleService)
    mock_local.execute_cycle.return_value = local_sample

    runner = agent_cli.build_agent_runner(
        config=cfg,
        local_service=mock_local,
        proxmox_client=mock_client,
        sql_writer=writer,
    )

    outcomes = runner.run_once(collected_at=local_sample.collected_at)
    assert len(outcomes) == 4
    assert {o.host_name for o in outcomes} == {"pve", "Monitor-server", "app-server", "db-server"}
    assert all(o.cycle_id is not None for o in outcomes)

    app_host_id = db.hosts["app-server"]["HostId"]
    app_cycle_id = [cid for cid, c in db.collection_cycles.items() if c["HostId"] == app_host_id][0]
    app_net_instances = [
        m["InstanceName"]
        for m in db.measurements
        if m["CycleId"] == app_cycle_id and m["MetricId"] in (4, 5)
    ]
    assert set(app_net_instances) == {"ens18"}
    assert "proxmox_net" not in app_net_instances
    assert len(db.power_readings) == 1


def test_merge_app_server_fills_missing_local_disk_from_proxmox():
    local = CollectedSample(
        run_id="l1",
        host_name="app-server",
        host_type="VM",
        collected_at=datetime.now(timezone.utc),
        metrics=[
            MetricSample("CPU_PERCENT", "", 10.0, "COLLECTED"),
            MetricSample("DISK_PERCENT", "/", None, "ERROR", "psutil perm error"),
        ],
    )
    pve_vm = CollectedSample(
        run_id="p1",
        host_name="app-server",
        host_type="VM",
        collected_at=local.collected_at,
        metrics=[
            MetricSample("CPU_PERCENT", "", 12.0, "COLLECTED"),
            MetricSample("DISK_PERCENT", "/var", 42.0, "COLLECTED"),
        ],
    )
    merged = merge_app_server_and_proxmox_vm(local, pve_vm)
    keys = {(m.metric_code, m.instance_name): m for m in merged.metrics}
    assert keys[("CPU_PERCENT", "")].raw_value == 10.0
    assert keys[("DISK_PERCENT", "/var")].raw_value == 42.0


def test_runner_graceful_shutdown_interrupts_interval(tmp_path: Path):
    db = MockSQLServerDatabase()
    writer = SQLServerWriter(
        TransactionManager(connection_factory=db.connect),
        MetricCatalog(),
        RetryHandler(max_retries=1, base_delay_seconds=0.0, jitter=False),
        QueueManager(str(tmp_path / "stop_dlq.jsonl")),
    )
    cfg = AgentConfig(
        host_name="app-server",
        host_type="VM",
        collection_interval=5,
        proxmox_enabled=False,
    )
    mock_local = MagicMock(spec=CollectionCycleService)
    mock_local.execute_cycle.return_value = CollectedSample(
        run_id="r",
        host_name="app-server",
        host_type="VM",
        collected_at=datetime.now(timezone.utc),
        metrics=[MetricSample("CPU_PERCENT", "", 5.0, "COLLECTED")],
    )
    runner = agent_cli.build_agent_runner(config=cfg, local_service=mock_local, sql_writer=writer)

    timer = threading.Timer(0.15, runner.request_stop)
    timer.start()
    t0 = time.monotonic()
    cycles = runner.run_forever()
    elapsed = time.monotonic() - t0
    timer.join()

    assert cycles >= 1
    assert elapsed < 2.0


def test_main_cli_check_config_modes(tmp_path: Path, capsys: pytest.CaptureFixture):
    repo_env_example = Path(__file__).resolve().parent.parent / ".env.example"
    rc_example = agent_cli.main(["--env-file", str(repo_env_example), "--check-config"])
    out_example = capsys.readouterr().out
    assert rc_example == 2
    assert "INCOMPLETE" in out_example
    assert "CHANGE_ME" in out_example

    valid_env = tmp_path / ".env"
    valid_env.write_text(
        "\n".join([
            "SQL_SERVER_HOST=192.168.10.104",
            "SQL_SERVER_PORT=1433",
            "SQL_SERVER_DATABASE=SmartMiniDataCenter",
            "SQL_SERVER_AUTH_MODE=SQL_AUTH",
            "SQL_SERVER_USERNAME=smdc_agent",
            "SQL_SERVER_PASSWORD=RealSecretPassword123",
            "PROXMOX_HOST=192.168.10.250",
            "PROXMOX_TOKEN_ID=monitoring@pve!smdc-agent",
            "PROXMOX_TOKEN_SECRET=RealTokenSecret456",
            "AGENT_HOST_NAME=app-server",
        ]),
        encoding="utf-8",
    )
    rc_valid = agent_cli.main(["--env-file", str(valid_env), "--check-config"])
    out_valid = capsys.readouterr().out
    assert rc_valid == 0
    assert '"status": "READY"' in out_valid
    assert "RealSecretPassword123" not in out_valid
    assert "RealTokenSecret456" not in out_valid
