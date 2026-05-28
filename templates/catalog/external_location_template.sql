-- ============================================================
-- Unity Catalog Setup Templates
-- Run these in the TARGET workspace BEFORE catalog migration.
-- ============================================================

-- Step 1: Create Storage Credential (Access Connector)
CREATE STORAGE CREDENTIAL IF NOT EXISTS `azure-access-connector`
  WITH AZURE MANAGED IDENTITY
  (CONNECTOR = '/subscriptions/<SUBSCRIPTION_ID>/resourceGroups/<RG>/providers/Microsoft.Databricks/accessConnectors/<CONNECTOR_NAME>');

-- Step 2: Create External Location pointing to ADLS Gen2
CREATE EXTERNAL LOCATION IF NOT EXISTS `prod-external-location`
  URL 'abfss://alef-bigdata-production@dlsbgnprod.dfs.core.windows.net/'
  WITH (STORAGE CREDENTIAL `azure-access-connector`);

-- Step 3: Validate external location access
DESCRIBE EXTERNAL LOCATION `prod-external-location`;
-- Should show: url, storage_credential_name, owner, etc.

-- Step 4: Create catalog bound to the metastore
CREATE CATALOG IF NOT EXISTS main;
USE CATALOG main;

-- Step 5: Create schemas (run after CatalogMigrator creates the catalog)
CREATE SCHEMA IF NOT EXISTS main.alefdw       COMMENT 'Migrated from alefdatalakeproduction';
CREATE SCHEMA IF NOT EXISTS main.monitoring   COMMENT 'Migrated from alefdatamonitoringprod';

-- Step 6: Grant permissions to groups
GRANT USE CATALOG ON CATALOG main TO `data-engineers`;
GRANT USE SCHEMA  ON SCHEMA main.alefdw TO `data-engineers`;
GRANT SELECT      ON SCHEMA main.alefdw TO `data-analysts`;
