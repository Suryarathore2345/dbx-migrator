# GCP Databricks Migration Notes

## Status: Future Extension

GCP support is scaffolded via `src/adapters/gcp_adapter.py`.

## Planned work to enable GCP migrations

1. Add `gcp` to the `CloudProvider` enum in `src/models/migration.py`
2. Extend `CloudTransformer` with `gcp` direction handling
3. Flesh out `GCPTransformer` in `src/adapters/gcp_adapter.py` with real machine type mappings
4. Add GCS path conversion (`gs://bucket/path`) to `convert_storage_path()`
5. Add GCP-specific fields to `WorkspaceCredentials` (service account JSON)
6. Test with a real GCP Databricks workspace

## Machine type stubs (already in gcp_adapter.py)

| AWS | GCP |
|-----|-----|
| m5.xlarge | n2-standard-4 |
| r5.2xlarge | n2-highmem-8 |
| c5.xlarge | n2-highcpu-4 |

| Azure | GCP |
|-------|-----|
| Standard_D4s_v3 | n2-standard-4 |
| Standard_E8s_v3 | n2-highmem-8 |
