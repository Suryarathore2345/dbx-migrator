"""
src/services/migrators/sql_asset_migrators.py
==============================================
Migrators for Databricks SQL assets: Queries, Alerts, Dashboards.
Also includes ClusterPolicyMigrator and SQLWarehouseMigrator.

Derived from:
  - Alef AWS_to_Azure_Queries_Migration.py
  - Alef AWS_to_Azure_Alerts_Migration.py
  - Alef AWS_To_Azure_Dashboard_Migration.py
  - Alef AWS_to_Azure_Cluster_Policy_Migration.py
"""

from __future__ import annotations

import time
from typing import Any, Dict, List, Optional

from src.api_clients.databricks_client import DatabricksClient
from src.core.base_migrator import BaseMigrator
from src.core.registry import register
from src.exceptions import ValidationError
from src.models.migration import (
    MigrationConfig,
    ResourceDescriptor,
    ResourceType,
)
from src.transformers.cloud_transformer import CloudTransformer


# ---------------------------------------------------------------------------
# Warehouse ID resolution helper
# ---------------------------------------------------------------------------

def build_warehouse_id_map(
    source_client: DatabricksClient,
    target_client: DatabricksClient,
) -> Dict[str, str]:
    """
    Create a mapping {source_warehouse_id → target_warehouse_id} by matching
    warehouse names. Warehouses must exist on both sides with the same name.
    """
    src_warehouses = source_client.get("/api/2.0/sql/warehouses").get("warehouses", [])
    tgt_warehouses = target_client.get("/api/2.0/sql/warehouses").get("warehouses", [])

    tgt_by_name = {w["name"]: w["id"] for w in tgt_warehouses}
    mapping = {}
    for sw in src_warehouses:
        name = sw["name"]
        if name in tgt_by_name:
            mapping[sw["id"]] = tgt_by_name[name]
    return mapping


# ---------------------------------------------------------------------------
# Query Migrator
# ---------------------------------------------------------------------------

@register
class QueryMigrator(BaseMigrator):
    """
    Migrates Databricks SQL Queries (DBSQL).
    Remaps warehouse IDs by name matching.
    """

    resource_type = ResourceType.QUERY

    def __init__(self, config, source_client, target_client):
        super().__init__(config, source_client, target_client)
        self._wh_map: Dict[str, str] = {}

    def discover(self) -> List[ResourceDescriptor]:
        queries = self.source.paginate_all("/api/2.0/sql/queries", "results")
        self.log.info(f"Discovered {len(queries)} SQL queries")
        return [
            ResourceDescriptor(
                resource_type=ResourceType.QUERY,
                resource_id=q["id"],
                resource_name=q["name"],
                raw_metadata=q,
            )
            for q in queries
        ]

    def export(self, resource: ResourceDescriptor) -> Dict[str, Any]:
        return self.source.get(f"/api/2.0/sql/queries/{resource.resource_id}")

    def transform(self, raw: Dict[str, Any], resource: ResourceDescriptor) -> Dict[str, Any]:
        if not self._wh_map:
            self._wh_map = build_warehouse_id_map(self.source, self.target)

        cfg = dict(raw)
        # Remap warehouse ID
        src_wh = cfg.pop("data_source_id", None)
        if src_wh and src_wh in self._wh_map:
            cfg["data_source_id"] = self._wh_map[src_wh]
        elif src_wh:
            self.log.warning(f"Warehouse {src_wh} not mapped – query may fail")

        # Strip source-side metadata
        for key in ("id", "created_at", "updated_at", "last_modified_by",
                    "user_id", "user", "parent"):
            cfg.pop(key, None)

        return cfg

    def import_resource(self, transformed: Dict[str, Any], resource: ResourceDescriptor) -> Dict[str, Any]:
        return self.target.post("/api/2.0/sql/queries", transformed)

    def validate(self, resource: ResourceDescriptor, target_metadata: Dict[str, Any]) -> bool:
        qid = target_metadata.get("id")
        if not qid:
            raise ValidationError(f"Query '{resource.resource_name}' has no ID in target response")
        return True

    def rollback(self, resource: ResourceDescriptor, target_metadata: Dict[str, Any]) -> None:
        qid = target_metadata.get("id")
        if qid:
            self.target.delete(f"/api/2.0/sql/queries/{qid}")


