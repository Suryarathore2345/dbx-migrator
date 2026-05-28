# Migration Runbook — Operations Guide

## Pre-Migration Checklist

### Source Workspace (AWS)
- [ ] PAT token has: `clusters`, `workspace`, `sql`, `unity-catalog` permissions
- [ ] Unity Catalog metastore attached and accessible
- [ ] Source workspace accessible from the migration runner (no IP allowlist issues)
- [ ] Run discovery: `make discover CONFIG=configs/aws_to_azure_prod.yaml`
- [ ] Review inventory CSV at `logs/migration_inventory.csv`

### Target Workspace (Azure)
- [ ] Workspace provisioned (Premium SKU for UC)
- [ ] PAT token has admin permissions
- [ ] Unity Catalog metastore attached
- [ ] External location created for ADLS (matching `storage_root` in config)
- [ ] Storage credential (Access Connector) configured
- [ ] SQL Warehouses created (migration framework will match by name)
- [ ] Same group names exist in Azure AD (for permission migration)

### Infrastructure
- [ ] ADLS containers exist and storage account is reachable
- [ ] Network connectivity between migration runner and both workspaces
- [ ] GitHub Secrets set: `SOURCE_*`, `TARGET_*` (see `.env.example`)

---

## Execution Steps

### Step 1: Dry Run
```bash
make dry-run CONFIG=configs/aws_to_azure_prod.yaml
```
Review output carefully. Check:
- No connectivity errors
- Node type mappings look correct
- Storage path conversions are correct

### Step 2: Selective Run (smoke test)
Migrate a small subset first:
```yaml
# configs/smoke_test.yaml
migration_id: smoke-test-001
resource_types: [cluster_policy, cluster]
catalogs: []
```
```bash
dbx-migrate run --config configs/smoke_test.yaml
```

### Step 3: Full Migration
```bash
dbx-migrate run --config configs/aws_to_azure_prod.yaml
```

### Step 4: Validate
```bash
dbx-migrate validate --config configs/aws_to_azure_prod.yaml --phase post
```

### Step 5: Review Reports
Open: `logs/reports/{migration_id}_*.html`

---

## Recovery Procedures

### Resume After Failure
The checkpoint file records every succeeded resource.
Simply re-run the same command — already-succeeded resources are skipped:
```bash
dbx-migrate run --config configs/aws_to_azure_prod.yaml
```

### Clear Checkpoint and Start Fresh
```bash
python -c "
from src.utils.checkpoint import CheckpointManager
ck = CheckpointManager('logs/checkpoints', 'YOUR_MIGRATION_ID')
ck.clear()
print('Checkpoint cleared')
"
```

### Rollback a Specific Resource Type
Resources are **not** auto-deleted unless `rollback_on_failure: true` in config.
For manual rollback:
```python
# Example: delete a cluster created by mistake
from src.api_clients.databricks_client import DatabricksClient
client = DatabricksClient(host="...", token="...")
client.post("/api/2.0/clusters/permanent-delete", {"cluster_id": "tgt-cluster-id"})
```

---

## Secret Values Repopulation

After migration, check `logs/reports/secrets_to_repopulate.json`.
For each scope and key listed, manually set the value in the target workspace:

```bash
# Databricks CLI
databricks secrets put-secret \
  --scope my-scope \
  --key my-key \
  --string-value "actual-secret-value"
```

Or via the Databricks UI: **Settings → Secrets → Secret Scopes**.

---

## Monitoring

### Log files
- `logs/runs/{migration_id}.log` — full execution log
- `logs/runs/{migration_id}.jsonl` — JSON log for aggregators

### Reports
- `logs/reports/{migration_id}.html` — visual dashboard
- `logs/reports/{migration_id}.csv` — spreadsheet
- `logs/reports/{migration_id}.json` — machine-readable

### Checkpoint status
```python
from src.utils.checkpoint import CheckpointManager
ck = CheckpointManager("logs/checkpoints", "my-migration-id")
print(ck.summary())
# {'total': 142, 'done': 138, 'failed': 4}
```

---

## Common Issues

| Error | Likely Cause | Fix |
|-------|-------------|-----|
| `AuthenticationError: 401` | Wrong token or expired PAT | Regenerate PAT with correct permissions |
| `APIError: 403 PERMISSION_DENIED` | Token lacks required permission | Add `clusters`, `sql`, `workspace` to PAT scope |
| `Node type not found` | Missing entry in `node_type_map` | Add mapping to config YAML |
| `Storage location invalid` | ADLS external location not configured | Create external location in target UC |
| `Catalog already exists` | Re-running migration | Normal — handled gracefully |
| `Rate limit (429)` | Too many API calls | Reduce `parallel.max_workers` in config |
| `Checkpoint corrupt` | Disk issue | Run `ck.clear()` and restart |

---

## Post-Migration Validation Queries

Run these SQL queries in the target workspace to verify data integrity:

```sql
-- Count tables per catalog
SELECT catalog_name, count(*) as table_count
FROM system.information_schema.tables
GROUP BY catalog_name
ORDER BY table_count DESC;

-- Verify external table locations are accessible
SELECT table_name, storage_location
FROM system.information_schema.tables
WHERE table_type = 'EXTERNAL'
  AND storage_location LIKE 'abfss://%'
LIMIT 20;

-- Check schemas migrated
SELECT catalog_name, schema_name
FROM system.information_schema.schemata
WHERE catalog_name = 'main'
ORDER BY schema_name;
```
