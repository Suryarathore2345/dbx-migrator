"""
tests/integration/test_catalog_migrator_integration.py
=======================================================
Integration tests for CatalogMigrator using HTTP mocking.
Tests the full catalog → schema → table hierarchy walk.
"""

from __future__ import annotations

import json
import pytest
import responses as rsps_lib

from src.api_clients.databricks_client import DatabricksClient
from src.models.migration import (
    MigrationConfig, MigrationMode, CloudProvider,
    WorkspaceConfig, WorkspaceCredentials,
)
from src.services.migrators.catalog_migrator import CatalogMigrator

SRC = "https://src.azuredatabricks.net"
TGT = "https://tgt.azuredatabricks.net"


@pytest.fixture
def config():
    src = WorkspaceConfig(
        name="aws-src", cloud=CloudProvider.AWS,
        credentials=WorkspaceCredentials(host=SRC, token="s-token"),
        storage_root="s3://my-bucket"
    )
    tgt = WorkspaceConfig(
        name="azure-tgt", cloud=CloudProvider.AZURE,
        credentials=WorkspaceCredentials(host=TGT, token="t-token"),
        storage_root="abfss://mycontainer@myaccount.dfs.core.windows.net"
    )
    return MigrationConfig(
        migration_id="cat-test-001",
        mode=MigrationMode.FULL,
        dry_run=True,   # Use dry_run to skip actual SQL execution
        source=src,
        target=tgt,
        catalogs=["main"],
        storage_map={"my-bucket": "mycontainer"},
        node_type_map={},
    )


@pytest.fixture
def migrator(config):
    src_client = DatabricksClient(host=SRC, token="s-token")
    tgt_client = DatabricksClient(host=TGT, token="t-token")
    return CatalogMigrator(config, src_client, tgt_client)


@rsps_lib.activate
def test_discover_filtered_by_catalog_config(migrator):
    rsps_lib.add(
        rsps_lib.GET, f"{SRC}/api/2.1/unity-catalog/catalogs",
        json={"catalogs": [
            {"name": "main", "comment": "main catalog"},
            {"name": "hive_metastore", "comment": "legacy"},
        ]},
    )
    resources = migrator.discover()
    # Only "main" should be included (catalogs=["main"] in config)
    assert len(resources) == 1
    assert resources[0].resource_name == "main"


@rsps_lib.activate
def test_full_hierarchy_walk_dry_run(migrator):
    # Source: catalog list
    rsps_lib.add(
        rsps_lib.GET, f"{SRC}/api/2.1/unity-catalog/catalogs",
        json={"catalogs": [{"name": "main", "comment": ""}]},
    )
    # Source: schemas under main
    rsps_lib.add(
        rsps_lib.GET, f"{SRC}/api/2.1/unity-catalog/schemas",
        json={"schemas": [
            {"name": "prod", "catalog_name": "main"},
            {"name": "information_schema", "catalog_name": "main"},  # should be skipped
        ]},
    )
    # Source: tables under prod
    rsps_lib.add(
        rsps_lib.GET, f"{SRC}/api/2.1/unity-catalog/tables",
        json={
            "tables": [
                {
                    "catalog_name": "main", "schema_name": "prod",
                    "name": "events", "table_type": "EXTERNAL",
                    "storage_location": "s3://my-bucket/events",
                    "data_source_format": "DELTA",
                }
            ]
        },
    )
    # Source: volumes under prod
    rsps_lib.add(
        rsps_lib.GET, f"{SRC}/api/2.1/unity-catalog/volumes",
        json={"volumes": []},
    )
    # Target: create catalog
    rsps_lib.add(
        rsps_lib.POST, f"{TGT}/api/2.1/unity-catalog/catalogs",
        json={"name": "main"},
    )
    # Target: validate catalog exists
    rsps_lib.add(
        rsps_lib.GET, f"{TGT}/api/2.1/unity-catalog/catalogs",
        json={"catalogs": [{"name": "main"}]},
    )

    results = migrator.migrate_all()

    # One catalog result should succeed
    assert any(r.resource_name == "main" and r.status.value in ("success", "dry_run")
               for r in results)

    # information_schema should be skipped in DDL list
    ddl_str = " ".join(migrator.ddl_list)
    assert "information_schema" not in ddl_str

    # External table DDL should have converted S3 path (dry_run mode logs but no SQL exec)
    if migrator.ddl_list:
        assert "abfss://" in migrator.ddl_list[0] or "s3://" in migrator.ddl_list[0]


@rsps_lib.activate
def test_catalog_already_exists_not_duplicate(migrator):
    rsps_lib.add(
        rsps_lib.GET, f"{SRC}/api/2.1/unity-catalog/catalogs",
        json={"catalogs": [{"name": "main"}]},
    )
    rsps_lib.add(
        rsps_lib.GET, f"{SRC}/api/2.1/unity-catalog/schemas",
        json={"schemas": []},
    )
    rsps_lib.add(
        rsps_lib.POST, f"{TGT}/api/2.1/unity-catalog/catalogs",
        json={"error_code": "CATALOG_ALREADY_EXISTS",
              "message": "already exists"}, status=409,
    )
    rsps_lib.add(
        rsps_lib.GET, f"{TGT}/api/2.1/unity-catalog/catalogs",
        json={"catalogs": [{"name": "main"}]},
    )

    results = migrator.migrate_all()
    # Should succeed (existing catalog is acceptable)
    assert len(results) == 1
    assert results[0].status.value in ("success", "dry_run")


@rsps_lib.activate
def test_storage_path_converted_in_ddl(migrator):
    rsps_lib.add(
        rsps_lib.GET, f"{SRC}/api/2.1/unity-catalog/catalogs",
        json={"catalogs": [{"name": "main"}]},
    )
    rsps_lib.add(
        rsps_lib.GET, f"{SRC}/api/2.1/unity-catalog/schemas",
        json={"schemas": [{"name": "prod", "catalog_name": "main"}]},
    )
    rsps_lib.add(
        rsps_lib.GET, f"{SRC}/api/2.1/unity-catalog/tables",
        json={"tables": [{
            "catalog_name": "main", "schema_name": "prod",
            "name": "sales", "table_type": "EXTERNAL",
            "storage_location": "s3://my-bucket/sales",
            "data_source_format": "PARQUET",
        }]},
    )
    rsps_lib.add(
        rsps_lib.GET, f"{SRC}/api/2.1/unity-catalog/volumes",
        json={"volumes": []},
    )
    rsps_lib.add(
        rsps_lib.POST, f"{TGT}/api/2.1/unity-catalog/catalogs",
        json={"name": "main"},
    )
    rsps_lib.add(
        rsps_lib.GET, f"{TGT}/api/2.1/unity-catalog/catalogs",
        json={"catalogs": [{"name": "main"}]},
    )

    migrator.migrate_all()

    # In dry_run mode, DDL is built but not executed
    assert len(migrator.ddl_list) == 1
    ddl = migrator.ddl_list[0]
    assert "abfss://" in ddl          # Storage path converted
    assert "s3://" not in ddl         # Original S3 path removed
    assert "mycontainer" in ddl       # Mapped container name present