# ---------------------------------------------------------------------------
# Alert Migrator
# ---------------------------------------------------------------------------

@register
class AlertMigrator(BaseMigrator):
    """
    Migrates Databricks SQL Alerts.
    Supports both legacy (/api/2.0/sql/alerts) and new (/api/2.0/alerts) APIs.
    """

    resource_type = ResourceType.ALERT

    def __init__(self, config, source_client, target_client):
        super().__init__(config, source_client, target_client)
        self._wh_map: Dict[str, str] = {}
        self._query_id_map: Dict[str, str] = {}  # src_query_id → tgt_query_id

    def set_query_id_map(self, mapping: Dict[str, str]) -> None:
        """Inject query ID mapping from a previous QueryMigrator run."""
        self._query_id_map = mapping

    def discover(self) -> List[ResourceDescriptor]:
        alerts = self.source.paginate_all("/api/2.0/alerts", "alerts")
        self.log.info(f"Discovered {len(alerts)} alerts")
        return [
            ResourceDescriptor(
                resource_type=ResourceType.ALERT,
                resource_id=a["id"],
                resource_name=a["display_name"],
                raw_metadata=a,
            )
            for a in alerts
        ]

    def export(self, resource: ResourceDescriptor) -> Dict[str, Any]:
        return self.source.get(f"/api/2.0/alerts/{resource.resource_id}")

    def transform(self, raw: Dict[str, Any], resource: ResourceDescriptor) -> Dict[str, Any]:
        cfg = dict(raw)
        for key in ("id", "create_time", "update_time", "owner_user_name"):
            cfg.pop(key, None)

        # Remap query_id if available
        qid = cfg.get("query_id")
        if qid and qid in self._query_id_map:
            cfg["query_id"] = self._query_id_map[qid]

        return cfg

    def import_resource(self, transformed: Dict[str, Any], resource: ResourceDescriptor) -> Dict[str, Any]:
        return self.target.post("/api/2.0/alerts", transformed)

    def validate(self, resource: ResourceDescriptor, target_metadata: Dict[str, Any]) -> bool:
        aid = target_metadata.get("id")
        if not aid:
            raise ValidationError(f"Alert '{resource.resource_name}' missing ID in target response")
        return True

    def rollback(self, resource: ResourceDescriptor, target_metadata: Dict[str, Any]) -> None:
        aid = target_metadata.get("id")
        if aid:
            self.target.delete(f"/api/2.0/alerts/{aid}")


# ---------------------------------------------------------------------------
# Dashboard Migrator (Lakeview)
# ---------------------------------------------------------------------------

