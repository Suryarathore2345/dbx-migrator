"""
src/cli/main.py
================
Typer-based CLI for the Databricks Migration Framework.

Commands:
  dbx-migrate run        --config <yaml>          Full migration run
  dbx-migrate discover   --config <yaml>          Discovery only
  dbx-migrate validate   --config <yaml>          Post-migration validation only
  dbx-migrate report     --config <yaml>          Re-generate report from checkpoint
  dbx-migrate plan       --config <yaml>          Print migration plan (no writes)
  dbx-migrate init       --output <path>          Generate a starter config YAML

Example::

    dbx-migrate run --config configs/aws_to_azure_prod.yaml --dry-run
    dbx-migrate discover --config configs/aws_to_azure_prod.yaml
    dbx-migrate init --output configs/my_migration.yaml
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Optional

import typer
import yaml
from rich.console import Console
from rich.panel import Panel

from src.models.migration import MigrationConfig, MigrationMode, ResourceType
from src.orchestrators.migration_orchestrator import MigrationOrchestrator
from src.utils.logging import configure_logging

app = typer.Typer(
    name="dbx-migrate",
    help="Databricks Migration Framework CLI",
    rich_markup_mode="rich",
)
console = Console()


def _load_config(config_path: str, dry_run: bool = False) -> MigrationConfig:
    """Parse a YAML manifest into a MigrationConfig model."""
    path = Path(config_path)
    if not path.exists():
        console.print(f"[red]Config file not found: {config_path}[/red]")
        raise typer.Exit(1)

    with path.open() as f:
        raw = yaml.safe_load(f)

    # Allow CLI --dry-run to override config
    if dry_run:
        raw["dry_run"] = True

    try:
        return MigrationConfig(**raw)
    except Exception as exc:
        console.print(f"[red]Config validation error:[/red] {exc}")
        raise typer.Exit(1)


# ---------------------------------------------------------------------------
# run
# ---------------------------------------------------------------------------

@app.command()
def run(
    config: str = typer.Option(..., "--config", "-c", help="Path to YAML migration config"),
    dry_run: bool = typer.Option(False, "--dry-run", help="Simulate without writing to target"),
    stop_on_failure: bool = typer.Option(False, "--stop-on-failure", help="Abort on first failure"),
):
    """
    Execute a full migration pipeline.

    Phases: discovery → export → transform → import → validate → report
    """
    cfg = _load_config(config, dry_run=dry_run)
    if stop_on_failure:
        cfg.stop_on_first_failure = True

    console.print(
        Panel(
            f"[bold cyan]Databricks Migration Framework[/bold cyan]\n"
            f"Run ID : {cfg.migration_id}\n"
            f"Source : {cfg.source.cloud.value.upper()} — {cfg.source.credentials.host}\n"
            f"Target : {cfg.target.cloud.value.upper()} — {cfg.target.credentials.host}\n"
            f"Mode   : {'[yellow]DRY-RUN[/yellow]' if cfg.dry_run else '[green]LIVE[/green]'}",
            title="Migration Run",
            expand=False,
        )
    )

    orchestrator = MigrationOrchestrator(cfg)
    report = orchestrator.run()

    if report.failed > 0:
        raise typer.Exit(1)


# ---------------------------------------------------------------------------
# discover
# ---------------------------------------------------------------------------

@app.command()
def discover(
    config: str = typer.Option(..., "--config", "-c", help="Path to YAML migration config"),
    resource_type: Optional[str] = typer.Option(None, "--type", "-t", help="Filter resource type"),
):
    """
    Scan source workspace and print a resource inventory (no writes).
    """
    cfg = _load_config(config)
    cfg.dry_run = True

    from src.core.registry import MigratorFactory
    from src.api_clients.databricks_client import client_from_config

    # trigger registrations
    import src.services.migrators.cluster_migrator    # noqa
    import src.services.migrators.catalog_migrator    # noqa
    import src.services.migrators.notebook_migrator   # noqa
    import src.services.migrators.sql_asset_migrators # noqa

    source_client = client_from_config(cfg.source)
    target_client = client_from_config(cfg.target)

    types = MigratorFactory.registered_types()
    if resource_type:
        types = [t for t in types if t.value == resource_type]

    total = 0
    for rt in types:
        migrator = MigratorFactory.create(rt, cfg, source_client, target_client)
        resources = migrator.discover()
        console.print(f"[cyan]{rt.value}[/cyan]: {len(resources)} resources found")
        for r in resources[:5]:
            console.print(f"  • {r.resource_name}")
        if len(resources) > 5:
            console.print(f"  … and {len(resources) - 5} more")
        total += len(resources)

    console.print(f"\n[bold]Total: {total} resources[/bold]")


# ---------------------------------------------------------------------------
# init
# ---------------------------------------------------------------------------

@app.command()
def init(
    output: str = typer.Option("configs/migration.yaml", "--output", "-o", help="Output path"),
):
    """
    Generate a starter migration config YAML from a template.
    """
    template = Path(__file__).parent.parent.parent / "configs" / "templates" / "migration_template.yaml"
    out = Path(output)
    out.parent.mkdir(parents=True, exist_ok=True)

    if template.exists():
        import shutil
        shutil.copy(template, out)
    else:
        # Inline fallback template
        out.write_text(_STARTER_TEMPLATE)

    console.print(f"[green]Config template written to: {out}[/green]")
    console.print("Edit the file to add your workspace credentials, then run:")
    console.print(f"  [bold]dbx-migrate run --config {out}[/bold]")


@app.command()
def plan(
    config: str = typer.Option(..., "--config", "-c", help="Path to YAML migration config"),
    save: bool = typer.Option(True, "--save/--no-save", help="Save plan JSON to logs/plans/"),
):
    """
    Build and print an execution plan (no writes to source or target).
    Runs discovery against source workspace to enumerate all resources.
    """
    cfg = _load_config(config)
    cfg.dry_run = True

    from src.orchestrators.migration_planner import MigrationPlanner
    planner = MigrationPlanner(cfg)

    console.print("[cyan]Building migration plan …[/cyan]")
    migration_plan = planner.build_plan()
    planner.print_plan(migration_plan)

    if save:
        path = planner.save_plan(migration_plan)
        console.print(f"[green]Plan saved to: {path}[/green]")


@app.command()
def validate(
    config: str = typer.Option(..., "--config", "-c", help="Path to YAML migration config"),
    phase: str = typer.Option("post", "--phase", help="pre | post"),
):
    """
    Run pre- or post-migration validation checks.
    """
    from src.api_clients.databricks_client import client_from_config
    from src.validators.migration_validator import (
        PostMigrationValidator, PreMigrationValidator
    )

    cfg = _load_config(config)
    src = client_from_config(cfg.source)
    tgt = client_from_config(cfg.target)

    if phase == "pre":
        validator = PreMigrationValidator(cfg, src, tgt)
    else:
        validator = PostMigrationValidator(cfg, src, tgt)

    report = validator.run()
    console.print(f"\n[bold]{'✓' if report.passed else '✗'} {report.summary()}[/bold]")

    if not report.passed:
        for c in report.failed_checks:
            console.print(f"  [red]✗ {c.name}: {c.message}[/red]")
        raise typer.Exit(1)


_STARTER_TEMPLATE = """\
# Databricks Migration Framework — Starter Config
migration_id: my-migration-001
description: AWS Production → Azure Production

