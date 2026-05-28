"""
tests/unit/test_checkpoint.py
===============================
Unit tests for CheckpointManager.
Uses tmp_path fixture (pytest built-in) – no real filesystem side effects.
"""

import pytest
from src.utils.checkpoint import CheckpointManager


@pytest.fixture
def ck(tmp_path):
    return CheckpointManager(str(tmp_path / "checkpoints"), "test-run-001")


class TestCheckpointManager:

    def test_initially_empty(self, ck):
        assert not ck.is_done("cluster", "my-cluster")
        assert not ck.is_failed("catalog", "main")

    def test_mark_done_and_check(self, ck):
        ck.mark_done("cluster", "my-cluster", target_id="cluster-abc")
        assert ck.is_done("cluster", "my-cluster")
        assert not ck.is_failed("cluster", "my-cluster")

    def test_mark_failed_and_check(self, ck):
        ck.mark_failed("catalog", "main", error="already exists")
        assert ck.is_failed("catalog", "main")
        assert not ck.is_done("catalog", "main")

    def test_summary_counts(self, ck):
        ck.mark_done("cluster", "c1")
        ck.mark_done("cluster", "c2")
        ck.mark_failed("notebook", "nb1")
        s = ck.summary()
        assert s["done"] == 2
        assert s["failed"] == 1
        assert s["total"] == 3

    def test_persistence_across_instances(self, tmp_path):
        """Checkpoint must survive process restart (new instance reads same file)."""
        ck1 = CheckpointManager(str(tmp_path / "ck"), "run-001")
        ck1.mark_done("cluster", "c-prod")

        ck2 = CheckpointManager(str(tmp_path / "ck"), "run-001")
        assert ck2.is_done("cluster", "c-prod")

    def test_clear_removes_all_state(self, ck):
        ck.mark_done("cluster", "c1")
        ck.clear()
        assert not ck.is_done("cluster", "c1")
        assert ck.summary()["total"] == 0

    def test_different_resource_types_dont_collide(self, ck):
        ck.mark_done("cluster", "prod")
        ck.mark_failed("catalog", "prod")
        assert ck.is_done("cluster", "prod")
        assert ck.is_failed("catalog", "prod")
