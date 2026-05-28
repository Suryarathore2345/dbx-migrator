"""
src/exceptions/__init__.py
===========================
Framework-level exception hierarchy.
All exceptions inherit from MigrationError so callers can catch broadly
or narrowly depending on need.
"""


class MigrationError(Exception):
    """Base class for all migration framework exceptions."""


class ConfigurationError(MigrationError):
    """Raised when config/manifest parsing fails."""


class AuthenticationError(MigrationError):
    """Raised when a workspace authentication attempt fails."""


class APIError(MigrationError):
    """Raised when a Databricks REST API call returns a non-2xx status."""

    def __init__(self, method: str, url: str, status_code: int, body: str):
        self.method = method
        self.url = url
        self.status_code = status_code
        self.body = body
        super().__init__(f"[{method}] {url} → HTTP {status_code}: {body}")


class RateLimitError(APIError):
    """Raised specifically on HTTP 429 responses."""


class ResourceNotFoundError(MigrationError):
    """Raised when a resource cannot be located in source or target."""


class TransformationError(MigrationError):
    """Raised during cloud-specific object transformation."""


class ValidationError(MigrationError):
    """Raised when pre/post-migration validation fails."""


class CheckpointError(MigrationError):
    """Raised when checkpoint read/write fails."""


class DependencyError(MigrationError):
    """Raised when dependency resolution fails (cycle, missing object)."""


class RollbackError(MigrationError):
    """Raised when rollback of a migration step fails."""


class PluginError(MigrationError):
    """Raised by plugin loader or plugin execution."""
