# Databricks notebook source
# MAGIC %md
# MAGIC # Databricks Migration Framework — Notebook Wrapper
# MAGIC
# MAGIC **Purpose:** Run the migration framework from within a Databricks notebook
# MAGIC (e.g. on the source or a utility cluster) without needing CLI access.
# MAGIC
# MAGIC **Usage:**
# MAGIC 1. Attach to any running cluster (Python 3.10+).
# MAGIC 2. Set the widget values below (or fill the `LOCAL_TESTING` block).
# MAGIC 3. Run All Cells.
# MAGIC
# MAGIC **Outputs:** Migration report files written to `/dbfs/tmp/migration_reports/`

# COMMAND ----------

# MAGIC %pip install databricks-sdk pydantic pydantic-settings PyYAML tenacity loguru rich typer python-dotenv networkx
# MAGIC dbutils.library.restartPython()

# COMMAND ----------

# ── Widgets (populated via Databricks job parameters or manually) ──────────
dbutils.widgets.text("migration_id",   "alef-aws-to-azure-001", "Migration Run ID")
dbutils.widgets.text("source_host",    "",  "Source Workspace Host")
dbutils.widgets.text("target_host",    "",  "Target Workspace Host")
dbutils.widgets.text("source_scope",   "databricks-migration-secret", "Source Secret Scope")
dbutils.widgets.text("target_scope",   "databricks-migration-secret", "Target Secret Scope")
dbutils.widgets.text("dry_run",        "true",  "Dry Run (true/false)")
dbutils.widgets.text("resource_types", "cluster,cluster_policy,notebook,query,alert,dashboard",
                     "Resource Types (comma-separated)")
dbutils.widgets.text("catalogs",       "main", "Catalogs to migrate (comma-separated, blank=all)")

# COMMAND ----------

import os

# ── Resolve credentials ────────────────────────────────────────────────────
SOURCE_HOST  = dbutils.widgets.get("source_host")  or \
               dbutils.secrets.get(scope=dbutils.widgets.get("source_scope"), key="source-host")
SOURCE_TOKEN = dbutils.secrets.get(scope=dbutils.widgets.get("source_scope"), key="source-token")

TARGET_HOST  = dbutils.widgets.get("target_host")  or \
               dbutils.secrets.get(scope=dbutils.widgets.get("target_scope"), key="target-host")
TARGET_TOKEN = dbutils.secrets.get(scope=dbutils.widgets.get("target_scope"), key="target-token")

# ── LOCAL TESTING BLOCK (NEVER commit real tokens) ─────────────────────────
# Uncomment and fill when testing locally without a secret scope:
#
# SOURCE_HOST  = "https://adb-1234567890.azuredatabricks.net"
# SOURCE_TOKEN = "dapiXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXX"
# TARGET_HOST  = "https://adb-0987654321.azuredatabricks.net"
# TARGET_TOKEN = "dapiYYYYYYYYYYYYYYYYYYYYYYYYYYYYYYYY"
# ──────────────────────────────────────────────────────────────────────────

os.environ["SOURCE_DATABRICKS_HOST"]  = SOURCE_HOST
os.environ["SOURCE_DATABRICKS_TOKEN"] = SOURCE_TOKEN
os.environ["TARGET_DATABRICKS_HOST"]  = TARGET_HOST
os.environ["TARGET_DATABRICKS_TOKEN"] = TARGET_TOKEN

print(f"Source: {SOURCE_HOST}")
print(f"Target: {TARGET_HOST}")

# COMMAND ----------

# ── Build config dict from widgets ─────────────────────────────────────────
resource_types_raw = dbutils.widgets.get("resource_types")
resource_types = [r.strip() for r in resource_types_raw.split(",") if r.strip()]

catalogs_raw = dbutils.widgets.get("catalogs")
catalogs = [c.strip() for c in catalogs_raw.split(",") if c.strip()] or None

dry_run = dbutils.widgets.get("dry_run").lower() == "true"
migration_id = dbutils.widgets.get("migration_id")

