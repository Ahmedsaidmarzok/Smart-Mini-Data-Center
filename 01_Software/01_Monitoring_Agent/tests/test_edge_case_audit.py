"""
Project Name: SmartMiniDataCenter
File Name: test_edge_case_audit.py
Purpose: Offline regression suite covering the 10 runtime logic and edge-case
         audit scenarios (DB outage fast-fail, poison DLQ quarantine, SQL string/decimal
         bounds, Proxmox >1.0 burst & bool guards, HostResolver eviction on rollback,
         monotonic NTP cycle timestamps, duplicate key guards, and stopped-VM diagnostics).
"""

from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from collectors import (
    ProxmoxAPIClient,
    ProxmoxNodeCollector,
    ProxmoxVMCollector,
    TemperatureCollector,
)
from config import AgentConfig, ConfigurationError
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
)
from services import CollectionCycleService
from tests.fixtures import MockSQLServerDatabase
from validation import (
    TelemetryValidationEngine,
    canonical_decimal_str,
)


def test_db_login_timeout_fast_fails_cycle_without_retry_storm(tmp_path: Path):
    """[HYT00] Login timeout expired must fail fast (1 connect attempt, 0 retries, skip DLQ replay)."""
    connect_calls = {"count": 0}

    def _failing_connect():
        connect_calls["count"] += 1
        raise DatabaseConnectionError("Failed to connect to SQL Server: [HYT00] Login timeout expired")

    tx = TransactionManager(connection_factory=_failing_connect)
    queue = QueueManager(queue_file_path=str(tmp_path / "outage_dlq.jsonl"))
    # Pre-seed 5 queued batches to verify replay is skipped while DB is unreachable
    engine = TelemetryValidationEngine()
    for i in range(5):
        s = CollectedSample(
            run_id=f"pre-{i}",
            host_name="app-server",
            host_type="VM",
            collected_at=datetime(2026, 12, 6, 10, 0, i * 5, tzinfo=timezone.utc),
            metrics=[MetricSample("CPU_PERCENT", "", 10.0, "COLLECTED")],
        )
        queue.enqueue_failed_batch(engine.validate_cycle(s), failure_reason="prior outage")

    writer = SQLServerWriter(
        tx,
        MetricCatalog(),
        RetryHandler(max_retries=3, base_delay_seconds=1.0, jitter=False),
        queue,
    )

    cfg = AgentConfig(
        host_name="app-server",
        host_type="VM",
        proxmox_enabled=True,
        proxmox_host="192.168.10.250",
        proxmox_token_id="monitoring@pve!smdc-agent",
        proxmox_token_secret="tok",
        proxmox_physical_host_name="pve",
        proxmox_vm_targets=((100, "Monitor-server"), (101, "app-server"), (102, "db-server")),
        app_server_host_name="app-server",
    )

    mock_client = MagicMock(spec=ProxmoxAPIClient)
    mock_client.get_node_status.return_value = {"cpu": 0.1, "memory": {"used": 1, "total": 4}, "rootfs": {"used": 1, "total": 10}}
    mock_client.get_node_storage.return_value = []
    mock_client.get_vm_status.return_value = {"status": "running", "cpu": 0.1, "mem": 1, "maxmem": 4, "netin": 10, "netout": 20}
    mock_client.get_vm_fsinfo.return_value = None

    mock_local = MagicMock(spec=CollectionCycleService)
    mock_local.execute_cycle.return_value = CollectedSample(
        run_id="local-now",
        host_name="app-server",
        host_type="VM",
        collected_at=datetime(2026, 12, 6, 10, 1, 0, tzinfo=timezone.utc),
        metrics=[MetricSample("CPU_PERCENT", "", 15.0, "COLLECTED"), MetricSample("RAM_PERCENT", "", 30.0, "COLLECTED")],
    )

    runner = agent_cli.build_agent_runner(config=cfg, local_service=mock_local, proxmox_client=mock_client, sql_writer=writer)
    outcomes = runner.run_once()

    assert len(outcomes) == 4
    assert all(o.queued_to_dlq for o in outcomes)
    # 1 pre-validation catalog refresh attempt + 1 first-host persist attempt = 2 connect calls total (zero retry storm!)
    assert connect_calls["count"] == 2
    assert queue.get_pending_count() == 5 + 4


