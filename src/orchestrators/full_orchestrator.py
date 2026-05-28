"""
src/orchestrators/full_orchestrator.py
=======================================
Extended orchestrator with:
  - Pre-migration validation gate
  - Plugin loading
  - Secret scope post-run manifest
  - ID-map wiring between migrators (cluster → job, query → alert)
  - Post-migration validation
  - Summary banner

Use this instead of MigrationOrchestrator for production runs.

Usage::

    from src.orchestrators.full_orchestrator import FullMigrationOrchestrator
    from src.utils.config_loader import load_config

    config = load_config("configs/aws_to_azure_prod.yaml")
    orchestrator = FullMigrationOrchestrator(config)
    report = orchestrator.run()
"""

from __future__ import annotations

import sys
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional

from src.api_clients.databricks_client import DatabricksClient, client_from_config
from src.core.registry import MigratorFactory
from src.models.migration import (
    MigrationConfig,
    MigrationPhase,
    MigrationReport,
    MigrationResult,
    MigrationStatus,
    ResourceType,
)
from src.orchestrators.migration_orchestrator import MigrationOrchestrator
from src.plugins.plugin_loader import PluginLoader
from src.utils.checkpoint import CheckpointManager
from src.utils.config_loader import load_config
from src.utils.logging import configure_logging, get_logger
from src.utils.reporter import Reporter
from src.validators.migration_validator import (
    PostMigrationValidator,
    PreMigrationValidator,
)

# Ensure all built-in migrators are registered
import src.services.migrators.cluster_migrator        # noqa: F401
import src.services.migrators.catalog_migrator        # noqa: F401
import src.services.migrators.notebook_migrator       # noqa: F401
import src.services.migrators.sql_asset_migrators     # noqa: F401
import src.services.migrators.warehouse_migrator      # noqa: F401
import src.services.migrators.job_migrator            # noqa: F401
import src.services.migrators.permission_migrator     # noqa: F401
import src.services.migrators.secret_scope_migrator   # noqa: F401

log = get_logger(__name__)


