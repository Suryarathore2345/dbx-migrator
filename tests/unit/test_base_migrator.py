"""
tests/unit/test_base_migrator.py
=================================
Tests for BaseMigrator orchestration logic (retry, dry-run, rollback, results).
Uses a minimal concrete migrator to avoid testing abstract class directly.
"""

from __future__ import annotations

from typing import Any, Dict, List
from unittest.mock import MagicMock, patch

import pytest

from src.core.base_migrator import BaseMigrator
from src.models.migration import (
    MigrationConfig,
    MigrationMode,
    MigrationPhase,
    MigrationStatus,
    ResourceDescriptor,
    ResourceType,
    WorkspaceConfig,
    WorkspaceCredentials,
)


# ---------------------------------------------------------------------------
# Minimal concrete migrator for testing
# ---------------------------------------------------------------------------

class _FakeMigrator(BaseMigrator):
    resource_type = ResourceType.NOTEBOOK

    def __init__(self, *args, fail_on_import=False, fail_on_validate=False, **kwargs):
        super().__init__(*args, **kwargs)
        self._fail_import = fail_on_import
        self._fail_validate = fail_on_validate
        self.rollback_called = False

    def discover(self) -> List[ResourceDescriptor]:
        return []

    def export(self, resource):
        return {"content": "bmFt", "language": "PYTHON"}

    def transform(self, raw, resource):
        return raw

    def import_resource(self, transformed, resource):
        if self._fail_import:
            raise RuntimeError("Simulated import failure")
        return {"id": "nb-001", "path": resource.resource_name}

    def validate(self, resource, target_metadata):
        if self._fail_validate:
            from src.exceptions import ValidationError
            raise ValidationError("Simulated validation failure")
        return True

    def rollback(self, resource, target_metadata):
        self.rollback_called = True


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

def _make_config(**overrides) -> MigrationConfig:
    creds = WorkspaceCredentials(host="https://src.azuredatabricks.net", token="src-token")
    tgt_creds = WorkspaceCredentials(host="https://tgt.azuredatabricks.net", token="tgt-token")
    src = WorkspaceConfig(name="source", cloud="aws", credentials=creds)
    tgt = WorkspaceConfig(name="target", cloud="azure", credentials=tgt_creds)
    base = dict(
        migration_id="test-001",
        mode=MigrationMode.FULL,
        source=src,
        target=tgt,
    )
    base.update(overrides)
    return MigrationConfig(**base)


@pytest.fixture
def resource():
    return ResourceDescriptor(
        resource_type=ResourceType.NOTEBOOK,
        resource_id="nb-src-001",
        resource_name="/Users/user/MyNotebook",
    )


@pytest.fixture
def migrator():
    config = _make_config()
    src_client = MagicMock()
    tgt_client = MagicMock()
    return _FakeMigrator(config, src_client, tgt_client)


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------

class TestBaseMigratorOrchestration:

    def test_successful_migration(self, migrator, resource):
        result = migrator.migrate(resource)
        assert result.status == MigrationStatus.SUCCESS
        assert result.resource_name == resource.resource_name
        assert result.duration_seconds is not None
        assert result.duration_seconds >= 0

    def test_failed_import_marks_failed(self, resource):
        config = _make_config()
        m = _FakeMigrator(config, MagicMock(), MagicMock(), fail_on_import=True)
        result = m.migrate(resource)
        assert result.status == MigrationStatus.FAILED
        assert "Simulated import failure" in result.error

    def test_failed_validate_marks_failed(self, resource):
        config = _make_config()
        m = _FakeMigrator(config, MagicMock(), MagicMock(), fail_on_validate=True)
        result = m.migrate(resource)
        assert result.status == MigrationStatus.FAILED

    def test_dry_run_returns_dry_run_status(self, resource):
        config = _make_config(dry_run=True)
        m = _FakeMigrator(config, MagicMock(), MagicMock())
        result = m.migrate(resource)
        assert result.status == MigrationStatus.DRY_RUN
        assert result.dry_run is True

    def test_rollback_called_on_failure_when_configured(self, resource):
        config = _make_config(rollback_on_failure=True)
        m = _FakeMigrator(config, MagicMock(), MagicMock(), fail_on_import=True)
        m.migrate(resource)
        assert m.rollback_called

    def test_rollback_not_called_without_flag(self, resource):
        config = _make_config(rollback_on_failure=False)
        m = _FakeMigrator(config, MagicMock(), MagicMock(), fail_on_import=True)
        m.migrate(resource)
        assert not m.rollback_called

    def test_results_accumulate(self, migrator):
        resources = [
            ResourceDescriptor(
                resource_type=ResourceType.NOTEBOOK,
                resource_id=f"nb-{i}",
                resource_name=f"/nb-{i}",
            )
            for i in range(5)
        ]
        for r in resources:
            migrator.migrate(r)
        assert len(migrator.results) == 5

    def test_stop_on_first_failure(self):
        config = _make_config(stop_on_first_failure=True)
        m = _FakeMigrator(config, MagicMock(), MagicMock(), fail_on_import=True)
        resources = [
            ResourceDescriptor(
                resource_type=ResourceType.NOTEBOOK,
                resource_id=f"nb-{i}",
                resource_name=f"/nb-{i}",
            )
            for i in range(5)
        ]
        results = m.migrate_all(resources)
        # Should stop after first failure
        assert len(results) == 1
        assert results[0].status == MigrationStatus.FAILED

    def test_timestamps_set(self, migrator, resource):
        result = migrator.migrate(resource)
        assert result.started_at is not None
        assert result.finished_at is not None
        assert result.finished_at >= result.started_at
