"""Intermediate representation between an OpenAPI spec and rendered markdown."""

from __future__ import annotations

import re
from dataclasses import dataclass, field

METHOD_ORDER = ["GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS", "TRACE"]


@dataclass
class Param:
    name: str
    type: str
    required: bool
    description: str = ""


@dataclass
class BodyField:
    name: str
    type: str
    required: bool
    validation: str = ""


@dataclass
class StatusCode:
    code: str
    error_code: str
    description: str = ""
    # True when the spec names the error code itself (x-error-code, or an
    # UPPER_SNAKE description) instead of it being a generic default.
    explicit: bool = False


@dataclass
class Endpoint:
    method: str
    path: str
    title: str
    # True when the title came from the spec's ``summary`` (not derived).
    explicit_title: bool = False
    description: str = ""
    access: list[str] = field(default_factory=list)
    path_params: list[Param] = field(default_factory=list)
    query_params: list[Param] = field(default_factory=list)
    example_request: str = ""
    explicit_example_request: bool = False
    body_fields: list[BodyField] = field(default_factory=list)
    has_body: bool = False
    example_body: str | None = None
    explicit_example_body: bool = False
    example_response: str | None = None
    explicit_example_response: bool = False
    status_codes: list[StatusCode] = field(default_factory=list)
    deprecated: bool = False

    @property
    def key(self) -> str:
        return endpoint_key(self.method, self.path)


@dataclass
class DocFile:
    service: str
    name: str  # file name without .md
    endpoints: list[Endpoint] = field(default_factory=list)


def endpoint_key(method: str, path: str) -> str:
    """Identity of an endpoint, independent of path parameter names."""
    normalized = re.sub(r"\{[^}]*\}", "{}", path.strip())
    if len(normalized) > 1:
        normalized = normalized.rstrip("/")
    return f"{method.upper()} {normalized}"


def sort_key(method: str, path: str) -> tuple:
    """CRUD order per route: by path (segment-wise), then by method."""
    segments = tuple(path.strip("/").split("/"))
    method = method.upper()
    rank = METHOD_ORDER.index(method) if method in METHOD_ORDER else len(METHOD_ORDER)
    return (segments, rank)
