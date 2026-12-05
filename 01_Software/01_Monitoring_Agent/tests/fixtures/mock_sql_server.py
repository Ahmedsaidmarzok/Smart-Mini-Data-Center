"""
Project Name: SmartMiniDataCenter
File Name: mock_sql_server.py
Related SCRUM ID: SCRUM-26
Purpose: High-fidelity in-memory mock SQL Server database simulating relational schema, triggers, and failures.
Main Responsibilities:
    - Simulate dbo.Host, dbo.CollectionCycle, dbo.Measurement, dbo.TemperatureReading, and dbo.PowerReading.
    - Track transactional boundaries with atomic commit and rollback support.
    - Support configurable failure injection: query failure, deadlock (1205), timeout (HYT00), and link drops.
    - Simulate uncertain commit outcomes where server commits but connection drops before acknowledgment.
    - Enforce relational constraints and physical-host power reading restrictions.
Related Modules or Dependencies:
    - typing, datetime, decimal
Related SCRUM Tickets:
    - SCRUM-24 (SQL Server Persistence): Direct test double.
    - SCRUM-26 (Test Fixtures): Integration test harness.
"""

from datetime import datetime
from decimal import Decimal
from typing import Any, Dict, List, Optional, Tuple

from validation.validation_models import normalize_datetime2_3


class MockSQLServerDatabase:
    """In-memory mock database enforcing schema rules and tracking state."""

    def __init__(self):
        # Seeded tables
        self.hosts = {
            "PHYS-SRV-01": {"HostId": 1, "HostType": "Physical", "IsActive": 1},
            "VM-GUEST-01": {"HostId": 2, "HostType": "VM", "IsActive": 1},
            "INACTIVE-SRV": {"HostId": 3, "HostType": "Physical", "IsActive": 0},
            "SIMULATED-PHYS-01": {"HostId": 10, "HostType": "Physical", "IsActive": 1},
            "SIMULATED-VM-01": {"HostId": 20, "HostType": "VM", "IsActive": 1},
            "pve": {"HostId": 101, "HostType": "Physical", "IsActive": 1},
            "Monitor-server": {"HostId": 102, "HostType": "VM", "IsActive": 1},
            "app-server": {"HostId": 103, "HostType": "VM", "IsActive": 1},
            "db-server": {"HostId": 104, "HostType": "VM", "IsActive": 1},
        }
        self.metric_definitions = {
            1: ("CPU_PERCENT", "CPU", "%", "DECIMAL", 0.0, 100.0, 1),
            2: ("RAM_PERCENT", "RAM", "%", "DECIMAL", 0.0, 100.0, 1),
            3: ("DISK_PERCENT", "DISK", "%", "DECIMAL", 0.0, 100.0, 1),
            4: ("NET_SENT_BYTES", "NETWORK", "Bytes", "COUNTER", 0.0, None, 1),
            5: ("NET_RECV_BYTES", "NETWORK", "Bytes", "COUNTER", 0.0, None, 1),
            6: ("GPU_PERCENT", "GPU", "%", "DECIMAL", 0.0, 100.0, 1),
            7: ("GPU_MEM_PERCENT", "GPU", "%", "DECIMAL", 0.0, 100.0, 1),
        }

        # Dynamic tables
        self.collection_cycles: Dict[int, Dict[str, Any]] = {}
        self.measurements: List[Dict[str, Any]] = []
        self.temperature_readings: List[Dict[str, Any]] = []
        self.power_readings: List[Dict[str, Any]] = []

        self._cycle_id_seq = 100
        self._measurement_id_seq = 1000
        self._temp_id_seq = 2000
        self._power_id_seq = 3000

        # Failure injection flags
        self.fail_on_connect = False
        self.fail_on_commit = False
        self.drop_connection_after_commit = False
        self.fail_on_query_substr: Optional[str] = None
        self.fail_on_attempt_number: Optional[int] = None
        self.injected_exception: Optional[Exception] = None
        self.attempt_counts: Dict[str, int] = {}

    def connect(self) -> "MockSQLConnection":
        """Factory returning a transactional MockSQLConnection (honoring fail_on_connect)."""
        if self.fail_on_connect:
            raise RuntimeError("Simulated offline SQL Server connection refusal")
        return MockSQLConnection(self)