config_dict = {
    "migration_id": migration_id,
    "mode": "full",
    "dry_run": dry_run,
    "source": {
        "name": "aws-prod",
        "cloud": "aws",
        "credentials": {"host": SOURCE_HOST, "token": SOURCE_TOKEN},
        "storage_root": "s3://alef-bigdata-ireland",
    },
    "target": {
        "name": "azure-prod",
        "cloud": "azure",
        "credentials": {"host": TARGET_HOST, "token": TARGET_TOKEN},
        "storage_root": "abfss://alef-bigdata-production@dlsbgnprod.dfs.core.windows.net",
    },
    "resource_types": resource_types,
    "catalogs": catalogs,
    "node_type_map": {
        "m5.xlarge":       "Standard_D4s_v3",
        "m5.2xlarge":      "Standard_D8s_v3",
        "m5d.large":       "Standard_D2ds_v6",
        "m5d.xlarge":      "Standard_D4s_v3",
        "m5dn.large":      "Standard_D2ds_v6",
        "m5dn.xlarge":     "Standard_D4s_v3",
        "r5.2xlarge":      "Standard_E8s_v3",
        "c-fleet.xlarge":  "Standard_F4s_v2",
        "m-fleet.xlarge":  "Standard_D4s_v3",
        "rd-fleet.xlarge": "Standard_E4s_v4",
        "r-fleet.2xlarge": "Standard_E8s_v3",
        "i3.2xlarge":      "Standard_L8as_v3",
    },
    "schema_map": {
        "alefdatalakeproduction": "alefdw",
        "alefdatamonitoringprod": "monitoring",
    },
    "storage_map": {
        "alef-bigdata-ireland": "alef-bigdata-production",
    },
    "retry":      {"max_attempts": 3, "wait_seconds": 2.0, "max_wait_seconds": 30.0},
    "parallel":   {"enabled": True, "max_workers": 8},
    "checkpoint": {"enabled": True, "checkpoint_dir": "/dbfs/tmp/migration_checkpoints"},
    "report_formats": ["json", "html", "csv"],
    "report_dir": "/dbfs/tmp/migration_reports",
    "log_level": "INFO",
}

print("Config prepared:")
for k, v in config_dict.items():
    if k not in ("source", "target"):  # hide credentials
        print(f"  {k}: {v}")

# COMMAND ----------

# ── Run migration ──────────────────────────────────────────────────────────
import sys
sys.path.insert(0, "/Workspace/Repos/migration-framework")  # adjust path

from src.models.migration import MigrationConfig
from src.orchestrators.migration_orchestrator import MigrationOrchestrator

config = MigrationConfig(**config_dict)
orchestrator = MigrationOrchestrator(config)
report = orchestrator.run()

# COMMAND ----------

# ── Display summary ────────────────────────────────────────────────────────
print(f"\n{'='*60}")
print(f"Migration Report: {report.migration_id}")
print(f"Total:     {report.total_resources}")
print(f"Succeeded: {report.succeeded}")
print(f"Failed:    {report.failed}")
print(f"Skipped:   {report.skipped}")
print(f"Rate:      {report.success_rate:.1f}%")
print(f"{'='*60}")

if report.failed > 0:
    print("\nFailed resources:")
    for r in report.results:
        if r.status.value == "failed":
            print(f"  [{r.resource_type.value}] {r.resource_name}: {r.error}")

# COMMAND ----------

# ── Show report file paths ─────────────────────────────────────────────────
import os
report_dir = "/dbfs/tmp/migration_reports"
if os.path.exists(report_dir):
    files = sorted(os.listdir(report_dir))
    print("Report files:")
    for f in files:
        print(f"  /dbfs/tmp/migration_reports/{f}")
    # Display HTML report link
    html_files = [f for f in files if f.endswith(".html")]
    if html_files:
        print(f"\nOpen HTML report: {report_dir}/{html_files[-1]}")

# COMMAND ----------

# ── Raise if failures exist (useful in scheduled job context) ──────────────
if report.failed > 0:
    raise Exception(
        f"Migration completed with {report.failed} failures. "
        f"Check /dbfs/tmp/migration_reports for details."
    )

print("Migration completed successfully!")
