"""
examples/discovery_and_report.py
==================================
Example: run discovery only and print a formatted inventory report
using Rich tables. No migration is performed.

Run with:
    python examples/discovery_and_report.py
"""

import os
import sys
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

# LOCAL TESTING:
# os.environ["SOURCE_DATABRICKS_HOST"]  = "https://adb-xxxx.azuredatabricks.net"
# os.environ["SOURCE_DATABRICKS_TOKEN"] = "dapiXXXXXXXXXXXXXXXX"

from rich.console import Console
from rich.table import Table

from src.api_clients.databricks_client import DatabricksClient
from src.core.registry import MigratorFactory
from src.models.migration import (
    MigrationConfig, MigrationMode, ResourceType, CloudProvider,
    WorkspaceConfig, WorkspaceCredentials,
)

# Import to trigger registration
import src.services.migrators.cluster_migrator       # noqa
import src.services.migrators.catalog_migrator       # noqa
import src.services.migrators.notebook_migrator      # noqa
import src.services.migrators.sql_asset_migrators    # noqa
import src.services.migrators.warehouse_migrator     # noqa
import src.services.migrators.job_migrator           # noqa


def main():
    host  = os.environ["SOURCE_DATABRICKS_HOST"]
    token = os.environ["SOURCE_DATABRICKS_TOKEN"]

    src_creds = WorkspaceCredentials(host=host, token=token)
    tgt_creds = WorkspaceCredentials(host="https://placeholder.example.com", token="placeholder")

    config = MigrationConfig(
        migration_id="discovery-only",
        mode=MigrationMode.FULL,
        dry_run=True,
        source=WorkspaceConfig(name="source", cloud=CloudProvider.AWS, credentials=src_creds),
        target=WorkspaceConfig(name="target", cloud=CloudProvider.AZURE, credentials=tgt_creds),
    )

    source_client = DatabricksClient(host=host, token=token)
    placeholder_client = DatabricksClient(host="https://placeholder.example.com", token="placeholder")

    console = Console()
    table = Table(title="Source Workspace Inventory", show_lines=True)
    table.add_column("Resource Type", style="cyan", width=20)
    table.add_column("Count", style="bold yellow", justify="right", width=8)
    table.add_column("Sample Names", style="white")

    total = 0
    for rt in MigratorFactory.registered_types():
        try:
            migrator = MigratorFactory.create(rt, config, source_client, placeholder_client)
            resources = migrator.discover()
            count = len(resources)
            samples = ", ".join(r.resource_name for r in resources[:3])
            if count > 3:
                samples += f" … (+{count - 3} more)"
            table.add_row(rt.value, str(count), samples)
            total += count
        except Exception as exc:
            table.add_row(rt.value, "ERR", f"[red]{str(exc)[:60]}[/red]")

    console.print(table)
    console.print(f"\n[bold]Total discoverable resources: {total}[/bold]")


if __name__ == "__main__":
    main()
