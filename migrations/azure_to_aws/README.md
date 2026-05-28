# Azure → AWS Migration Notes

## Pre-requisites on AWS side

1. **Provision AWS Databricks workspace** (E2 architecture)
2. **Attach Unity Catalog metastore** with S3-backed storage
3. **Create S3 bucket** and configure Unity Catalog External Location
4. **Create IAM instance profile** for S3 access
5. **Create SQL Warehouses** (same names as source Azure workspace)

## Key Transformations Applied

| Azure Object | AWS Equivalent | Framework Action |
|--------------|---------------|-----------------|
| Azure VM SKUs | EC2 Instance Types | `node_type_map` (reverse) in config |
| `azure_attributes` | `aws_attributes` | Stripped/replaced by `CloudTransformer` |
| `abfss://container@account.dfs.../path` | `s3://bucket/path` | `convert_storage_path()` |
| Access Connector | Instance Profile | Metadata note only |
| AKV Secret Scope | Databricks Secret Scope | Structure migrated; values need re-population |

## Config to use

```bash
dbx-migrate run --config configs/azure_to_aws_prod.yaml
```
