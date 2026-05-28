"""
src/services/migrators/warehouse_migrator.py
=============================================
Migrates Databricks SQL Warehouses (compute endpoints) from source → target.

Derived from Alef AWS_to_Azure_SQL_Warehouses_Migration notebook.

Behaviour:
  - Lists all SQL warehouses on source
  - Strips source-specific IDs and runtime fields
  - Remaps warehouse size and cluster count if needed
  - Creates in target; skips if same name exists
  - Builds a warehouse ID map for use by QueryMigrator / AlertMigrator
"""

from __future__ import annotations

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


@register
class SQLWarehouseMigrator(BaseMigrator):
    """Migrates SQL Warehouses and exposes a source→target ID map."""

    resource_type = ResourceType.SQL_WAREHOUSE

    # After migration, callers can read this to remap query/alert warehouse IDs
    warehouse_id_map: Dict[str, str] = {}

    def discover(self) -> List[ResourceDescriptor]:
        data = self.source.get("/api/2.0/sql/warehouses")
        warehouses = data.get("warehouses", [])
        self.log.info(f"Discovered {len(warehouses)} SQL warehouses")
        return [
            ResourceDescriptor(
                resource_type=ResourceType.SQL_WAREHOUSE,
                resource_id=w["id"],
                resource_name=w["name"],
                raw_metadata=w,
            )
            for w in warehouses
        ]

    def export(self, resource: ResourceDescriptor) -> Dict[str, Any]:
        return self.source.get(f"/api/2.0/sql/warehouses/{resource.resource_id}")

    def transform(self, raw: Dict[str, Any], resource: ResourceDescriptor) -> Dict[str, Any]:
        cfg = dict(raw)
        # Strip runtime/source-side fields
        for key in ("id", "state", "health", "num_active_sessions",
                    "creator_name", "jdbc_url", "odbc_params"):
            cfg.pop(key, None)
        return cfg

    def import_resource(self, transformed: Dict[str, Any], resource: ResourceDescriptor) -> Dict[str, Any]:
        existing = self._find_warehouse_by_name(resource.resource_name)
        if existing:
            self.log.info(f"Warehouse '{resource.resource_name}' exists – skipping")
            tgt_id = existing["id"]
        else:
            result = self.target.post("/api/2.0/sql/warehouses", transformed)
            tgt_id = result["id"]

        self.warehouse_id_map[resource.resource_id] = tgt_id
        return {"id": tgt_id, "name": resource.resource_name}

    def validate(self, resource: ResourceDescriptor, target_metadata: Dict[str, Any]) -> bool:
        found = self._find_warehouse_by_name(resource.resource_name)
        if not found:
            raise ValidationError(f"Warehouse '{resource.resource_name}' not found in target")
        return True

    def rollback(self, resource: ResourceDescriptor, target_metadata: Dict[str, Any]) -> None:
        wid = target_metadata.get("id")
        if wid:
            self.target.delete(f"/api/2.0/sql/warehouses/{wid}")

    def _find_warehouse_by_name(self, name: str) -> Optional[Dict[str, Any]]:
        data = self.target.get("/api/2.0/sql/warehouses")
        for w in data.get("warehouses", []):
            if w.get("name") == name:
                return w
        return None
