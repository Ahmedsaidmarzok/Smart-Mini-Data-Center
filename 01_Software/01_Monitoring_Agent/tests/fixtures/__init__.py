"""Package fixtures initialization for Monitoring Agent integration testing."""

import sys
from pathlib import Path
import importlib.util

def _load_module(module_name: str, file_name: str):
    file_path = Path(__file__).parent / file_name
    spec = importlib.util.spec_from_file_location(module_name, file_path)
    if spec is None or spec.loader is None:
        raise ImportError(f"Could not load {file_name} from {file_path}")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = mod
    sys.modules[f"{__name__}.{module_name}"] = mod
    spec.loader.exec_module(mod)
    return mod

_clock_mod = _load_module("SCRUM_26_Deterministic_Clock", "SCRUM-26_Deterministic_Clock.py")
_hw_mod = _load_module("SCRUM_26_Fake_Hardware_Providers", "SCRUM-26_Fake_Hardware_Providers.py")
_data_mod = _load_module("SCRUM_26_Synthetic_Data_Generators", "SCRUM-26_Synthetic_Data_Generators.py")
_sql_mod = _load_module("SCRUM_26_Mock_SQL_Server", "SCRUM-26_Mock_SQL_Server.py")

DeterministicClock = _clock_mod.DeterministicClock
FakeCPUProvider = _hw_mod.FakeCPUProvider
FakeRAMProvider = _hw_mod.FakeRAMProvider
FakeDiskProvider = _hw_mod.FakeDiskProvider
FakeNetworkProvider = _hw_mod.FakeNetworkProvider
FakeTemperatureProvider = _hw_mod.FakeTemperatureProvider
FakeIntelRAPLProvider = _hw_mod.FakeIntelRAPLProvider
FakeNVMLProvider = _hw_mod.FakeNVMLProvider
make_test_collected_sample = _data_mod.make_test_collected_sample
make_test_validated_reading = _data_mod.make_test_validated_reading
MockSQLServerDatabase = _sql_mod.MockSQLServerDatabase
MockSQLConnection = _sql_mod.MockSQLConnection
MockSQLCursor = _sql_mod.MockSQLCursor

__all__ = [
    "DeterministicClock",
    "FakeCPUProvider",
    "FakeRAMProvider",
    "FakeDiskProvider",
    "FakeNetworkProvider",
    "FakeTemperatureProvider",
    "FakeIntelRAPLProvider",
    "FakeNVMLProvider",
    "make_test_collected_sample",
    "make_test_validated_reading",
    "MockSQLServerDatabase",
    "MockSQLConnection",
    "MockSQLCursor",
]
