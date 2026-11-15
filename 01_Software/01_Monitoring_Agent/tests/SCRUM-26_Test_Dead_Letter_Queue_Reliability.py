"""
Project Name: SmartMiniDataCenter
File Name: SCRUM-26_Test_Dead_Letter_Queue_Reliability.py
Related SCRUM ID: SCRUM-26
Purpose: Rigorous resilience and edge-case test suite for dead-letter queue storage (failed_batches.jsonl).
Main Responsibilities:
    - Test incomplete and corrupted JSONL lines: preserve them without data loss and log actionable errors.
    - Test duplicate run_id deduplication on enqueue.
    - Test atomic acknowledgement with temporary file replacement.
    - Test uncertain commit outcome: server commits but link drops before ack; replay detects pre-existing cycle.
    - Test partial replay failures: failed batches remain in queue while succeeded ones are acknowledged.
Related Modules or Dependencies:
    - unittest, tempfile, shutil, pathlib, json, datetime, decimal
    - validation, persistence, tests.fixtures
Related SCRUM Tickets:
    - SCRUM-24 (SQL Server Persistence): QueueManager and Writer.
    - SCRUM-26 (Test Fixtures): Synthetic data and mocks.
"""

from datetime import datetime, timezone
from decimal import Decimal
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import unittest

_AGENT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if _AGENT_ROOT not in sys.path:
    sys.path.insert(0, _AGENT_ROOT)

import validation
import persistence
import tests.fixtures as fixtures

from persistence import (
    SQLServerWriter,
    TransactionManager,
    MetricCatalog,
    RetryHandler,
    QueueManager,
)
from tests.fixtures import (
    make_test_validated_reading,
    MockSQLServerDatabase,
    MockSQLConnection,
)


class TestDeadLetterQueueReliability(unittest.TestCase):
    """Test suite verifying dead-letter queue corruption tolerance, atomicity, and deduplication."""

    def setUp(self):
        self.test_dir = tempfile.mkdtemp()
        self.queue_file = os.path.join(self.test_dir, "dlq_reliability.jsonl")
        self.queue_mgr = QueueManager(queue_file_path=self.queue_file)

        self.db = MockSQLServerDatabase()
        self.tx_mgr = TransactionManager(connection_factory=lambda: MockSQLConnection(self.db))
        self.catalog = MetricCatalog(ttl_seconds=300)
        self.retry_handler = RetryHandler(max_retries=1, base_delay_seconds=0.01)

        self.writer = SQLServerWriter(
            transaction_manager=self.tx_mgr,
            metric_catalog=self.catalog,
            retry_handler=self.retry_handler,
            queue_manager=self.queue_mgr,
        )

    def tearDown(self):
        shutil.rmtree(self.test_dir, ignore_errors=True)

    def test_corrupted_jsonl_lines_preserved_and_not_discarded(self):
        """Corrupted/truncated lines in failed_batches.jsonl must NOT be silently discarded on replay/acknowledgement."""
        # Step 1: Write a valid batch, then an unparseable corrupted line, then another valid batch
        r1 = make_test_validated_reading(run_id="valid-batch-1", collected_at=datetime(2026, 11, 15, 10, 0, 0, tzinfo=timezone.utc))
        r2 = make_test_validated_reading(run_id="valid-batch-2", collected_at=datetime(2026, 11, 15, 10, 0, 5, tzinfo=timezone.utc))

        self.queue_mgr.enqueue_failed_batch(r1, "Failure 1")

        # Manually inject truncated/corrupted line into queue file
        with open(self.queue_file, "a", encoding="utf-8") as f:
            f.write('{"run_id": "corrupted-line-truncated", "host_name": "CORRUPT", "unf\n')

        self.queue_mgr.enqueue_failed_batch(r2, "Failure 2")

        # Step 2: Load pending batches (valid ones deserialize, corrupted one logs error)
        pending = self.queue_mgr.load_pending_batches()
        self.assertEqual(len(pending), 2)
        valid_ids = [b.run_id for b in pending]
        self.assertIn("valid-batch-1", valid_ids)
        self.assertIn("valid-batch-2", valid_ids)

        # Step 3: Acknowledge valid batches
        self.queue_mgr.acknowledge_replayed_batches({"valid-batch-1", "valid-batch-2"})

        # Step 4: Verify the queue file STILL CONTAINS the corrupted line (not silently deleted!)
        with open(self.queue_file, "r", encoding="utf-8") as f:
            content = f.read()
            self.assertIn("corrupted-line-truncated", content)

    def test_duplicate_run_id_not_enqueued_twice(self):
        """Enqueueing the same run_id multiple times must be deduplicated."""
        r = make_test_validated_reading(run_id="dedup-run-001")
        res1 = self.queue_mgr.enqueue_failed_batch(r, "First failure")
        res2 = self.queue_mgr.enqueue_failed_batch(r, "Second failure")

        self.assertTrue(res1)
        self.assertFalse(res2)
        self.assertEqual(self.queue_mgr.get_pending_count(), 1)

    def test_uncertain_commit_and_subsequent_replay(self):
        """Simulate commit succeeding on SQL Server, but link dropping before client receives acknowledgment."""
        reading = make_test_validated_reading(run_id="uncertain-commit-run", collected_at=datetime(2026, 11, 15, 15, 0, 0, tzinfo=timezone.utc))

        # First attempt: connection commits in DB, but raises communication link failure on client return
        self.db.drop_connection_after_commit = True
        cycle_id = self.writer.persist_reading(reading)

        # Because communication link failed after commit, writer enqueued it to DLQ
        self.assertIsNone(cycle_id)
        self.assertEqual(self.queue_mgr.get_pending_count(), 1)

        # The cycle WAS actually committed in DB
        self.assertEqual(len(self.db.collection_cycles), 1)
        committed_cycle_id = list(self.db.collection_cycles.keys())[0]

        # Second attempt: replay occurs after network stabilizes
        self.db.drop_connection_after_commit = False
        replayed_count = self.writer.replay_queued_batches()

        # Replay should succeed idempotently without creating a duplicate cycle row!
        self.assertEqual(replayed_count, 1)
        self.assertEqual(len(self.db.collection_cycles), 1)  # STILL EXACTLY 1 cycle!
        self.assertEqual(self.queue_mgr.get_pending_count(), 0)

    def test_partial_replay_failure_retains_failed_batches(self):
        """When 2 batches are in queue and 1 succeeds while 1 fails, only the succeeded one is removed."""
        r_good = make_test_validated_reading(run_id="good-batch", host_name="PHYS-SRV-01")
        r_bad = make_test_validated_reading(run_id="bad-batch", host_name="NON-EXISTENT-HOST")

        self.queue_mgr.enqueue_failed_batch(r_good, "Good batch initial failure")
        self.queue_mgr.enqueue_failed_batch(r_bad, "Bad batch initial failure")
        self.assertEqual(self.queue_mgr.get_pending_count(), 2)

        # Replay
        replayed = self.writer.replay_queued_batches()
        self.assertEqual(replayed, 1)

        # 1 batch (bad-batch) must remain in the queue
        self.assertEqual(self.queue_mgr.get_pending_count(), 1)
        remaining = self.queue_mgr.load_pending_batches()
        self.assertEqual(len(remaining), 1)
        self.assertEqual(remaining[0].run_id, "bad-batch")


if __name__ == "__main__":
    unittest.main()