mode: full           # full | selective | dry_run | plan
dry_run: false

source:
  name: aws-prod
  cloud: aws
  credentials:
    host: ${SOURCE_DATABRICKS_HOST}     # or hardcode for local testing
    token: ${SOURCE_DATABRICKS_TOKEN}
  storage_root: s3://my-bucket

target:
  name: azure-prod
  cloud: azure
  credentials:
    host: ${TARGET_DATABRICKS_HOST}
    token: ${TARGET_DATABRICKS_TOKEN}
  storage_root: abfss://mycontainer@myaccount.dfs.core.windows.net

# Optionally restrict to specific catalogs or schemas
# catalogs: [main, production]
# schemas: [alefdatalakeproduction, monitoring]

resource_types:
  - catalog
  - cluster_policy
  - cluster
  - notebook
  - query
  - alert
  - dashboard

node_type_map:
  m5.xlarge: Standard_D4s_v3
  m5.2xlarge: Standard_D8s_v3
  r5.2xlarge: Standard_E8s_v3

schema_map:
  alefdatalakeproduction: alefdw
  alefdatamonitoringprod: monitoring

storage_map:
  alef-bigdata-ireland: alef-bigdata-production

retry:
  max_attempts: 3
  wait_seconds: 2.0
  max_wait_seconds: 30.0

parallel:
  enabled: true
  max_workers: 8

checkpoint:
  enabled: true
  checkpoint_dir: logs/checkpoints

report_formats: [json, html, csv]
report_dir: logs/reports
log_level: INFO
"""


if __name__ == "__main__":
    app()
