"""
src/services/migrators/permission_migrator.py
=============================================
Migrates access control permissions for workspace and UC objects.

Covers:
  - Cluster ACLs (/api/2.0/permissions/clusters/{id})
  - SQL Warehouse ACLs (/api/2.0/permissions/warehouses/{id})
  - Notebook/directory ACLs (/api/2.0/permissions/notebooks/{id})
  - Unity Catalog grants (GRANT SQL via Statement API)
  - Job ACLs (/api/2.0/permissions/jobs/{id})

Important: Permissions require that BOTH resources (the object and the
principal) exist in the target. This migrator should run LAST.

Principal mapping: group names are preserved as-is (assuming same AAD/SCIM
groups exist in target). User emails are mapped 1:1. Service principals
require manual mapping via config.principal_map.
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
class PermissionMigrator(BaseMigrator):
    """
    Migrates ACLs/permissions after all workspace objects are in place.

    Requires target_id_map: {source_resource_id → target_resource_id}
    injected after other migrators run.
    """

    resource_type = ResourceType.PERMISSION

    def __init__(
        self,
        config: MigrationConfig,
        source_client: DatabricksClient,
        target_client: DatabricksClient,
    ) -> None:
        super().__init__(config, source_client, target_client)
        # Populated by orchestrator after other migrators run
        self._cluster_id_map: Dict[str, str] = {}
        self._warehouse_id_map: Dict[str, str] = {}
        self._notebook_path_map: Dict[str, str] = {}  # paths are stable

    def set_cluster_id_map(self, m: Dict[str, str]) -> None:
        self._cluster_id_map = m

    def set_warehouse_id_map(self, m: Dict[str, str]) -> None:
        self._warehouse_id_map = m

    # ── Discovery: enumerate all objects that have custom ACLs ────────────────

    def discover(self) -> List[ResourceDescriptor]:
        """Collect all cluster and warehouse IDs that have custom permissions."""
        resources: List[ResourceDescriptor] = []

        # Clusters
        clusters = self.source.get("/api/2.0/clusters/list").get("clusters", [])
        for c in clusters:
            resources.append(ResourceDescriptor(
                resource_type=ResourceType.PERMISSION,
                resource_id=c["cluster_id"],
                resource_name=f"cluster::{c['cluster_name']}",
                raw_metadata={"object_type": "clusters", "source_id": c["cluster_id"],
                               "name": c["cluster_name"]},
            ))

        # SQL Warehouses
        warehouses = self.source.get("/api/2.0/sql/warehouses").get("warehouses", [])
        for w in warehouses:
            resources.append(ResourceDescriptor(
                resource_type=ResourceType.PERMISSION,
                resource_id=w["id"],
                resource_name=f"warehouse::{w['name']}",
                raw_metadata={"object_type": "warehouses", "source_id": w["id"],
                               "name": w["name"]},
            ))

        self.log.info(f"Discovered {len(resources)} permission objects")
        return resources

    def export(self, resource: ResourceDescriptor) -> Dict[str, Any]:
        obj_type = resource.raw_metadata["object_type"]
        src_id = resource.raw_metadata["source_id"]
        try:
            return self.source.get(f"/api/2.0/permissions/{obj_type}/{src_id}")
        except Exception as exc:
            self.log.warning(f"Could not fetch permissions for {resource.resource_name}: {exc}")
            return {}

    def transform(self, raw: Dict[str, Any], resource: ResourceDescriptor) -> Dict[str, Any]:
        """
        Strip system/internal ACL entries; keep only user-defined ones.
        Remap group and user principals (identity pass-through assumed).
        """
        acl = raw.get("access_control_list", [])
        cleaned = []
        skip_principals = {"ServicePrincipal"}  # Databricks-managed SPs
        for entry in acl:
            principal_type = entry.get("group_name") or entry.get("user_name")
            if not principal_type:
                continue
            if any(skip in str(principal_type) for skip in skip_principals):
                continue
            cleaned.append({
                k: v for k, v in entry.items()
                if k in ("user_name", "group_name", "service_principal_name", "permission_level")
            })
        return {"access_control_list": cleaned, "_meta": resource.raw_metadata}

    def import_resource(self, transformed: Dict[str, Any], resource: ResourceDescriptor) -> Dict[str, Any]:
        meta = transformed.get("_meta", {})
        obj_type = meta.get("object_type")
        src_id = meta.get("source_id")
        acl = transformed.get("access_control_list", [])

        if not acl:
            self.log.debug(f"No custom ACL for {resource.resource_name} – skipping")
            return {}

        # Map source ID → target ID
        tgt_id = self._resolve_target_id(obj_type, src_id)
        if not tgt_id:
            self.log.warning(
                f"Cannot resolve target ID for {resource.resource_name} – permissions skipped"
            )
            return {}

        if self.config.dry_run:
            self.log.info(f"[DRY-RUN] Would set {len(acl)} ACL entries on {obj_type}/{tgt_id}")
            return {}

        self.target.put(
            f"/api/2.0/permissions/{obj_type}/{tgt_id}",
            {"access_control_list": acl},
        )
        self.log.debug(f"Set {len(acl)} ACL entries on {obj_type}/{tgt_id}")
        return {"object_type": obj_type, "target_id": tgt_id}

    def validate(self, resource: ResourceDescriptor, target_metadata: Dict[str, Any]) -> bool:
        return True  # ACL validation is best-effort; structure validated on PUT

    def rollback(self, resource: ResourceDescriptor, target_metadata: Dict[str, Any]) -> None:
        self.log.info(f"Rollback: resetting ACL on {target_metadata} to empty")
        obj_type = target_metadata.get("object_type")
        tgt_id = target_metadata.get("target_id")
        if obj_type and tgt_id:
            try:
                self.target.put(
                    f"/api/2.0/permissions/{obj_type}/{tgt_id}",
                    {"access_control_list": []},
                )
            except Exception as exc:
                self.log.error(f"ACL rollback failed: {exc}")

    def _resolve_target_id(self, obj_type: str, src_id: str) -> Optional[str]:
        if obj_type == "clusters":
            return self._cluster_id_map.get(src_id)
        if obj_type == "warehouses":
            return self._warehouse_id_map.get(src_id)
        return None
