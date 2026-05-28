"""
src/adapters/gcp_adapter.py
=============================
GCP Databricks adapter stub.

Provides the transformation layer for AWS/Azure → GCP migrations.
Currently a stub with placeholder mappings — extend as GCP Databricks
support matures.

GCP-specific concepts:
  - GCS paths:          gs://bucket/path
  - Machine types:      n1-standard-4, n2-standard-8, etc.
  - Service Accounts:   sa@project.iam.gserviceaccount.com
  - VPC networks:       projects/{project}/global/networks/{network}
  - GCP credentials:    Service Account JSON key / Workload Identity

Extension pattern:
  1. Add GCP to CloudProvider enum in models/migration.py
  2. Extend CloudTransformer with GCP direction handling
  3. Flesh out this adapter with real GCP machine type mappings
  4. Add GCP-specific fields to WorkspaceCredentials
"""

from __future__ import annotations

from typing import Any, Dict

from src.utils.logging import get_logger

log = get_logger(__name__)

# ---------------------------------------------------------------------------
# GCP Machine Type Mappings
# ---------------------------------------------------------------------------

# AWS EC2 → GCP Compute Engine (stub — refine with actual equivalents)
AWS_TO_GCP_NODE_TYPE_MAP: Dict[str, str] = {
    "m5.xlarge":   "n2-standard-4",
    "m5.2xlarge":  "n2-standard-8",
    "m5.4xlarge":  "n2-standard-16",
    "r5.xlarge":   "n2-highmem-4",
    "r5.2xlarge":  "n2-highmem-8",
    "c5.xlarge":   "n2-highcpu-4",
    "c5.2xlarge":  "n2-highcpu-8",
    "i3.2xlarge":  "n2-standard-8",   # Storage optimised approx
}

# Azure VM → GCP Compute Engine (stub)
AZURE_TO_GCP_NODE_TYPE_MAP: Dict[str, str] = {
    "Standard_D4s_v3":  "n2-standard-4",
    "Standard_D8s_v3":  "n2-standard-8",
    "Standard_E4s_v3":  "n2-highmem-4",
    "Standard_E8s_v3":  "n2-highmem-8",
    "Standard_F4s_v2":  "n2-highcpu-4",
}


class GCPTransformer:
    """
    Transforms cluster / storage configs for GCP Databricks.
    Mirrors the CloudTransformer interface for drop-in substitution.
    """

    def __init__(self, source_cloud: str = "aws") -> None:
        self.source_cloud = source_cloud
        self._node_map = (
            AWS_TO_GCP_NODE_TYPE_MAP
            if source_cloud == "aws"
            else AZURE_TO_GCP_NODE_TYPE_MAP
        )

    def map_node_type(self, node_type_id: str) -> str:
        mapped = self._node_map.get(node_type_id)
        if not mapped:
            log.warning(f"No GCP node type mapping for '{node_type_id}' — using as-is")
            return node_type_id
        return mapped

    def convert_storage_path(self, path: str) -> str:
        """Convert S3/ADLS paths to GCS."""
        if path.startswith("s3://"):
            # s3://bucket/path → gs://bucket/path (bucket rename may be needed)
            return path.replace("s3://", "gs://", 1)
        if path.startswith("abfss://"):
            # abfss://container@account.dfs.core.windows.net/path → gs://container/path
            import re
            m = re.match(r"abfss://([^@]+)@[^/]+/?(.*)", path)
            if m:
                return f"gs://{m.group(1)}/{m.group(2)}"
        return path

    def transform_cluster(self, cluster_cfg: Dict[str, Any]) -> Dict[str, Any]:
        """Apply GCP-specific cluster transformations."""
        cfg = dict(cluster_cfg)

        # Strip source cloud attributes
        cfg.pop("aws_attributes", None)
        cfg.pop("azure_attributes", None)

        # Add GCP attributes
        cfg.setdefault("gcp_attributes", {
            "use_preemptible_executors": True,
            "availability": "PREEMPTIBLE_WITH_FALLBACK_GCP",
        })

        # Remap node types
        if "node_type_id" in cfg:
            cfg["node_type_id"] = self.map_node_type(cfg["node_type_id"])
        if "driver_node_type_id" in cfg:
            cfg["driver_node_type_id"] = self.map_node_type(cfg["driver_node_type_id"])

        # Strip runtime fields
        for key in ("cluster_id", "state", "creator_user_name", "default_tags"):
            cfg.pop(key, None)

        return cfg
