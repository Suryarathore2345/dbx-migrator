# AWS → Azure Migration Notes

## Pre-requisites on Azure side

1. **Provision workspace** using `ci_cd/terraform/databricks_workspace.tf`
2. **Attach Unity Catalog metastore** to the new workspace
3. **Create External Location** using `templates/catalog/external_location_template.sql`
4. **Create SQL Warehouses** (same names as source) — the framework matches by name
5. **Configure Azure AD groups** matching source workspace group names

## Key Transformations Applied

| AWS Object | Azure Equivalent | Framework Action |
|------------|-----------------|-----------------|
| EC2 node types | Azure VM SKUs | `node_type_map` in config |
| `aws_attributes` | `azure_attributes` | Stripped/replaced by `CloudTransformer` |
| `s3://bucket/path` | `abfss://container@account.dfs.core.windows.net/path` | `convert_storage_path()` |
| Instance Profile ARN | Access Connector | Metadata note only — manual IAM step |
| Custom tag `OrcaScan` | (removed) | Filtered by transformer |
| AWS Secret Scope | Databricks/AKV Scope | Structure migrated; values need re-population |

## Recommended Migration Order

```
1. cluster_policy   — policies before clusters
2. instance_pool    — pools before clusters (auto-handled by ClusterMigrator)
3. cluster          — includes pool dependency resolution
4. sql_warehouse    — needed before queries/alerts
5. catalog          — UC hierarchy: catalog → schema → table → volume
6. notebook         — recursive workspace export/import
7. query            — warehouse ID remapped by name
8. alert            — query ID remapped by name
9. dashboard        — Lakeview dashboards
10. job             — cluster ID remapped
11. secret_scope    — scope structure; values need manual re-population
12. permission      — run last (all objects must exist first)
```

## Post-Migration Steps

- Re-populate secret values (see `logs/reports/secrets_to_repopulate.json`)
- Re-configure instance profiles / access connectors for storage
- Test a sample of notebooks / jobs manually
- Run SQL validation queries from `docs/runbook.md`
