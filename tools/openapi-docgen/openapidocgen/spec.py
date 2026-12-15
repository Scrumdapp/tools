"""Loading OpenAPI documents and resolving local ``$ref`` pointers."""

from __future__ import annotations

import json
import sys
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from .errors import SpecError

HTTP_TIMEOUT = 30


def is_url(source: str) -> bool:
    return source.startswith(("http://", "https://"))


def load_spec(source: str, base_dir: Path | None = None) -> dict[str, Any]:
    """Load an OpenAPI document from a file path, an http(s) URL or ``-`` (stdin)."""
    if source == "-":
        text = sys.stdin.read()
        origin = "<stdin>"
    elif is_url(source):
        text = _fetch(source)
        origin = source
    else:
        path = Path(source)
        if base_dir is not None and not path.is_absolute():
            path = base_dir / path
        try:
            text = path.read_text(encoding="utf-8")
        except OSError as exc:
            raise SpecError(f"cannot read spec {path}: {exc.strerror or exc}") from exc
        origin = str(path)
    spec = parse_spec(text, origin)
    validate_spec(spec, origin)
    return spec


def _fetch(url: str) -> str:
    request = urllib.request.Request(
        url, headers={"Accept": "application/json, application/yaml;q=0.9, */*;q=0.1"}
    )
    try:
        with urllib.request.urlopen(request, timeout=HTTP_TIMEOUT) as response:  # noqa: S310
            charset = response.headers.get_content_charset() or "utf-8"
            return response.read().decode(charset)
    except urllib.error.HTTPError as exc:
        raise SpecError(f"cannot fetch spec {url}: HTTP {exc.code}") from exc
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        reason = getattr(exc, "reason", exc)
        raise SpecError(f"cannot fetch spec {url}: {reason}") from exc


def parse_spec(text: str, origin: str = "<spec>") -> dict[str, Any]:
    """Parse JSON, falling back to YAML when PyYAML is installed."""
    stripped = text.lstrip()
    if stripped.startswith(("{", "[")):
        try:
            data = json.loads(text)
        except json.JSONDecodeError as exc:
            raise SpecError(f"{origin}: invalid JSON: {exc}") from exc
    else:
        try:
            import yaml  # type: ignore[import-untyped]
        except ImportError as exc:
            raise SpecError(
                f"{origin}: looks like YAML but PyYAML is not installed "
                "(install the 'yaml' extra or use a JSON spec)"
            ) from exc
        try:
            data = yaml.safe_load(text)
        except yaml.YAMLError as exc:
            raise SpecError(f"{origin}: invalid YAML: {exc}") from exc
    if not isinstance(data, dict):
        raise SpecError(f"{origin}: an OpenAPI document must be an object")
    return data


def validate_spec(spec: dict[str, Any], origin: str = "<spec>") -> None:
    version = spec.get("openapi")
    if version is None:
        if "swagger" in spec:
            raise SpecError(
                f"{origin}: Swagger 2.0 is not supported, convert it to OpenAPI 3 first"
            )
        raise SpecError(f"{origin}: missing 'openapi' version field")
    if not str(version).startswith("3."):
        raise SpecError(f"{origin}: unsupported OpenAPI version {version!r} (need 3.x)")
    if not isinstance(spec.get("paths", {}), dict):
        raise SpecError(f"{origin}: 'paths' must be an object")


class Resolver:
    """Resolves local JSON pointers (``#/components/...``) within one document."""

    def __init__(self, spec: dict[str, Any]):
        self.spec = spec

    def lookup(self, ref: str) -> Any:
        if not ref.startswith("#/"):
            raise SpecError(f"only local $ref values are supported, got {ref!r}")
        node: Any = self.spec
        for raw in ref[2:].split("/"):
            part = raw.replace("~1", "/").replace("~0", "~")
            if isinstance(node, dict) and part in node:
                node = node[part]
            elif isinstance(node, list) and part.isdigit() and int(part) < len(node):
                node = node[int(part)]
            else:
                raise SpecError(f"unresolvable $ref {ref!r}")
        return node

    def deref(self, node: Any, _seen: frozenset[str] = frozenset()) -> Any:
        """Follow ``$ref`` chains on *node* itself (not recursively into children)."""
        while isinstance(node, dict) and "$ref" in node:
            ref = node["$ref"]
            if ref in _seen:
                raise SpecError(f"circular $ref {ref!r}")
            _seen = _seen | {ref}
            target = self.lookup(ref)
            # OpenAPI 3.1 allows siblings next to $ref; they override the target.
            siblings = {k: v for k, v in node.items() if k != "$ref"}
            if siblings and isinstance(target, dict):
                target = {**target, **siblings}
            node = target
        return node


def ref_name(node: Any) -> str | None:
    """The component name a ``$ref`` points to, e.g. ``SessionResponseDto``."""
    if isinstance(node, dict) and isinstance(node.get("$ref"), str):
        return node["$ref"].rsplit("/", 1)[-1]
    return None
