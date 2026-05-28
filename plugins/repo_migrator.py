"""
plugins/repo_migrator.py
========================
Example plugin — migrates Databricks Repos (Git-backed notebooks).

Install as a plugin by adding to your config YAML:
    plugins:
      - plugins.repo_migrator

This migrator creates the same Repos in the target workspace,
pointing to the same Git remote URL (remote is cloud-agnostic).
Branches and paths are preserved.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from src.core.base_migrator import BaseMigrator
from src.core.registry import register
from src.exceptions import ValidationError
from src.models.migration import ResourceDescriptor, ResourceType


# Register REPO as a custom resource type (if not in the core enum,
# extend via string-based registration or add to ResourceType).
# For this example we re-use REPO from the enum.

@register
class RepoMigrator(BaseMigrator):
    """
    Migrates Databricks Repos (Git-integrated folders).

    Prerequisites:
      - Same Git provider accessible from target workspace
      - Target workspace has Git credentials configured
    """

    resource_type = ResourceType.REPO

    def discover(self) -> List[ResourceDescriptor]:
        data = self.source.get("/api/2.0/repos")
        repos = data.get("repos", [])
        self.log.info(f"Discovered {len(repos)} Repos")
        return [
            ResourceDescriptor(
                resource_type=ResourceType.REPO,
                resource_id=str(r["id"]),
                resource_name=r["path"],
                raw_metadata=r,
            )
            for r in repos
        ]

    def export(self, resource: ResourceDescriptor) -> Dict[str, Any]:
        return self.source.get(f"/api/2.0/repos/{resource.resource_id}")

    def transform(self, raw: Dict[str, Any], resource: ResourceDescriptor) -> Dict[str, Any]:
        # Repos reference a remote Git URL – completely cloud-agnostic
        return {
            "url":    raw["url"],
            "provider": raw["provider"],
            "path":   raw["path"],
            "branch": raw.get("branch", "main"),
        }

    def import_resource(self, transformed: Dict[str, Any], resource: ResourceDescriptor) -> Dict[str, Any]:
        existing = self._find_repo_by_path(transformed["path"])
        if existing:
            self.log.info(f"Repo '{transformed['path']}' exists – skipping")
            return existing
        return self.target.post("/api/2.0/repos", transformed)

    def validate(self, resource: ResourceDescriptor, target_metadata: Dict[str, Any]) -> bool:
        found = self._find_repo_by_path(resource.resource_name)
        if not found:
            raise ValidationError(f"Repo '{resource.resource_name}' not found in target")
        return True

    def rollback(self, resource: ResourceDescriptor, target_metadata: Dict[str, Any]) -> None:
        rid = target_metadata.get("id")
        if rid:
            self.target.delete(f"/api/2.0/repos/{rid}")

    def _find_repo_by_path(self, path: str) -> Optional[Dict[str, Any]]:
        data = self.target.get("/api/2.0/repos")
        for r in data.get("repos", []):
            if r.get("path") == path:
                return r
        return None
