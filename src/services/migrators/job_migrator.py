"""
src/services/migrators/job_migrator.py
=======================================
Migrates Databricks Jobs (Workflows) from source to target workspace.

Handles:
  - Job cluster specs (node type remapping, cloud attribute rewriting)
  - Existing cluster references (via cluster_id map from ClusterMigrator)
  - Notebook task paths (preserved as-is; notebooks must be migrated first)
  - Spark Python / Python wheel / SQL / DLT tasks
  - Job schedules (Cron expressions – cloud-agnostic, preserved verbatim)
  - Job ACLs via PermissionMigrator (separate pass)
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
from src.transformers.cloud_transformer import CloudTransformer


@register
class JobMigrator(BaseMigrator):
    """
    Migrates Databricks Workflow Jobs.
    Requires ClusterMigrator to have run first so cluster_id_map is populated.
    """

    resource_type = ResourceType.JOB

    def __init__(
        self,
        config: MigrationConfig,
        source_client: DatabricksClient,
        target_client: DatabricksClient,
    ) -> None:
        super().__init__(config, source_client, target_client)
        self._transformer = CloudTransformer(
            node_type_map=config.node_type_map or {},
            direction=f"{config.source.cloud.value}_to_{config.target.cloud.value}",
        )
        self._cluster_id_map: Dict[str, str] = {}

    def set_cluster_id_map(self, mapping: Dict[str, str]) -> None:
        """Inject source→target cluster ID map from ClusterMigrator."""
        self._cluster_id_map = mapping

    # ── Discovery ─────────────────────────────────────────────────────────────

    def discover(self) -> List[ResourceDescriptor]:
        jobs = self.source.paginate_all(
            "/api/2.1/jobs/list",
            result_key="jobs",
            params={"expand_tasks": "false", "limit": 100},
            page_token_key="next_page_token",
        )
        self.log.info(f"Discovered {len(jobs)} jobs")
        return [
            ResourceDescriptor(
                resource_type=ResourceType.JOB,
                resource_id=str(j["job_id"]),
                resource_name=j["settings"]["name"],
                raw_metadata=j,
            )
            for j in jobs
        ]

    # ── Export ────────────────────────────────────────────────────────────────

    def export(self, resource: ResourceDescriptor) -> Dict[str, Any]:
        return self.source.get(
            "/api/2.1/jobs/get",
            params={"job_id": resource.resource_id},
        )

    # ── Transform ─────────────────────────────────────────────────────────────

    def transform(self, raw: Dict[str, Any], resource: ResourceDescriptor) -> Dict[str, Any]:
        settings = dict(raw.get("settings", {}))

        # Remap job clusters (embedded cluster specs within the job)
        job_clusters = settings.get("job_clusters", [])
        transformed_clusters = []
        for jc in job_clusters:
            new_spec = dict(jc)
            if "new_cluster" in jc:
                new_spec["new_cluster"] = self._transformer.transform_cluster(jc["new_cluster"])
            transformed_clusters.append(new_spec)
        settings["job_clusters"] = transformed_clusters

        # Remap existing_cluster_id references in tasks
        tasks = settings.get("tasks", [])
        for task in tasks:
            src_cluster_id = task.get("existing_cluster_id")
            if src_cluster_id and src_cluster_id in self._cluster_id_map:
                task["existing_cluster_id"] = self._cluster_id_map[src_cluster_id]
            elif src_cluster_id:
                self.log.warning(
                    f"Task '{task.get('task_key')}' in job '{resource.resource_name}' "
                    f"references unmapped cluster {src_cluster_id} – kept as-is"
                )
            # Remap inline new_cluster within tasks
            if "new_cluster" in task:
                task["new_cluster"] = self._transformer.transform_cluster(task["new_cluster"])

        settings["tasks"] = tasks
        return {"settings": settings}

    # ── Import ────────────────────────────────────────────────────────────────

    def import_resource(self, transformed: Dict[str, Any], resource: ResourceDescriptor) -> Dict[str, Any]:
        existing = self._find_job_by_name(resource.resource_name)
        if existing:
            self.log.info(f"Job '{resource.resource_name}' exists – resetting settings")
            payload = dict(transformed)
            payload["job_id"] = existing["job_id"]
            self.target.post("/api/2.1/jobs/reset", payload)
            return {"job_id": existing["job_id"]}

        result = self.target.post("/api/2.1/jobs/create", transformed["settings"])
        return result

    # ── Validate ──────────────────────────────────────────────────────────────

    def validate(self, resource: ResourceDescriptor, target_metadata: Dict[str, Any]) -> bool:
        found = self._find_job_by_name(resource.resource_name)
        if not found:
            raise ValidationError(f"Job '{resource.resource_name}' not found in target")
        return True

    # ── Rollback ──────────────────────────────────────────────────────────────

    def rollback(self, resource: ResourceDescriptor, target_metadata: Dict[str, Any]) -> None:
        jid = target_metadata.get("job_id")
        if jid:
            self.target.post("/api/2.1/jobs/delete", {"job_id": jid})

    # ── Helpers ───────────────────────────────────────────────────────────────

    def _find_job_by_name(self, name: str) -> Optional[Dict[str, Any]]:
        jobs = self.target.paginate_all(
            "/api/2.1/jobs/list",
            result_key="jobs",
            params={"limit": 100},
        )
        for j in jobs:
            if j.get("settings", {}).get("name") == name:
                return j
        return None
