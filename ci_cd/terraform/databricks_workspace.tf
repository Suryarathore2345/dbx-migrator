# ci_cd/terraform/databricks_workspace.tf
# =========================================
# Terraform stub for provisioning Azure Databricks workspace
# before running the migration framework.
#
# This creates:
#   - Resource Group
#   - Azure Databricks Workspace (Premium, with Unity Catalog)
#   - Storage Account + ADLS Gen2 container
#   - Databricks Access Connector (for Unity Catalog managed identity)
#
# Usage:
#   terraform init
#   terraform plan -var-file="prod.tfvars"
#   terraform apply -var-file="prod.tfvars"
#
# After apply, extract outputs and set as GitHub Secrets:
#   TARGET_DATABRICKS_HOST  = azurerm_databricks_workspace.main.workspace_url
#   TARGET_DATABRICKS_TOKEN = (generate PAT from workspace)

terraform {
  required_version = ">= 1.5"
  required_providers {
    azurerm = {
      source  = "hashicorp/azurerm"
      version = "~> 3.80"
    }
    databricks = {
      source  = "databricks/databricks"
      version = "~> 1.30"
    }
  }
  backend "azurerm" {
    resource_group_name  = "rg-terraform-state"
    storage_account_name = "sttfstate"
    container_name       = "tfstate"
    key                  = "databricks-migration.tfstate"
  }
}

provider "azurerm" {
  features {}
  subscription_id = var.subscription_id
}

# ── Variables ─────────────────────────────────────────────────────────────

variable "subscription_id"    { type = string }
variable "location"           { type = string  default = "uksouth" }
variable "environment"        { type = string  default = "prod" }
variable "project_name"       { type = string  default = "alef" }
variable "storage_account_name" { type = string }
variable "adls_container_name"  { type = string  default = "alef-bigdata-production" }

locals {
  prefix = "${var.project_name}-${var.environment}"
  tags   = {
    Project     = var.project_name
    Environment = var.environment
    ManagedBy   = "Terraform"
  }
}

# ── Resource Group ────────────────────────────────────────────────────────

resource "azurerm_resource_group" "main" {
  name     = "rg-${local.prefix}-databricks"
  location = var.location
  tags     = local.tags
}

# ── Storage Account (ADLS Gen2) ────────────────────────────────────────────

resource "azurerm_storage_account" "main" {
  name                     = var.storage_account_name
  resource_group_name      = azurerm_resource_group.main.name
  location                 = var.location
  account_tier             = "Standard"
  account_replication_type = "LRS"
  account_kind             = "StorageV2"
  is_hns_enabled           = true   # ADLS Gen2
  tags                     = local.tags
}

resource "azurerm_storage_container" "main" {
  name                  = var.adls_container_name
  storage_account_name  = azurerm_storage_account.main.name
  container_access_type = "private"
}

# ── Databricks Workspace ───────────────────────────────────────────────────

resource "azurerm_databricks_workspace" "main" {
  name                = "dbw-${local.prefix}"
  resource_group_name = azurerm_resource_group.main.name
  location            = var.location
  sku                 = "premium"   # Required for Unity Catalog
  tags                = local.tags

  custom_parameters {
    no_public_ip             = true
    storage_account_name     = var.storage_account_name
    storage_account_sku_name = "Standard_LRS"
  }
}

# ── Databricks Access Connector (for Unity Catalog) ────────────────────────

resource "azurerm_databricks_access_connector" "main" {
  name                = "dbac-${local.prefix}"
  resource_group_name = azurerm_resource_group.main.name
  location            = var.location
  identity {
    type = "SystemAssigned"
  }
  tags = local.tags
}

# Grant Storage Blob Data Contributor to the connector
resource "azurerm_role_assignment" "connector_storage" {
  scope                = azurerm_storage_account.main.id
  role_definition_name = "Storage Blob Data Contributor"
  principal_id         = azurerm_databricks_access_connector.main.identity[0].principal_id
}

# ── Outputs ────────────────────────────────────────────────────────────────

output "workspace_url" {
  description = "Databricks workspace URL (use as TARGET_DATABRICKS_HOST)"
  value       = "https://${azurerm_databricks_workspace.main.workspace_url}"
}

output "workspace_id" {
  description = "Azure resource ID of the Databricks workspace"
  value       = azurerm_databricks_workspace.main.id
}

output "storage_account_name" {
  description = "ADLS Gen2 storage account name"
  value       = azurerm_storage_account.main.name
}

output "adls_container" {
  description = "ADLS container name for Unity Catalog external location"
  value       = var.adls_container_name
}

output "access_connector_id" {
  description = "Access connector resource ID (for Unity Catalog storage credential)"
  value       = azurerm_databricks_access_connector.main.id
}
