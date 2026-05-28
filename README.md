# Databricks Migration Framework

**Production-grade, metadata-driven, cloud-agnostic Databricks workspace migration engine.**

Supports **AWS Databricks ↔ Azure Databricks** with extensibility for GCP. Fully generic — works for any workspace-to-workspace migration regardless of organisation.

---

## Table of Contents

- [Architecture Overview](#architecture-overview)
- [Folder Structure](#folder-structure)
- [Quick Start](#quick-start)
- [Configuration](#configuration)
- [CLI Reference](#cli-reference)
- [Resource Migrators](#resource-migrators)
- [Cloud Difference Handling](#cloud-difference-handling)
- [Execution Modes](#execution-modes)
- [Checkpointing & Resumability](#checkpointing--resumability)
- [Reporting](#reporting)
- [Plugin System](#plugin-system)
- [CI/CD Integration](#cicd-integration)
- [Notebook Execution](#notebook-execution)
- [Testing](#testing)
- [Security](#security)
- [Future Roadmap](#future-roadmap)

---

## Architecture Overview

```
┌─────────────────────────────────────────────────────────────────┐
│                     CLI / Notebook Wrapper                       │
│              dbx-migrate run --config config.yaml               │
└────────────────────────┬────────────────────────────────────────┘
                         │
                         ▼
┌─────────────────────────────────────────────────────────────────┐
│                   MigrationOrchestrator                          │
│  Phases: Discovery → Export → Transform → Import → Validate      │
│  Parallel execution │ Checkpointing │ Reporting                  │
└──────────┬──────────────────────────────────────┬───────────────┘
           │                                      │
           ▼                                      ▼
┌──────────────────────┐              ┌───────────────────────────┐
│   MigratorFactory    │              │    CloudTransformer        │
│   (Registry/Factory) │              │  node_type_map             │
│                      │              │  s3 ↔ adls conversion      │
│  ClusterMigrator     │              │  policy JSON rewriting      │
│  CatalogMigrator     │              └───────────────────────────┘
│  NotebookMigrator    │
│  QueryMigrator       │              ┌───────────────────────────┐
│  AlertMigrator       │              │    DatabricksClient        │
│  DashboardMigrator   │◄────────────►│  Retry │ Pagination       │
│  ClusterPolicyMig.   │              │  Rate-limit handling       │
│  SQLWarehouseMig.    │              └───────────────────────────┘
│  JobMigrator         │
│  PermissionMigrator  │              ┌───────────────────────────┐
│  RepoMigrator (plgn) │              │    CheckpointManager       │
└──────────────────────┘              │  Resume from failure       │
                                      └───────────────────────────┘
           │
           ▼
┌─────────────────────────────────────────────────────────────────┐
│                      Reporter                                    │
│              JSON │ CSV │ HTML audit report                      │
└─────────────────────────────────────────────────────────────────┘
```

### Design Principles

| Principle | Implementation |
|-----------|---------------|
| **SOLID** | Abstract `BaseMigrator`, single-responsibility migrators, registry DI |
| **Template Method** | `BaseMigrator.migrate()` skeleton; subclasses implement steps |
| **Registry + Factory** | `@register` decorator; `MigratorFactory.create()` |
| **Adapter Pattern** | `CloudTransformer` adapts AWS↔Azure configs |
| **Plugin Architecture** | `PluginLoader` for third-party migrators |
| **Config-driven** | YAML manifests drive every aspect of execution |

---

## Folder Structure

```
databricks-migration-framework/
│
├── src/
│   ├── api_clients/          # REST API clients (DatabricksClient)
│   ├── cli/                  # Typer CLI entrypoint
│   ├── core/                 # BaseMigrator, Registry, Factory
│   ├── exceptions/           # Typed exception hierarchy
│   ├── models/               # Pydantic v2 data models
│   ├── orchestrators/        # MigrationOrchestrator (top-level driver)
│   ├── plugins/              # PluginLoader
│   ├── services/
│   │   └── migrators/        # Resource-specific migrators
│   │       ├── cluster_migrator.py
│   │       ├── catalog_migrator.py
│   │       ├── notebook_migrator.py
│   │       ├── sql_asset_migrators.py   # Query, Alert, Dashboard, Policy
│   │       ├── warehouse_migrator.py
│   │       ├── job_migrator.py
│   │       └── permission_migrator.py
│   ├── transformers/         # CloudTransformer (AWS↔Azure mappings)
│   ├── utils/
│   │   ├── checkpoint.py     # Resumable migration state
│   │   ├── config_loader.py  # YAML → MigrationConfig
│   │   ├── dependency_resolver.py  # NetworkX DAG ordering
│   │   ├── logging.py        # Loguru setup
│   │   ├── reporter.py       # JSON/CSV/HTML report generation
│   │   └── settings.py       # Pydantic settings + secret resolver
│   └── validators/           # Pre/post migration validation
│
├── configs/
│   ├── aws_to_azure_prod.yaml
│   └── azure_to_aws_prod.yaml
│
├── migrations/               # Per-run migration manifests (generated)
├── manifests/                # Saved discovery manifests
├── notebooks/
│   └── wrappers/             # Databricks notebook wrappers
│       ├── run_migration.py
│       └── discover_resources.py
│
├── plugins/                  # Third-party / org-specific migrators
│   └── repo_migrator.py
│
├── tests/
│   ├── unit/                 # Pure unit tests (no API calls)
│   └── integration/          # HTTP-mocked integration tests
│
├── ci_cd/
│   └── github_actions/
│       └── migration.yml
│
├── scripts/
│   └── bootstrap.sh
│
├── docs/                     # Extended documentation
├── logs/                     # Runtime logs, reports, checkpoints
├── .env.example
├── Makefile
└── pyproject.toml
```

---

## Quick Start

### 1. Install

```bash
# Clone and bootstrap
git clone https://github.com/your-org/databricks-migration-framework.git
cd databricks-migration-framework
bash scripts/bootstrap.sh
```

### 2. Configure credentials

```bash
cp .env.example .env
# Edit .env with real workspace URLs and tokens
```

### 3. Dry run (safe — no writes to target)

```bash
make dry-run CONFIG=configs/aws_to_azure_prod.yaml
```

### 4. Discover what will be migrated

```bash
make discover CONFIG=configs/aws_to_azure_prod.yaml
```

### 5. Live migration

```bash
make migrate CONFIG=configs/aws_to_azure_prod.yaml
```

---

## Configuration

All migration behaviour is driven by a YAML manifest. Environment variable substitution is supported using `${VAR_NAME}` syntax.

```yaml
migration_id: my-run-001
mode: full            # full | selective | dry_run | plan
dry_run: false

source:
  name: aws-prod
  cloud: aws
  credentials:
    host: ${SOURCE_DATABRICKS_HOST}
    token: ${SOURCE_DATABRICKS_TOKEN}

target:
  name: azure-prod
  cloud: azure
  credentials:
    host: ${TARGET_DATABRICKS_HOST}
    token: ${TARGET_DATABRICKS_TOKEN}

resource_types: [catalog, cluster_policy, cluster, notebook, query, alert, dashboard]

node_type_map:
  m5.xlarge: Standard_D4s_v3
  r5.2xlarge: Standard_E8s_v3

schema_map:
  alefdatalakeproduction: alefdw

storage_map:
  alef-bigdata-ireland: alef-bigdata-production
```

### Secret Backends

| Backend | `SECRET_BACKEND` | Notes |
|---------|-----------------|-------|
| Environment variables | `env` | Default; works with `.env` file |
| Azure Key Vault | `azure_kv` | Set `AZURE_KEY_VAULT_URL` |
| AWS Secrets Manager | `aws_sm` | Uses boto3 |
| Databricks Secret Scope | `databricks` | Notebook runtime only |

---

## CLI Reference

```bash
# Full migration
dbx-migrate run --config configs/aws_to_azure_prod.yaml

# Dry run (no writes)
dbx-migrate run --config configs/aws_to_azure_prod.yaml --dry-run

# Abort on first failure
dbx-migrate run --config configs/aws_to_azure_prod.yaml --stop-on-failure

# Discover source resources
dbx-migrate discover --config configs/aws_to_azure_prod.yaml

# Filter by resource type
dbx-migrate discover --config configs/aws_to_azure_prod.yaml --type cluster

# Generate starter config
dbx-migrate init --output configs/my_migration.yaml
```

---

## Resource Migrators

| Migrator | Resource | Notes |
|----------|----------|-------|
| `ClusterMigrator` | Clusters + Pools | Pools migrated first; node type remapped |
| `ClusterPolicyMigrator` | Cluster Policies | Rewrites embedded JSON |
| `CatalogMigrator` | UC Catalogs → Schemas → Tables → Volumes | Full hierarchy walk |
| `NotebookMigrator` | Notebooks | Recursive workspace tree |
| `SQLWarehouseMigrator` | SQL Warehouses | Builds warehouse ID map for queries |
| `QueryMigrator` | SQL Queries | Remaps warehouse IDs by name |
| `AlertMigrator` | Alerts | Remaps query IDs |
| `DashboardMigrator` | Lakeview Dashboards | Full serialised model preserved |
| `JobMigrator` | Workflows | Remaps cluster and node type references |
| `PermissionMigrator` | ACLs | Run last; requires all objects present |
| `RepoMigrator` *(plugin)* | Git Repos | Remote URL preserved as-is |

---

## Cloud Difference Handling

| AWS Concept | Azure Equivalent | Framework Handling |
|-------------|-----------------|-------------------|
| EC2 Instance Types | Azure VM SKUs | `node_type_map` in config |
| `aws_attributes` | `azure_attributes` | Stripped/added by `CloudTransformer` |
| S3 paths `s3://` | ADLS paths `abfss://` | `convert_storage_path()` |
| Instance Profile | Access Connector | Annotation only (manual IAM step) |
| AWS Secrets Manager | Azure Key Vault | `SECRET_BACKEND` config |
| IAM Role ARN | Managed Identity | Storage credentials (manual) |
| Custom tag `OrcaScan` | N/A | Stripped automatically |

---

## Execution Modes

| Mode | Writes to Target | Notes |
|------|-----------------|-------|
| `full` | Yes | All resources of configured types |
| `selective` | Yes | Only resources in `include_resources` list |
| `dry_run` | **No** | Simulates all phases; logs what would happen |
| `plan` | No | Prints ordered resource list and exits |

---

## Checkpointing & Resumability

Every successfully migrated resource is recorded in a checkpoint file:
`logs/checkpoints/{migration_id}.json`

On re-run, already-succeeded resources are **skipped automatically**. This means long migrations can be safely interrupted and resumed.

```bash
# Resume a failed migration (re-runs only failed/pending resources)
dbx-migrate run --config configs/aws_to_azure_prod.yaml
```

---

## Reporting

Three report formats are generated after each run:

- `logs/reports/{run_id}.json` — machine-readable full report
- `logs/reports/{run_id}.csv` — spreadsheet-friendly summary
- `logs/reports/{run_id}.html` — visual dashboard with success/failure metrics

---

## Plugin System

Add custom migrators without modifying framework source:

```python
# plugins/my_migrator.py
from src.core.base_migrator import BaseMigrator
from src.core.registry import register
from src.models.migration import ResourceType

@register
class MyCustomMigrator(BaseMigrator):
    resource_type = ResourceType.JOB  # or a custom type
    ...
```

```yaml
# In your config YAML
plugins:
  - plugins.my_migrator
```

---

## CI/CD Integration

```yaml
# .github/workflows/migration.yml (see ci_cd/github_actions/)
# Secrets required:
#   SOURCE_DATABRICKS_HOST, SOURCE_DATABRICKS_TOKEN
#   TARGET_DATABRICKS_HOST, TARGET_DATABRICKS_TOKEN
```

Pipeline stages:
1. **Unit tests** — always runs on push
2. **Dry run** — validates config + connectivity
3. **Live migration** — manual trigger, non-dry-run only
4. **Validation** — post-migration count/name parity checks

---

## Notebook Execution

For environments without CLI access, use the provided notebook wrappers:

| Notebook | Purpose |
|----------|---------|
| `notebooks/wrappers/run_migration.py` | Full migration via widgets |
| `notebooks/wrappers/discover_resources.py` | Source inventory as DataFrame |

---

## Testing

```bash
# All tests
make test

# Unit only (fast, no network)
make test-unit

# Integration (HTTP-mocked)
make test-int

# With coverage
poetry run pytest tests/ --cov=src --cov-report=html
```

---

## Security

- **Never commit** real tokens to source control
- Use `.env` locally (`.gitignore` it)
- Use GitHub Secrets / Azure Key Vault / Databricks Secret Scopes in CI/CD
- PATs are minimum-scope (Cluster, Workspace, SQL, UC access only)
- `resolve_secret()` in `settings.py` centralises all credential resolution

---

## Future Roadmap

| Feature | Priority |
|---------|----------|
| GCP Databricks support | High |
| DLT Pipeline migration | High |
| Secret Scope migration | Medium |
| Unity Catalog credential migration | Medium |
| Terraform state export | Medium |
| Delta Sharing migration | Low |
| Async/aiohttp execution | Low |
| Web UI for migration monitoring | Low |
