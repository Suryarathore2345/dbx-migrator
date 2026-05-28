"""
examples/run_with_sdk_connector.py
====================================
Example showing the Databricks SDK connector alongside the REST client.
Useful when you want SDK ergonomics for some operations and raw REST for others.

Run with:
    python examples/run_with_sdk_connector.py
"""

import os
import sys
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

# LOCAL TESTING:
# os.environ["SOURCE_DATABRICKS_HOST"]  = "https://adb-xxxx.azuredatabricks.net"
# os.environ["SOURCE_DATABRICKS_TOKEN"] = "dapiXXXXXXXXXXXXXXXX"

from src.models.migration import WorkspaceCredentials, WorkspaceConfig, CloudProvider
from connectors.databricks_sdk_connector import DatabricksSDKConnector
from src.api_clients.databricks_client import DatabricksClient


def main():
    host  = os.environ["SOURCE_DATABRICKS_HOST"]
    token = os.environ["SOURCE_DATABRICKS_TOKEN"]

    # ── SDK connector (higher-level) ───────────────────────────────────
    src_cfg = WorkspaceConfig(
        name="source",
        cloud=CloudProvider.AWS,
        credentials=WorkspaceCredentials(host=host, token=token),
    )
    sdk = DatabricksSDKConnector.from_config(src_cfg)

    print(f"Workspace reachable via SDK: {sdk.ping()}")

    # List jobs via SDK
    jobs = sdk.list_jobs()
    print(f"Jobs found (SDK): {len(jobs)}")
    for j in jobs[:3]:
        print(f"  [{j.get('job_id')}] {j.get('settings', {}).get('name')}")

    # ── REST client (lower-level, full control) ────────────────────────
    rest = DatabricksClient(host=host, token=token)

    clusters = rest.get("/api/2.0/clusters/list").get("clusters", [])
    print(f"\nClusters found (REST): {len(clusters)}")
    for c in clusters[:3]:
        print(f"  [{c['cluster_id']}] {c['cluster_name']} — {c.get('node_type_id')}")


if __name__ == "__main__":
    main()