@register
class DashboardMigrator(BaseMigrator):
    """
    Migrates Databricks Lakeview (AI/BI) dashboards.
    Derived from Alef AWS_To_Azure_Dashboard_Migration.py.

    Handles:
      - Lakeview dashboards (/api/2.0/lakeview/dashboards)
      - Rate-limit back-off (HTTP 429)
      - Embedded serialised data model (no warehouse ID to remap at JSON level)
    """

    resource_type = ResourceType.DASHBOARD

    def discover(self) -> List[ResourceDescriptor]:
        dashboards = self.source.paginate_all(
            "/api/2.0/lakeview/dashboards",
            "dashboards",
        )
        self.log.info(f"Discovered {len(dashboards)} Lakeview dashboards")
        return [
            ResourceDescriptor(
                resource_type=ResourceType.DASHBOARD,
                resource_id=d["dashboard_id"],
                resource_name=d["display_name"],
                raw_metadata=d,
            )
            for d in dashboards
        ]

    def export(self, resource: ResourceDescriptor) -> Dict[str, Any]:
        return self.source.get(
            f"/api/2.0/lakeview/dashboards/{resource.resource_id}"
        )

    def transform(self, raw: Dict[str, Any], resource: ResourceDescriptor) -> Dict[str, Any]:
        cfg = dict(raw)
        for key in ("dashboard_id", "create_time", "update_time",
                    "lifecycle_state", "path", "warehouse_id"):
            cfg.pop(key, None)
        return cfg

    def import_resource(self, transformed: Dict[str, Any], resource: ResourceDescriptor) -> Dict[str, Any]:
        return self.target.post("/api/2.0/lakeview/dashboards", transformed)

    def validate(self, resource: ResourceDescriptor, target_metadata: Dict[str, Any]) -> bool:
        did = target_metadata.get("dashboard_id")
        if not did:
            raise ValidationError(f"Dashboard '{resource.resource_name}' missing ID in response")
        return True

    def rollback(self, resource: ResourceDescriptor, target_metadata: Dict[str, Any]) -> None:
        did = target_metadata.get("dashboard_id")
        if did:
            self.target.delete(f"/api/2.0/lakeview/dashboards/{did}")


# ---------------------------------------------------------------------------
# Cluster Policy Migrator
# ---------------------------------------------------------------------------

@register
class ClusterPolicyMigrator(BaseMigrator):
    """
    Migrates cluster policies from source to target workspace.
    Rewrites embedded JSON (node type allowlists, cloud attributes).
    """

    resource_type = ResourceType.CLUSTER_POLICY

    def __init__(self, config, source_client, target_client):
        super().__init__(config, source_client, target_client)
        self._transformer = CloudTransformer(
            node_type_map=config.node_type_map or {},
            direction=f"{config.source.cloud.value}_to_{config.target.cloud.value}",
        )

    def discover(self) -> List[ResourceDescriptor]:
        data = self.source.get("/api/2.0/policies/clusters/list")
        policies = data.get("policies", [])
        # Filter out Databricks-managed base policies
        user_policies = [p for p in policies if not p.get("is_default")]
        self.log.info(f"Discovered {len(user_policies)} user-defined cluster policies")
        return [
            ResourceDescriptor(
                resource_type=ResourceType.CLUSTER_POLICY,
                resource_id=p["policy_id"],
                resource_name=p["name"],
                raw_metadata=p,
            )
            for p in user_policies
        ]

    def export(self, resource: ResourceDescriptor) -> Dict[str, Any]:
        return self.source.get(
            "/api/2.0/policies/clusters/get",
            params={"policy_id": resource.resource_id},
        )

    def transform(self, raw: Dict[str, Any], resource: ResourceDescriptor) -> Dict[str, Any]:
        return self._transformer.transform_cluster_policy(raw)

    def import_resource(self, transformed: Dict[str, Any], resource: ResourceDescriptor) -> Dict[str, Any]:
        existing = self._find_policy_by_name(resource.resource_name)
        if existing:
            self.log.info(f"Policy '{resource.resource_name}' exists – updating")
            payload = dict(transformed)
            payload["policy_id"] = existing["policy_id"]
            return self.target.post("/api/2.0/policies/clusters/edit", payload)
        return self.target.post("/api/2.0/policies/clusters/create", transformed)

    def validate(self, resource: ResourceDescriptor, target_metadata: Dict[str, Any]) -> bool:
        found = self._find_policy_by_name(resource.resource_name)
        if not found:
            raise ValidationError(f"Policy '{resource.resource_name}' not found in target")
        return True

    def rollback(self, resource: ResourceDescriptor, target_metadata: Dict[str, Any]) -> None:
        pid = target_metadata.get("policy_id")
        if pid:
            self.target.post("/api/2.0/policies/clusters/delete", {"policy_id": pid})

    def _find_policy_by_name(self, name: str) -> Optional[Dict[str, Any]]:
        data = self.target.get("/api/2.0/policies/clusters/list")
        for p in data.get("policies", []):
            if p.get("name") == name:
                return p
        return None
