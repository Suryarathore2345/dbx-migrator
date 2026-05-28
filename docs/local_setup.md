# Local Setup Guide

## Requirements

| Tool | Version | Install |
|------|---------|---------|
| Python | 3.10+ | [python.org](https://python.org) |
| Poetry | 1.7+ | `curl -sSL https://install.python-poetry.org \| python3 -` |
| Git | any | system package manager |

---

## Step 1 — Clone and install

```bash
git clone https://github.com/your-org/databricks-migration-framework.git
cd databricks-migration-framework

# One-shot bootstrap (installs deps, creates .env, runs tests)
bash scripts/bootstrap.sh
```

Manual install:
```bash
poetry install --with dev
```

---

## Step 2 — Configure credentials

```bash
cp .env.example .env
```

Edit `.env`:
```bash
SOURCE_DATABRICKS_HOST=https://adb-1234567890.azuredatabricks.net
SOURCE_DATABRICKS_TOKEN=dapiXXXXXXXXXXXXXXXXXXXX
TARGET_DATABRICKS_HOST=https://adb-0987654321.azuredatabricks.net
TARGET_DATABRICKS_TOKEN=dapiYYYYYYYYYYYYYYYYYYYY
```

> **Never commit `.env`** — it is in `.gitignore`

Alternatively, hardcode directly in any config YAML for quick local testing:
```yaml
source:
  credentials:
    host: "https://adb-1234567890.azuredatabricks.net"   # LOCAL TEST
    token: "dapiXXXXXXXXXXXXXXXXXXXX"                   # LOCAL TEST
```

---

## Step 3 — Run tests

```bash
make test             # all 81 tests
make test-unit        # fast unit tests only (no network)
make test-int         # HTTP-mocked integration tests
```

---

## Step 4 — Discover source workspace

```bash
make discover CONFIG=configs/aws_to_azure_prod.yaml
```

Sample output:
```
catalog          : 1 resources found
  • main
cluster_policy   : 3 resources found
  • Shared Compute Policy
  • Job Cluster Policy
  • ...
cluster          : 5 resources found
notebook         : 47 resources found
query            : 12 resources found
...
Total: 89 resources
```

---

## Step 5 — Dry run (safe — zero writes)

```bash
make dry-run CONFIG=configs/aws_to_azure_prod.yaml
```

Check:
- `logs/runs/` for the full log
- `logs/reports/*.html` — open in browser for visual summary

---

## Step 6 — Live migration

```bash
make migrate CONFIG=configs/aws_to_azure_prod.yaml
```

The framework:
1. Runs pre-migration validation
2. Migrates resources in dependency order
3. Checkpoints each success (safe to interrupt and resume)
4. Runs post-migration validation
5. Writes reports to `logs/reports/`

---

## Resuming after interruption

```bash
# Just re-run the same command — already-succeeded resources are skipped
make migrate CONFIG=configs/aws_to_azure_prod.yaml
```

Checkpoint state is stored in `logs/checkpoints/{migration_id}.json`.

---

## Directory layout after a run

```
logs/
  runs/
    alef-aws-to-azure-prod-001.log        ← full execution log
  reports/
    alef-aws-to-azure-prod-001_<ts>.html  ← open in browser
    alef-aws-to-azure-prod-001_<ts>.csv   ← open in Excel
    alef-aws-to-azure-prod-001_<ts>.json  ← machine-readable
    secrets_to_repopulate.json            ← manual action needed
  checkpoints/
    alef-aws-to-azure-prod-001.json       ← resume state
  plans/
    alef-aws-to-azure-prod-001_plan.json  ← from dbx-migrate plan
```
