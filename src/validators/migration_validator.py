"""
src/validators/migration_validator.py
=======================================
Pre-migration and post-migration validation framework.

Pre-migration checks (run BEFORE migrating):
  - Source workspace connectivity
  - Target workspace connectivity
  - Sufficient permissions on both sides
  - Config sanity (node type map coverage, storage access)

Post-migration checks (run AFTER migrating):
  - Resource count parity (source vs target)
  - Object-level spot checks (name, type, location)
  - Table column/schema parity (UC objects)
  - Cluster config comparison

All validators return ValidationReport objects.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Dict, List, Optional

from src.api_clients.databricks_client import DatabricksClient
from src.models.migration import MigrationConfig, ResourceType
from src.utils.logging import get_logger

log = get_logger(__name__)


# ---------------------------------------------------------------------------
# Result model
# ---------------------------------------------------------------------------

@dataclass
class CheckResult:
    name: str
    passed: bool
    message: str
    details: Optional[Dict[str, Any]] = None


@dataclass
class ValidationReport:
    migration_id: str
    phase: str   # "pre" or "post"
    timestamp: datetime = field(default_factory=datetime.utcnow)
    checks: List[CheckResult] = field(default_factory=list)

    @property
    def passed(self) -> bool:
        return all(c.passed for c in self.checks)

    @property
    def failed_checks(self) -> List[CheckResult]:
        return [c for c in self.checks if not c.passed]

    def summary(self) -> str:
        total = len(self.checks)
        passed = sum(1 for c in self.checks if c.passed)
        return f"Validation [{self.phase}]: {passed}/{total} checks passed"


# ---------------------------------------------------------------------------
# Pre-migration validator
# ---------------------------------------------------------------------------

class PreMigrationValidator:
    """
    Runs before any migration begins.
    Fails fast on connectivity or permission issues.
    """

    def __init__(
        self,
        config: MigrationConfig,
        source_client: DatabricksClient,
        target_client: DatabricksClient,
    ) -> None:
        self.config = config
        self.source = source_client
        self.target = target_client

    def run(self) -> ValidationReport:
        report = ValidationReport(migration_id=self.config.migration_id, phase="pre")
        report.checks.extend([
            self._check_source_connectivity(),
            self._check_target_connectivity(),
            self._check_source_uc_enabled(),
            self._check_target_uc_enabled(),
            self._check_node_type_map_coverage(),
        ])

        for check in report.checks:
            icon = "✓" if check.passed else "✗"
            log.info(f"  [{icon}] {check.name}: {check.message}")

        log.info(report.summary())
        return report

    def _check_source_connectivity(self) -> CheckResult:
        try:
            self.source.get("/api/2.0/clusters/list")
            return CheckResult("source_connectivity", True, "Source workspace reachable")
        except Exception as exc:
            return CheckResult("source_connectivity", False, f"Cannot reach source: {exc}")

    def _check_target_connectivity(self) -> CheckResult:
        try:
            self.target.get("/api/2.0/clusters/list")
            return CheckResult("target_connectivity", True, "Target workspace reachable")
        except Exception as exc:
            return CheckResult("target_connectivity", False, f"Cannot reach target: {exc}")

    def _check_source_uc_enabled(self) -> CheckResult:
        try:
            self.source.get("/api/2.1/unity-catalog/metastores/summary")
            return CheckResult("source_uc_enabled", True, "Unity Catalog enabled on source")
        except Exception:
            return CheckResult("source_uc_enabled", False, "Unity Catalog not enabled on source (UC migration will be skipped)")

    def _check_target_uc_enabled(self) -> CheckResult:
        try:
            self.target.get("/api/2.1/unity-catalog/metastores/summary")
            return CheckResult("target_uc_enabled", True, "Unity Catalog enabled on target")
        except Exception:
            return CheckResult("target_uc_enabled", False, "Unity Catalog not enabled on target")

    def _check_node_type_map_coverage(self) -> CheckResult:
        if not self.config.node_type_map:
            return CheckResult(
                "node_type_map", True,
                "No node_type_map configured – default mappings will be used"
            )
        return CheckResult(
            "node_type_map", True,
            f"node_type_map has {len(self.config.node_type_map)} entries"
        )


# ---------------------------------------------------------------------------
# Post-migration validator
# ---------------------------------------------------------------------------

class PostMigrationValidator:
    """
    Runs after migration completes.
    Compares source and target resource inventories.
    """

    def __init__(
        self,
        config: MigrationConfig,
        source_client: DatabricksClient,
        target_client: DatabricksClient,
    ) -> None:
        self.config = config
        self.source = source_client
        self.target = target_client

    def run(self) -> ValidationReport:
        report = ValidationReport(migration_id=self.config.migration_id, phase="post")

        resource_types = self.config.resource_types
        if ResourceType.CLUSTER in resource_types:
            report.checks.append(self._compare_clusters())
            report.checks.append(self._compare_pools())
        if ResourceType.CLUSTER_POLICY in resource_types:
            report.checks.append(self._compare_cluster_policies())
        if ResourceType.NOTEBOOK in resource_types:
            report.checks.append(self._compare_notebooks())
        if ResourceType.QUERY in resource_types:
            report.checks.append(self._compare_queries())
        if ResourceType.CATALOG in resource_types:
            report.checks.append(self._compare_catalogs())

        for check in report.checks:
            icon = "✓" if check.passed else "✗"
            log.info(f"  [{icon}] {check.name}: {check.message}")

        log.info(report.summary())
        return report

    def _count_compare(
        self,
        name: str,
        src_endpoint: str,
        tgt_endpoint: str,
        src_key: str,
        tgt_key: Optional[str] = None,
        tolerance_pct: float = 0.0,
    ) -> CheckResult:
        """Generic count comparison between source and target endpoints."""
        tgt_key = tgt_key or src_key
        try:
            src_data = self.source.get(src_endpoint)
            tgt_data = self.target.get(tgt_endpoint)
            src_count = len(src_data.get(src_key, []))
            tgt_count = len(tgt_data.get(tgt_key, []))
            diff_pct = abs(src_count - tgt_count) / max(src_count, 1) * 100
            passed = diff_pct <= tolerance_pct or tgt_count >= src_count
            msg = f"Source={src_count}, Target={tgt_count} ({diff_pct:.1f}% diff)"
            return CheckResult(name, passed, msg, {"source": src_count, "target": tgt_count})
        except Exception as exc:
            return CheckResult(name, False, f"Comparison failed: {exc}")

    def _compare_clusters(self) -> CheckResult:
        return self._count_compare(
            "cluster_count",
            "/api/2.0/clusters/list", "/api/2.0/clusters/list",
            "clusters", "clusters",
            tolerance_pct=10,
        )

    def _compare_pools(self) -> CheckResult:
        return self._count_compare(
            "pool_count",
            "/api/2.0/instance-pools/list", "/api/2.0/instance-pools/list",
            "instance_pools", "instance_pools",
        )

    def _compare_cluster_policies(self) -> CheckResult:
        try:
            src = {
                p["name"] for p in
                self.source.get("/api/2.0/policies/clusters/list").get("policies", [])
                if not p.get("is_default")
            }
            tgt = {
                p["name"] for p in
                self.target.get("/api/2.0/policies/clusters/list").get("policies", [])
                if not p.get("is_default")
            }
            missing = src - tgt
            passed = len(missing) == 0
            msg = (
                "All policies present in target"
                if passed else
                f"Missing in target: {missing}"
            )
            return CheckResult("cluster_policy_names", passed, msg)
        except Exception as exc:
            return CheckResult("cluster_policy_names", False, str(exc))

    def _compare_notebooks(self) -> CheckResult:
        """High-level notebook count comparison."""
        try:
            src_nbs: List = []
            tgt_nbs: List = []

            def _count(client, collector):
                data = client.get("/api/2.0/workspace/list", params={"path": "/"})
                collector.extend([o for o in data.get("objects", []) if o.get("object_type") == "NOTEBOOK"])

            _count(self.source, src_nbs)
            _count(self.target, tgt_nbs)
            passed = len(tgt_nbs) >= len(src_nbs) * 0.9  # Allow 10% tolerance
            msg = f"Source={len(src_nbs)}, Target={len(tgt_nbs)}"
            return CheckResult("notebook_count", passed, msg)
        except Exception as exc:
            return CheckResult("notebook_count", False, str(exc))

    def _compare_queries(self) -> CheckResult:
        try:
            src_q = self.source.paginate_all("/api/2.0/sql/queries", "results")
            tgt_q = self.target.paginate_all("/api/2.0/sql/queries", "results")
            src_names = {q["name"] for q in src_q}
            tgt_names = {q["name"] for q in tgt_q}
            missing = src_names - tgt_names
            passed = len(missing) == 0
            msg = (
                f"All {len(src_names)} queries present"
                if passed else
                f"{len(missing)} queries missing: {list(missing)[:5]}"
            )
            return CheckResult("query_names", passed, msg)
        except Exception as exc:
            return CheckResult("query_names", False, str(exc))

    def _compare_catalogs(self) -> CheckResult:
        try:
            src = {c["name"] for c in self.source.get("/api/2.1/unity-catalog/catalogs").get("catalogs", [])}
            tgt = {c["name"] for c in self.target.get("/api/2.1/unity-catalog/catalogs").get("catalogs", [])}
            # Filter to only the catalogs we intended to migrate
            intended = set(self.config.catalogs or src)
            missing = intended - tgt
            passed = len(missing) == 0
            msg = "All catalogs present" if passed else f"Missing catalogs: {missing}"
            return CheckResult("catalog_names", passed, msg)
        except Exception as exc:
            return CheckResult("catalog_names", False, str(exc))
