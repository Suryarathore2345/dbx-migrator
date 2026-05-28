# Databricks notebook source
# MAGIC %md
# MAGIC # Migration Framework — Discovery Notebook
# MAGIC
# MAGIC Scans the source workspace and produces a full inventory of all
# MAGIC migratable resources. No writes to the target workspace.
# MAGIC
# MAGIC **Output:** DataFrame displayed inline + saved to `/dbfs/tmp/migration_inventory.csv`

# COMMAND ----------

# MAGIC %pip install databricks-sdk pydantic pydantic-settings PyYAML tenacity loguru rich typer python-dotenv networkx
# MAGIC dbutils.library.restartPython()

# COMMAND ----------

import os
import sys
sys.path.insert(0, "/Workspace/Repos/migration-framework")

# ── Credentials ───────────────────────────────────────────────────────────
SOURCE_HOST  = dbutils.secrets.get(scope="databricks-migration-secret", key="source-host")
SOURCE_TOKEN = dbutils.secrets.get(scope="databricks-migration-secret", key="source-token")

# LOCAL TESTING:
# SOURCE_HOST  = "https://adb-xxxx.azuredatabricks.net"
# SOURCE_TOKEN = "dapiXXXXXXXXX"

os.environ["SOURCE_DATABRICKS_HOST"]  = SOURCE_HOST
os.environ["SOURCE_DATABRICKS_TOKEN"] = SOURCE_TOKEN

# COMMAND ----------

from src.api_clients.databricks_client import DatabricksClient
from src.core.registry import MigratorFactory
from src.models.migration import (
    MigrationConfig, MigrationMode, WorkspaceConfig, WorkspaceCredentials,
    ResourceType, CloudProvider
)

# Import migrators to trigger registration
import src.services.migrators.cluster_migrator
import src.services.migrators.catalog_migrator
import src.services.migrators.notebook_migrator
import src.services.migrators.sql_asset_migrators
import src.services.migrators.warehouse_migrator
import src.services.migrators.job_migrator

source_client = DatabricksClient(host=SOURCE_HOST, token=SOURCE_TOKEN)

# Dummy target (not used in discovery)
tgt_creds = WorkspaceCredentials(host="https://placeholder.azuredatabricks.net", token="placeholder")
src_creds = WorkspaceCredentials(host=SOURCE_HOST, token=SOURCE_TOKEN)

config = MigrationConfig(
    migration_id="discovery-run-001",
    mode=MigrationMode.FULL,
    dry_run=True,
    source=WorkspaceConfig(name="source", cloud=CloudProvider.AWS, credentials=src_creds),
    target=WorkspaceConfig(name="target", cloud=CloudProvider.AZURE, credentials=tgt_creds),
)

# COMMAND ----------

# ── Run discovery across all registered migrators ─────────────────────────
import pandas as pd

inventory_rows = []

for resource_type in MigratorFactory.registered_types():
    try:
        migrator = MigratorFactory.create(resource_type, config, source_client, source_client)
        resources = migrator.discover()
        for r in resources:
            inventory_rows.append({
                "resource_type": r.resource_type.value,
                "resource_id":   r.resource_id,
                "resource_name": r.resource_name,
                "full_name":     r.full_name or "",
            })
        print(f"  {resource_type.value}: {len(resources)} resources")
    except Exception as e:
        print(f"  {resource_type.value}: discovery failed – {e}")

# COMMAND ----------

# ── Display as Spark DataFrame ────────────────────────────────────────────
inventory_df = pd.DataFrame(inventory_rows)
display(spark.createDataFrame(inventory_df))

# COMMAND ----------

# ── Save inventory ────────────────────────────────────────────────────────
inventory_df.to_csv("/dbfs/tmp/migration_inventory.csv", index=False)
print(f"Inventory saved: {len(inventory_df)} resources → /dbfs/tmp/migration_inventory.csv")
print(f"\nSummary by type:")
print(inventory_df.groupby("resource_type").size().to_string())
