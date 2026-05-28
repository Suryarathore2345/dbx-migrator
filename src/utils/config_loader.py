"""
src/utils/config_loader.py
===========================
Load and resolve MigrationConfig from YAML files.

Supports:
  - ${ENV_VAR} substitution in YAML values
  - Merging base config with environment-specific overrides
  - Validation via Pydantic
"""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any, Dict, Optional

import yaml

from src.models.migration import MigrationConfig
from src.exceptions import ConfigurationError
from src.utils.logging import get_logger

log = get_logger(__name__)

_ENV_PATTERN = re.compile(r"\$\{([^}]+)\}")


def _substitute_env(value: Any) -> Any:
    """
    Recursively substitute ${ENV_VAR} placeholders in YAML values.

    Example:
        host: ${SOURCE_DATABRICKS_HOST}
        → host: https://adb-xxx.azuredatabricks.net
    """
    if isinstance(value, str):
        def replacer(match):
            var_name = match.group(1)
            env_val = os.getenv(var_name)
            if env_val is None:
                log.warning(f"Environment variable '{var_name}' not set – keeping placeholder")
                return match.group(0)
            return env_val
        return _ENV_PATTERN.sub(replacer, value)
    if isinstance(value, dict):
        return {k: _substitute_env(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_substitute_env(item) for item in value]
    return value


def load_config(
    config_path: str,
    overrides: Optional[Dict[str, Any]] = None,
) -> MigrationConfig:
    """
    Parse a YAML migration manifest into a validated MigrationConfig.

    Args:
        config_path: Path to the YAML config file.
        overrides:   Dict of values to merge/override after YAML parsing.

    Returns:
        Validated MigrationConfig instance.

    Raises:
        ConfigurationError: If the file is missing, invalid YAML, or fails
                            Pydantic validation.

    Example::

        config = load_config("configs/aws_to_azure_prod.yaml", overrides={"dry_run": True})
    """
    path = Path(config_path)
    if not path.exists():
        raise ConfigurationError(f"Config file not found: {config_path}")

    try:
        with path.open() as f:
            raw: Dict = yaml.safe_load(f) or {}
    except yaml.YAMLError as exc:
        raise ConfigurationError(f"YAML parse error in {config_path}: {exc}") from exc

    # Substitute environment variables
    raw = _substitute_env(raw)

    # Apply CLI / programmatic overrides
    if overrides:
        raw.update(overrides)

    try:
        config = MigrationConfig(**raw)
        log.info(f"Config loaded: {config.migration_id} ({config.mode.value})")
        return config
    except Exception as exc:
        raise ConfigurationError(f"Config validation failed: {exc}") from exc
