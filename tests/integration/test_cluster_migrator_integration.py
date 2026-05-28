"""
tests/integration/test_cluster_migrator_integration.py
========================================================
Integration-style tests for ClusterMigrator using ``responses`` to mock
the Databricks REST API at the HTTP level.

Run with:
    pytest tests/integration/test_cluster_migrator_integration.py -v
"""

from __future__ import annotations

import json
from unittest.mock import MagicMock

import pytest
import responses as rsps_lib

from src.api_clients.databricks_client import DatabricksClient
from src.models.migration import (
    MigrationConfig,
    MigrationMode,
    WorkspaceConfig,
    WorkspaceCredentials,
)
from src.services.migrators.cluster_migrator import ClusterMigrator

SRC_HOST = "https://src.azuredatabricks.net"
TGT_HOST = "https://tgt.azuredatabricks.net"


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

@pytest.fixture
def config():
    src_creds = WorkspaceCredentials(host=SRC_HOST, token="src-token")
    tgt_creds = WorkspaceCredentials(host=TGT_HOST, token="tgt-token")
    src = WorkspaceConfig(name="aws-src", cloud="aws", credentials=src_creds)
    tgt = WorkspaceConfig(name="azure-tgt", cloud="azure", credentials=tgt_creds)
    return MigrationConfig(
        migration_id="integration-test-001",
        mode=MigrationMode.FULL,
        source=src,
        target=tgt,
        node_type_map={"m5.xlarge": "Standard_D4s_v3"},
    )


@pytest.fixture
def source_client():
    return DatabricksClient(host=SRC_HOST, token="src-token")


@pytest.fixture
def target_client():
    return DatabricksClient(host=TGT_HOST, token="tgt-token")


@pytest.fixture
def migrator(config, source_client, target_client):
    return ClusterMigrator(config, source_client, target_client)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _src(path: str) -> str:
    return f"{SRC_HOST}{path}"

def _tgt(path: str) -> str:
    return f"{TGT_HOST}{path}"


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------

@rsps_lib.activate
def test_discover_returns_all_clusters(migrator):
    rsps_lib.add(
        rsps_lib.GET, _src("/api/2.0/clusters/list"),
        json={"clusters": [
            {"cluster_id": "c1", "cluster_name": "alpha"},
            {"cluster_id": "c2", "cluster_name": "beta"},
        ]},
    )
    resources = migrator.discover()
    assert len(resources) == 2
    assert {r.resource_name for r in resources} == {"alpha", "beta"}


@rsps_lib.activate
def test_migrate_creates_cluster_in_target(migrator):
    # Source: list clusters
    rsps_lib.add(
        rsps_lib.GET, _src("/api/2.0/instance-pools/list"),
        json={"instance_pools": []},
    )
    rsps_lib.add(
        rsps_lib.GET, _src("/api/2.0/clusters/list"),
        json={"clusters": [{
            "cluster_id": "c1",
            "cluster_name": "alpha",
            "node_type_id": "m5.xlarge",
            "num_workers": 4,
            "spark_version": "14.3.x-scala2.12",
        }]},
    )
    # Source: get cluster details
    rsps_lib.add(
        rsps_lib.GET, _src("/api/2.0/clusters/get"),
        json={
            "cluster_id": "c1",
            "cluster_name": "alpha",
            "node_type_id": "m5.xlarge",
            "num_workers": 4,
            "spark_version": "14.3.x-scala2.12",
            "aws_attributes": {"availability": "SPOT"},
        },
    )
    # Target: list (cluster not found)
    rsps_lib.add(
        rsps_lib.GET, _tgt("/api/2.0/clusters/list"),
        json={"clusters": []},
    )
    # Target: create cluster
    rsps_lib.add(
        rsps_lib.POST, _tgt("/api/2.0/clusters/create"),
        json={"cluster_id": "tgt-c1"},
    )
    # Validation: list clusters
    rsps_lib.add(
        rsps_lib.GET, _tgt("/api/2.0/clusters/list"),
        json={"clusters": [{"cluster_id": "tgt-c1", "cluster_name": "alpha"}]},
    )

    results = migrator.migrate_all()
    cluster_results = [r for r in results if r.resource_name == "alpha"]
    assert len(cluster_results) == 1
    assert cluster_results[0].status.value == "success"


@rsps_lib.activate
def test_migrate_skips_existing_cluster(migrator):
    rsps_lib.add(
        rsps_lib.GET, _src("/api/2.0/instance-pools/list"),
        json={"instance_pools": []},
    )
    rsps_lib.add(
        rsps_lib.GET, _src("/api/2.0/clusters/list"),
        json={"clusters": [{"cluster_id": "c1", "cluster_name": "existing-cluster"}]},
    )
    rsps_lib.add(
        rsps_lib.GET, _src("/api/2.0/clusters/get"),
        json={"cluster_id": "c1", "cluster_name": "existing-cluster",
              "node_type_id": "m5.xlarge", "spark_version": "14.3.x-scala2.12"},
    )
    # Target: cluster already exists
    rsps_lib.add(
        rsps_lib.GET, _tgt("/api/2.0/clusters/list"),
        json={"clusters": [{"cluster_id": "tgt-existing", "cluster_name": "existing-cluster"}]},
    )
    # Validation
    rsps_lib.add(
        rsps_lib.GET, _tgt("/api/2.0/clusters/list"),
        json={"clusters": [{"cluster_id": "tgt-existing", "cluster_name": "existing-cluster"}]},
    )

    results = migrator.migrate_all()
    cluster_results = [r for r in results if "existing" in r.resource_name]
    assert cluster_results[0].status.value == "success"
    # Ensure POST /create was NOT called
    create_calls = [
        call for call in rsps_lib.calls
        if "create" in call.request.url
    ]
    assert len(create_calls) == 0


@rsps_lib.activate
def test_node_type_remapped_in_payload(migrator):
    rsps_lib.add(
        rsps_lib.GET, _src("/api/2.0/instance-pools/list"),
        json={"instance_pools": []},
    )
    rsps_lib.add(
        rsps_lib.GET, _src("/api/2.0/clusters/list"),
        json={"clusters": [{"cluster_id": "c1", "cluster_name": "compute-cluster"}]},
    )
    rsps_lib.add(
        rsps_lib.GET, _src("/api/2.0/clusters/get"),
        json={"cluster_id": "c1", "cluster_name": "compute-cluster",
              "node_type_id": "m5.xlarge", "spark_version": "14.3.x-scala2.12"},
    )
    rsps_lib.add(
        rsps_lib.GET, _tgt("/api/2.0/clusters/list"),
        json={"clusters": []},
    )
    rsps_lib.add(
        rsps_lib.POST, _tgt("/api/2.0/clusters/create"),
        json={"cluster_id": "tgt-c1"},
    )
    rsps_lib.add(
        rsps_lib.GET, _tgt("/api/2.0/clusters/list"),
        json={"clusters": [{"cluster_id": "tgt-c1", "cluster_name": "compute-cluster"}]},
    )

    migrator.migrate_all()

    create_call = next(
        c for c in rsps_lib.calls if "clusters/create" in c.request.url
    )
    body = json.loads(create_call.request.body)
    assert body["node_type_id"] == "Standard_D4s_v3"
    assert "aws_attributes" not in body
    assert "azure_attributes" in body
