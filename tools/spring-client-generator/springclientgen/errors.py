"""Error types raised by spring-client-generator."""

from __future__ import annotations


class SpringClientGenError(Exception):
    """Base class for every expected, user-facing error."""


class ConfigError(SpringClientGenError):
    """The configuration file or command line options are invalid."""


class SpecError(SpringClientGenError):
    """The OpenAPI document cannot be read or is not supported."""


class GenerationError(SpringClientGenError):
    """Kotlin code cannot be generated for a part of the specification."""
