"""
src/services/migrators/cluster_migrator.py
===========================================
Migrates Databricks clusters AND instance pools from source to target.

Derived from the production Alef AWS_To_Azure_Cluster_Migration notebook.

Covers:
  - Instance pool discovery and migration (must happen BEFORE clusters)
  - All-purpose cluster discovery and migration
  - Node type remapping (AWS EC2 ↔ Azure VM SKU)
  - Cloud-attribute rewriting
  - Forbidden custom-tag removal
  - Idempotent upsert (update if exists, create if not)
  - Post-migration name-based validation

Usage::

    migrator = ClusterMigrator(config, source_client, target_client)
    results  = migrator.migrate_all()
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from src.api_clients.databricks_client import DatabricksClient
from src.core.base_migrator import BaseMigrator
from src.core.registry import register
from src.models.migration import (
    MigrationConfig,
    MigrationPhase,
    MigrationResult,
    MigrationStatus,
    ResourceDescriptor,
    ResourceType,
)
from src.transformers.cloud_transformer import CloudTransformer


@register
class ClusterMigrator(BaseMigrator):
    """
    Migrates instance pools and all-purpose clusters from source → target.

    Dependency order: pools must be created before clusters that reference them.
    """

    resource_type = ResourceType.CLUSTER

    def __init__(
        self,
        config: MigrationConfig,
        source_client: DatabricksClient,
        target_client: DatabricksClient,
    ) -> None:
        super().__init__(config, source_client, target_client)
        self._transformer = CloudTransformer(
            node_type_map=config.node_type_map or {},
            schema_map=config.schema_map or {},
            storage_map=config.storage_map or {},
            direction=f"{config.source.cloud.value}_to_{config.target.cloud.value}",
        )
        # Pool ID mapping: source_pool_id → target_pool_id
        self._pool_id_map: Dict[str, str] = {}

    # ── Discovery ─────────────────────────────────────────────────────────────

    def discover(self) -> List[ResourceDescriptor]:
        """Return all-purpose clusters from source workspace."""
        data = self.source.get("/api/2.0/clusters/list")
        clusters = data.get("clusters", [])
        self.log.info(f"Discovered {len(clusters)} clusters on source")

        resources = []
        for c in clusters:
            resources.append(
                ResourceDescriptor(
                    resource_type=ResourceType.CLUSTER,
                    resource_id=c["cluster_id"],
                    resource_name=c["cluster_name"],
                    raw_metadata=c,
                )
            )
        return resources

    def discover_pools(self) -> List[ResourceDescriptor]:
        """Return all instance pools from source workspace."""
        data = self.source.get("/api/2.0/instance-pools/list")
        pools = data.get("instance_pools", [])
        self.log.info(f"Discovered {len(pools)} instance pools on source")

        return [
            ResourceDescriptor(
                resource_type=ResourceType.INSTANCE_POOL,
                resource_id=p["instance_pool_id"],
                resource_name=p["instance_pool_name"],
                raw_metadata=p,
            )
            for p in pools
        ]

    # ── Export ────────────────────────────────────────────────────────────────

    def export(self, resource: ResourceDescriptor) -> Dict[str, Any]:
        """Fetch full cluster config; for pools use raw_metadata (already full)."""
        if resource.resource_type == ResourceType.INSTANCE_POOL:
            return resource.raw_metadata
        return self.source.get(
            "/api/2.0/clusters/get",
            params={"cluster_id": resource.resource_id},
        )

    def export_pool(self, pool: ResourceDescriptor) -> Dict[str, Any]:
        """Fetch full pool config from source."""
        return self.source.get(
            "/api/2.0/instance-pools/get",
            params={"instance_pool_id": pool.resource_id},
        )

    # ── Transform ─────────────────────────────────────────────────────────────

    def transform(
        self,
        raw_metadata: Dict[str, Any],
        resource: ResourceDescriptor,
    ) -> Dict[str, Any]:
        """Apply cloud-specific transformations."""
        if resource.resource_type == ResourceType.INSTANCE_POOL:
            return self._transformer.transform_instance_pool(raw_metadata)

        transformed = self._transformer.transform_cluster(raw_metadata)

        # Remap instance_pool_id if the cluster is pinned to a pool
        src_pool_id = transformed.pop("instance_pool_id", None)
        if src_pool_id and src_pool_id in self._pool_id_map:
            transformed["instance_pool_id"] = self._pool_id_map[src_pool_id]
        elif src_pool_id:
            self.log.warning(
                f"Cluster '{resource.resource_name}' references pool {src_pool_id} "
                "which has not been migrated yet. Pool reference dropped."
            )

        return transformed

    # ── Import ────────────────────────────────────────────────────────────────

    def import_resource(
        self,
        transformed: Dict[str, Any],
        resource: ResourceDescriptor,
    ) -> Dict[str, Any]:
        """Create or update cluster/pool in target workspace."""
        if resource.resource_type == ResourceType.INSTANCE_POOL:
            return self._import_pool(transformed, resource)
        return self._import_cluster(transformed, resource)

    def _import_pool(self, cfg: Dict[str, Any], resource: ResourceDescriptor) -> Dict[str, Any]:
        """Create pool if it doesn't exist; update if it does."""
        existing = self._find_pool_by_name(resource.resource_name)
        if existing:
            self.log.info(f"Pool '{resource.resource_name}' exists – updating")
            payload = dict(cfg)
            payload["instance_pool_id"] = existing["instance_pool_id"]
            self.target.post("/api/2.0/instance-pools/edit", payload)
            tgt_pool_id = existing["instance_pool_id"]
        else:
            result = self.target.post("/api/2.0/instance-pools/create", cfg)
            tgt_pool_id = result["instance_pool_id"]

        self._pool_id_map[resource.resource_id] = tgt_pool_id
        self.log.debug(f"Pool map: {resource.resource_id} → {tgt_pool_id}")
        return {"instance_pool_id": tgt_pool_id, "name": resource.resource_name}

    def _import_cluster(self, cfg: Dict[str, Any], resource: ResourceDescriptor) -> Dict[str, Any]:
        """Create cluster; skip if same name already exists."""
        existing = self._find_cluster_by_name(resource.resource_name)
        if existing:
            self.log.info(f"Cluster '{resource.resource_name}' already exists – skipping create")
            return existing
        return self.target.post("/api/2.0/clusters/create", cfg)

    # ── Validate ──────────────────────────────────────────────────────────────

    def validate(
        self,
        resource: ResourceDescriptor,
        target_metadata: Dict[str, Any],
    ) -> bool:
        """Confirm the cluster/pool exists in target by name lookup."""
        if resource.resource_type == ResourceType.INSTANCE_POOL:
            found = self._find_pool_by_name(resource.resource_name)
        else:
            found = self._find_cluster_by_name(resource.resource_name)

        if not found:
            from src.exceptions import ValidationError
            raise ValidationError(
                f"'{resource.resource_name}' not found in target after migration."
            )
        return True

    # ── Rollback ──────────────────────────────────────────────────────────────

    def rollback(
        self,
        resource: ResourceDescriptor,
        target_metadata: Dict[str, Any],
    ) -> None:
        """Delete the cluster/pool created in target."""
        if resource.resource_type == ResourceType.INSTANCE_POOL:
            pool_id = target_metadata.get("instance_pool_id")
            if pool_id:
                self.target.post(
                    "/api/2.0/instance-pools/delete",
                    {"instance_pool_id": pool_id},
                )
        else:
            cluster_id = target_metadata.get("cluster_id")
            if cluster_id:
                self.target.post(
                    "/api/2.0/clusters/permanent-delete",
                    {"cluster_id": cluster_id},
                )

    # ── Orchestration override ────────────────────────────────────────────────

    def migrate_all(
        self,
        resources: Optional[List[ResourceDescriptor]] = None,
    ) -> List[MigrationResult]:
        """
        Override to ensure pools are migrated BEFORE clusters.
        """
        # Step 1: Migrate pools
        pools = self.discover_pools()
        self.log.info(f"Migrating {len(pools)} instance pools first …")
        pool_results: List[MigrationResult] = []
        for pool in pools:
            pool.resource_type = ResourceType.INSTANCE_POOL
            result = self.migrate(pool)
            pool_results.append(result)

        # Step 2: Migrate clusters (with pool IDs now available)
        clusters = resources or self.discover()
        self.log.info(f"Migrating {len(clusters)} clusters …")
        cluster_results = super().migrate_all(clusters)

        return pool_results + cluster_results

    # ── Lookup helpers ────────────────────────────────────────────────────────

    def _find_cluster_by_name(self, name: str) -> Optional[Dict[str, Any]]:
        data = self.target.get("/api/2.0/clusters/list")
        for c in data.get("clusters", []):
            if c.get("cluster_name") == name:
                return c
        return None

    def _find_pool_by_name(self, name: str) -> Optional[Dict[str, Any]]:
        data = self.target.get("/api/2.0/instance-pools/list")
        for p in data.get("instance_pools", []):
            if p.get("instance_pool_name") == name:
                return p
        return None