class MockSQLCursor:
    """Mock cursor connected to MockSQLServerDatabase."""

    def __init__(self, db: MockSQLServerDatabase, connection: "MockSQLConnection"):
        self.db = db
        self.conn = connection
        self.executed_queries: List[Tuple[str, tuple]] = []
        self._last_identity: Optional[int] = None
        self._next_fetchone: Any = None
        self._next_fetchall: Any = None

    def execute(self, query: str, params: Any = None):
        clean_q = " ".join(query.strip().split())
        self.executed_queries.append((clean_q, params))

        # Check failure injection
        if self.db.fail_on_query_substr and self.db.fail_on_query_substr in clean_q:
            attempt_key = self.db.fail_on_query_substr
            curr_attempt = self.db.attempt_counts.get(attempt_key, 0) + 1
            self.db.attempt_counts[attempt_key] = curr_attempt

            if self.db.fail_on_attempt_number is None or curr_attempt == self.db.fail_on_attempt_number:
                raise self.db.injected_exception or RuntimeError(f"Simulated failure on query: {clean_q}")

        # Dispatch queries
        if "FROM dbo.Host" in clean_q:
            if "WHERE HostId = ?" in clean_q:
                host_id = params[0]
                found_host = None
                for name, h in self.db.hosts.items():
                    if h["HostId"] == host_id:
                        found_host = (name, h["HostType"])
                        break
                self._next_fetchone = found_host
            else:
                host_name = params[0]
                host = self.db.hosts.get(host_name)
                if host and host["IsActive"] == 1:
                    self._next_fetchone = (host["HostId"], host["HostType"])
                else:
                    self._next_fetchone = None

        elif "FROM dbo.CollectionCycle WHERE HostId = ?" in clean_q:
            host_id, col_at = params[0], params[1]
            found = None
            col_at_norm = normalize_datetime2_3(col_at) if isinstance(col_at, datetime) else col_at
            for c_id, c_data in self.db.collection_cycles.items():
                db_col = c_data["CollectedAtUtc"]
                db_col_norm = normalize_datetime2_3(db_col) if isinstance(db_col, datetime) else db_col
                if c_data["HostId"] == host_id and db_col_norm == col_at_norm:
                    found = (c_id, db_col_norm, c_data["Status"], c_data["IntervalSeconds"], c_data["AgentVersion"], c_data.get("ErrorMessage"))
                    break
            self._next_fetchone = found

        elif "FROM dbo.Measurement" in clean_q and "WHERE" in clean_q:
            cycle_id = params[0]
            rows = []
            for m in self.db.measurements:
                if m["CycleId"] == cycle_id:
                    m_code = self.db.metric_definitions.get(m["MetricId"], (f"METRIC_{m['MetricId']}",))[0]
                    rows.append((m_code, m["InstanceName"], m["MetricValue"], m["Quality"]))
            self._next_fetchall = rows

        elif "FROM dbo.TemperatureReading" in clean_q and "WHERE" in clean_q:
            cycle_id = params[0]
            rows = []
            for t in self.db.temperature_readings:
                if t["CycleId"] == cycle_id:
                    rows.append((t["SensorName"], t["ComponentType"], t["TemperatureC"], t["Quality"]))
            self._next_fetchall = rows

        elif "FROM dbo.PowerReading" in clean_q and "WHERE" in clean_q:
            cycle_id = params[0]
            rows = []
            for p in self.db.power_readings:
                if p["CycleId"] == cycle_id:
                    rows.append((
                        p["PowerScope"],
                        p["TelemetrySource"],
                        p["CalculationMethod"],
                        p.get("ModelVersion"),
                        p.get("ModelParameters"),
                        p["PowerWatts"],
                        p["EnergyWh"],
                        p["IntervalSeconds"],
                        p.get("ActualDurationSeconds"),
                        p["Quality"],
                    ))
            self._next_fetchall = rows

        elif "FROM dbo.MetricDefinition" in clean_q:
            rows = []
            for m_id, data in self.db.metric_definitions.items():
                rows.append((m_id, data[0], data[0], data[1], data[2], data[3], data[4], data[5], data[6]))
            self._next_fetchall = rows

        elif "INSERT INTO dbo.CollectionCycle" in clean_q:
            if "OUTPUT INSERTED.CycleId" not in clean_q:
                raise AssertionError("CollectionCycle INSERT must include OUTPUT INSERTED.CycleId")
            self.db._cycle_id_seq += 1
            c_id = self.db._cycle_id_seq
            self._last_identity = c_id
            col_at = params[1]
            col_at_norm = normalize_datetime2_3(col_at).replace(tzinfo=None) if isinstance(col_at, datetime) else col_at
            status = params[3]
            if status not in ("OK", "PARTIAL", "ERROR"):
                raise RuntimeError(f"[547] CK_CollectionCycle_Status violation: '{status}'")
            if params[2] != 5:
                raise RuntimeError(f"[547] CK_CollectionCycle_IntervalSeconds violation: '{params[2]}'")
            self.conn._uncommitted_cycles[c_id] = {
                "HostId": params[0],
                "CollectedAtUtc": col_at_norm,
                "IntervalSeconds": params[2],
                "Status": status,
                "AgentVersion": params[4],
                "ErrorMessage": params[5],
            }
            self._next_fetchone = (c_id,)

        elif "SELECT SCOPE_IDENTITY()" in clean_q:
            raise AssertionError("Separate SELECT SCOPE_IDENTITY() is prohibited; use OUTPUT INSERTED.CycleId.")

        elif "INSERT INTO dbo.Measurement" in clean_q:
            m_val = params[3]
            qual = params[4]
            if qual not in ("OK", "MISSING", "INVALID"):
                raise RuntimeError(f"[547] CK_Measurement_Quality violation: '{qual}'")
            if (qual == "OK" and m_val is None) or (qual in ("MISSING", "INVALID") and m_val is not None):
                raise RuntimeError(f"[547] CK_Measurement_ValueQuality violation: Quality={qual}, MetricValue={m_val}")
            self.conn._uncommitted_measurements.append({
                "CycleId": params[0],
                "MetricId": params[1],
                "InstanceName": params[2],
                "MetricValue": m_val,
                "Quality": qual,
            })

        elif "INSERT INTO dbo.TemperatureReading" in clean_q:
            comp_type = params[2]
            temp_c = params[3]
            qual = params[4]
            if comp_type not in ("CPU", "GPU", "DISK", "MOTHERBOARD", "OTHER"):
                raise RuntimeError(f"[547] CK_TemperatureReading_ComponentType violation: '{comp_type}'")
            if qual not in ("OK", "MISSING", "INVALID", "UNSUPPORTED"):
                raise RuntimeError(f"[547] CK_TemperatureReading_Quality violation: '{qual}'")
            if (qual == "OK" and temp_c is None) or (qual != "OK" and temp_c is not None):
                raise RuntimeError(f"[547] CK_TemperatureReading_Value violation: Quality={qual}, TemperatureC={temp_c}")
            self.conn._uncommitted_temperatures.append({
                "CycleId": params[0],
                "SensorName": params[1],
                "ComponentType": comp_type,
                "TemperatureC": temp_c,
                "Quality": qual,
            })

        elif "INSERT INTO dbo.PowerReading" in clean_q:
            host_id = params[1]
            p_scope = params[2]
            t_src = params[3]
            model_ver = params[5]
            p_watts = params[7]
            e_wh = params[8]
            interval_s = params[9]
            act_dur = params[10]
            qual = params[11]

            # Physical-only host trigger check
            host_rec = next((h for h in self.db.hosts.values() if h["HostId"] == host_id), None)
            if not host_rec or host_rec["HostType"] != "Physical":
                raise RuntimeError("[51002] TR_PowerReading_PhysicalOnly: PowerReading is allowed for Physical Hosts only.")

            valid_pairs = {
                ("CPU_PACKAGE", "HARDWARE_SENSOR"),
                ("GPU", "HARDWARE_SENSOR"),
                ("CPU_ESTIMATED", "MODEL_ESTIMATE"),
                ("TOTAL_ESTIMATED", "MODEL_ESTIMATE"),
            }
            if (p_scope, t_src) not in valid_pairs:
                raise RuntimeError(f"[547] CK_PowerReading_ScopeSourceMatrix violation: {(p_scope, t_src)}")
            if qual not in ("OK", "MISSING", "INVALID"):
                raise RuntimeError(f"[547] CK_PowerReading_Quality violation: '{qual}'")
            if interval_s != 5:
                raise RuntimeError(f"[547] CK_PowerReading_IntervalSeconds violation: '{interval_s}'")
            if model_ver is not None and len(str(model_ver)) > 40:
                raise RuntimeError("[2628] ModelVersion exceeds varchar(40)")
            if qual == "OK":
                if p_watts is None or p_watts < 0 or e_wh is None or e_wh < 0:
                    raise RuntimeError("[547] CK_PowerReading_Values violation for Quality=OK")
                if act_dur is not None and (act_dur <= 0 or act_dur > Decimal("999.9999")):
                    raise RuntimeError("[547/8115] ActualDurationSeconds out of bounds")
            elif p_watts is not None or e_wh is not None:
                raise RuntimeError("[547] CK_PowerReading_Values violation for Quality != OK")

            self.conn._uncommitted_powers.append({
                "CycleId": params[0],
                "HostId": host_id,
                "PowerScope": p_scope,
                "TelemetrySource": t_src,
                "CalculationMethod": params[4],
                "ModelVersion": model_ver,
                "ModelParameters": params[6],
                "PowerWatts": p_watts,
                "EnergyWh": e_wh,
                "IntervalSeconds": interval_s,
                "ActualDurationSeconds": act_dur,
                "Quality": qual,
            })

    def fetchone(self):
        val = self._next_fetchone
        self._next_fetchone = None
        return val

    def fetchall(self):
        val = self._next_fetchall or []
        self._next_fetchall = None
        return val

    def close(self):
        pass


