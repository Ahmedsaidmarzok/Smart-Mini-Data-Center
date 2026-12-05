"""Offline deterministic test fixtures and mock SQL Server harness."""

from tests.fixtures.deterministic_clock import DeterministicClock
from tests.fixtures.fake_hardware_providers import (
    FakeCPUProvider,
    FakeDiskProvider,
    FakeIntelRAPLProvider,
    FakeNVMLProvider,
    FakeNetworkProvider,
    FakeRAMProvider,
    FakeTemperatureProvider,
)
from tests.fixtures.mock_sql_server import (
    MockSQLConnection,
    MockSQLCursor,
    MockSQLServerDatabase,
)
from tests.fixtures.synthetic_data_generators import (
    make_test_collected_sample,
    make_test_validated_reading,
)

__all__ = [
    "DeterministicClock",
    "FakeCPUProvider",
    "FakeDiskProvider",
    "FakeIntelRAPLProvider",
    "FakeNVMLProvider",
    "FakeNetworkProvider",
    "FakeRAMProvider",
    "FakeTemperatureProvider",
    "MockSQLConnection",
    "MockSQLCursor",
    "MockSQLServerDatabase",
    "make_test_collected_sample",
    "make_test_validated_reading",
]
