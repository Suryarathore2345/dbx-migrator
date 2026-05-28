"""
src/utils/settings.py
======================
Centralised settings / secrets resolution.

Priority chain (highest → lowest):
  1. Explicit Python kwargs  (unit tests)
  2. Environment variables   (CI/CD, containers)
  3. .env file               (local dev)
  4. Azure Key Vault         (enterprise Azure)
  5. AWS Secrets Manager     (enterprise AWS)
  6. Databricks Secret Scope (when running inside a notebook)

All credential lookups go through ``resolve()`` so the rest of the
framework never hard-codes a secret-retrieval strategy.

──────────────────────────────────────────────────
LOCAL TESTING  — uncomment the block below in your
                 .env or set it directly here.
──────────────────────────────────────────────────
"""

from __future__ import annotations

import os
from functools import lru_cache
from typing import Optional

from dotenv import load_dotenv
from pydantic_settings import BaseSettings, SettingsConfigDict

# Load .env automatically on import (safe to call multiple times)
load_dotenv(override=False)


# ---------------------------------------------------------------------------
# Pydantic settings model – every field can come from env vars
# ---------------------------------------------------------------------------

class FrameworkSettings(BaseSettings):
    """
    All tuneable settings for the migration framework.

    Production: set as environment variables (GitHub Secrets / container env).
    Local dev:  create a .env file in the project root.
    """

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="allow",
    )

    # ── Source Workspace ─────────────────────────────────────────────────────
    SOURCE_DATABRICKS_HOST: Optional[str] = None
    SOURCE_DATABRICKS_TOKEN: Optional[str] = None
    SOURCE_CLOUD: str = "aws"

    # ── Target Workspace ─────────────────────────────────────────────────────
    TARGET_DATABRICKS_HOST: Optional[str] = None
    TARGET_DATABRICKS_TOKEN: Optional[str] = None
    TARGET_CLOUD: str = "azure"

    # ── Azure SPN (optional, alternative to PAT) ─────────────────────────────
    AZURE_CLIENT_ID: Optional[str] = None
    AZURE_CLIENT_SECRET: Optional[str] = None
    AZURE_TENANT_ID: Optional[str] = None

    # ── AWS credentials (optional) ───────────────────────────────────────────
    AWS_ACCESS_KEY_ID: Optional[str] = None
    AWS_SECRET_ACCESS_KEY: Optional[str] = None
    AWS_DEFAULT_REGION: str = "eu-west-1"

    # ── Storage ──────────────────────────────────────────────────────────────
    SOURCE_STORAGE_ACCOUNT: Optional[str] = None   # ADLS account name (Azure src)
    TARGET_STORAGE_ACCOUNT: Optional[str] = None   # ADLS account name (Azure tgt)
    SOURCE_S3_BUCKET: Optional[str] = None
    TARGET_S3_BUCKET: Optional[str] = None

    # ── Framework behaviour ──────────────────────────────────────────────────
    LOG_LEVEL: str = "INFO"
    DRY_RUN: bool = False
    MAX_WORKERS: int = 8
    RETRY_MAX_ATTEMPTS: int = 3

    # ── Secret backends ──────────────────────────────────────────────────────
    SECRET_BACKEND: str = "env"          # env | azure_kv | aws_sm | databricks
    AZURE_KEY_VAULT_URL: Optional[str] = None
    DATABRICKS_SECRET_SCOPE: Optional[str] = "databricks-secret"

    # ── Local testing overrides (NEVER commit real values) ───────────────────
    # Uncomment and set values when testing locally WITHOUT a .env file:
    #
    # SOURCE_DATABRICKS_HOST = "https://adb-1234567890.azuredatabricks.net"
    # SOURCE_DATABRICKS_TOKEN = "dapiXXXXXXXXXXXXXXXX"
    # TARGET_DATABRICKS_HOST = "https://adb-0987654321.azuredatabricks.net"
    # TARGET_DATABRICKS_TOKEN = "dapiYYYYYYYYYYYYYYYY"


@lru_cache(maxsize=1)
def get_settings() -> FrameworkSettings:
    """Return the singleton settings instance."""
    return FrameworkSettings()


# ---------------------------------------------------------------------------
# Universal secret resolver
# ---------------------------------------------------------------------------

def resolve_secret(key: str, default: Optional[str] = None) -> Optional[str]:
    """
    Resolve a secret by key using the configured backend.

    Args:
        key:     The secret key / name.
        default: Fallback value if the secret is not found.

    Returns:
        Secret value as a string, or default.

    Raises:
        RuntimeError: If the configured backend is unavailable.

    Examples::

        host = resolve_secret("SOURCE_DATABRICKS_HOST")
        token = resolve_secret("aws-databricks-prod-pat")  # Databricks scope key
    """
    settings = get_settings()
    backend = settings.SECRET_BACKEND.lower()

    # 1. Environment variable (covers .env too, since dotenv is loaded)
    env_val = os.getenv(key.upper())
    if env_val:
        return env_val

    if backend == "azure_kv":
        return _resolve_azure_key_vault(key, settings)

    if backend == "aws_sm":
        return _resolve_aws_secrets_manager(key, settings)

    if backend == "databricks":
        return _resolve_databricks_scope(key, settings)

    return default


def _resolve_azure_key_vault(key: str, settings: FrameworkSettings) -> Optional[str]:
    """Retrieve a secret from Azure Key Vault."""
    try:
        from azure.identity import DefaultAzureCredential
        from azure.keyvault.secrets import SecretClient

        credential = DefaultAzureCredential()
        client = SecretClient(vault_url=settings.AZURE_KEY_VAULT_URL, credential=credential)
        secret = client.get_secret(key)
        return secret.value
    except Exception as exc:
        raise RuntimeError(f"Azure Key Vault lookup failed for '{key}': {exc}") from exc


def _resolve_aws_secrets_manager(key: str, settings: FrameworkSettings) -> Optional[str]:
    """Retrieve a secret from AWS Secrets Manager."""
    try:
        import boto3

        client = boto3.client("secretsmanager", region_name=settings.AWS_DEFAULT_REGION)
        response = client.get_secret_value(SecretId=key)
        return response.get("SecretString")
    except Exception as exc:
        raise RuntimeError(f"AWS Secrets Manager lookup failed for '{key}': {exc}") from exc


def _resolve_databricks_scope(key: str, settings: FrameworkSettings) -> Optional[str]:
    """
    Retrieve a secret from a Databricks secret scope.
    Only works when running inside a Databricks notebook/cluster.
    """
    try:
        # dbutils is injected by Databricks runtime
        import IPython  # noqa: F401

        ip = IPython.get_ipython()
        dbutils = ip.user_ns.get("dbutils")
        if dbutils is None:
            return None
        return dbutils.secrets.get(scope=settings.DATABRICKS_SECRET_SCOPE, key=key)
    except Exception:
        return None