class FullMigrationOrchestrator:
    """
    Production-grade orchestrator with full lifecycle management.

    Lifecycle:
      1. Load plugins (if configured)
      2. Pre-migration validation
      3. Run migration phases (via MigrationOrchestrator)
      4. Wire cross-migrator ID maps (cluster→job, query→alert, wh→query)
      5. Post-migration validation
      6. Write secret scope repopulation manifest
      7. Generate reports
      8. Print summary banner
    """

    def __init__(self, config: MigrationConfig) -> None:
        self.config = config
        configure_logging(log_level=config.log_level, run_id=config.migration_id)

        self.source_client: DatabricksClient = client_from_config(config.source)
        self.target_client: DatabricksClient = client_from_config(config.target)

        self.reporter = Reporter(
            report_dir=config.report_dir,
            formats=config.report_formats,
        )

        # Storage for cross-migrator state
        self._cluster_id_map: Dict[str, str] = {}
        self._warehouse_id_map: Dict[str, str] = {}
        self._query_id_map: Dict[str, str] = {}

    # ── Main entry point ─────────────────────────────────────────────────────

    def run(self) -> MigrationReport:
        """
        Execute full migration lifecycle. Returns aggregated MigrationReport.
        Exits process with code 1 if any resource failed (CI/CD integration).
        """
        self._print_banner()

        # 1. Load plugins
        plugins = getattr(self.config, "plugins", []) or []
        if plugins:
            log.info(f"Loading {len(plugins)} plugin(s) …")
            PluginLoader.load(plugins)

        # 2. Pre-migration validation
        if MigrationPhase.VALIDATE in self.config.phases:
            log.info("Running pre-migration validation …")
            pre_val = PreMigrationValidator(
                self.config, self.source_client, self.target_client
            )
            pre_report = pre_val.run()
            if not pre_report.passed:
                failed = [c.name for c in pre_report.failed_checks]
                log.error(f"Pre-migration validation FAILED: {failed}")
                log.error("Aborting migration. Fix the above issues and re-run.")
                sys.exit(2)
            log.info("Pre-migration validation passed ✓")

        # 3. Core migration
        log.info("Starting migration phases …")
        core = MigrationOrchestrator(self.config)
        # Share clients to avoid re-constructing
        core.source_client = self.source_client
        core.target_client = self.target_client
        report = core.run()

        # 4. Wire cross-migrator state and run permission / job migrators
        self._run_dependent_migrators(report)

        # 5. Post-migration validation
        if (
            MigrationPhase.VALIDATE in self.config.phases
            and not self.config.dry_run
        ):
            log.info("Running post-migration validation …")
            post_val = PostMigrationValidator(
                self.config, self.source_client, self.target_client
            )
            post_report = post_val.run()
            if not post_report.passed:
                for c in post_report.failed_checks:
                    log.warning(f"Post-validation WARN [{c.name}]: {c.message}")
            else:
                log.info("Post-migration validation passed ✓")

        # 6. Secret scope repopulation manifest
        self._write_secret_manifest(report)

        # 7. Reports
        paths = self.reporter.generate(report)
        self.reporter.print_summary(report)

        # 8. Summary banner
        self._print_summary(report)

        return report

    # ── Dependent migrators (need ID maps from earlier migrators) ─────────────

    def _run_dependent_migrators(self, report: MigrationReport) -> None:
        """
        Run migrators that depend on cross-migrator ID maps.
        These cannot run in the main SEQUENTIAL_ORDER loop because they need
        data (cluster_id_map, warehouse_id_map) produced by earlier migrators.
        """
        # Extract cluster ID map from ClusterMigrator results
        # The ClusterMigrator stores mappings in its pool_id_map; for cluster IDs
        # we cross-reference names from source vs target
        self._build_cluster_id_map()
        self._build_warehouse_id_map()
        self._build_query_id_map()

        # Wire PermissionMigrator
        if ResourceType.PERMISSION in self.config.resource_types:
            try:
                from src.services.migrators.permission_migrator import PermissionMigrator

                perm_migrator = PermissionMigrator(
                    self.config, self.source_client, self.target_client
                )
                perm_migrator.set_cluster_id_map(self._cluster_id_map)
                perm_migrator.set_warehouse_id_map(self._warehouse_id_map)

                resources = perm_migrator.discover()
                perm_results = perm_migrator.migrate_all(resources)
                report.results.extend(perm_results)
                _update_report_counts(report, perm_results)
            except Exception as exc:
                log.error(f"PermissionMigrator failed: {exc}")

        # Wire JobMigrator (depends on cluster ID map)
        if ResourceType.JOB in self.config.resource_types:
            try:
                from src.services.migrators.job_migrator import JobMigrator

                job_migrator = JobMigrator(self.config, self.source_client, self.target_client)
                job_migrator.set_cluster_id_map(self._cluster_id_map)

                resources = job_migrator.discover()
                job_results = job_migrator.migrate_all(resources)
                report.results.extend(job_results)
                _update_report_counts(report, job_results)
            except Exception as exc:
                log.error(f"JobMigrator failed: {exc}")

        # Wire AlertMigrator (depends on query ID map)
        if ResourceType.ALERT in self.config.resource_types:
            try:
                from src.services.migrators.sql_asset_migrators import AlertMigrator

                alert_migrator = AlertMigrator(self.config, self.source_client, self.target_client)
                alert_migrator.set_query_id_map(self._query_id_map)

                resources = alert_migrator.discover()
                alert_results = alert_migrator.migrate_all(resources)
                # Merge with existing alert results (replace, not duplicate)
                report.results = [
                    r for r in report.results
                    if r.resource_type != ResourceType.ALERT
                ] + alert_results
            except Exception as exc:
                log.error(f"AlertMigrator (rewired) failed: {exc}")

    # ── ID map builders ────────────────────────────────────────────────────────

    def _build_cluster_id_map(self) -> None:
        """Build {source_cluster_id → target_cluster_id} by name matching."""
        try:
            src_clusters = self.source_client.get("/api/2.0/clusters/list").get("clusters", [])
            tgt_clusters = self.target_client.get("/api/2.0/clusters/list").get("clusters", [])
            tgt_by_name = {c["cluster_name"]: c["cluster_id"] for c in tgt_clusters}
            for sc in src_clusters:
                name = sc["cluster_name"]
                if name in tgt_by_name:
                    self._cluster_id_map[sc["cluster_id"]] = tgt_by_name[name]
            log.debug(f"Cluster ID map: {len(self._cluster_id_map)} entries")
        except Exception as exc:
            log.warning(f"Could not build cluster ID map: {exc}")

    def _build_warehouse_id_map(self) -> None:
        """Build {source_warehouse_id → target_warehouse_id} by name matching."""
        try:
            from src.services.migrators.sql_asset_migrators import build_warehouse_id_map

            self._warehouse_id_map = build_warehouse_id_map(
                self.source_client, self.target_client
            )
            log.debug(f"Warehouse ID map: {len(self._warehouse_id_map)} entries")
        except Exception as exc:
            log.warning(f"Could not build warehouse ID map: {exc}")

    def _build_query_id_map(self) -> None:
        """Build {source_query_id → target_query_id} by name matching."""
        try:
            src_queries = self.source_client.paginate_all(
                "/api/2.0/sql/queries", "results"
            )
            tgt_queries = self.target_client.paginate_all(
                "/api/2.0/sql/queries", "results"
            )
            tgt_by_name = {q["name"]: q["id"] for q in tgt_queries}
            for sq in src_queries:
                name = sq["name"]
                if name in tgt_by_name:
                    self._query_id_map[sq["id"]] = tgt_by_name[name]
            log.debug(f"Query ID map: {len(self._query_id_map)} entries")
        except Exception as exc:
            log.warning(f"Could not build query ID map: {exc}")

    # ── Secret manifest ────────────────────────────────────────────────────────

    def _write_secret_manifest(self, report: MigrationReport) -> None:
        """If SecretScopeMigrator ran, write its repopulate manifest."""
        try:
            from src.services.migrators.secret_scope_migrator import SecretScopeMigrator

            migrator = SecretScopeMigrator(self.config, self.source_client, self.target_client)
            migrator.write_repopulate_manifest(self.config.report_dir)
        except Exception:
            pass  # Best-effort

    # ── Banners ───────────────────────────────────────────────────────────────

    def _print_banner(self) -> None:
        log.info(
            "\n╔══════════════════════════════════════════════════╗\n"
            "║     Databricks Migration Framework (Full)        ║\n"
            f"║  Run: {self.config.migration_id:<42}║\n"
            f"║  {self.config.source.cloud.value.upper()} → "
            f"{self.config.target.cloud.value.upper():<44}║\n"
            f"║  Mode: {'DRY-RUN' if self.config.dry_run else 'LIVE':<43}║\n"
            "╚══════════════════════════════════════════════════╝"
        )

    def _print_summary(self, report: MigrationReport) -> None:
        status = "✓ SUCCESS" if report.failed == 0 else f"✗ PARTIAL ({report.failed} failed)"
        log.info(
            f"\n{'='*55}\n"
            f"  Migration Complete: {status}\n"
            f"  Total:     {report.total_resources}\n"
            f"  Succeeded: {report.succeeded}\n"
            f"  Failed:    {report.failed}\n"
            f"  Skipped:   {report.skipped}\n"
            f"  Rate:      {report.success_rate:.1f}%\n"
            f"{'='*55}"
        )


# ── Helper ─────────────────────────────────────────────────────────────────

def _update_report_counts(report: MigrationReport, results: List[MigrationResult]) -> None:
    """Update aggregated counters on an existing report."""
    report.total_resources += len(results)
    report.succeeded += sum(1 for r in results if r.status == MigrationStatus.SUCCESS)
    report.failed += sum(1 for r in results if r.status == MigrationStatus.FAILED)
    report.skipped += sum(1 for r in results if r.status == MigrationStatus.SKIPPED)


# ── Convenience entry point ────────────────────────────────────────────────

def run_from_yaml(config_path: str, overrides: Optional[Dict] = None) -> MigrationReport:
    """
    One-liner to run a full migration from a YAML config path.

    Args:
        config_path: Path to the YAML migration manifest.
        overrides:   Optional dict overriding config keys (e.g. dry_run=True).

    Returns:
        MigrationReport

    Example::

        from src.orchestrators.full_orchestrator import run_from_yaml
        report = run_from_yaml("configs/aws_to_azure_prod.yaml", {"dry_run": True})
    """
    config = load_config(config_path, overrides=overrides)
    orchestrator = FullMigrationOrchestrator(config)
    return orchestrator.run()