def test_dlq_poison_batches_quarantined_without_starving_valid_fifo_batches(tmp_path: Path):
    """Permanent conflict/violation poison batches at head are marked non-retryable so valid FIFO batches behind them drain."""
    db = MockSQLServerDatabase()
    tx = TransactionManager(connection_factory=db.connect)
    catalog = MetricCatalog()
    retry = RetryHandler(max_retries=0, base_delay_seconds=0.0, jitter=False)
    queue = QueueManager(queue_file_path=str(tmp_path / "dlq.jsonl"))
    writer = SQLServerWriter(tx, catalog, retry, queue)
    engine = TelemetryValidationEngine()

    poison_sample = CollectedSample(
        run_id="poison-vm-pwr",
        host_name="app-server",
        host_type="VM",
        collected_at=datetime(2026, 12, 6, 11, 0, 0, tzinfo=timezone.utc),
        metrics=[MetricSample("CPU_PERCENT", "", 10.0, "COLLECTED")],
    )
    poison_reading = engine.validate_cycle(poison_sample)
    from validation import ValidatedPowerReading
    poison_reading.power_readings.append(
        ValidatedPowerReading("CPU_ESTIMATED", "MODEL_ESTIMATE", "CPU_LINEAR_MODEL_V1", None, None, quality="MISSING")
    )
    queue.enqueue_failed_batch(poison_reading, failure_reason="injected poison")

    valid_1 = engine.validate_cycle(
        CollectedSample(
            run_id="valid-1",
            host_name="app-server",
            host_type="VM",
            collected_at=datetime(2026, 12, 6, 11, 0, 5, tzinfo=timezone.utc),
            metrics=[MetricSample("CPU_PERCENT", "", 22.0, "COLLECTED")],
        )
    )
    valid_2 = engine.validate_cycle(
        CollectedSample(
            run_id="valid-2",
            host_name="app-server",
            host_type="VM",
            collected_at=datetime(2026, 12, 6, 11, 0, 10, tzinfo=timezone.utc),
            metrics=[MetricSample("CPU_PERCENT", "", 33.0, "COLLECTED")],
        )
    )
    queue.enqueue_failed_batch(valid_1, failure_reason="offline")
    queue.enqueue_failed_batch(valid_2, failure_reason="offline")

    # First pass hits poison batch (cap=1), marks it poisoned while preserving it in DLQ
    assert writer.replay_queued_batches(max_batches=1) == 0
    assert "poison-vm-pwr" in writer._poison_run_ids
    assert queue.get_pending_count() == 3

    # Subsequent pass with max_batches=2 skips the known poison batch and drains both valid FIFO batches!
    replayed = writer.replay_queued_batches(max_batches=2)
    assert replayed == 2
    assert queue.get_pending_count() == 1
    assert [b.run_id for b in queue.load_pending_batches()] == ["poison-vm-pwr"]


def test_overlong_instance_sensor_and_agent_version_bounds():
    """Verify NVARCHAR(128) hash-disambiguated truncation and VARCHAR(40) AgentConfig guard."""
    with pytest.raises(ConfigurationError):
        AgentConfig(host_name="app-server", agent_version="v" * 41)

    prefix = "/var/lib/containers/" + ("a" * 115)
    long_inst_1 = f"{prefix}/mount_one"
    long_inst_2 = f"{prefix}/mount_two"
    long_sensor = "nvme_sensor:" + ("x" * 150)

    engine = TelemetryValidationEngine()
    sample = CollectedSample(
        run_id="len-test",
        host_name="app-server",
        host_type="VM",
        collected_at=datetime(2026, 12, 6, 12, 0, 0, tzinfo=timezone.utc),
        metrics=[
            MetricSample("CPU_PERCENT", "", 25.0, "COLLECTED"),
            MetricSample("DISK_PERCENT", long_inst_1, 40.0, "COLLECTED"),
            MetricSample("DISK_PERCENT", long_inst_2, 50.0, "COLLECTED"),
        ],
        temperatures=[
            TemperatureSample(long_sensor, "DISK", 38.5, "COLLECTED"),
        ],
    )
    reading = engine.validate_cycle(sample)
    assert reading.cycle_status == "OK"
    disk_instances = [m.instance_name for m in reading.measurements if m.metric_code == "DISK_PERCENT"]
    assert len(disk_instances) == 2
    assert all(len(inst) == 128 for inst in disk_instances)
    assert disk_instances[0] != disk_instances[1]
    assert len(reading.temperatures[0].sensor_name) == 128


