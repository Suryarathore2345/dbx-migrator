"""
src/services/migrators/catalog_migrator.py
===========================================
Unity Catalog object migration: Catalogs → Schemas → Tables → Volumes.

Derived from the Alef AWS_To_Azure_Catalog_Migration and
AWS_To_Azure_Whole_Catalog_Migration notebooks.

Migration order (dependencies respected):
  Catalog → Schema → Table (DDL) → Volume

Key behaviours:
  - Skips information_schema automatically
  - Converts EXTERNAL table locations (S3 → ADLS)
  - Converts EXTERNAL volume locations (S3 → ADLS)
  - Supports include/exclude catalog/schema filters from config
  - Dry-run generates DDL list without executing anything
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from src.api_clients.databricks_client import DatabricksClient
from src.core.base_migrator import BaseMigrator
from src.core.registry import register
from src.exceptions import ValidationError
from src.models.migration import (
    MigrationConfig,
    MigrationResult,
    MigrationStatus,
    ResourceDescriptor,
    ResourceType,
)
from src.transformers.cloud_transformer import CloudTransformer

SKIP_SCHEMAS = {"information_schema"}


@register
class CatalogMigrator(BaseMigrator):
    """
    Migrates Unity Catalog hierarchy: Catalog → Schema → Table → Volume.

    The ``discover()`` method returns catalog-level descriptors.
    ``migrate_all()`` is overridden to walk the hierarchy top-down.
    """

    resource_type = ResourceType.CATALOG

    def __init__(
        self,
        config: MigrationConfig,
        source_client: DatabricksClient,
        target_client: DatabricksClient,
    ) -> None:
        super().__init__(config, source_client, target_client)
        self._transformer = CloudTransformer(
            node_type_map=config.node_type_map or {},
            schema_map=config.schema_map or {},
            storage_map=config.storage_map or {},
            target_adls_account=config.target.credentials.host,
            direction=f"{config.source.cloud.value}_to_{config.target.cloud.value}",
        )
        self._ddl_list: List[str] = []
        self._failed: Dict[str, List[str]] = {
            "catalogs": [], "schemas": [], "tables": [], "volumes": []
        }

    # ── Discovery ─────────────────────────────────────────────────────────────

    def discover(self) -> List[ResourceDescriptor]:
        """Return all catalogs in source (optionally filtered by config.catalogs)."""
        data = self.source.get("/api/2.1/unity-catalog/catalogs")
        catalogs = data.get("catalogs", [])

        allowed = set(self.config.catalogs or [])
        resources = []
        for cat in catalogs:
            name = cat["name"]
            if allowed and name not in allowed:
                continue
            resources.append(
                ResourceDescriptor(
                    resource_type=ResourceType.CATALOG,
                    resource_id=name,
                    resource_name=name,
                    raw_metadata=cat,
                )
            )
        self.log.info(f"Discovered {len(resources)} catalogs to migrate")
        return resources

    # ── Export ────────────────────────────────────────────────────────────────

    def export(self, resource: ResourceDescriptor) -> Dict[str, Any]:
        return resource.raw_metadata

    def _list_schemas(self, catalog_name: str) -> List[Dict]:
        data = self.source.get(
            "/api/2.1/unity-catalog/schemas",
            params={"catalog_name": catalog_name},
        )
        return data.get("schemas", [])

    def _list_tables(self, catalog_name: str, schema_name: str) -> List[Dict]:
        return self.source.paginate_all(
            "/api/2.1/unity-catalog/tables",
            result_key="tables",
            params={"catalog_name": catalog_name, "schema_name": schema_name},
        )

    def _list_volumes(self, catalog_name: str, schema_name: str) -> List[Dict]:
        data = self.source.get(
            "/api/2.1/unity-catalog/volumes",
            params={"catalog_name": catalog_name, "schema_name": schema_name},
        )
        return data.get("volumes", [])

    # ── Transform ─────────────────────────────────────────────────────────────

    def transform(self, raw_metadata: Dict[str, Any], resource: ResourceDescriptor) -> Dict[str, Any]:
        """Catalog-level transform: nothing to remap at catalog level."""
        return raw_metadata

    def _build_table_ddl(self, table_meta: Dict[str, Any]) -> str:
        """Generate CREATE TABLE IF NOT EXISTS DDL."""
        transformed = self._transformer.transform_table(table_meta)
        catalog = transformed.get("catalog_name")
        schema = transformed.get("schema_name")
        table = transformed.get("name")
        full_name = f"`{catalog}`.`{schema}`.`{table}`"

        fmt = transformed.get("data_source_format", "DELTA")
        table_type = (transformed.get("table_type") or "").upper()
        location = transformed.get("storage_location", "")

        if table_type == "EXTERNAL" and location:
            location_clause = f"\nLOCATION '{location}'"
        else:
            location_clause = ""

        return f"CREATE TABLE IF NOT EXISTS {full_name} USING {fmt}{location_clause};"

    def _build_volume_sql(self, vol_meta: Dict[str, Any]) -> str:
        """Generate CREATE [EXTERNAL] VOLUME IF NOT EXISTS SQL."""
        transformed = self._transformer.transform_volume(vol_meta)
        catalog = transformed.get("catalog_name")
        schema = transformed.get("schema_name")
        name = transformed.get("name")
        volume_type = (transformed.get("volume_type") or "").upper()
        qualified = f"`{catalog}`.`{schema}`.`{name}`"

        if volume_type == "EXTERNAL":
            loc = transformed.get("storage_location", "")
            return f"CREATE EXTERNAL VOLUME IF NOT EXISTS {qualified} LOCATION '{loc}';"
        return f"CREATE VOLUME IF NOT EXISTS {qualified};"

    # ── Import ────────────────────────────────────────────────────────────────

    def import_resource(
        self,
        transformed: Dict[str, Any],
        resource: ResourceDescriptor,
    ) -> Dict[str, Any]:
        """Create the catalog in the target workspace."""
        cat_name = resource.resource_name
        self.log.info(f"Creating catalog: {cat_name}")
        try:
            result = self.target.post(
                "/api/2.1/unity-catalog/catalogs",
                {"name": cat_name, "comment": transformed.get("comment", "")},
            )
            return result
        except Exception as exc:
            if "already exists" in str(exc).lower():
                self.log.info(f"Catalog '{cat_name}' already exists – skipping")
                return {"name": cat_name}
            raise

    def _import_schema(self, catalog_name: str, schema: Dict[str, Any]) -> None:
        schema_name = schema["name"]
        mapped_name = self._transformer.map_schema_name(schema_name)
        try:
            self.target.post(
                "/api/2.1/unity-catalog/schemas",
                {"name": mapped_name, "catalog_name": catalog_name,
                 "comment": schema.get("comment", "")},
            )
            self.log.debug(f"  Schema created: {catalog_name}.{mapped_name}")
        except Exception as exc:
            if "already exists" in str(exc).lower():
                self.log.debug(f"  Schema exists: {catalog_name}.{mapped_name}")
            else:
                self.log.error(f"  Schema failed: {catalog_name}.{schema_name}: {exc}")
                self._failed["schemas"].append(f"{catalog_name}.{schema_name}")

    def _import_table(self, table_meta: Dict[str, Any]) -> None:
        ddl = self._build_table_ddl(table_meta)
        self._ddl_list.append(ddl)
        if self.config.dry_run:
            self.log.debug(f"  [DRY-RUN] DDL: {ddl}")
            return
        try:
            # Execute DDL via SQL warehouse or Spark
            self._execute_sql(ddl)
        except Exception as exc:
            name = f"{table_meta.get('catalog_name')}.{table_meta.get('schema_name')}.{table_meta.get('name')}"
            self.log.error(f"  Table failed: {name}: {exc}")
            self._failed["tables"].append(name)

    def _import_volume(self, vol_meta: Dict[str, Any]) -> None:
        sql = self._build_volume_sql(vol_meta)
        if self.config.dry_run:
            self.log.debug(f"  [DRY-RUN] Volume SQL: {sql}")
            return
        try:
            self._execute_sql(sql)
        except Exception as exc:
            name = f"{vol_meta.get('catalog_name')}.{vol_meta.get('schema_name')}.{vol_meta.get('name')}"
            self.log.error(f"  Volume failed: {name}: {exc}")
            self._failed["volumes"].append(name)

    def _execute_sql(self, sql: str) -> None:
        """
        Execute SQL on the target workspace.

        In notebook context: use spark.sql(sql)
        In standalone context: use Databricks SQL Statement API.
        """
        try:
            # Notebook / Spark context
            from pyspark.sql import SparkSession  # type: ignore

            spark = SparkSession.builder.getOrCreate()
            spark.sql(sql)
        except ImportError:
            # Standalone Python: use Databricks SQL Statement Execution API
            self.log.warning(
                "No Spark context found; SQL statement execution requires "
                "a warehouse_id in config (not yet wired). SQL skipped."
            )

    # ── Validate ──────────────────────────────────────────────────────────────

    def validate(self, resource: ResourceDescriptor, target_metadata: Dict[str, Any]) -> bool:
        """Verify catalog exists in target."""
        data = self.target.get("/api/2.1/unity-catalog/catalogs")
        names = {c["name"] for c in data.get("catalogs", [])}
        if resource.resource_name not in names:
            raise ValidationError(
                f"Catalog '{resource.resource_name}' not found in target after migration."
            )
        return True

    # ── Rollback ──────────────────────────────────────────────────────────────

    def rollback(self, resource: ResourceDescriptor, target_metadata: Dict[str, Any]) -> None:
        """Drop the catalog from the target (FORCE for UC)."""
        self.log.warning(f"Rolling back catalog: {resource.resource_name}")
        self.target.delete(
            f"/api/2.1/unity-catalog/catalogs/{resource.resource_name}",
            params={"force": "true"},
        )

    # ── Orchestration override ────────────────────────────────────────────────

    def migrate_all(
        self,
        resources: Optional[List[ResourceDescriptor]] = None,
    ) -> List[MigrationResult]:
        """
        Walk the full catalog → schema → table → volume hierarchy.
        """
        catalogs = resources or self.discover()
        all_results: List[MigrationResult] = []

        for cat_resource in catalogs:
            # 1. Catalog
            cat_result = self.migrate(cat_resource)
            all_results.append(cat_result)
            if not cat_result.success and self.config.stop_on_first_failure:
                break

            # 2. Schemas
            schemas = self._list_schemas(cat_resource.resource_name)
            for schema in schemas:
                schema_name = schema["name"]
                if schema_name in SKIP_SCHEMAS:
                    self.log.debug(f"  Skipping internal schema: {schema_name}")
                    continue

                allowed_schemas = set(self.config.schemas or [])
                if allowed_schemas and schema_name not in allowed_schemas:
                    continue

                self.log.info(f"  Migrating schema: {cat_resource.resource_name}.{schema_name}")
                self._import_schema(cat_resource.resource_name, schema)

                # 3. Tables
                tables = self._list_tables(cat_resource.resource_name, schema_name)
                self.log.info(f"    {len(tables)} tables in {schema_name}")
                for table in tables:
                    self._import_table(table)

                # 4. Volumes
                volumes = self._list_volumes(cat_resource.resource_name, schema_name)
                self.log.info(f"    {len(volumes)} volumes in {schema_name}")
                for vol in volumes:
                    self._import_volume(vol)

        self.log.info(
            f"Catalog migration complete. "
            f"Failed: schemas={self._failed['schemas']}, "
            f"tables={len(self._failed['tables'])}, "
            f"volumes={len(self._failed['volumes'])}"
        )
        return all_results

    @property
    def ddl_list(self) -> List[str]:
        """All DDL statements generated during migration (useful for dry-run review)."""
        return list(self._ddl_list)

    @property
    def failed_objects(self) -> Dict[str, List[str]]:
        """Objects that failed migration, grouped by type."""
        return dict(self._failed)
