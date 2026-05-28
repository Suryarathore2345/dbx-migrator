# Databricks Notebook Execution Guide

## Upload the Framework

### Option A — Git Repos (recommended)
1. In your Databricks workspace: **Repos → Add Repo**
2. URL: `https://github.com/your-org/databricks-migration-framework.git`
3. Branch: `main`

The framework will appear at `/Repos/<username>/databricks-migration-framework/`

### Option B — Manual upload
Upload the `src/` folder to a workspace path, e.g. `/Shared/migration-framework/src/`

---

## Create a Secret Scope

Store credentials in a Databricks secret scope so no tokens appear in notebook cells.

```bash
# Using Databricks CLI
databricks secrets create-scope --scope databricks-migration-secret

databricks secrets put-secret \
  --scope databricks-migration-secret \
  --key source-host \
  --string-value "https://adb-1234567890.azuredatabricks.net"

databricks secrets put-secret \
  --scope databricks-migration-secret \
  --key source-token \
  --string-value "dapiXXXXXXXXXXXXXXXXXXXX"

databricks secrets put-secret \
  --scope databricks-migration-secret \
  --key target-host \
  --string-value "https://adb-0987654321.azuredatabricks.net"

databricks secrets put-secret \
  --scope databricks-migration-secret \
  --key target-token \
  --string-value "dapiYYYYYYYYYYYYYYYYYYYY"
```

---

## Run the Migration Notebook

1. Open `notebooks/wrappers/run_migration.py` in the workspace
2. Attach to a cluster (Python 3.10+, single-node or multi-node)
3. Set widgets:

| Widget | Example value |
|--------|--------------|
| `migration_id` | `alef-aws-to-azure-001` |
| `source_scope` | `databricks-migration-secret` |
| `target_scope` | `databricks-migration-secret` |
| `dry_run` | `true` (first run), then `false` |
| `resource_types` | `cluster,notebook,query,alert,dashboard` |
| `catalogs` | `main` |

4. **Run All Cells**

---

## Run as a Databricks Job

For automated / scheduled migration:

1. Create a new **Job** in the Databricks UI
2. **Task type**: Notebook
3. **Path**: `/Repos/<username>/databricks-migration-framework/notebooks/wrappers/run_migration`
4. **Parameters** (passed as notebook parameters):
   ```json
   {
     "migration_id":   "alef-prod-001",
     "dry_run":        "false",
     "resource_types": "cluster,notebook,query,dashboard",
     "catalogs":       "main"
   }
   ```
5. **Cluster**: Attach an existing all-purpose cluster, or define a job cluster

---

## Output Locations (Notebook)

| Output | Path |
|--------|------|
| Checkpoint | `/dbfs/tmp/migration_checkpoints/{migration_id}.json` |
| HTML report | `/dbfs/tmp/migration_reports/{migration_id}_*.html` |
| CSV report | `/dbfs/tmp/migration_reports/{migration_id}_*.csv` |
| JSON report | `/dbfs/tmp/migration_reports/{migration_id}_*.json` |
| Secret manifest | `/dbfs/tmp/migration_reports/secrets_to_repopulate.json` |

Download reports from DBFS using:
```python
# In a notebook cell
dbutils.fs.cp(
  "dbfs:/tmp/migration_reports/alef-prod-001_20240115_120000.html",
  "file:/tmp/report.html"
)
```

Or via the Databricks CLI:
```bash
databricks fs cp dbfs:/tmp/migration_reports/ ./reports/ --recursive
```

---

## Discovery Notebook

For a read-only inventory of the source workspace:

1. Open `notebooks/wrappers/discover_resources.py`
2. Set the `source_scope` widget
3. Run All Cells
4. A Spark DataFrame displays all discovered resources inline
5. CSV saved to `/dbfs/tmp/migration_inventory.csv`
