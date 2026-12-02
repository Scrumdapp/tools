"""Errors raised by pgroll-generator."""

from __future__ import annotations


class PgrollGenError(Exception):
    """Base class for all user-facing errors."""


class ConfigError(PgrollGenError):
    """The configuration file is missing or invalid."""


class SourceError(PgrollGenError):
    """Java/Kotlin source could not be parsed or mapped to a schema."""


class GenerationError(PgrollGenError):
    """A schema change cannot be represented safely as a pgroll migration."""


class MigrationError(PgrollGenError):
    """An existing migration file could not be read or replayed."""
