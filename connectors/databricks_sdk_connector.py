"""
connectors/databricks_sdk_connector.py
========================================
Optional Databricks SDK connector — wraps the official ``databricks-sdk``
Python client for operations that benefit from its higher-level abstractions
(e.g. Jobs API v2.1, Workspace files, Unity Catalog).

This is an ALTERNATIVE to DatabricksClient (which uses raw REST).
Use it where the SDK provides clearer ergonomics; fall back to
DatabricksClient for APIs not yet covered by the SDK.

Usage::

    connector = DatabricksSDKConnector.from_config(workspace_config)
    jobs      = connector.list_jobs()
    connector.upload_notebook("/path/to/nb", content_bytes)
"""

from __future__ import annotations

from typing import Any, Dict, Iterator, List, Optional

from src.models.migration import WorkspaceConfig
from src.utils.logging import get_logger

log = get_logger(__name__)


class DatabricksSDKConnector:
    """
    Thin wrapper around the Databricks SDK WorkspaceClient.

    Falls back gracefully if ``databricks-sdk`` is not installed,
    logging a warning so the rest of the framework continues using
    the raw DatabricksClient.
    """

    def __init__(self, host: str, token: str) -> None:
        self._host = host
        self._token = token
        self._client = self._init_client()

    def _init_client(self):
        try:
            from databricks.sdk import WorkspaceClient
            from databricks.sdk.config import Config

            cfg = Config(host=self._host, token=self._token)
            client = WorkspaceClient(config=cfg)
            log.debug(f"Databricks SDK WorkspaceClient initialised for {self._host}")
            return client
        except ImportError:
            log.warning(
                "databricks-sdk not installed. "
                "Install with: pip install databricks-sdk  "
                "Falling back to REST-only client."
            )
            return None

    @classmethod
    def from_config(cls, workspace_config: WorkspaceConfig) -> "DatabricksSDKConnector":
        """Create a connector from a WorkspaceConfig model."""
        return cls(
            host=workspace_config.credentials.host,
            token=workspace_config.credentials.token,
        )

    # ── Jobs (SDK) ────────────────────────────────────────────────────────────

    def list_jobs(self) -> List[Dict[str, Any]]:
        """List all jobs using the SDK."""
        if not self._client:
            return []
        return [
            j.as_dict()
            for j in self._client.jobs.list(expand_tasks=False)
        ]

    def get_job(self, job_id: int) -> Optional[Dict[str, Any]]:
        if not self._client:
            return None
        return self._client.jobs.get(job_id=job_id).as_dict()

    def create_job(self, settings: Dict[str, Any]) -> Dict[str, Any]:
        if not self._client:
            raise RuntimeError("SDK not available")
        from databricks.sdk.service.jobs import JobSettings
        result = self._client.jobs.create(**settings)
        return {"job_id": result.job_id}

    # ── Workspace files (SDK) ─────────────────────────────────────────────────

    def export_notebook(self, path: str) -> bytes:
        """Export notebook content as bytes."""
        if not self._client:
            raise RuntimeError("SDK not available")
        return self._client.workspace.export(path=path).content or b""

    def upload_notebook(self, path: str, content: bytes, overwrite: bool = True) -> None:
        """Upload a notebook to the workspace."""
        if not self._client:
            raise RuntimeError("SDK not available")
        import base64
        from databricks.sdk.service.workspace import ImportFormat, Language
        self._client.workspace.import_(
            path=path,
            content=base64.b64encode(content).decode(),
            format=ImportFormat.SOURCE,
            overwrite=overwrite,
        )

    def list_workspace(self, path: str = "/") -> List[Dict[str, Any]]:
        """List workspace objects at path."""
        if not self._client:
            return []
        try:
            return [obj.as_dict() for obj in self._client.workspace.list(path=path)]
        except Exception:
            return []

    # ── Clusters (SDK) ────────────────────────────────────────────────────────

    def list_clusters(self) -> List[Dict[str, Any]]:
        if not self._client:
            return []
        return [c.as_dict() for c in self._client.clusters.list()]

    def create_cluster(self, config: Dict[str, Any]) -> Dict[str, Any]:
        if not self._client:
            raise RuntimeError("SDK not available")
        from databricks.sdk.service.compute import CreateCluster
        result = self._client.clusters.create(**config)
        return {"cluster_id": result.cluster_id}

    # ── Unity Catalog (SDK) ───────────────────────────────────────────────────

    def list_catalogs(self) -> List[Dict[str, Any]]:
        if not self._client:
            return []
        return [c.as_dict() for c in self._client.catalogs.list()]

    def list_schemas(self, catalog_name: str) -> List[Dict[str, Any]]:
        if not self._client:
            return []
        return [
            s.as_dict()
            for s in self._client.schemas.list(catalog_name=catalog_name)
        ]

    def list_tables(self, catalog_name: str, schema_name: str) -> List[Dict[str, Any]]:
        if not self._client:
            return []
        return [
            t.as_dict()
            for t in self._client.tables.list(
                catalog_name=catalog_name, schema_name=schema_name
            )
        ]

    # ── SQL Warehouses (SDK) ──────────────────────────────────────────────────

    def list_warehouses(self) -> List[Dict[str, Any]]:
        if not self._client:
            return []
        return [w.as_dict() for w in self._client.warehouses.list()]

    # ── SQL Queries (SDK) ─────────────────────────────────────────────────────

    def list_queries(self) -> List[Dict[str, Any]]:
        """List SQL queries (uses SDK if available)."""
        if not self._client:
            return []
        try:
            return [q.as_dict() for q in self._client.queries.list()]
        except Exception as exc:
            log.warning(f"SDK query list failed: {exc}")
            return []

    # ── Health check ─────────────────────────────────────────────────────────

    def ping(self) -> bool:
        """Return True if the workspace is reachable via the SDK."""
        if not self._client:
            return False
        try:
            self._client.clusters.list()
            return True
        except Exception:
            return False
