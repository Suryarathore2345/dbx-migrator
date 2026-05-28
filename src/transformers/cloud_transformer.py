"""
src/transformers/cloud_transformer.py
=======================================
Stateless transformation utilities that convert cloud-specific
configurations between AWS, Azure, and GCP Databricks.

Key conversions:
  - EC2 instance types ↔ Azure VM SKUs
  - s3:// ↔ abfss:// storage paths
  - AWS IAM instance profiles ↔ Azure access connectors
  - AWS security groups ↔ Azure NSGs (metadata only)
  - AWS availability zones ↔ Azure availability zones
  - Schema / catalog name remapping

All transform_* functions are pure (no side effects) and can be unit-tested
without any live workspace.
"""

from __future__ import annotations

import re
from typing import Any, Dict, Optional

from src.utils.logging import get_logger

log = get_logger(__name__)

# ---------------------------------------------------------------------------
# Default node type mapping  (AWS EC2 → Azure VM SKU)
# Alef project mappings are included; override via config.node_type_map
# ---------------------------------------------------------------------------

DEFAULT_NODE_TYPE_MAP: Dict[str, str] = {
    # General purpose
    "m4.large":           "Standard_D2ds_v6",
    "m4.xlarge":          "Standard_D4s_v3",
    "m4.2xlarge":         "Standard_D8s_v3",
    "m5.large":           "Standard_D2ds_v6",
    "m5.xlarge":          "Standard_D4s_v3",
    "m5.2xlarge":         "Standard_D8s_v3",
    "m5d.large":          "Standard_D2ds_v6",
    "m5d.xlarge":         "Standard_D4s_v3",
    "m5dn.large":         "Standard_D2ds_v6",
    "m5dn.xlarge":        "Standard_D4s_v3",
    "m6g.2xlarge":        "Standard_D8s_v3",
    # Compute optimised
    "c5.xlarge":          "Standard_F4s_v2",
    "c5.2xlarge":         "Standard_F8s_v2",
    "c-fleet.xlarge":     "Standard_F4s_v2",
    # Memory optimised
    "r5.xlarge":          "Standard_E4s_v3",
    "r5.2xlarge":         "Standard_E8s_v3",
    "r-fleet.2xlarge":    "Standard_E8s_v3",
    "rd-fleet.xlarge":    "Standard_E4s_v4",
    "rgd-fleet.xlarge":   "Standard_E4as_v5",
    # Storage optimised
    "i3.2xlarge":         "Standard_L8as_v3",
    # Fleet types
    "m-fleet.xlarge":     "Standard_D4s_v3",
    "md-fleet.xlarge":    "Standard_D4s_v3",
}

# Azure → AWS (reversed)
DEFAULT_NODE_TYPE_MAP_REVERSE: Dict[str, str] = {v: k for k, v in DEFAULT_NODE_TYPE_MAP.items()}


