"""
Project Name: SmartMiniDataCenter
File Name: SCRUM-26_Deterministic_Clock.py
Related SCRUM ID: SCRUM-26
Purpose: Deterministic mock clock and time controller for fast, repeatable, sleep-free testing.
Main Responsibilities:
    - Control time.time(), time.monotonic(), and datetime.now(timezone.utc) deterministically.
    - Provide advance(seconds) method to test TTLs, delays, and timeouts instantly without sleeping.
    - Provide context manager to patch standard time modules during tests.
Related Modules or Dependencies:
    - datetime, time, typing, unittest.mock
Related SCRUM Tickets:
    - SCRUM-23 (Metric Collection): Monotonic duration testing.
    - SCRUM-24 (SQL Server Persistence): Retry delays and catalog TTL testing.
    - SCRUM-25 (Validation Engine): Cycle timestamp verification.
"""

from datetime import datetime, timezone
import time
from typing import Optional
from unittest.mock import patch


class DeterministicClock:
    """Deterministic simulated clock for testing without real-time delays."""

    def __init__(self, initial_timestamp: float = 1700000000.0):
        self._current_time: float = initial_timestamp
        self._monotonic_time: float = 1000.0

    @property
    def current_time(self) -> float:
        return self._current_time

    @property
    def monotonic_time(self) -> float:
        return self._monotonic_time

    def now_utc(self) -> datetime:
        return datetime.fromtimestamp(self._current_time, tz=timezone.utc)

    def advance(self, seconds: float):
        """Advance deterministic time by a specified duration."""
        self._current_time += seconds
        self._monotonic_time += seconds

    def patch_time(self):
        """Context manager patching time.time and time.monotonic."""
        class _TimePatcher:
            def __init__(self, clock):
                self.clock = clock
                self._p_time = patch("time.time", side_effect=lambda: self.clock.current_time)
                self._p_mono = patch("time.monotonic", side_effect=lambda: self.clock.monotonic_time)

            def __enter__(self):
                self._p_time.start()
                self._p_mono.start()
                return self.clock

            def __exit__(self, exc_type, exc_val, exc_tb):
                self._p_mono.stop()
                self._p_time.stop()

        return _TimePatcher(self)
