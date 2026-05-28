# ci_cd/terraform/prod.tfvars
# ==============================
# Production variable values.
# Fill in before running: terraform apply -var-file="prod.tfvars"

subscription_id      = "xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx"
location             = "uksouth"
environment          = "prod"
project_name         = "alef"
storage_account_name = "dlsbgnprod"
adls_container_name  = "alef-bigdata-production"
