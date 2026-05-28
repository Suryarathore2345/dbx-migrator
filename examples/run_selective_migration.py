"""
examples/run_selective_migration.py
=====================================
Example: migrate ONLY specific resource types and named resources.
Useful for re-running a subset after partial failure.

Run with:
    python examples/run_selective_migration.py
"""

import os
import sys
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

# ── Credentials ─────────────────────────────────────────────────────────────
# Production: set as environment variables
# Local testing: fill in directly (NEVER commit real values)
#
# os.environ["SOURCE_DATABRICKS_HOST"]  = "https://adb-xxxx.azuredatabricks.net"
# os.environ["SOURCE_DATABRICKS_TOKEN"] = "dapiXXXXXXXXXXXXXXXX"
# os.environ["TARGET_DATABRICKS_HOST"]  = "https://adb-yyyy.azuredatabricks.net"
# os.environ["TARGET_DATABRICKS_TOKEN"] = "dapiYYYYYYYYYYYYYYYY"
# ─────────────────────────────────────────────────────────────────────────────

from src.models.migration import (
    MigrationConfig, MigrationMode, MigrationPhase, ResourceType,
    WorkspaceConfig, WorkspaceCredentials, CloudProvider,
    RetryConfig, ParallelConfig, CheckpointConfig,
)
from src.orchestrators.migration_orchestrator import MigrationOrchestrator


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
        migration_id="selective-re-run-001",
        mode=MigrationMode.SELECTIVE,
        dry_run=False,
        source=WorkspaceConfig(name="aws-prod", cloud=CloudProvider.AWS, credentials=src_creds),
        target=WorkspaceConfig(name="azure-prod", cloud=CloudProvider.AZURE, credentials=tgt_creds),
        # Only migrate these resource types
        resource_types=[ResourceType.CLUSTER, ResourceType.CLUSTER_POLICY],
        # Only these specific resource names
        include_resources=["prod-cluster-1", "prod-cluster-2", "default-policy"],
        node_type_map={"m5.xlarge": "Standard_D4s_v3"},
        retry=RetryConfig(max_attempts=5),
        parallel=ParallelConfig(enabled=False),  # Sequential for debugging
        checkpoint=CheckpointConfig(enabled=True),
        report_formats=["json", "html"],
        report_dir="logs/reports",
        log_level="DEBUG",
    )


if __name__ == "__main__":
    config = build_config()
    orchestrator = MigrationOrchestrator(config)
    report = orchestrator.run()
    print(f"\nCompleted: {report.succeeded}/{report.total_resources} succeeded")
    sys.exit(1 if report.failed > 0 else 0)
