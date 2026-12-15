"""Load OpenAPI documents (JSON or YAML) and resolve ``$ref`` pointers."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from urllib.parse import unquote

from .errors import SpecError

SUPPORTED_MAJOR_VERSIONS = ("3.0", "3.1")


def parse_document(text: str, source: str) -> Any:
    """Parse JSON or YAML text; ``source`` is only used in messages."""
    stripped = text.lstrip()
    if stripped.startswith("{") or stripped.startswith("["):
        try:
            return json.loads(text)
        except json.JSONDecodeError:
            pass  # Could still be YAML flow style; fall through.
    try:
        import yaml
    except ImportError as exc:  # pragma: no cover - dependency is declared
        raise SpecError(
            f"{source}: reading YAML requires PyYAML (pip install pyyaml)"
        ) from exc

    # libyaml's C parser is roughly ten times faster on large specifications.
    base = getattr(yaml, "CSafeLoader", yaml.SafeLoader)

    class _Loader(base):  # type: ignore[valid-type, misc]
        pass

    # Keep dates, times and similar scalars as plain strings, as JSON would.
    _Loader.yaml_implicit_resolvers = {
        key: [(tag, regexp) for tag, regexp in resolvers if tag != "tag:yaml.org,2002:timestamp"]
        for key, resolvers in base.yaml_implicit_resolvers.items()
    }
    try:
        data = yaml.load(text, Loader=_Loader)  # noqa: S506 - SafeLoader subclass
    except yaml.YAMLError as exc:
        raise SpecError(f"{source}: invalid YAML: {exc}") from exc
    return _string_keys(data, {})


def _string_keys(node: Any, memo: dict[int, Any]) -> Any:
    """YAML turns ``200:`` into an int key; OpenAPI keys are always strings.

    ``memo`` keeps YAML anchors/aliases pointing at one shared object, so a
    schema reused through an alias still produces a single Kotlin type.
    """
    if isinstance(node, (dict, list)) and id(node) in memo:
        return memo[id(node)]
    if isinstance(node, dict):
        out: dict[str, Any] = {}
        memo[id(node)] = out
        for key, value in node.items():
            out[_key_text(key)] = _string_keys(value, memo)
        return out
    if isinstance(node, list):
        items: list[Any] = []
        memo[id(node)] = items
        items.extend(_string_keys(item, memo) for item in node)
        return items
    return node


def _key_text(key: Any) -> str:
    if isinstance(key, bool):
        return "true" if key else "false"
    if key is None:
        return "null"
    return str(key)


RefKey = tuple[str, str]  # (absolute document path, JSON pointer)


class Spec:
    """An OpenAPI document plus every external document it references."""

    def __init__(self, path: Path) -> None:
        self.path = path.resolve()
        self._documents: dict[str, Any] = {}
        self.root = self.document(str(self.path))
        if not isinstance(self.root, dict):
            raise SpecError(f"{path}: an OpenAPI document must be a mapping")
        self._check_version()

    @property
    def root_file(self) -> str:
        return str(self.path)

    def _check_version(self) -> None:
        if "swagger" in self.root:
            raise SpecError(
                f"{self.path.name}: Swagger/OpenAPI 2.0 is not supported; convert it to "
                "OpenAPI 3 first (for example with swagger2openapi)"
            )
        version = str(self.root.get("openapi", ""))
        if not version.startswith(SUPPORTED_MAJOR_VERSIONS):
            raise SpecError(
                f"{self.path.name}: unsupported or missing 'openapi' version {version!r}; "
                "expected 3.0.x or 3.1.x"
            )

    def document(self, file: str) -> Any:
        if file not in self._documents:
            path = Path(file)
            try:
                text = path.read_text(encoding="utf-8")
            except OSError as exc:
                raise SpecError(f"cannot read {path}: {exc.strerror or exc}") from exc
            self._documents[file] = parse_document(text, str(path))
        return self._documents[file]

    def ref_key(self, ref: str, base_file: str) -> RefKey:
        """Turn a ``$ref`` string into an absolute (file, pointer) key."""
        if not isinstance(ref, str):
            raise SpecError(f"$ref must be a string, got {ref!r}")
        location, _, pointer = ref.partition("#")
        if location.startswith(("http://", "https://")):
            raise SpecError(f"remote $ref is not supported: {ref}")
        if location:
            file = str((Path(base_file).parent / unquote(location)).resolve())
        else:
            file = base_file
        return file, pointer

    def lookup(self, key: RefKey) -> Any:
        file, pointer = key
        node = self.document(file)
        if not pointer or pointer == "/":
            return node
        if not pointer.startswith("/"):
            raise SpecError(f"invalid JSON pointer {pointer!r} in {file}")
        for raw in pointer[1:].split("/"):
            part = unquote(raw).replace("~1", "/").replace("~0", "~")
            if isinstance(node, dict) and part in node:
                node = node[part]
            elif isinstance(node, list) and part.isdigit() and int(part) < len(node):
                node = node[int(part)]
            else:
                where = Path(file).name
                raise SpecError(f"unresolvable $ref {where}#{pointer}")
        return node

    def deref(self, node: Any, base_file: str, seen: set[RefKey] | None = None) -> tuple[Any, str]:
        """Follow ``$ref`` chains of a non-schema object (parameter, body, ...)."""
        seen = set() if seen is None else seen
        while isinstance(node, dict) and "$ref" in node:
            key = self.ref_key(node["$ref"], base_file)
            if key in seen:
                raise SpecError(f"circular $ref {node['$ref']}")
            seen.add(key)
            node = self.lookup(key)
            base_file = key[0]
        return node, base_file
