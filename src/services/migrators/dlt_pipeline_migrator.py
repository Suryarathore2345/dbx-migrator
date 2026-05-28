"""
src/services/migrators/dlt_pipeline_migrator.py
================================================
Migrates Delta Live Tables (DLT) pipelines from source → target workspace.

DLT pipelines reference:
  - Notebook paths (migrated by NotebookMigrator — run first)
  - Cluster configurations (node types, cloud attributes)
  - Storage locations (S3 → ADLS)
  - Unity Catalog targets (catalog.schema)
  - Libraries (pip/whl packages — cloud-agnostic)

Migration order dependency:
  Notebooks → DLT Pipelines

Usage::

    migrator = DLTPipelineMigrator(config, source_client, target_client)
    results = migrator.migrate_all()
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


# We reuse the JOB resource_type slot as a placeholder until a DLT type is added.
# In production, extend ResourceType enum with DLT_PIPELINE.
_DLT_RESOURCE_LABEL = "dlt_pipeline"


class DLTPipelineMigrator(BaseMigrator):
    """
    Migrates DLT pipelines.
    Not auto-registered via @register because DLT_PIPELINE is not yet in
    the ResourceType enum. Register manually if needed:

        from src.core.registry import _REGISTRY
        from src.models.migration import ResourceType
        _REGISTRY[ResourceType.JOB] = DLTPipelineMigrator   # override example
    """

    resource_type = ResourceType.JOB  # placeholder

    def __init__(
        self,
        config: MigrationConfig,
        source_client: DatabricksClient,
        target_client: DatabricksClient,
    ) -> None:
        super().__init__(config, source_client, target_client)
        self._transformer = CloudTransformer(
            node_type_map=config.node_type_map or {},
            storage_map=config.storage_map or {},
            direction=f"{config.source.cloud.value}_to_{config.target.cloud.value}",
        )

    # ── Discovery ─────────────────────────────────────────────────────────────

    def discover(self) -> List[ResourceDescriptor]:
        pipelines = self.source.paginate_all(
            "/api/2.0/pipelines",
            result_key="statuses",
            params={"max_results": 50},
            page_token_key="next_page_token",
        )
        self.log.info(f"Discovered {len(pipelines)} DLT pipelines")
        return [
            ResourceDescriptor(
                resource_type=ResourceType.JOB,
                resource_id=p["pipeline_id"],
                resource_name=p["name"],
                raw_metadata=p,
            )
            for p in pipelines
        ]

    # ── Export ────────────────────────────────────────────────────────────────

    def export(self, resource: ResourceDescriptor) -> Dict[str, Any]:
        return self.source.get(f"/api/2.0/pipelines/{resource.resource_id}")

    # ── Transform ─────────────────────────────────────────────────────────────

    def transform(self, raw: Dict[str, Any], resource: ResourceDescriptor) -> Dict[str, Any]:
        spec = dict(raw.get("spec", {}))

        # Strip source-side IDs
        raw.pop("pipeline_id", None)
        raw.pop("state", None)
        raw.pop("creator_user_name", None)
        raw.pop("run_as_user_name", None)

        # Remap cluster configs inside the pipeline spec
        clusters = spec.get("clusters", [])
        transformed_clusters = []
        for cl in clusters:
            new_cl = dict(cl)
            if "node_type_id" in new_cl:
                new_cl["node_type_id"] = self._transformer.map_node_type(new_cl["node_type_id"])
            if "driver_node_type_id" in new_cl:
                new_cl["driver_node_type_id"] = self._transformer.map_node_type(
                    new_cl["driver_node_type_id"]
                )
            if self._transformer.direction == "aws_to_azure":
                new_cl.pop("aws_attributes", None)
                new_cl.setdefault("azure_attributes", {"availability": "SPOT_WITH_FALLBACK_AZURE"})
            elif self._transformer.direction == "azure_to_aws":
                new_cl.pop("azure_attributes", None)
                new_cl.setdefault("aws_attributes", {"availability": "SPOT_WITH_FALLBACK"})
            transformed_clusters.append(new_cl)
        spec["clusters"] = transformed_clusters

        # Remap storage location
        storage = spec.get("storage", "")
        if storage:
            spec["storage"] = self._transformer.convert_storage_path(storage)

        return {"spec": spec}

    # ── Import ────────────────────────────────────────────────────────────────

    def import_resource(
        self,
        transformed: Dict[str, Any],
        resource: ResourceDescriptor,
    ) -> Dict[str, Any]:
        existing = self._find_pipeline_by_name(resource.resource_name)
        if existing:
            self.log.info(f"Pipeline '{resource.resource_name}' exists — updating")
            payload = dict(transformed["spec"])
            payload["pipeline_id"] = existing["pipeline_id"]
            self.target.put(f"/api/2.0/pipelines/{existing['pipeline_id']}", payload)
            return {"pipeline_id": existing["pipeline_id"]}

        result = self.target.post("/api/2.0/pipelines", transformed["spec"])
        return result

    # ── Validate ──────────────────────────────────────────────────────────────

    def validate(self, resource: ResourceDescriptor, target_metadata: Dict[str, Any]) -> bool:
        found = self._find_pipeline_by_name(resource.resource_name)
        if not found:
            raise ValidationError(f"DLT pipeline '{resource.resource_name}' not in target")
        return True

    # ── Rollback ──────────────────────────────────────────────────────────────

    def rollback(self, resource: ResourceDescriptor, target_metadata: Dict[str, Any]) -> None:
        pid = target_metadata.get("pipeline_id")
        if pid:
            self.target.delete(f"/api/2.0/pipelines/{pid}")

    # ── Helpers ───────────────────────────────────────────────────────────────

    def _find_pipeline_by_name(self, name: str) -> Optional[Dict[str, Any]]:
        pipelines = self.target.paginate_all(
            "/api/2.0/pipelines",
            result_key="statuses",
            params={"max_results": 50},
        )
        for p in pipelines:
            if p.get("name") == name:
                return p
        return None
