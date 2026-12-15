"""Error types raised by openapi-docgen."""


class DocgenError(Exception):
    """Base class for all expected (user-facing) errors."""


class SpecError(DocgenError):
    """The OpenAPI spec could not be loaded or is invalid."""


class ConfigError(DocgenError):
    """The configuration is invalid."""
