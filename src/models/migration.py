"""
src/models/migration.py
=======================
Pydantic v2 data models for the migration framework.
All configuration, context, result, and resource objects are typed here.
"""

from __future__ import annotations

from datetime import datetime
from enum import Enum
from typing import Any, Dict, List, Optional
from pydantic import BaseModel, Field, model_validator


# ---------------------------------------------------------------------------
# Enums
# ---------------------------------------------------------------------------

class CloudProvider(str, Enum):
    AWS = "aws"
    AZURE = "azure"
    GCP = "gcp"


class MigrationPhase(str, Enum):
    DISCOVERY = "discovery"
    EXPORT = "export"
    TRANSFORM = "transform"
    IMPORT = "import"
    VALIDATE = "validate"
    ROLLBACK = "rollback"
    REPORT = "report"


class ResourceType(str, Enum):
    CATALOG = "catalog"
    SCHEMA = "schema"
    TABLE = "table"
    VOLUME = "volume"
    NOTEBOOK = "notebook"
    CLUSTER = "cluster"
    CLUSTER_POLICY = "cluster_policy"
    INSTANCE_POOL = "instance_pool"
    JOB = "job"
    DASHBOARD = "dashboard"
    QUERY = "query"
    ALERT = "alert"
    SQL_WAREHOUSE = "sql_warehouse"
    PERMISSION = "permission"
    SECRET_SCOPE = "secret_scope"
    REPO = "repo"


class MigrationStatus(str, Enum):
    PENDING = "pending"
    IN_PROGRESS = "in_progress"
    SUCCESS = "success"
    FAILED = "failed"
    SKIPPED = "skipped"
    DRY_RUN = "dry_run"
    ROLLED_BACK = "rolled_back"


class MigrationMode(str, Enum):
    FULL = "full"         # migrate everything discovered
    SELECTIVE = "selective"  # only resources listed in manifest
    DRY_RUN = "dry_run"   # simulate, no writes
    PLAN = "plan"         # generate plan only


# ---------------------------------------------------------------------------
# Workspace / Auth
# ---------------------------------------------------------------------------

class WorkspaceCredentials(BaseModel):
    """Credentials for a single Databricks workspace."""

    host: str = Field(..., description="Workspace URL, e.g. https://adb-xxx.azuredatabricks.net")
    token: Optional[str] = Field(None, description="Personal Access Token (PAT)")
    # OAuth / SPN fields
    client_id: Optional[str] = None
    client_secret: Optional[str] = None
    tenant_id: Optional[str] = None          # Azure AD tenant
    # AWS-specific
    aws_account_id: Optional[str] = None
    aws_region: Optional[str] = None

    class Config:
        # allow env-based population
        env_prefix = ""


class WorkspaceConfig(BaseModel):
    """Full workspace configuration including cloud metadata."""

    name: str = Field(..., description="Logical name, e.g. 'aws-prod' or 'azure-prod'")
    cloud: CloudProvider
    credentials: WorkspaceCredentials
    # Storage roots
    storage_root: Optional[str] = Field(None, description="s3://bucket or abfss://container@account.dfs...")
    metastore_id: Optional[str] = None
    unity_catalog_enabled: bool = True
    tags: Dict[str, str] = Field(default_factory=dict)


# ---------------------------------------------------------------------------
# Migration Config (top-level, drives everything)
# ---------------------------------------------------------------------------

class RetryConfig(BaseModel):
    max_attempts: int = 3
    wait_seconds: float = 2.0
    backoff_multiplier: float = 2.0
    max_wait_seconds: float = 30.0


class ParallelConfig(BaseModel):
    enabled: bool = True
    max_workers: int = 8


class CheckpointConfig(BaseModel):
    enabled: bool = True
    checkpoint_dir: str = "logs/checkpoints"


