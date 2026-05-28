"""
src/services/table_data_migrator.py
=====================================
Incremental managed/external table data migration from S3 to ADLS.

Derived from Alef AWS_To_Azure_Managed_Tables_Incremental_Load.py

This module handles the DATA LAYER migration (actual Parquet/Delta files),
complementing the metadata migration in CatalogMigrator.

Strategy:
  1. FULL load for tables < full_load_threshold_gb
  2. INCREMENTAL load (based on partition or modification date) for larger tables
  3. Deep Clone for Delta tables (preserves history)
  4. CTAS (CREATE TABLE AS SELECT) for non-Delta / Parquet tables

Usage::

    migrator = TableDataMigrator(spark, config)
    migrator.migrate_table("main", "prod", "events")
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, List, Optional


@dataclass
class TableDataMigrationResult:
    catalog: str
    schema: str
    table: str
    strategy: str        # "deep_clone" | "ctas" | "incremental"
    rows_migrated: int
    status: str          # "success" | "failed" | "skipped"
    error: Optional[str] = None


class TableDataMigrator:
    """
    Handles actual data migration between Delta / Parquet tables across clouds.

    Requires an active SparkSession with access to BOTH source (S3)
    and target (ADLS) storage via Unity Catalog external locations or
    legacy mount points.
    """

    def __init__(
        self,
        spark,                      # SparkSession (injected)
        source_storage_root: str,   # s3://bucket or abfss://...
        target_storage_root: str,
        source_catalog: str = "src_catalog",
        target_catalog: str = "tgt_catalog",
        full_load_threshold_gb: float = 50.0,
        incremental_date_column: Optional[str] = None,
        incremental_watermark: Optional[str] = None,  # "2024-01-01"
    ) -> None:
        self.spark = spark
        self.source_storage_root = source_storage_root.rstrip("/")
        self.target_storage_root = target_storage_root.rstrip("/")
        self.source_catalog = source_catalog
        self.target_catalog = target_catalog
        self.full_load_threshold_gb = full_load_threshold_gb
        self.incremental_date_column = incremental_date_column
        self.incremental_watermark = incremental_watermark

    # ── Public API ────────────────────────────────────────────────────────────

    def migrate_table(
        self,
        schema: str,
        table: str,
        strategy: Optional[str] = None,
        failed_tables: Optional[List[str]] = None,
    ) -> TableDataMigrationResult:
        """
        Migrate a single table from source catalog to target catalog.

        Args:
            schema:    Schema (database) name.
            table:     Table name.
            strategy:  Override auto-selection: "deep_clone" | "ctas" | "incremental"
            failed_tables: List to append failure names to (for batch tracking).

        Returns:
            TableDataMigrationResult
        """
        src_full  = f"`{self.source_catalog}`.`{schema}`.`{table}`"
        tgt_full  = f"`{self.target_catalog}`.`{schema}`.`{table}`"

        try:
            table_format = self._detect_format(src_full)
            selected_strategy = strategy or self._select_strategy(src_full, table_format)

            rows = 0
            if selected_strategy == "deep_clone":
                rows = self._deep_clone(src_full, tgt_full)
            elif selected_strategy == "incremental":
                rows = self._incremental_load(src_full, tgt_full)
            else:
                rows = self._ctas(src_full, tgt_full)

            return TableDataMigrationResult(
                catalog=self.target_catalog,
                schema=schema,
                table=table,
                strategy=selected_strategy,
                rows_migrated=rows,
                status="success",
            )

        except Exception as exc:
            if failed_tables is not None:
                failed_tables.append(f"{schema}.{table}")
            return TableDataMigrationResult(
                catalog=self.target_catalog,
                schema=schema,
                table=table,
                strategy=strategy or "unknown",
                rows_migrated=0,
                status="failed",
                error=str(exc),
            )

    def migrate_schema(
        self,
        schema: str,
        exclude_tables: Optional[List[str]] = None,
    ) -> List[TableDataMigrationResult]:
        """Migrate all tables in a schema."""
        exclude = set(exclude_tables or [])
        tables = self.spark.sql(
            f"SHOW TABLES IN `{self.source_catalog}`.`{schema}`"
        ).collect()

        results = []
        failed = []
        for row in tables:
            tbl = row.tableName
            if tbl in exclude:
                continue
            result = self.migrate_table(schema, tbl, failed_tables=failed)
            results.append(result)

        return results

    # ── Strategies ────────────────────────────────────────────────────────────

    def _deep_clone(self, src: str, tgt: str) -> int:
        """
        Delta DEEP CLONE – copies all Delta log + data files.
        Preserves change history. Fastest for Delta tables.
        """
        self.spark.sql(f"""
            CREATE OR REPLACE TABLE {tgt}
            DEEP CLONE {src}
        """)
        return self.spark.table(tgt).count()

    def _ctas(self, src: str, tgt: str) -> int:
        """
        CREATE TABLE AS SELECT – works for any format.
        Converts to Delta in target.
        """
        self.spark.sql(f"""
            CREATE OR REPLACE TABLE {tgt}
            USING DELTA
            AS SELECT * FROM {src}
        """)
        return self.spark.table(tgt).count()

    def _incremental_load(self, src: str, tgt: str) -> int:
        """
        Load only rows newer than watermark.
        Requires incremental_date_column and incremental_watermark to be set.
        """
        if not self.incremental_date_column or not self.incremental_watermark:
            raise ValueError(
                "incremental_date_column and incremental_watermark must be set "
                "for incremental strategy"
            )
        col = self.incremental_date_column
        watermark = self.incremental_watermark

        # Upsert using MERGE if table exists, otherwise full load first pass
        try:
            self.spark.table(tgt)
            table_exists = True
        except Exception:
            table_exists = False

        if not table_exists:
            return self._ctas(src, tgt)

        # MERGE incremental delta
        self.spark.sql(f"""
            MERGE INTO {tgt} AS tgt
            USING (
                SELECT * FROM {src}
                WHERE {col} > '{watermark}'
            ) AS src
            ON tgt.{col} = src.{col}
            WHEN MATCHED THEN UPDATE SET *
            WHEN NOT MATCHED THEN INSERT *
        """)
        new_rows = self.spark.sql(
            f"SELECT COUNT(*) as cnt FROM {src} WHERE {col} > '{watermark}'"
        ).collect()[0]["cnt"]
        return new_rows

    # ── Helpers ───────────────────────────────────────────────────────────────

    def _detect_format(self, full_table_name: str) -> str:
        """Return the data source format (DELTA, PARQUET, CSV, etc.)"""
        try:
            detail = self.spark.sql(f"DESCRIBE DETAIL {full_table_name}").collect()[0]
            return detail.format.upper()
        except Exception:
            return "DELTA"

    def _get_size_gb(self, full_table_name: str) -> float:
        """Estimate table size in GB from DESCRIBE DETAIL."""
        try:
            detail = self.spark.sql(f"DESCRIBE DETAIL {full_table_name}").collect()[0]
            size_bytes = detail.sizeInBytes or 0
            return size_bytes / (1024 ** 3)
        except Exception:
            return 0.0

    def _select_strategy(self, full_table_name: str, table_format: str) -> str:
        """Auto-select migration strategy based on format and size."""
        if table_format == "DELTA":
            return "deep_clone"
        size_gb = self._get_size_gb(full_table_name)
        if size_gb > self.full_load_threshold_gb and self.incremental_date_column:
            return "incremental"
        return "ctas"