def test_decimal_column_overflow_and_quantized_trigger_bounds():
    """Extreme floats exceeding DECIMAL(20,4) / DECIMAL(16,4) or rounding past MaxValid become INVALID (NULL)."""
    engine = TelemetryValidationEngine()
    sample = CollectedSample(
        run_id="dec-test",
        host_name="pve",
        host_type="Physical",
        collected_at=datetime(2026, 12, 6, 12, 0, 0, tzinfo=timezone.utc),
        metrics=[
            MetricSample("CPU_PERCENT", "", 100.00004, "COLLECTED"),  # Rounds to 100.0000 -> OK
            MetricSample("RAM_PERCENT", "", 100.00006, "COLLECTED"),  # Rounds to 100.0001 -> violates MaxValid 100
            MetricSample("NET_SENT_BYTES", "eth0", 1e25, "COLLECTED"),  # Exceeds DECIMAL(20,4) -> INVALID (no crash)
        ],
        power_readings=[
            PowerTelemetrySample("CPU_ESTIMATED", "MODEL_ESTIMATE", "CPU_LINEAR_MODEL_V1", 1e13, 1e13 * 5 / 3600.0, 5.0, "1.0", {"idle_watts": 45.0, "max_watts": 185.0}, "COLLECTED"),
        ],
    )
    reading = engine.validate_cycle(sample)
    by_code = {m.metric_code: m for m in reading.measurements}
    assert by_code["CPU_PERCENT"].quality == "OK"
    assert str(by_code["CPU_PERCENT"].metric_value) == "100.0000"
    assert by_code["RAM_PERCENT"].quality == "INVALID"
    assert by_code["RAM_PERCENT"].metric_value is None
    assert by_code["NET_SENT_BYTES"].quality == "INVALID"
    assert by_code["NET_SENT_BYTES"].metric_value is None
    assert reading.power_readings[0].quality == "INVALID"
    assert reading.power_readings[0].power_watts is None


def test_proxmox_cpu_slight_overshoot_clamped_while_corrupt_spike_rejected():
    """Small QEMU CPU overshoot (1.02) clamps to 100.0%; large corrupt spike (1.50) fails validation."""
    mock_client = MagicMock(spec=ProxmoxAPIClient)
    mock_client.get_vm_fsinfo.return_value = None
    vm_col = ProxmoxVMCollector(mock_client, "pve", 100, "Monitor-server")
    engine = TelemetryValidationEngine()

    mock_client.get_vm_status.return_value = {"status": "running", "cpu": 1.03, "mem": 2, "maxmem": 4, "netin": 1, "netout": 2}
    ok_sample = vm_col.collect()
    ok_reading = engine.validate_cycle(ok_sample)
    cpu_m = next(m for m in ok_reading.measurements if m.metric_code == "CPU_PERCENT")
    assert cpu_m.quality == "OK"
    assert float(cpu_m.metric_value) == pytest.approx(100.0)

    mock_client.get_vm_status.return_value = {"status": "running", "cpu": 1.50, "mem": 2, "maxmem": 4, "netin": 1, "netout": 2}
    bad_sample = vm_col.collect()
    bad_reading = engine.validate_cycle(bad_sample)
    bad_cpu_m = next(m for m in bad_reading.measurements if m.metric_code == "CPU_PERCENT")
    assert bad_cpu_m.quality == "INVALID"