class MockSQLConnection:
    """Mock connection providing transactional staging and rollback."""

    def __init__(self, db: MockSQLServerDatabase):
        self.db = db
        self.is_closed = False
        self.is_committed = False
        self.is_rolled_back = False

        self._uncommitted_cycles: Dict[int, Any] = {}
        self._uncommitted_measurements: List[Any] = []
        self._uncommitted_temperatures: List[Any] = []
        self._uncommitted_powers: List[Any] = []

    def cursor(self):
        return MockSQLCursor(self.db, self)

    def commit(self):
        if self.db.fail_on_commit:
            raise RuntimeError("Simulated transaction commit failure.")

        # Stage uncommitted records to database tables
        self.db.collection_cycles.update(self._uncommitted_cycles)
        self.db.measurements.extend(self._uncommitted_measurements)
        self.db.temperature_readings.extend(self._uncommitted_temperatures)
        self.db.power_readings.extend(self._uncommitted_powers)

        self._clear_uncommitted()
        self.is_committed = True

        if self.db.drop_connection_after_commit:
            self.is_closed = True
            raise Exception(("08S01", "Communication link failure after commit acknowledgment lost."))

    def rollback(self):
        self._clear_uncommitted()
        self.is_rolled_back = True

    def _clear_uncommitted(self):
        self._uncommitted_cycles.clear()
        self._uncommitted_measurements.clear()
        self._uncommitted_temperatures.clear()
        self._uncommitted_powers.clear()

    def close(self):
        self.is_closed = True
