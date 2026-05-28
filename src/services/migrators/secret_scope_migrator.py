"""
src/services/migrators/secret_scope_migrator.py
================================================
Migrates Databricks Secret Scopes from source → target workspace.

Important limitations:
  - Secret VALUES cannot be read via the API (by design — Databricks hides them).
  - This migrator creates the scope structures and, if the secrets are stored
    in an external backend (Azure Key Vault / AWS Secrets Manager), recreates
    the ACL and backend linkage.
  - For PAT-backed scopes: structure + ACLs are migrated; a human must
    re-populate the secret values after migration.
  - A "TODO" manifest of missing secrets is written to the report directory.

Strategy:
  AZURE_KEYVAULT backend → recreate with same Key Vault URL + resource ID
  DATABRICKS backend    → create empty scope; emit "secrets_to_repopulate.txt"
"""

from __future__ import annotations

import json
from pathlib import Path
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
class SecretScopeMigrator(BaseMigrator):
    """
    Migrates secret scope structures and ACLs.
    Secret values require manual re-population (security limitation).
    """

    resource_type = ResourceType.SECRET_SCOPE

    def __init__(
        self,
        config: MigrationConfig,
        source_client: DatabricksClient,
        target_client: DatabricksClient,
    ) -> None:
        super().__init__(config, source_client, target_client)
        self._secrets_to_repopulate: Dict[str, List[str]] = {}

    # ── Discovery ─────────────────────────────────────────────────────────────

    def discover(self) -> List[ResourceDescriptor]:
        data = self.source.get("/api/2.0/secrets/scopes/list")
        scopes = data.get("scopes", [])
        self.log.info(f"Discovered {len(scopes)} secret scopes")
        return [
            ResourceDescriptor(
                resource_type=ResourceType.SECRET_SCOPE,
                resource_id=s["name"],
                resource_name=s["name"],
                raw_metadata=s,
            )
            for s in scopes
        ]

    # ── Export ────────────────────────────────────────────────────────────────

    def export(self, resource: ResourceDescriptor) -> Dict[str, Any]:
        """Export scope metadata + ACLs + secret key names (not values)."""
        scope_name = resource.resource_name

        # List secret keys (names only — values are unreadable by API design)
        keys_data = self.source.get(
            "/api/2.0/secrets/list",
            params={"scope": scope_name},
        )
        secret_keys = [s["key"] for s in keys_data.get("secrets", [])]

        # List scope ACLs
        acls_data = self.source.get(
            "/api/2.0/secrets/acls/list",
            params={"scope": scope_name},
        )
        acls = acls_data.get("items", [])

        return {
            **resource.raw_metadata,
            "secret_keys": secret_keys,
            "acls": acls,
        }

    # ── Transform ─────────────────────────────────────────────────────────────

    def transform(self, raw: Dict[str, Any], resource: ResourceDescriptor) -> Dict[str, Any]:
        """No transformation needed — scope names and ACLs are cloud-agnostic."""
        return raw

    # ── Import ────────────────────────────────────────────────────────────────

    def import_resource(
        self,
        transformed: Dict[str, Any],
        resource: ResourceDescriptor,
    ) -> Dict[str, Any]:
        scope_name = resource.resource_name
        backend_type = transformed.get("backend_type", "DATABRICKS")
        kv_meta = transformed.get("keyvault_metadata", {})

        # 1. Create scope
        try:
            if backend_type == "AZURE_KEYVAULT" and kv_meta:
                self.target.post("/api/2.0/secrets/scopes/create", {
                    "scope": scope_name,
                    "scope_backend_type": "AZURE_KEYVAULT",
                    "backend_azure_keyvault": {
                        "resource_id": kv_meta.get("resource_id", ""),
                        "dns_name": kv_meta.get("dns_name", ""),
                    },
                    "initial_manage_principal": "users",
                })
                self.log.info(f"Created AKV-backed scope: {scope_name}")
            else:
                self.target.post("/api/2.0/secrets/scopes/create", {
                    "scope": scope_name,
                    "initial_manage_principal": "users",
                })
                self.log.info(f"Created Databricks-backed scope: {scope_name}")

                # Record keys that need manual re-population
                keys = transformed.get("secret_keys", [])
                if keys:
                    self._secrets_to_repopulate[scope_name] = keys
                    self.log.warning(
                        f"Scope '{scope_name}' has {len(keys)} secrets that need "
                        f"manual re-population: {keys}"
                    )
        except Exception as exc:
            if "already exists" in str(exc).lower():
                self.log.info(f"Scope '{scope_name}' already exists — skipping create")
            else:
                raise

        # 2. Restore ACLs
        for acl in transformed.get("acls", []):
            try:
                self.target.post("/api/2.0/secrets/acls/put", {
                    "scope": scope_name,
                    "principal": acl["principal"],
                    "permission": acl["permission"],
                })
            except Exception as exc:
                self.log.warning(f"ACL put failed for {scope_name}/{acl.get('principal')}: {exc}")

        return {"scope": scope_name, "backend_type": backend_type}

    # ── Validate ──────────────────────────────────────────────────────────────

    def validate(self, resource: ResourceDescriptor, target_metadata: Dict[str, Any]) -> bool:
        data = self.target.get("/api/2.0/secrets/scopes/list")
        names = {s["name"] for s in data.get("scopes", [])}
        if resource.resource_name not in names:
            raise ValidationError(f"Secret scope '{resource.resource_name}' not in target")
        return True

    # ── Rollback ──────────────────────────────────────────────────────────────

    def rollback(self, resource: ResourceDescriptor, target_metadata: Dict[str, Any]) -> None:
        try:
            self.target.post(
                "/api/2.0/secrets/scopes/delete",
                {"scope": resource.resource_name},
            )
        except Exception as exc:
            self.log.warning(f"Secret scope rollback failed: {exc}")

    # ── Post-run helper ────────────────────────────────────────────────────────

    def write_repopulate_manifest(self, output_dir: str = "logs/reports") -> Optional[Path]:
        """
        Write a human-readable manifest of secret keys that need manual
        re-population after migration.

        Returns path to the manifest file, or None if nothing to repopulate.
        """
        if not self._secrets_to_repopulate:
            self.log.info("No secrets require manual re-population.")
            return None

        Path(output_dir).mkdir(parents=True, exist_ok=True)
        manifest_path = Path(output_dir) / "secrets_to_repopulate.json"

        with manifest_path.open("w") as f:
            json.dump(
                {
                    "message": (
                        "The following secret keys were discovered on the source workspace. "
                        "Their VALUES could not be read via the Databricks API (by design). "
                        "Please manually re-populate them in the target workspace."
                    ),
                    "scopes": self._secrets_to_repopulate,
                },
                f,
                indent=2,
            )

        self.log.warning(
            f"Secrets repopulation manifest written to: {manifest_path}\n"
            f"  {sum(len(v) for v in self._secrets_to_repopulate.values())} secrets across "
            f"{len(self._secrets_to_repopulate)} scopes need manual attention."
        )
        return manifest_path