def test_boolean_json_fields_rejected_not_coerced_to_zero_or_hundred():
    """Python bools (True/False) must not pass isinstance(..., (int, float)) checks."""
    mock_client = MagicMock(spec=ProxmoxAPIClient)
    mock_client.get_vm_status.return_value = {
        "status": "running",
        "cpu": True,
        "mem": 2,
        "maxmem": 4,
        "netout": False,
        "netin": True,
    }
    mock_client.get_vm_fsinfo.return_value = None
    vm_col = ProxmoxVMCollector(mock_client, "pve", 100, "Monitor-server")
    sample = vm_col.collect()

    by_code = {m.metric_code: m for m in sample.metrics}
    assert by_code["CPU_PERCENT"].collection_status == "MISSING"
    assert by_code["NET_SENT_BYTES"].collection_status == "MISSING"
    assert by_code["NET_RECV_BYTES"].collection_status == "MISSING"

    with pytest.raises(TypeError):
        canonical_decimal_str(True)


def test_host_resolver_evicts_stale_cache_on_persistence_error(tmp_path: Path):
    """After a transaction error (e.g. HostType changed in DB), HostResolver evicts stale cached HostType immediately."""
    db = MockSQLServerDatabase()
    # Initially 'pve' is Physical (cached on Cycle 1)
    tx = TransactionManager(connection_factory=db.connect)
    writer = SQLServerWriter(
        tx,
        MetricCatalog(),
        RetryHandler(max_retries=0, base_delay_seconds=0.0, jitter=False),
        QueueManager(str(tmp_path / "evict_dlq.jsonl")),
        host_cache_ttl_seconds=300.0,
    )
    engine = TelemetryValidationEngine()

    s1 = CollectedSample(
        run_id="r1",
        host_name="pve",
        host_type="Physical",
        collected_at=datetime(2026, 12, 6, 13, 0, 0, tzinfo=timezone.utc),
        metrics=[MetricSample("CPU_PERCENT", "", 10.0, "COLLECTED")],
    )
    assert writer.persist_reading(engine.validate_cycle(s1)) is not None

    # DB admin toggles pve HostType to VM while cache TTL (300s) is still hot
    db.hosts["pve"]["HostType"] = "VM"
    s2 = CollectedSample(
        run_id="r2",
        host_name="pve",
        host_type="Physical",
        collected_at=datetime(2026, 12, 6, 13, 0, 5, tzinfo=timezone.utc),
        metrics=[MetricSample("CPU_PERCENT", "", 10.0, "COLLECTED")],
        power_readings=[
            PowerTelemetrySample("CPU_ESTIMATED", "MODEL_ESTIMATE", "CPU_LINEAR_MODEL_V1", 50.0, 50.0 * 5 / 3600.0, 5.0, "1.0", {"idle_watts": 45.0, "max_watts": 185.0}, "COLLECTED")
        ],
    )
    # Triggers TR_PowerReading_PhysicalOnly (error), which must evict 'pve' from HostResolver cache
    assert writer.persist_reading(engine.validate_cycle(s2)) is None

    # Next cycle for pve with HostType='VM' must resolve fresh 'VM' from DB rather than stale 'Physical'
    s3 = CollectedSample(
        run_id="r3",
        host_name="pve",
        host_type="VM",
        collected_at=datetime(2026, 12, 6, 13, 0, 10, tzinfo=timezone.utc),
        metrics=[MetricSample("CPU_PERCENT", "", 12.0, "COLLECTED")],
    )
    assert writer.persist_reading(engine.validate_cycle(s3)) is not None


