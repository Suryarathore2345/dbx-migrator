"""
src/services/migrators/notebook_migrator.py
============================================
Migrates Databricks workspace notebooks from source to target.

Derived from Alef AWS_to_Azure_Notebook_Migration notebook.

Behaviour:
  - Recursively lists all notebooks from source workspace root (or subtree)
  - Exports each notebook as SOURCE format (DBC/JUPYTER/HTML/R/SCALA/SQL/PYTHON)
  - Re-imports to the same path in target workspace
  - Skips system paths (/databricks-results, /Repos)
  - Supports path prefix filtering (include_resources / exclude_resources)
  - Validates by comparing paths in both workspaces
"""

from __future__ import annotations

import base64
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

SKIP_PATHS = {"/databricks-results", "/Repos", "/.ide"}


@register
class NotebookMigrator(BaseMigrator):
    """Recursively migrates all notebooks from source to target workspace."""

    resource_type = ResourceType.NOTEBOOK

    def __init__(
        self,
        config: MigrationConfig,
        source_client: DatabricksClient,
        target_client: DatabricksClient,
        root_path: str = "/",
    ) -> None:
        super().__init__(config, source_client, target_client)
        self.root_path = root_path

    # ── Discovery ─────────────────────────────────────────────────────────────

    def discover(self) -> List[ResourceDescriptor]:
        """Recursively list all notebooks from source workspace."""
        all_notebooks: List[Dict] = []
        self._list_recursive(self.root_path, all_notebooks)
        self.log.info(f"Discovered {len(all_notebooks)} notebooks")

        include = set(self.config.include_resources or [])
        exclude = set(self.config.exclude_resources or [])

        resources = []
        for nb in all_notebooks:
            path = nb["path"]
            if include and not any(path.startswith(p) for p in include):
                continue
            if any(path.startswith(p) for p in exclude):
                continue
            resources.append(
                ResourceDescriptor(
                    resource_type=ResourceType.NOTEBOOK,
                    resource_id=str(nb["object_id"]),
                    resource_name=path,
                    full_name=path,
                    raw_metadata=nb,
                )
            )
        return resources

    def _list_recursive(self, path: str, collector: List[Dict]) -> None:
        """Walk workspace tree recursively, skipping system directories."""
        if any(path.startswith(sp) for sp in SKIP_PATHS):
            return

        data = self.source.get("/api/2.0/workspace/list", params={"path": path})
        for obj in data.get("objects", []):
            obj_type = obj.get("object_type", "")
            obj_path = obj["path"]
            if obj_type == "NOTEBOOK":
                collector.append(obj)
            elif obj_type == "DIRECTORY":
                self._list_recursive(obj_path, collector)
            # Skip LIBRARY and other object types

    # ── Export ────────────────────────────────────────────────────────────────

    def export(self, resource: ResourceDescriptor) -> Dict[str, Any]:
        """Export notebook content as base64-encoded SOURCE format."""
        data = self.source.get(
            "/api/2.0/workspace/export",
            params={"path": resource.resource_name, "format": "SOURCE", "direct_download": "false"},
        )
        return data  # Contains 'content' (base64) and 'file_type'

    # ── Transform ─────────────────────────────────────────────────────────────

    def transform(self, raw_metadata: Dict[str, Any], resource: ResourceDescriptor) -> Dict[str, Any]:
        """
        Notebooks are cloud-agnostic Python/SQL/Scala files.
        No structural transformation needed.
        If you need to rewrite specific strings (host URLs, S3 paths),
        decode the content, replace, and re-encode here.
        """
        return raw_metadata

    # ── Import ────────────────────────────────────────────────────────────────

    def import_resource(
        self,
        transformed: Dict[str, Any],
        resource: ResourceDescriptor,
    ) -> Dict[str, Any]:
        """Import notebook to the same path in target workspace."""
        path = resource.resource_name
        language = resource.raw_metadata.get("language", "PYTHON")
        content = transformed.get("content", "")

        # Ensure parent directory exists
        parent = "/".join(path.split("/")[:-1]) or "/"
        self._mkdirs(parent)

        payload = {
            "path": path,
            "format": "SOURCE",
            "language": language,
            "content": content,
            "overwrite": True,
        }
        self.target.post("/api/2.0/workspace/import", payload)
        self.log.debug(f"  Imported notebook: {path}")
        return {"path": path}

    def _mkdirs(self, path: str) -> None:
        """Create directory and parents in target workspace."""
        try:
            self.target.post("/api/2.0/workspace/mkdirs", {"path": path})
        except Exception:
            pass  # Directory may already exist

    # ── Validate ──────────────────────────────────────────────────────────────

    def validate(self, resource: ResourceDescriptor, target_metadata: Dict[str, Any]) -> bool:
        """Check the notebook path exists in target workspace."""
        try:
            self.target.get(
                "/api/2.0/workspace/get-status",
                params={"path": resource.resource_name},
            )
            return True
        except Exception as exc:
            raise ValidationError(
                f"Notebook not found in target: {resource.resource_name}: {exc}"
            ) from exc

    # ── Rollback ──────────────────────────────────────────────────────────────

    def rollback(self, resource: ResourceDescriptor, target_metadata: Dict[str, Any]) -> None:
        """Delete notebook from target workspace."""
        try:
            self.target.post(
                "/api/2.0/workspace/delete",
                {"path": resource.resource_name, "recursive": False},
            )
        except Exception as exc:
            self.log.warning(f"Rollback (notebook delete) failed for {resource.resource_name}: {exc}")
