"""
src/plugins/plugin_loader.py
=============================
Dynamic plugin loader for third-party and project-specific migrators.

Plugins are Python modules placed in the ``plugins/`` directory or any
directory on the PYTHONPATH. They self-register by calling ``@register``
on a BaseMigrator subclass.

Usage in config YAML:
    plugins:
      - my_company.migrators.custom_migrator
      - plugins.repo_migrator

Usage in code::

    from src.plugins.plugin_loader import PluginLoader
    PluginLoader.load(["my_company.migrators.custom_migrator"])
"""

from __future__ import annotations

import importlib
from typing import List

from src.exceptions import PluginError
from src.utils.logging import get_logger

log = get_logger(__name__)


class PluginLoader:
    """Dynamically loads and registers custom migrator plugins."""

    @staticmethod
    def load(module_paths: List[str]) -> None:
        """
        Import each module in ``module_paths``.

        The act of importing triggers ``@register`` decorators, which add
        the migrators into the global registry automatically.

        Args:
            module_paths: List of dotted Python module paths.

        Raises:
            PluginError: If a module cannot be imported.

        Example::

            PluginLoader.load([
                "plugins.repo_migrator",
                "my_org.migrators.dlt_migrator",
            ])
        """
        for module_path in module_paths:
            try:
                importlib.import_module(module_path)
                log.info(f"Plugin loaded: {module_path}")
            except ImportError as exc:
                raise PluginError(
                    f"Cannot import plugin '{module_path}': {exc}"
                ) from exc
            except Exception as exc:
                raise PluginError(
                    f"Plugin '{module_path}' raised an error during load: {exc}"
                ) from exc