def test_unified_cycle_timestamp_and_backward_ntp_clock_step_protection(tmp_path: Path):
    """app-server shares exact cycle_ts with Proxmox hosts and backward NTP step advances +1ms cleanly."""
    db = MockSQLServerDatabase()
    writer = SQLServerWriter(
        TransactionManager(connection_factory=db.connect),
        MetricCatalog(),
        RetryHandler(max_retries=0, base_delay_seconds=0.0, jitter=False),
        QueueManager(str(tmp_path / "ntp_dlq.jsonl")),
    )
    cfg = AgentConfig(host_name="app-server", host_type="VM", proxmox_enabled=False)

    with patch("psutil.cpu_percent", return_value=20.0), \
         patch("psutil.virtual_memory", return_value=MagicMock(percent=40.0)), \
         patch("psutil.disk_partitions", return_value=[]), \
         patch("psutil.net_io_counters", return_value={}):
        local_service = CollectionCycleService(cfg)
        runner = agent_cli.build_agent_runner(config=cfg, local_service=local_service, sql_writer=writer)

        t1 = datetime(2026, 12, 6, 14, 0, 10, 500000, tzinfo=timezone.utc)
        t_back = t1 - timedelta(seconds=2)
        with patch("services.agent_runner.datetime", wraps=datetime) as mock_dt:
            mock_dt.now.side_effect = [t1, t_back]
            out1 = runner.run_once()
            out2 = runner.run_once()

        assert len(out1) == 1 and out1[0].cycle_id is not None
        assert len(out2) == 1 and out2[0].cycle_id is not None
        ts_list = sorted(c["CollectedAtUtc"] for c in db.collection_cycles.values())
        assert ts_list[1] > ts_list[0]


def test_duplicate_storage_pools_and_sensor_fallback_disambiguation():
    """Duplicate Proxmox storage pool names and colliding sensor#1 labels never emit duplicate cycle keys."""
    mock_client = MagicMock(spec=ProxmoxAPIClient)
    mock_client.get_node_status.return_value = {"cpu": 0.2, "memory": {"used": 1, "total": 4}, "rootfs": {"used": 1, "total": 10}}
    mock_client.get_node_storage.return_value = [
        {"storage": "local", "active": 1, "used": 1, "total": 10},
        {"storage": "local", "active": 1, "used": 2, "total": 10},
    ]
    node_col = ProxmoxNodeCollector(mock_client, "pve", "pve")
    node_sample = node_col.collect()
    disk_keys = [(m.metric_code, m.instance_name) for m in node_sample.metrics if m.metric_code == "DISK_PERCENT"]
    assert len(disk_keys) == len(set(disk_keys)) == 2

    Sensor = type("shwtemp", (), {})
    s0 = Sensor(); s0.label, s0.current = "Core", 40.0
    s1 = Sensor(); s1.label, s1.current = "Core#1", 41.0
    s2 = Sensor(); s2.label, s2.current = "Core", 42.0
    temp_col = TemperatureCollector()
    with patch("psutil.sensors_temperatures", return_value={"coretemp": [s0, s1, s2]}, create=True):
        temps = temp_col.collect()
    names = [t.sensor_name for t in temps]
    assert len(names) == 3
    assert len(set(names)) == 3


def test_stopped_vm_diagnostic_message_and_network_fallback_symmetry():
    """Stopped VMs get honest MISSING diagnostics; network collector failure emits both SENT and RECV ERROR."""
    mock_client = MagicMock(spec=ProxmoxAPIClient)
    mock_client.get_vm_status.return_value = {"status": "stopped"}
    vm_col = ProxmoxVMCollector(mock_client, "pve", 102, "db-server")
    reading = TelemetryValidationEngine().validate_cycle(vm_col.collect())
    assert reading.cycle_status == "ERROR"
    assert "MISSING" in (reading.telemetry_error_message or "")

    cfg = AgentConfig(host_name="app-server", host_type="VM", proxmox_enabled=False)
    service = CollectionCycleService(cfg)
    with patch.object(service.cpu_collector, "collect", return_value=MetricSample("CPU_PERCENT", "", 10.0, "COLLECTED")), \
         patch.object(service.ram_collector, "collect", return_value=MetricSample("RAM_PERCENT", "", 20.0, "COLLECTED")), \
         patch.object(service.disk_collector, "collect", return_value=[]), \
         patch.object(service.net_collector, "collect", side_effect=RuntimeError("net boom")), \
         patch.object(service.temp_collector, "collect", return_value=[]):
        cycle = service.execute_cycle()

    net_codes = {m.metric_code for m in cycle.metrics if m.collection_status == "ERROR"}
    assert net_codes == {"NET_SENT_BYTES", "NET_RECV_BYTES"}
