"""
src/utils/reporter.py
======================
Generates migration audit reports in JSON, CSV, and HTML formats.

Call ``Reporter.generate()`` after a migration run to produce all
configured formats in the report directory.
"""

from __future__ import annotations

import csv
import json
from datetime import datetime
from pathlib import Path
from typing import List

from src.models.migration import MigrationReport, MigrationResult, MigrationStatus
from src.utils.logging import get_logger

log = get_logger(__name__)

_HTML_TEMPLATE = """\
<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8"/>
  <title>Migration Report — {migration_id}</title>
  <style>
    body {{ font-family: Arial, sans-serif; margin: 2rem; background: #f9f9f9; }}
    h1 {{ color: #333; }}
    .summary {{ display: flex; gap: 2rem; margin: 1rem 0; }}
    .card {{ background: #fff; border-radius: 8px; padding: 1rem 2rem;
             box-shadow: 0 2px 6px rgba(0,0,0,.1); text-align: center; }}
    .card h2 {{ margin: 0; font-size: 2.5rem; }}
    .card p {{ margin: 0; color: #666; }}
    .success {{ color: #27ae60; }} .failed {{ color: #e74c3c; }}
    .skipped {{ color: #f39c12; }} .dry {{ color: #2980b9; }}
    table {{ width: 100%; border-collapse: collapse; margin-top: 1rem; }}
    th {{ background: #2c3e50; color: #fff; padding: 0.5rem 1rem; text-align: left; }}
    tr:nth-child(even) {{ background: #ecf0f1; }}
    td {{ padding: 0.4rem 1rem; font-size: 0.85rem; }}
    .status-SUCCESS {{ color: #27ae60; font-weight: bold; }}
    .status-FAILED {{ color: #e74c3c; font-weight: bold; }}
    .status-SKIPPED {{ color: #f39c12; }}
    .status-DRY_RUN {{ color: #2980b9; }}
  </style>
</head>
<body>
  <h1>Databricks Migration Report</h1>
  <p><b>Run ID:</b> {migration_id} &nbsp;|&nbsp;
     <b>Source:</b> {source_cloud} → <b>Target:</b> {target_cloud} &nbsp;|&nbsp;
     <b>Started:</b> {started_at} &nbsp;|&nbsp; <b>Duration:</b> {duration}
  </p>
  <div class="summary">
    <div class="card"><h2>{total}</h2><p>Total</p></div>
    <div class="card"><h2 class="success">{succeeded}</h2><p>Succeeded</p></div>
    <div class="card"><h2 class="failed">{failed}</h2><p>Failed</p></div>
    <div class="card"><h2 class="skipped">{skipped}</h2><p>Skipped</p></div>
    <div class="card"><h2>{success_rate:.1f}%</h2><p>Success Rate</p></div>
  </div>
  <table>
    <tr>
      <th>Resource Type</th><th>Resource Name</th><th>Status</th>
      <th>Duration (s)</th><th>Target ID</th><th>Error</th>
    </tr>
    {rows}
  </table>
</body>
</html>
"""

_ROW_TEMPLATE = """\
    <tr>
      <td>{resource_type}</td>
      <td>{resource_name}</td>
      <td class="status-{status}">{status}</td>
      <td>{duration:.1f}</td>
      <td>{target_id}</td>
      <td style="color:#e74c3c;max-width:300px;word-break:break-word;">{error}</td>
    </tr>"""


class Reporter:
    """
    Generates audit reports from a MigrationReport model.

    Usage::

        reporter = Reporter(report_dir="logs/reports", formats=["json","html","csv"])
        reporter.generate(report)
    """

    def __init__(self, report_dir: str = "logs/reports", formats: List[str] | None = None) -> None:
        self.report_dir = Path(report_dir)
        self.report_dir.mkdir(parents=True, exist_ok=True)
        self.formats = formats or ["json", "html", "csv"]

    def generate(self, report: MigrationReport) -> List[Path]:
        """Write all configured report formats; return list of file paths."""
        paths = []
        ts = datetime.utcnow().strftime("%Y%m%d_%H%M%S")
        stem = f"{report.migration_id}_{ts}"

        if "json" in self.formats:
            paths.append(self._write_json(report, stem))
        if "csv" in self.formats:
            paths.append(self._write_csv(report, stem))
        if "html" in self.formats:
            paths.append(self._write_html(report, stem))

        log.info(f"Reports written to: {[str(p) for p in paths]}")
        return paths

    def _write_json(self, report: MigrationReport, stem: str) -> Path:
        path = self.report_dir / f"{stem}.json"
        with path.open("w") as f:
            json.dump(report.model_dump(mode="json"), f, indent=2, default=str)
        return path

    def _write_csv(self, report: MigrationReport, stem: str) -> Path:
        path = self.report_dir / f"{stem}.csv"
        with path.open("w", newline="") as f:
            writer = csv.DictWriter(
                f,
                fieldnames=[
                    "resource_type", "resource_name", "status",
                    "target_resource_id", "duration_seconds", "error",
                    "started_at", "finished_at",
                ],
            )
            writer.writeheader()
            for r in report.results:
                writer.writerow({
                    "resource_type": r.resource_type.value,
                    "resource_name": r.resource_name,
                    "status": r.status.value,
                    "target_resource_id": r.target_resource_id or "",
                    "duration_seconds": f"{r.duration_seconds:.2f}" if r.duration_seconds else "",
                    "error": r.error or "",
                    "started_at": str(r.started_at),
                    "finished_at": str(r.finished_at),
                })
        return path

    def _write_html(self, report: MigrationReport, stem: str) -> Path:
        path = self.report_dir / f"{stem}.html"
        finished = report.finished_at or datetime.utcnow()
        duration = str(finished - report.started_at).split(".")[0]

        rows_html = "\n".join(
            _ROW_TEMPLATE.format(
                resource_type=r.resource_type.value,
                resource_name=r.resource_name,
                status=r.status.value,
                duration=r.duration_seconds or 0,
                target_id=r.target_resource_id or "—",
                error=r.error or "",
            )
            for r in report.results
        )

        html = _HTML_TEMPLATE.format(
            migration_id=report.migration_id,
            source_cloud=report.source_cloud.value,
            target_cloud=report.target_cloud.value,
            started_at=report.started_at.strftime("%Y-%m-%d %H:%M:%S UTC"),
            duration=duration,
            total=report.total_resources,
            succeeded=report.succeeded,
            failed=report.failed,
            skipped=report.skipped,
            success_rate=report.success_rate,
            rows=rows_html,
        )
        path.write_text(html, encoding="utf-8")
        return path

    def print_summary(self, report: MigrationReport) -> None:
        """Print a Rich-formatted summary table to the console."""
        try:
            from rich.console import Console
            from rich.table import Table

            console = Console()
            table = Table(title=f"Migration Summary — {report.migration_id}")
            table.add_column("Metric", style="cyan")
            table.add_column("Value", style="bold")
            table.add_row("Total resources", str(report.total_resources))
            table.add_row("Succeeded", f"[green]{report.succeeded}[/green]")
            table.add_row("Failed", f"[red]{report.failed}[/red]")
            table.add_row("Skipped", f"[yellow]{report.skipped}[/yellow]")
            table.add_row("Success rate", f"{report.success_rate:.1f}%")
            console.print(table)
        except ImportError:
            log.info(
                f"Summary: total={report.total_resources}, "
                f"succeeded={report.succeeded}, failed={report.failed}, "
                f"skipped={report.skipped}, rate={report.success_rate:.1f}%"
            )
