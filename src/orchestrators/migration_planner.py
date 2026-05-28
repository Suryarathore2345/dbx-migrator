"""
src/orchestrators/migration_planner.py
========================================
Migration planner — generates an ordered execution plan without
performing any writes to source or target workspaces.

Outputs:
  - Console table (Rich)
  - JSON plan file (logs/plans/{migration_id}_plan.json)

Usage::

    dbx-migrate plan --config configs/aws_to_azure_prod.yaml

Or programmatically::

    planner = MigrationPlanner(config)
    plan = planner.build_plan()
    planner.print_plan(plan)
    planner.save_plan(plan)
"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List

from src.api_clients.databricks_client import DatabricksClient, client_from_config
from src.core.registry import MigratorFactory
from src.models.migration import MigrationConfig, ResourceDescriptor
from src.orchestrators.migration_orchestrator import SEQUENTIAL_ORDER
from src.utils.dependency_resolver import sort_resource_types
from src.utils.logging import get_logger

# Trigger registrations
import src.services.migrators.cluster_migrator       # noqa: F401
import src.services.migrators.catalog_migrator       # noqa: F401
import src.services.migrators.notebook_migrator      # noqa: F401
import src.services.migrators.sql_asset_migrators    # noqa: F401
import src.services.migrators.warehouse_migrator     # noqa: F401
import src.services.migrators.job_migrator           # noqa: F401

log = get_logger(__name__)


class MigrationPlanner:
    """
    Builds a migration execution plan by running discovery against the
    source workspace. No writes to either workspace.
    """

    def __init__(self, config: MigrationConfig) -> None:
        self.config = config
        self.source_client: DatabricksClient = client_from_config(config.source)
        # Use source client as placeholder for target (no writes)
        self.target_client: DatabricksClient = self.source_client

    def build_plan(self) -> Dict[str, Any]:
        """
        Discover all resources and return a structured plan dict.

        Returns::
            {
                "migration_id": ...,
                "generated_at": ...,
                "source": ...,
                "target": ...,
                "total_resources": N,
                "by_type": {
                    "cluster": [{"id": ..., "name": ...}, ...],
                    ...
                },
                "ordered_types": [...],
            }
        """
        plan: Dict[str, Any] = {
            "migration_id": self.config.migration_id,
            "generated_at": datetime.utcnow().isoformat(),
            "source": self.config.source.name,
            "target": self.config.target.name,
            "dry_run": self.config.dry_run,
            "total_resources": 0,
            "by_type": {},
            "ordered_types": [],
        }

        requested = self.config.resource_types
        available = MigratorFactory.registered_types()
        types_to_plan = [rt for rt in SEQUENTIAL_ORDER if rt in requested and rt in available]
        plan["ordered_types"] = [t.value for t in types_to_plan]

        for rt in types_to_plan:
            try:
                migrator = MigratorFactory.create(
                    rt, self.config, self.source_client, self.target_client
                )
                resources: List[ResourceDescriptor] = migrator.discover()
                plan["by_type"][rt.value] = [
                    {
                        "id": r.resource_id,
                        "name": r.resource_name,
                        "full_name": r.full_name or "",
                        "dependencies": r.dependencies,
                    }
                    for r in resources
                ]
                plan["total_resources"] += len(resources)
                log.info(f"  {rt.value}: {len(resources)} resources")
            except Exception as exc:
                log.warning(f"  {rt.value}: discovery failed — {exc}")
                plan["by_type"][rt.value] = []

        return plan

    def print_plan(self, plan: Dict[str, Any]) -> None:
        """Print a Rich-formatted migration plan to the console."""
        try:
            from rich.console import Console
            from rich.table import Table

            console = Console()
            console.print(f"\n[bold cyan]Migration Plan[/bold cyan]: {plan['migration_id']}")
            console.print(
                f"[dim]{plan['source']} → {plan['target']} | "
                f"Generated: {plan['generated_at']}[/dim]\n"
            )

            table = Table(show_lines=True)
            table.add_column("#", style="dim", width=4)
            table.add_column("Resource Type", style="cyan", width=22)
            table.add_column("Count", style="yellow", justify="right", width=8)
            table.add_column("Sample Names", style="white")

            for i, rt_name in enumerate(plan["ordered_types"], start=1):
                resources = plan["by_type"].get(rt_name, [])
                count = len(resources)
                samples = ", ".join(r["name"] for r in resources[:3])
                if count > 3:
                    samples += f" … (+{count - 3})"
                table.add_row(str(i), rt_name, str(count), samples)

            console.print(table)
            console.print(
                f"\n[bold]Total: {plan['total_resources']} resources[/bold] "
                f"across {len(plan['ordered_types'])} types\n"
            )
        except ImportError:
            # Rich not available — plain text fallback
            print(f"\nMigration Plan: {plan['migration_id']}")
            for rt, resources in plan["by_type"].items():
                print(f"  {rt}: {len(resources)}")
            print(f"Total: {plan['total_resources']}")

    def save_plan(self, plan: Dict[str, Any], output_dir: str = "logs/plans") -> Path:
        """Save plan as JSON to output_dir/{migration_id}_plan.json."""
        Path(output_dir).mkdir(parents=True, exist_ok=True)
        path = Path(output_dir) / f"{plan['migration_id']}_plan.json"
        with path.open("w") as f:
            json.dump(plan, f, indent=2)
        log.info(f"Plan saved: {path}")
        return path