class CloudTransformer:
    """
    Applies cloud-specific transformations to resource metadata dictionaries.

    Each transform method accepts a raw metadata dict (as exported from the
    source API) and returns a transformed dict suitable for the target API.
    """

    def __init__(
        self,
        node_type_map: Optional[Dict[str, str]] = None,
        schema_map: Optional[Dict[str, str]] = None,
        storage_map: Optional[Dict[str, str]] = None,
        target_adls_account: Optional[str] = None,
        direction: str = "aws_to_azure",  # aws_to_azure | azure_to_aws
    ) -> None:
        self.direction = direction
        self.node_type_map = node_type_map or DEFAULT_NODE_TYPE_MAP
        self.schema_map = schema_map or {}
        self.storage_map = storage_map or {}
        self.target_adls_account = target_adls_account

    # ── Storage path conversion ───────────────────────────────────────────────

    def convert_storage_path(self, path: str) -> str:
        """
        Convert a storage path between cloud formats.

        AWS → Azure:  s3://bucket/prefix → abfss://bucket@account.dfs.core.windows.net/prefix
        Azure → AWS:  abfss://... → s3://bucket/prefix
        """
        if not path:
            return path

        if self.direction == "aws_to_azure" and path.startswith("s3://"):
            return self._s3_to_adls(path)

        if self.direction == "azure_to_aws" and path.startswith("abfss://"):
            return self._adls_to_s3(path)

        # Already correct format or unrecognised – pass through
        return path

    def _s3_to_adls(self, s3_path: str) -> str:
        """s3://bucket/sub/path → abfss://bucket@account.dfs.core.windows.net/sub/path"""
        path_no_prefix = s3_path.replace("s3://", "", 1)
        parts = path_no_prefix.split("/", 1)
        bucket = parts[0]
        sub_path = parts[1] if len(parts) > 1 else ""
        # Check explicit storage_map for bucket-level remapping
        container = self.storage_map.get(bucket, bucket)
        account = self.target_adls_account or "yourstorageaccount"
        return f"abfss://{container}@{account}.dfs.core.windows.net/{sub_path}"

    def _adls_to_s3(self, abfss_path: str) -> str:
        """abfss://container@account.dfs.core.windows.net/path → s3://container/path"""
        # abfss://container@account.dfs.core.windows.net/path
        m = re.match(r"abfss://([^@]+)@[^/]+/?(.*)", abfss_path)
        if not m:
            log.warning(f"Cannot parse ABFSS path: {abfss_path}")
            return abfss_path
        container = m.group(1)
        sub_path = m.group(2)
        bucket = self.storage_map.get(container, container)
        return f"s3://{bucket}/{sub_path}"

    # ── Node type mapping ─────────────────────────────────────────────────────

    def map_node_type(self, node_type_id: str) -> str:
        """Return the target-cloud equivalent of the given node type."""
        if self.direction == "aws_to_azure":
            mapped = self.node_type_map.get(node_type_id)
        else:
            mapped = DEFAULT_NODE_TYPE_MAP_REVERSE.get(node_type_id)

        if mapped is None:
            log.warning(
                f"No node type mapping for '{node_type_id}' "
                f"(direction={self.direction}). Keeping original."
            )
            return node_type_id
        log.debug(f"Node type: {node_type_id} → {mapped}")
        return mapped

    # ── Schema / catalog name mapping ─────────────────────────────────────────

    def map_schema_name(self, schema_name: str) -> str:
        """Apply schema name remapping (e.g. alefdatalakeproduction → alefdw)."""
        return self.schema_map.get(schema_name, schema_name)

    # ── Cluster config transformer ────────────────────────────────────────────

    def transform_cluster(self, cluster_cfg: Dict[str, Any]) -> Dict[str, Any]:
        """
        Transform a full cluster configuration dict.

        Handles:
          - node_type_id remapping
          - driver_node_type_id remapping
          - Removal of AWS-specific fields (aws_attributes)
          - Addition of Azure-specific fields (azure_attributes)
          - Instance profile → access connector (annotation only)
          - Forbidden custom tag removal
        """
        cfg = dict(cluster_cfg)

        # Remove source-side IDs that target will assign
        for key in ("cluster_id", "creator_user_name", "default_tags", "state",
                    "state_message", "cluster_memory_mb", "cluster_cores",
                    "cluster_source", "spark_context_id", "jdbc_port",
                    "start_time", "terminated_at", "termination_reason"):
            cfg.pop(key, None)

        # Node type remapping
        if "node_type_id" in cfg:
            cfg["node_type_id"] = self.map_node_type(cfg["node_type_id"])
        if "driver_node_type_id" in cfg:
            cfg["driver_node_type_id"] = self.map_node_type(cfg["driver_node_type_id"])

        # Remove cloud-specific attributes from source cloud
        if self.direction == "aws_to_azure":
            cfg.pop("aws_attributes", None)
            # Azure default spot policy (customise per project)
            cfg.setdefault("azure_attributes", {
                "availability": "SPOT_WITH_FALLBACK_AZURE",
                "first_on_demand": 1,
            })

        elif self.direction == "azure_to_aws":
            cfg.pop("azure_attributes", None)
            cfg.setdefault("aws_attributes", {
                "availability": "SPOT_WITH_FALLBACK",
                "first_on_demand": 1,
            })

        # Strip forbidden custom tags (e.g. OrcaScan, Owner are AWS-only billing tags)
        custom_tags = cfg.get("custom_tags", {})
        forbidden = {"OrcaScan", "Owner"}
        cfg["custom_tags"] = {k: v for k, v in custom_tags.items() if k not in forbidden}

        return cfg

    def transform_instance_pool(self, pool_cfg: Dict[str, Any]) -> Dict[str, Any]:
        """Transform an instance pool configuration."""
        cfg = dict(pool_cfg)
        # Remove source IDs
        for key in ("instance_pool_id", "stats", "status", "default_tags"):
            cfg.pop(key, None)

        if "node_type_id" in cfg:
            cfg["node_type_id"] = self.map_node_type(cfg["node_type_id"])

        if self.direction == "aws_to_azure":
            cfg.pop("aws_attributes", None)
            cfg.setdefault("azure_attributes", {"availability": "SPOT_WITH_FALLBACK_AZURE"})

        elif self.direction == "azure_to_aws":
            cfg.pop("azure_attributes", None)
            cfg.setdefault("aws_attributes", {"availability": "SPOT_WITH_FALLBACK"})

        custom_tags = cfg.get("custom_tags", {})
        forbidden = {"OrcaScan", "Owner"}
        cfg["custom_tags"] = {k: v for k, v in custom_tags.items() if k not in forbidden}

        return cfg

    def transform_cluster_policy(self, policy: Dict[str, Any]) -> Dict[str, Any]:
        """Rewrite policy JSON: remap node types and cloud-specific fields."""
        import json

        cfg = dict(policy)
        cfg.pop("policy_id", None)
        cfg.pop("creator_user_name", None)
        cfg.pop("created_at_timestamp", None)

        # Re-encode definition JSON if present
        definition_str = cfg.get("definition", "{}")
        try:
            definition = json.loads(definition_str)
        except (json.JSONDecodeError, TypeError):
            return cfg

        # Remap node_type_id allowlist/default values inside the policy JSON
        for field_key in list(definition.keys()):
            field_def = definition[field_key]
            if "node_type_id" in field_key and isinstance(field_def, dict):
                if "defaultValue" in field_def:
                    field_def["defaultValue"] = self.map_node_type(field_def["defaultValue"])
                if "values" in field_def:
                    field_def["values"] = [self.map_node_type(v) for v in field_def["values"]]

            # Strip AWS-specific attribute keys
            if self.direction == "aws_to_azure" and field_key.startswith("aws_attributes"):
                definition.pop(field_key, None)
            if self.direction == "azure_to_aws" and field_key.startswith("azure_attributes"):
                definition.pop(field_key, None)

        cfg["definition"] = json.dumps(definition)
        return cfg

    def transform_table(self, table_meta: Dict[str, Any]) -> Dict[str, Any]:
        """Transform a Unity Catalog table metadata dict."""
        cfg = dict(table_meta)
        location = cfg.get("storage_location", "")
        if location:
            cfg["storage_location"] = self.convert_storage_path(location)

        # Remap schema name if configured
        if "schema_name" in cfg:
            cfg["schema_name"] = self.map_schema_name(cfg["schema_name"])

        return cfg

    def transform_volume(self, vol_meta: Dict[str, Any]) -> Dict[str, Any]:
        """Transform a Unity Catalog volume metadata dict."""
        cfg = dict(vol_meta)
        location = cfg.get("storage_location", "")
        if location:
            cfg["storage_location"] = self.convert_storage_path(location)
        return cfg
