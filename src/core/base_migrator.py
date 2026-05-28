"""
src/core/base_migrator.py
==========================
Abstract base class that every resource migrator must implement.

Design:
  - Template Method Pattern: execute() defines the algorithm skeleton;
    subclasses override the individual steps.
  - Retry, dry-run, checkpoint, and audit logic live here so migrators
    never duplicate boilerplate.
  - All public methods return typed MigrationResult objects.
"""

from __future__ import annotations

import time
from abc import ABC, abstractmethod
from datetime import datetime
from typing import Any, Dict, List, Optional

from tenacity import (
    RetryError,
    retry,
    retry_if_exception_type,
    stop_after_attempt,
    wait_exponential,
)

from src.api_clients.databricks_client import DatabricksClient
from src.exceptions import MigrationError, ValidationError
from src.models.migration import (
    MigrationConfig,
    MigrationPhase,
    MigrationResult,
    MigrationStatus,
    ResourceDescriptor,
    ResourceType,
)
from src.utils.logging import get_logger


class BaseMigrator(ABC):
    """
    Abstract migrator for a specific ``ResourceType``.

    Subclasses must implement:
      - ``resource_type`` (class attribute)
      - ``discover()``
      - ``export()``
      - ``transform()``
      - ``import_resource()``
      - ``validate()``
      - ``rollback()``

    The public ``migrate()`` method orchestrates all phases and records results.
    """

    resource_type: ResourceType  # Override in every subclass

    def __init__(
        self,
        config: MigrationConfig,
        source_client: DatabricksClient,
        target_client: DatabricksClient,
    ) -> None:
        self.config = config
        self.source = source_client
        self.target = target_client
        self.log = get_logger(f"{self.__class__.__name__}")
        self._results: List[MigrationResult] = []

    # ── Abstract interface ────────────────────────────────────────────────────

    @abstractmethod
    def discover(self) -> List[ResourceDescriptor]:
        """
        Scan the source workspace and return all resources of this type.
        No writes to either workspace.
        """

    @abstractmethod
    def export(self, resource: ResourceDescriptor) -> Dict[str, Any]:
        """
        Fetch full metadata/content for a single resource from source.
        Returns a dict that is then passed to transform().
        """

    @abstractmethod
    def transform(
        self,
        raw_metadata: Dict[str, Any],
        resource: ResourceDescriptor,
    ) -> Dict[str, Any]:
        """
        Apply cloud-specific transformations to the exported metadata.
        E.g. AWS → Azure node type mapping, S3 → ADLS path conversion.
        Must be idempotent and side-effect-free.
        """

    @abstractmethod
    def import_resource(
        self,
        transformed: Dict[str, Any],
        resource: ResourceDescriptor,
    ) -> Dict[str, Any]:
        """
        Create / upsert the resource in the target workspace.
        Returns target response metadata.
        """

    @abstractmethod
    def validate(
        self,
        resource: ResourceDescriptor,
        target_metadata: Dict[str, Any],
    ) -> bool:
        """
        Compare source and target to confirm successful migration.
        Raises ValidationError if the comparison fails.
        """

    @abstractmethod
    def rollback(self, resource: ResourceDescriptor, target_metadata: Dict[str, Any]) -> None:
        """
        Attempt to delete / revert whatever was created in the target.
        Should be best-effort; log failures but do not raise.
        """

    # ── Orchestration ─────────────────────────────────────────────────────────

    def migrate(
        self,
        resource: ResourceDescriptor,
        phases: Optional[List[MigrationPhase]] = None,
    ) -> MigrationResult:
        """
        Run the full migration pipeline for a single resource.

        Args:
            resource: Discovered resource descriptor.
            phases:   Phases to execute (default: all from config).

        Returns:
            MigrationResult capturing outcome, timing, and error details.
        """
        phases = phases or self.config.phases
        started_at = datetime.utcnow()
        target_meta: Dict[str, Any] = {}

        result = MigrationResult(
            resource_type=self.resource_type,
            resource_id=resource.resource_id,
            resource_name=resource.resource_name,
            phase=MigrationPhase.EXPORT,
            status=MigrationStatus.IN_PROGRESS,
            started_at=started_at,
            dry_run=self.config.dry_run,
        )

        try:
            # EXPORT
            if MigrationPhase.EXPORT in phases:
                self.log.info(f"[EXPORT] {resource.resource_name}")
                raw = self._with_retry(self.export, resource)
                result.source_metadata = raw
            else:
                raw = resource.raw_metadata

            # TRANSFORM
            if MigrationPhase.TRANSFORM in phases:
                self.log.info(f"[TRANSFORM] {resource.resource_name}")
                transformed = self.transform(raw, resource)
            else:
                transformed = raw

            # IMPORT
            if MigrationPhase.IMPORT in phases:
                if self.config.dry_run:
                    self.log.info(f"[DRY-RUN] Would import: {resource.resource_name}")
                    result.status = MigrationStatus.DRY_RUN
                else:
                    self.log.info(f"[IMPORT] {resource.resource_name}")
                    target_meta = self._with_retry(self.import_resource, transformed, resource)
                    result.target_metadata = target_meta
                    result.target_resource_id = str(
                        target_meta.get("id") or target_meta.get("cluster_id") or ""
                    )

            # VALIDATE
            if MigrationPhase.VALIDATE in phases and not self.config.dry_run:
                self.log.info(f"[VALIDATE] {resource.resource_name}")
                self.validate(resource, target_meta)

            if result.status != MigrationStatus.DRY_RUN:
                result.status = MigrationStatus.SUCCESS
            self.log.success(f"✓ {resource.resource_name} ({self.resource_type})")

        except ValidationError as exc:
            result.status = MigrationStatus.FAILED
            result.error = f"Validation failed: {exc}"
            self.log.error(result.error)
            if self.config.rollback_on_failure:
                self._safe_rollback(resource, target_meta)

        except Exception as exc:  # noqa: BLE001
            result.status = MigrationStatus.FAILED
            result.error = str(exc)
            self.log.error(f"✗ {resource.resource_name}: {exc}")
            if self.config.rollback_on_failure:
                self._safe_rollback(resource, target_meta)

        finally:
            result.finished_at = datetime.utcnow()
            result.duration_seconds = (
                result.finished_at - started_at
            ).total_seconds()
            self._results.append(result)

        return result

    def migrate_all(
        self,
        resources: Optional[List[ResourceDescriptor]] = None,
    ) -> List[MigrationResult]:
        """
        Migrate all discovered resources of this type.

        Args:
            resources: Pre-supplied list; if None, ``discover()`` is called.

        Returns:
            List of MigrationResult for every resource.
        """
        if resources is None:
            self.log.info(f"Discovering {self.resource_type} resources …")
            resources = self.discover()
            self.log.info(f"Found {len(resources)} {self.resource_type} resources")

        results: List[MigrationResult] = []
        for resource in resources:
            result = self.migrate(resource)
            results.append(result)
            if self.config.stop_on_first_failure and not result.success:
                self.log.warning("stop_on_first_failure=True – aborting.")
                break

        return results

    # ── Internal helpers ──────────────────────────────────────────────────────

    def _with_retry(self, fn, *args, **kwargs):
        """
        Call fn(*args, **kwargs) with tenacity retry logic drawn from config.
        """
        rc = self.config.retry

        @retry(
            retry=retry_if_exception_type(Exception),
            stop=stop_after_attempt(rc.max_attempts),
            wait=wait_exponential(
                multiplier=rc.wait_seconds,
                max=rc.max_wait_seconds,
            ),
            reraise=True,
        )
        def _inner():
            return fn(*args, **kwargs)

        return _inner()

    def _safe_rollback(
        self,
        resource: ResourceDescriptor,
        target_meta: Dict[str, Any],
    ) -> None:
        """Attempt rollback; log but never propagate exceptions."""
        try:
            self.log.warning(f"[ROLLBACK] {resource.resource_name}")
            self.rollback(resource, target_meta)
        except Exception as exc:
            self.log.error(f"Rollback failed for {resource.resource_name}: {exc}")

    @property
    def results(self) -> List[MigrationResult]:
        """All results accumulated across migrate() calls."""
        return list(self._results)
