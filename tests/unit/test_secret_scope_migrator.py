"""
tests/unit/test_secret_scope_migrator.py
=========================================
Unit tests for SecretScopeMigrator.
"""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from src.models.migration import (
    MigrationConfig, MigrationMode, CloudProvider,
    WorkspaceConfig, WorkspaceCredentials,
)
from src.services.migrators.secret_scope_migrator import SecretScopeMigrator


def _make_config(dry_run: bool = False) -> MigrationConfig:
    src = WorkspaceConfig(
        name="src", cloud=CloudProvider.AWS,
        credentials=WorkspaceCredentials(host="https://src.example.com", token="t1")
    )
    tgt = WorkspaceConfig(
        name="tgt", cloud=CloudProvider.AZURE,
        credentials=WorkspaceCredentials(host="https://tgt.example.com", token="t2")
    )
    return MigrationConfig(
        migration_id="secret-test", mode=MigrationMode.FULL,
        dry_run=dry_run, source=src, target=tgt,
    )


@pytest.fixture
def migrator():
    config = _make_config()
    src = MagicMock()
    tgt = MagicMock()
    return SecretScopeMigrator(config, src, tgt)


class TestSecretScopeMigrator:

    def test_discover_returns_descriptors(self, migrator):
        migrator.source.get.return_value = {"scopes": [
            {"name": "scope-a", "backend_type": "DATABRICKS"},
            {"name": "scope-b", "backend_type": "AZURE_KEYVAULT"},
        ]}
        resources = migrator.discover()
        assert len(resources) == 2
        assert resources[0].resource_name == "scope-a"

    def test_export_includes_keys_and_acls(self, migrator):
        from src.models.migration import ResourceDescriptor, ResourceType
        resource = ResourceDescriptor(
            resource_type=ResourceType.SECRET_SCOPE,
            resource_id="my-scope",
            resource_name="my-scope",
            raw_metadata={"name": "my-scope", "backend_type": "DATABRICKS"},
        )
        migrator.source.get.side_effect = [
            {"secrets": [{"key": "db_password"}, {"key": "api_key"}]},
            {"items": [{"principal": "group-a", "permission": "READ"}]},
        ]
        result = migrator.export(resource)
        assert result["secret_keys"] == ["db_password", "api_key"]
        assert len(result["acls"]) == 1

    def test_import_creates_databricks_scope(self, migrator):
        from src.models.migration import ResourceDescriptor, ResourceType
        resource = ResourceDescriptor(
            resource_type=ResourceType.SECRET_SCOPE,
            resource_id="test-scope",
            resource_name="test-scope",
            raw_metadata={"name": "test-scope"},
        )
        transformed = {
            "name": "test-scope",
            "backend_type": "DATABRICKS",
            "secret_keys": ["my-secret"],
            "acls": [],
        }
        migrator.target.post.return_value = {}
        result = migrator.import_resource(transformed, resource)
        assert result["scope"] == "test-scope"
        assert "test-scope" in migrator._secrets_to_repopulate

    def test_import_skips_existing_scope(self, migrator):
        from src.models.migration import ResourceDescriptor, ResourceType
        resource = ResourceDescriptor(
            resource_type=ResourceType.SECRET_SCOPE,
            resource_id="existing",
            resource_name="existing",
            raw_metadata={},
        )
        migrator.target.post.side_effect = Exception("already exists")
        transformed = {"backend_type": "DATABRICKS", "secret_keys": [], "acls": []}
        # Should not raise
        result = migrator.import_resource(transformed, resource)
        assert result["scope"] == "existing"

    def test_write_repopulate_manifest(self, migrator, tmp_path):
        migrator._secrets_to_repopulate = {
            "scope-a": ["key1", "key2"],
            "scope-b": ["token"],
        }
        path = migrator.write_repopulate_manifest(str(tmp_path))
        assert path is not None
        data = json.loads(path.read_text())
        assert "scope-a" in data["scopes"]
        assert "key1" in data["scopes"]["scope-a"]

    def test_write_repopulate_manifest_empty(self, migrator, tmp_path):
        path = migrator.write_repopulate_manifest(str(tmp_path))
        assert path is None

    def test_validate_passes_when_scope_exists(self, migrator):
        from src.models.migration import ResourceDescriptor, ResourceType
        resource = ResourceDescriptor(
            resource_type=ResourceType.SECRET_SCOPE,
            resource_id="my-scope",
            resource_name="my-scope",
            raw_metadata={},
        )
        migrator.target.get.return_value = {
            "scopes": [{"name": "my-scope"}, {"name": "other"}]
        }
        assert migrator.validate(resource, {}) is True

    def test_validate_raises_when_scope_missing(self, migrator):
        from src.models.migration import ResourceDescriptor, ResourceType
        from src.exceptions import ValidationError
        resource = ResourceDescriptor(
            resource_type=ResourceType.SECRET_SCOPE,
            resource_id="missing-scope",
            resource_name="missing-scope",
            raw_metadata={},
        )
        migrator.target.get.return_value = {"scopes": [{"name": "other"}]}
        with pytest.raises(ValidationError):
            migrator.validate(resource, {})