class MigrationConfig(BaseModel):
    """Root configuration object – parsed from YAML manifest."""

    migration_id: str = Field(..., description="Unique run identifier")
    description: Optional[str] = None
    mode: MigrationMode = MigrationMode.FULL
    source: WorkspaceConfig
    target: WorkspaceConfig
    phases: List[MigrationPhase] = Field(
        default=[
            MigrationPhase.DISCOVERY,
            MigrationPhase.EXPORT,
            MigrationPhase.TRANSFORM,
            MigrationPhase.IMPORT,
            MigrationPhase.VALIDATE,
            MigrationPhase.REPORT,
        ]
    )
    resource_types: List[ResourceType] = Field(
        default_factory=lambda: list(ResourceType)
    )
    # Optional allowlist / denylist of specific resource names
    include_resources: Optional[List[str]] = None
    exclude_resources: Optional[List[str]] = None
    # Catalogues / schemas to include (UC)
    catalogs: Optional[List[str]] = None
    schemas: Optional[List[str]] = None

    retry: RetryConfig = Field(default_factory=RetryConfig)
    parallel: ParallelConfig = Field(default_factory=ParallelConfig)
    checkpoint: CheckpointConfig = Field(default_factory=CheckpointConfig)

    dry_run: bool = False
    rollback_on_failure: bool = False
    stop_on_first_failure: bool = False

    report_formats: List[str] = Field(default=["json", "html", "csv"])
    report_dir: str = "logs/reports"
    log_level: str = "INFO"

    # Cloud-specific transformation mappings
    node_type_map: Dict[str, str] = Field(default_factory=dict)
    schema_map: Dict[str, str] = Field(default_factory=dict)
    storage_map: Dict[str, str] = Field(default_factory=dict)

    created_at: datetime = Field(default_factory=datetime.utcnow)

    @model_validator(mode="after")
    def validate_cloud_direction(self) -> "MigrationConfig":
        if self.source.cloud == self.target.cloud:
            # Same-cloud migration is allowed (e.g., region migration)
            pass
        return self


# ---------------------------------------------------------------------------
# Resource Descriptor
# ---------------------------------------------------------------------------

class ResourceDescriptor(BaseModel):
    """Represents a single discoverable/migratable resource."""

    resource_type: ResourceType
    resource_id: str              # source-side ID
    resource_name: str
    full_name: Optional[str] = None   # catalog.schema.table for UC objects
    raw_metadata: Dict[str, Any] = Field(default_factory=dict)
    dependencies: List[str] = Field(default_factory=list)  # resource_ids
    tags: Dict[str, str] = Field(default_factory=dict)
    discovered_at: datetime = Field(default_factory=datetime.utcnow)


# ---------------------------------------------------------------------------
# Migration Result
# ---------------------------------------------------------------------------

class MigrationResult(BaseModel):
    """Per-resource migration outcome."""

    resource_type: ResourceType
    resource_id: str
    resource_name: str
    phase: MigrationPhase
    status: MigrationStatus
    source_metadata: Optional[Dict[str, Any]] = None
    target_metadata: Optional[Dict[str, Any]] = None
    target_resource_id: Optional[str] = None
    error: Optional[str] = None
    warning: Optional[str] = None
    duration_seconds: Optional[float] = None
    started_at: Optional[datetime] = None
    finished_at: Optional[datetime] = None
    dry_run: bool = False

    @property
    def success(self) -> bool:
        return self.status == MigrationStatus.SUCCESS


class MigrationReport(BaseModel):
    """Aggregated report for a full migration run."""

    migration_id: str
    mode: MigrationMode
    source_cloud: CloudProvider
    target_cloud: CloudProvider
    started_at: datetime
    finished_at: Optional[datetime] = None
    total_resources: int = 0
    succeeded: int = 0
    failed: int = 0
    skipped: int = 0
    results: List[MigrationResult] = Field(default_factory=list)
    phases_executed: List[MigrationPhase] = Field(default_factory=list)

    @property
    def success_rate(self) -> float:
        if self.total_resources == 0:
            return 0.0
        return self.succeeded / self.total_resources * 100
