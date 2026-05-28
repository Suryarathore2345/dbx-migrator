"""
src/core/registry.py
=====================
Registry + Factory for migrators.

Migrators self-register via the ``@register`` decorator.
The ``MigratorFactory`` resolves the correct migrator class at runtime
from a ``ResourceType`` enum value.

This enables a plugin architecture: third-party migrators just need to
import and call ``@register`` on their class.

Usage::

    from src.core.registry import register, MigratorFactory

    @register
    class MyCustomMigrator(BaseMigrator):
        resource_type = ResourceType.JOB
        ...

    # Later:
    migrator_cls = MigratorFactory.get(ResourceType.JOB)
    migrator = migrator_cls(config, source_client, target_client)
"""

from __future__ import annotations

from typing import Dict, Type

from src.models.migration import ResourceType
from src.utils.logging import get_logger

log = get_logger(__name__)

_REGISTRY: Dict[ResourceType, Type] = {}


def register(cls):
    """
    Class decorator that registers a migrator in the global registry.

    The decorated class MUST have a ``resource_type`` class attribute
    of type ``ResourceType``.
    """
    rt = getattr(cls, "resource_type", None)
    if rt is None:
        raise AttributeError(
            f"Migrator class '{cls.__name__}' must define a 'resource_type' class attribute."
        )
    if not isinstance(rt, ResourceType):
        raise TypeError(
            f"'{cls.__name__}.resource_type' must be a ResourceType enum value, got {type(rt)}."
        )
    if rt in _REGISTRY:
        log.warning(f"Overriding existing migrator for {rt}: {_REGISTRY[rt].__name__} → {cls.__name__}")
    _REGISTRY[rt] = cls
    log.debug(f"Registered migrator: {rt} → {cls.__name__}")
    return cls


class MigratorFactory:
    """Resolves and instantiates migrators by ResourceType."""

    @staticmethod
    def get(resource_type: ResourceType) -> Type:
        """
        Return the migrator class registered for *resource_type*.

        Raises:
            KeyError: If no migrator is registered for the given type.
        """
        if resource_type not in _REGISTRY:
            available = [r.value for r in _REGISTRY]
            raise KeyError(
                f"No migrator registered for '{resource_type}'. "
                f"Available: {available}"
            )
        return _REGISTRY[resource_type]

    @staticmethod
    def create(resource_type: ResourceType, config, source_client, target_client):
        """
        Instantiate the migrator for *resource_type* with the given deps.

        Args:
            resource_type:  The resource type to migrate.
            config:         MigrationConfig instance.
            source_client:  DatabricksClient for the source workspace.
            target_client:  DatabricksClient for the target workspace.

        Returns:
            An initialised BaseMigrator subclass instance.
        """
        cls = MigratorFactory.get(resource_type)
        return cls(config=config, source_client=source_client, target_client=target_client)

    @staticmethod
    def registered_types() -> list:
        """Return all currently registered resource types."""
        return list(_REGISTRY.keys())
