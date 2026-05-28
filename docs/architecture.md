# Architecture Deep-Dive

## Component Responsibilities

### `src/models/migration.py`
Single source of truth for all data shapes:
- `WorkspaceCredentials` — host + token (or OAuth fields)
- `WorkspaceConfig` — workspace + cloud metadata
- `MigrationConfig` — root config; parsed from YAML
- `ResourceDescriptor` — any discoverable resource
- `MigrationResult` — per-resource outcome
- `MigrationReport` — aggregated run summary

### `src/api_clients/databricks_client.py`
Low-level HTTP layer. Responsibilities:
- Bearer token injection
- HTTP retry via `urllib3.Retry`
- Rate-limit back-off (HTTP 429)
- Cursor pagination (`paginate()`)
- Offset pagination (`paginate_offset()`)
- `APIError`, `RateLimitError`, `AuthenticationError` raising

**Never contains business logic.** Only transports bytes.

### `src/core/base_migrator.py`
Abstract Template Method for all migrators:

```
migrate(resource)
  ├── export(resource)           → Dict (raw API response)
  ├── transform(raw, resource)   → Dict (cloud-adapted)
  ├── import_resource(tf, res)   → Dict (target response)
  └── validate(res, target_meta) → bool
```

Handles retry, dry-run skip, rollback trigger, result recording,
and timing — so subclasses contain ONLY business logic.

### `src/core/registry.py`
`@register` decorator pattern:
```python
@register
class ClusterMigrator(BaseMigrator):
    resource_type = ResourceType.CLUSTER
```
`MigratorFactory.create(ResourceType.CLUSTER, ...)` → instance

### `src/transformers/cloud_transformer.py`
Pure-function transformation library. All methods:
- Take a dict, return a dict
- Have **no side effects**
- Are independently unit-testable

Key methods:
- `convert_storage_path(path)` — S3 ↔ ADLS
- `map_node_type(node_type_id)` — EC2 ↔ Azure SKU
- `transform_cluster(cfg)` — full cluster dict rewrite
- `transform_cluster_policy(policy)` — embedded JSON rewrite
- `transform_table(meta)` — location path conversion
- `transform_volume(vol)` — location path conversion

### `src/orchestrators/migration_orchestrator.py`
Top-level driver. Algorithm:

```
for resource_type in SEQUENTIAL_ORDER:
    migrator = MigratorFactory.create(resource_type, ...)
    resources = migrator.discover()
    resources = [r for r not in checkpoint]
    if parallel_safe(resource_type):
        results = run_parallel(migrator, resources, max_workers)
    else:
        results = migrator.migrate_all(resources)
    update_checkpoint(results)
report = aggregate(all_results)
reporter.generate(report)
```

### `src/utils/checkpoint.py`
Persists `{resource_type}::{name}` → `{status, target_id}` to JSON.
Enables safe interruption and resumption.

### `src/utils/reporter.py`
Post-run report generation. Three formats:
- **JSON**: `report.model_dump()` — full fidelity
- **CSV**: flat tabular for spreadsheet analysis
- **HTML**: self-contained dashboard (no external dependencies)

### `src/validators/migration_validator.py`
Two-phase validation:
- **Pre-migration**: connectivity, permissions, config sanity
- **Post-migration**: count parity, name parity, existence checks

### `src/plugins/plugin_loader.py`
`importlib.import_module(path)` — the act of importing triggers `@register`.
No plugin API to implement beyond `BaseMigrator` + `resource_type`.

## Data Flow

```
YAML Config
    │
    ▼ config_loader.load_config()
MigrationConfig (Pydantic)
    │
    ▼ MigrationOrchestrator.__init__()
DatabricksClient(source), DatabricksClient(target)
    │
    ▼ for each resource_type:
    │
    ├── migrator.discover()
    │     └── source_client.get("/api/2.0/clusters/list")
    │         Returns: [ResourceDescriptor, ...]
    │
    ├── migrator.export(resource)
    │     └── source_client.get("/api/2.0/clusters/get?...")
    │         Returns: {raw API dict}
    │
    ├── migrator.transform(raw, resource)
    │     └── CloudTransformer.transform_cluster(raw)
    │         Returns: {cloud-adapted dict}
    │
    ├── migrator.import_resource(transformed, resource)
    │     └── target_client.post("/api/2.0/clusters/create", ...)
    │         Returns: {target response dict}
    │
    └── migrator.validate(resource, target_meta)
          └── target_client.get("/api/2.0/clusters/list")
              Raises: ValidationError if not found
```

## Sequence Diagram (simplified)

```
CLI          Orchestrator      MigratorFactory    ClusterMigrator    DatabricksClient
 │                │                  │                  │                  │
 │──run()─────────►│                  │                  │                  │
 │                │──create(CLUSTER)─►│                  │                  │
 │                │◄─ClusterMigrator──│                  │                  │
 │                │──discover()───────────────────────────►                 │
 │                │                                       │──GET /clusters──►│
 │                │                                       │◄─[clusters]──────│
 │                │◄──[ResourceDescriptors]────────────────│                  │
 │                │──migrate(resource)────────────────────►│                  │
 │                │                                       │──GET /clusters/get►│
 │                │                                       │──transform()─────►│
 │                │                                       │──POST /clusters───►│
 │                │                                       │──validate()──────►│
 │                │◄──MigrationResult──────────────────────│                  │
 │                │──report.generate()                    │                  │
 │◄─MigrationReport│                                      │                  │
```

## Error Handling Standards

```python
# In migrators: let exceptions propagate to BaseMigrator
def import_resource(self, transformed, resource):
    try:
        return self.target.post("/api/2.0/clusters/create", transformed)
    except APIError as exc:
        if "already exists" in exc.body.lower():
            return self._find_cluster_by_name(resource.resource_name)
        raise  # Let BaseMigrator catch and record

# In BaseMigrator: catch everything, record, optionally rollback
except Exception as exc:
    result.status = MigrationStatus.FAILED
    result.error = str(exc)
    if self.config.rollback_on_failure:
        self._safe_rollback(resource, target_meta)
```

## Coding Standards

- **Type hints**: all public functions and methods
- **Docstrings**: every public class and method
- **Pydantic v2**: all data models (no raw dicts for config)
- **Loguru**: `get_logger(__name__)` in every module
- **No hardcoded secrets**: `resolve_secret()` or env vars
- **Line length**: 100 characters (Black + ruff)
- **Test coverage**: ≥80% for `src/` (CI gate)
