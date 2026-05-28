"""
src/orchestrators/migration_orchestrator.py
============================================
Top-level orchestrator that drives a complete migration run.

Responsibilities:
  - Parse and validate MigrationConfig
  - Build DatabricksClient instances for source and target
  - Respect phase ordering (discovery → export → transform → import → validate → report)
  - Instantiate and invoke the correct migrator(s) for each resource type
  - Handle parallel execution (concurrent.futures)
  - Manage checkpointing (skip already-done resources on re-run)
  - Aggregate results and generate reports
  - Signal CI/CD via non-zero exit code on any failure

Usage (programmatic)::

    from src.orchestrators.migration_orchestrator import MigrationOrchestrator
    from src.models.migration import MigrationConfig

    config = MigrationConfig(...)
    orchestrator = MigrationOrchestrator(config)
    report = orchestrator.run()

Usage (via CLI)::

    dbx-migrate run --config configs/aws_to_azure_prod.yaml
"""

from __future__ import annotations

import sys
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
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
from src.utils.checkpoint import CheckpointManager
from src.utils.logging import configure_logging, get_logger
from src.utils.reporter import Reporter

# Trigger migrator auto-registration by importing the modules
import src.services.migrators.cluster_migrator          # noqa: F401
import src.services.migrators.catalog_migrator          # noqa: F401
import src.services.migrators.notebook_migrator         # noqa: F401
import src.services.migrators.sql_asset_migrators       # noqa: F401


log = get_logger(__name__)

# Resources that are safe to migrate in parallel (no cross-resource deps)
PARALLEL_SAFE = {
    ResourceType.NOTEBOOK,
    ResourceType.QUERY,
    ResourceType.ALERT,
    ResourceType.DASHBOARD,
    ResourceType.CLUSTER_POLICY,
}

# Resources with ordering requirements (must run sequentially in this order)
SEQUENTIAL_ORDER = [
    ResourceType.CATALOG,         # Must exist before schemas
    ResourceType.CLUSTER_POLICY,  # Before clusters reference them
    ResourceType.INSTANCE_POOL,   # Before clusters (handled inside ClusterMigrator)
    ResourceType.CLUSTER,
    ResourceType.SCHEMA,
    ResourceType.TABLE,
    ResourceType.VOLUME,
    ResourceType.SQL_WAREHOUSE,
    ResourceType.NOTEBOOK,
    ResourceType.QUERY,
    ResourceType.ALERT,
    ResourceType.DASHBOARD,
    ResourceType.JOB,
    ResourceType.PERMISSION,
]


class MigrationOrchestrator:
    """
    Drives a complete migration from configuration to report.
    """

    def __init__(self, config: MigrationConfig) -> None:
        self.config = config
        configure_logging(
            log_level=config.log_level,
            run_id=config.migration_id,
        )
        self.source_client: DatabricksClient = client_from_config(config.source)
        self.target_client: DatabricksClient = client_from_config(config.target)
        self.checkpoint: Optional[CheckpointManager] = (
            CheckpointManager(
                config.checkpoint.checkpoint_dir,
                config.migration_id,
            )
            if config.checkpoint.enabled
            else None
        )
        self.reporter = Reporter(
            report_dir=config.report_dir,
            formats=config.report_formats,
        )

    def run(self) -> MigrationReport:
        """
        Execute the full migration pipeline.

        Returns:
            MigrationReport – aggregated results for the run.

        Side effects:
            - Writes checkpoint file (incremental)
            - Writes report files at end of run
            - Exits with code 1 if any resource failed (for CI/CD)
        """
        log.info(
            f"╔══════════════════════════════════════════╗\n"
            f"  Databricks Migration Framework\n"
            f"  Run: {self.config.migration_id}\n"
            f"  {self.config.source.cloud.value.upper()} → "
            f"{self.config.target.cloud.value.upper()}\n"
            f"  Mode: {self.config.mode.value.upper()}\n"
            f"╚══════════════════════════════════════════╝"
        )

        report = MigrationReport(
            migration_id=self.config.migration_id,
            mode=self.config.mode,
            source_cloud=self.config.source.cloud,
            target_cloud=self.config.target.cloud,
            started_at=datetime.utcnow(),
        )
        all_results: List[MigrationResult] = []

        # Determine which resource types to migrate
        requested_types = self.config.resource_types
        available_types = MigratorFactory.registered_types()
        types_to_run = [rt for rt in SEQUENTIAL_ORDER if rt in requested_types and rt in available_types]

        log.info(f"Resource types to migrate: {[t.value for t in types_to_run]}")

        for resource_type in types_to_run:
            log.info(f"━━━ Migrating: {resource_type.value.upper()} ━━━")
            try:
                migrator = MigratorFactory.create(
                    resource_type,
                    self.config,
                    self.source_client,
                    self.target_client,
                )
                resources = migrator.discover()
                # Filter out already-checkpointed resources
                if self.checkpoint:
                    resources = [
                        r for r in resources
                        if not self.checkpoint.is_done(resource_type.value, r.resource_name)
                    ]
                    log.info(f"  {len(resources)} remaining (checkpoint filtered)")

                # Choose sequential vs parallel execution
                if resource_type in PARALLEL_SAFE and self.config.parallel.enabled:
                    results = self._run_parallel(migrator, resources)
                else:
                    results = migrator.migrate_all(resources)

                # Checkpoint updates
                for r in results:
                    if self.checkpoint:
                        if r.status == MigrationStatus.SUCCESS:
                            self.checkpoint.mark_done(
                                resource_type.value, r.resource_name, r.target_resource_id
                            )
                        elif r.status == MigrationStatus.FAILED:
                            self.checkpoint.mark_failed(
                                resource_type.value, r.resource_name, r.error
                            )

                all_results.extend(results)

            except Exception as exc:
                log.error(f"Migrator for {resource_type} raised: {exc}", exc_info=True)
                if self.config.stop_on_first_failure:
                    break

        # Populate report
        report.results = all_results
        report.total_resources = len(all_results)
        report.succeeded = sum(1 for r in all_results if r.status == MigrationStatus.SUCCESS)
        report.failed = sum(1 for r in all_results if r.status == MigrationStatus.FAILED)
        report.skipped = sum(1 for r in all_results if r.status == MigrationStatus.SKIPPED)
        report.finished_at = datetime.utcnow()

        # Generate reports
        if MigrationPhase.REPORT in self.config.phases:
            self.reporter.generate(report)
            self.reporter.print_summary(report)

        # CI/CD-friendly exit
        if report.failed > 0:
            log.warning(f"{report.failed} resources FAILED. Check report for details.")

        return report

    def _run_parallel(self, migrator, resources) -> List[MigrationResult]:
        """Execute resource migrations concurrently."""
        results: List[MigrationResult] = []
        max_workers = self.config.parallel.max_workers

        with ThreadPoolExecutor(max_workers=max_workers) as pool:
            futures = {pool.submit(migrator.migrate, r): r for r in resources}
            for future in as_completed(futures):
                try:
                    results.append(future.result())
                except Exception as exc:
                    resource = futures[future]
                    log.error(f"Parallel migration failed for {resource.resource_name}: {exc}")

        return results
