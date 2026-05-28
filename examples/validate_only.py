"""
examples/validate_only.py
===========================
Example: run post-migration validation only (no migration performed).
Useful for verifying a migration that was run earlier.

Run with:
    python examples/validate_only.py
"""

import os
import sys
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

# LOCAL TESTING:
# os.environ["SOURCE_DATABRICKS_HOST"]  = "https://adb-xxxx.azuredatabricks.net"
# os.environ["SOURCE_DATABRICKS_TOKEN"] = "dapiXXXXXXXXXXXXXXXX"
# os.environ["TARGET_DATABRICKS_HOST"]  = "https://adb-yyyy.azuredatabricks.net"
# os.environ["TARGET_DATABRICKS_TOKEN"] = "dapiYYYYYYYYYYYYYYYY"

from src.api_clients.databricks_client import DatabricksClient
from src.models.migration import (
    MigrationConfig, MigrationMode, CloudProvider,
    WorkspaceConfig, WorkspaceCredentials, ResourceType,
)
from src.validators.migration_validator import (
    PreMigrationValidator,
    PostMigrationValidator,
)


def build_config() -> MigrationConfig:
    src_creds = WorkspaceCredentials(
        host=os.environ["SOURCE_DATABRICKS_HOST"],
        token=os.environ["SOURCE_DATABRICKS_TOKEN"],
    )
    tgt_creds = WorkspaceCredentials(
        host=os.environ["TARGET_DATABRICKS_HOST"],
        token=os.environ["TARGET_DATABRICKS_TOKEN"],
    )
    return MigrationConfig(
        migration_id="validation-run-001",
        mode=MigrationMode.FULL,
        dry_run=True,
        source=WorkspaceConfig(name="aws-prod", cloud=CloudProvider.AWS, credentials=src_creds),
        target=WorkspaceConfig(name="azure-prod", cloud=CloudProvider.AZURE, credentials=tgt_creds),
        resource_types=[
            ResourceType.CLUSTER,
            ResourceType.CLUSTER_POLICY,
            ResourceType.CATALOG,
            ResourceType.NOTEBOOK,
            ResourceType.QUERY,
        ],
        catalogs=["main"],
    )


if __name__ == "__main__":
    config = build_config()
    src_client = DatabricksClient(
        host=config.source.credentials.host,
        token=config.source.credentials.token,
    )
    tgt_client = DatabricksClient(
        host=config.target.credentials.host,
        token=config.target.credentials.token,
    )

    # Pre-migration checks
    print("\n── Pre-Migration Validation ──")
    pre = PreMigrationValidator(config, src_client, tgt_client)
    pre_report = pre.run()
    print(pre_report.summary())

    # Post-migration checks
    print("\n── Post-Migration Validation ──")
    post = PostMigrationValidator(config, src_client, tgt_client)
    post_report = post.run()
    print(post_report.summary())

    if post_report.failed_checks:
        print("\nFailed checks:")
        for c in post_report.failed_checks:
            print(f"  ✗ [{c.name}] {c.message}")
        sys.exit(1)

    print("\n✓ All validation checks passed")
