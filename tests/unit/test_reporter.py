"""
tests/unit/test_reporter.py
============================
Tests for the Reporter (JSON, CSV, HTML output).
"""

from datetime import datetime
from pathlib import Path

import pytest

from src.models.migration import (
    CloudProvider, MigrationMode, MigrationPhase, MigrationReport,
    MigrationResult, MigrationStatus, ResourceType,
)
from src.utils.reporter import Reporter


def _make_report(tmp_path) -> tuple:
    results = [
        MigrationResult(
            resource_type=ResourceType.CLUSTER,
            resource_id="c1",
            resource_name="prod-cluster",
            phase=MigrationPhase.IMPORT,
            status=MigrationStatus.SUCCESS,
            target_resource_id="tgt-c1",
            duration_seconds=3.5,
            started_at=datetime(2024, 1, 1, 10, 0, 0),
            finished_at=datetime(2024, 1, 1, 10, 0, 3),
        ),
        MigrationResult(
            resource_type=ResourceType.NOTEBOOK,
            resource_id="nb1",
            resource_name="/Users/u/MyNotebook",
            phase=MigrationPhase.IMPORT,
            status=MigrationStatus.FAILED,
            error="404 Not Found",
            duration_seconds=1.0,
            started_at=datetime(2024, 1, 1, 10, 0, 5),
            finished_at=datetime(2024, 1, 1, 10, 0, 6),
        ),
    ]
    report = MigrationReport(
        migration_id="test-report-001",
        mode=MigrationMode.FULL,
        source_cloud=CloudProvider.AWS,
        target_cloud=CloudProvider.AZURE,
        started_at=datetime(2024, 1, 1, 10, 0, 0),
        finished_at=datetime(2024, 1, 1, 10, 5, 0),
        total_resources=2,
        succeeded=1,
        failed=1,
        results=results,
    )
    reporter = Reporter(report_dir=str(tmp_path / "reports"), formats=["json", "csv", "html"])
    return report, reporter


class TestReporter:

    def test_generates_all_formats(self, tmp_path):
        report, reporter = _make_report(tmp_path)
        paths = reporter.generate(report)
        assert len(paths) == 3
        suffixes = {p.suffix for p in paths}
        assert suffixes == {".json", ".csv", ".html"}

    def test_json_report_parseable(self, tmp_path):
        import json
        report, reporter = _make_report(tmp_path)
        paths = reporter.generate(report)
        json_path = next(p for p in paths if p.suffix == ".json")
        data = json.loads(json_path.read_text())
        assert data["migration_id"] == "test-report-001"
        assert data["succeeded"] == 1
        assert data["failed"] == 1
        assert len(data["results"]) == 2

    def test_csv_has_correct_headers(self, tmp_path):
        import csv
        report, reporter = _make_report(tmp_path)
        paths = reporter.generate(report)
        csv_path = next(p for p in paths if p.suffix == ".csv")
        with csv_path.open() as f:
            reader = csv.DictReader(f)
            headers = reader.fieldnames
        assert "resource_type" in headers
        assert "status" in headers
        assert "error" in headers

    def test_csv_row_count(self, tmp_path):
        import csv
        report, reporter = _make_report(tmp_path)
        paths = reporter.generate(report)
        csv_path = next(p for p in paths if p.suffix == ".csv")
        with csv_path.open() as f:
            rows = list(csv.DictReader(f))
        assert len(rows) == 2

    def test_html_contains_migration_id(self, tmp_path):
        report, reporter = _make_report(tmp_path)
        paths = reporter.generate(report)
        html_path = next(p for p in paths if p.suffix == ".html")
        html = html_path.read_text()
        assert "test-report-001" in html
        assert "prod-cluster" in html

    def test_success_rate(self):
        report = MigrationReport(
            migration_id="sr-test",
            mode=MigrationMode.FULL,
            source_cloud=CloudProvider.AWS,
            target_cloud=CloudProvider.AZURE,
            started_at=datetime.utcnow(),
            total_resources=10,
            succeeded=8,
            failed=2,
        )
        assert report.success_rate == 80.0

    def test_zero_resources_success_rate(self):
        report = MigrationReport(
            migration_id="zero",
            mode=MigrationMode.FULL,
            source_cloud=CloudProvider.AWS,
            target_cloud=CloudProvider.AZURE,
            started_at=datetime.utcnow(),
        )
        assert report.success_rate == 0.0
