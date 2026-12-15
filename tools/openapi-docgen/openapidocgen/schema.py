"""Turning JSON schemas into documentation types, validation rules and examples."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from .spec import Resolver, ref_name

MAX_DEPTH = 6

# Fixed sample values keep generated examples deterministic.
FORMAT_EXAMPLES: dict[str, Any] = {
    "date": "2026-01-01",
    "date-time": "2026-01-01T09:00:00Z",
    "time": "09:00:00",
    "partial-time": "09:00:00",
    "uuid": "3fa85f64-5717-4562-b3fc-2c963f66afa6",
    "email": "student@scrumd.app",
    "uri": "https://scrumd.app",
    "url": "https://scrumd.app",
    "hostname": "scrumd.app",
    "ipv4": "127.0.0.1",
    "ipv6": "::1",
    "byte": "U2NydW1kYXBw",
    "binary": "<binary>",
    "password": "********",
}

FORMAT_TYPES = {
    ("integer", "int64"): "Long",
    ("integer", "int32"): "Int",
    ("integer", None): "Int",
    ("number", "double"): "Double",
    ("number", "float"): "Float",
    ("number", None): "Double",
    ("boolean", None): "Boolean",
    ("string", "date"): "Date",
    ("string", "date-time"): "DateTime",
    ("string", "time"): "LocalTime",
    ("string", "partial-time"): "LocalTime",
    ("string", "uuid"): "UUID",
    ("string", "binary"): "File",
    ("string", None): "String",
}

FORMAT_HINTS = {
    "date": "Format: YYYY-MM-DD",
    "date-time": "Format: YYYY-MM-DDTHH:mm:ssZ",
    "time": "Format: HH:mm:ss",
    "partial-time": "Format: HH:mm:ss",
    "year-month": "Format: YYYY-MM",
}


@dataclass
class Normalized:
    """A schema with ``$ref``/``allOf``/nullable-unions collapsed."""

    schema: dict[str, Any]
    nullable: bool
    name: str | None  # component name, when the schema came from a $ref


class SchemaTools:
    def __init__(self, resolver: Resolver):
        self.resolver = resolver

    # ------------------------------------------------------------------ shape

    def normalize(self, schema: Any) -> Normalized:
        if not isinstance(schema, dict):
            return Normalized({}, False, None)
        name = ref_name(schema)
        schema = self.resolver.deref(schema)
        if not isinstance(schema, dict):
            return Normalized({}, False, name)
        nullable = bool(schema.get("nullable"))

        types = schema.get("type")
        if isinstance(types, list):  # OpenAPI 3.1: type: [string, "null"]
            non_null = [t for t in types if t != "null"]
            nullable = nullable or len(non_null) != len(types)
            schema = {**schema, "type": non_null[0] if len(non_null) == 1 else non_null or None}
            if schema["type"] is None:
                schema.pop("type")

        for key in ("oneOf", "anyOf"):
            options = schema.get(key)
            if isinstance(options, list):
                non_null = [o for o in options if not _is_null_schema(o)]
                if len(non_null) != len(options):
                    nullable = True
                if len(non_null) == 1:
                    inner = self.normalize(non_null[0])
                    rest = {k: v for k, v in schema.items() if k != key}
                    return Normalized(
                        {**inner.schema, **rest}, nullable or inner.nullable, inner.name or name
                    )

        if isinstance(schema.get("allOf"), list):
            merged: dict[str, Any] = {}
            properties: dict[str, Any] = {}
            required: list[str] = []
            inner_name = None
            parts = schema["allOf"]
            for part in parts:
                inner = self.normalize(part)
                if len(parts) == 1:
                    inner_name = inner.name
                nullable = nullable or inner.nullable
                properties.update(inner.schema.get("properties", {}))
                required.extend(inner.schema.get("required", []))
                merged.update({k: v for k, v in inner.schema.items() if k not in ("properties", "required")})
            rest = {k: v for k, v in schema.items() if k != "allOf"}
            properties.update(rest.pop("properties", {}))
            required.extend(rest.pop("required", []))
            merged.update(rest)
            if properties:
                merged["properties"] = properties
                merged.setdefault("type", "object")
            if required:
                merged["required"] = list(dict.fromkeys(required))
            return Normalized(merged, nullable, name or inner_name)

        return Normalized(schema, nullable, name)

    def kind(self, schema: dict[str, Any]) -> str | None:
        kind = schema.get("type")
        if kind is None:
            if "properties" in schema or "additionalProperties" in schema:
                return "object"
            if "items" in schema:
                return "array"
            if "enum" in schema and schema["enum"]:
                return _json_kind(schema["enum"][0])
        return kind if isinstance(kind, str) else None

    # ------------------------------------------------------------------ types

    def type_name(self, schema: Any, *, with_nullable: bool = True, depth: int = 0) -> str:
        norm = self.normalize(schema)
        name = self._type_name(norm, depth)
        if with_nullable and norm.nullable:
            name += "?"
        return name

    def _type_name(self, norm: Normalized, depth: int) -> str:
        schema = norm.schema
        kind = self.kind(schema)
        fmt = schema.get("format")
        if kind == "array":
            if depth > MAX_DEPTH:
                return "List"
            return f"List<{self.type_name(schema.get('items', {}), depth=depth + 1)}>"
        if kind == "object":
            if norm.name:
                return norm.name
            extra = schema.get("additionalProperties")
            if isinstance(extra, dict) and depth <= MAX_DEPTH:
                return f"Map<String, {self.type_name(extra, depth=depth + 1)}>"
            return "Object"
        if kind is None:
            return norm.name or "Any"
        if kind == "string" and norm.name and schema.get("enum"):
            return norm.name  # named enum component
        if kind == "string" and fmt == "year-month":
            return "YearMonth"
        found = FORMAT_TYPES.get((kind, fmt)) or FORMAT_TYPES.get((kind, None))
        return found or kind.capitalize()

    # ------------------------------------------------------------- validation

    def validation(self, schema: Any) -> str:
        """Human readable validation rules, Dutch, as used in the docs tables."""
        s = self.normalize(schema).schema
        rules: list[str] = []
        lo = s.get("minimum")
        # @Size(max = n) emits minLength: 0, which is no real rule.
        for key in ("minLength", "minItems"):
            if s.get(key):
                lo = s[key]
        hi = s.get("maxLength", s.get("maximum", s.get("maxItems")))
        if s.get("exclusiveMinimum") is not None and not isinstance(s.get("exclusiveMinimum"), bool):
            rules.append(f"> {_num(s['exclusiveMinimum'])}")
        elif lo is not None:
            rules.append(f"min {_num(lo)}")
        if s.get("exclusiveMaximum") is not None and not isinstance(s.get("exclusiveMaximum"), bool):
            rules.append(f"< {_num(s['exclusiveMaximum'])}")
        elif hi is not None:
            rules.append(f"max {_num(hi)}")
        if s.get("uniqueItems"):
            rules.append("unieke items")
        if s.get("enum"):
            rules.append("een van: " + ", ".join(_enum_value(v) for v in s["enum"]))
        if s.get("pattern"):
            rules.append(f"patroon: `{s['pattern']}`")
        if s.get("format") in ("email", "uri", "url", "uuid"):
            rules.append(f"geldig {s['format']}")
        return ", ".join(rules)

    def hint(self, schema: Any) -> str:
        """Extra explanation for parameter tables: format, enum, default."""
        s = self.normalize(schema).schema
        parts: list[str] = []
        fmt = FORMAT_HINTS.get(s.get("format", ""))
        if fmt:
            parts.append(fmt)
        if s.get("enum"):
            parts.append("Een van: " + ", ".join(_enum_value(v) for v in s["enum"]))
        if "default" in s and s["default"] is not None:
            parts.append(f"Standaard: `{_scalar(s['default'])}`")
        validation = self.validation_bounds(s)
        if validation:
            parts.append(validation)
        return ", ".join(parts)

    def validation_bounds(self, s: dict[str, Any]) -> str:
        lo = s.get("minimum", s.get("minLength"))
        hi = s.get("maximum", s.get("maxLength"))
        if lo is not None and hi is not None:
            return f"Tussen {_num(lo)} en {_num(hi)}"
        if lo is not None:
            return f"Minimaal {_num(lo)}"
        if hi is not None:
            return f"Maximaal {_num(hi)}"
        return ""

    # --------------------------------------------------------------- examples

    def example(self, schema: Any, depth: int = 0, _stack: tuple[str, ...] = ()) -> Any:
        """Build a representative example value for *schema*."""
        norm = self.normalize(schema)
        s = norm.schema
        if "example" in s:
            return s["example"]
        if isinstance(s.get("examples"), list) and s["examples"]:
            return s["examples"][0]
        if "const" in s:
            return s["const"]
        if "default" in s and s["default"] is not None:
            return s["default"]
        if s.get("enum"):
            return next((v for v in s["enum"] if v is not None), None)
        if norm.name and norm.name in _stack:
            return {}  # recursive structure: stop expanding
        stack = _stack + ((norm.name,) if norm.name else ())

        kind = self.kind(s)
        if kind == "object":
            if depth > MAX_DEPTH:
                return {}
            props = s.get("properties") or {}
            if props:
                return {
                    key: self.example(value, depth + 1, stack) for key, value in props.items()
                }
            extra = s.get("additionalProperties")
            if isinstance(extra, dict):
                return {"key": self.example(extra, depth + 1, stack)}
            return {}
        if kind == "array":
            if depth > MAX_DEPTH:
                return []
            return [self.example(s.get("items", {}), depth + 1, stack)]
        if kind == "integer":
            return _bounded(s, 1)
        if kind == "number":
            return _bounded(s, 1.5)
        if kind == "boolean":
            return True
        if kind == "string":
            fmt = s.get("format")
            if fmt in FORMAT_EXAMPLES:
                return FORMAT_EXAMPLES[fmt]
            if fmt == "year-month":
                return "2026-01"
            return "string"
        if s.get("oneOf") or s.get("anyOf"):
            first = (s.get("oneOf") or s.get("anyOf"))[0]
            return self.example(first, depth + 1, stack)
        return None

    def param_example(self, param: dict[str, Any]) -> Any:
        if "example" in param:
            return param["example"]
        examples = param.get("examples")
        if isinstance(examples, dict) and examples:
            first = self.resolver.deref(next(iter(examples.values())))
            if isinstance(first, dict) and "value" in first:
                return first["value"]
        return self.example(param.get("schema", {}))

    # ---------------------------------------------------------------- flatten

    def fields(self, schema: Any, prefix: str = "", depth: int = 0,
               _stack: tuple[str, ...] = ()) -> list["Field"]:
        """Flatten an object schema into ``a``, ``a.b``, ``a[].c`` field rows."""
        norm = self.normalize(schema)
        s = norm.schema
        kind = self.kind(s)
        if kind == "array" and not prefix:
            # Top-level array body: describe its items with a ``[]`` prefix.
            return self.fields(s.get("items", {}), "[]", depth + 1, _stack)
        if kind != "object" or depth > MAX_DEPTH or (norm.name and norm.name in _stack):
            return []
        stack = _stack + ((norm.name,) if norm.name else ())
        required = set(s.get("required") or [])
        rows: list[Field] = []
        for key, value in (s.get("properties") or {}).items():
            child = self.normalize(value)
            if child.schema.get("readOnly"):
                continue
            path = f"{prefix}.{key}" if prefix else key
            rows.append(
                Field(
                    name=path,
                    type=self.type_name(value),
                    required=key in required,
                    validation=self.validation(value),
                    description=_one_line(child.schema.get("description", "")),
                )
            )
            child_kind = self.kind(child.schema)
            if child_kind == "object":
                rows.extend(self.fields(value, path, depth + 1, stack))
            elif child_kind == "array":
                rows.extend(self.fields(child.schema.get("items", {}), f"{path}[]", depth + 1, stack))
        return rows


@dataclass
class Field:
    name: str
    type: str
    required: bool
    validation: str
    description: str = ""


def _is_null_schema(node: Any) -> bool:
    return isinstance(node, dict) and node.get("type") == "null"


def _json_kind(value: Any) -> str | None:
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, int):
        return "integer"
    if isinstance(value, float):
        return "number"
    if isinstance(value, str):
        return "string"
    return None


def _bounded(s: dict[str, Any], fallback: Any) -> Any:
    lo = s.get("minimum")
    hi = s.get("maximum")
    if lo is not None and fallback < lo:
        return lo
    if hi is not None and fallback > hi:
        return hi
    return fallback


def _num(value: Any) -> str:
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value)


def _scalar(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


def _enum_value(value: Any) -> str:
    return "null" if value is None else f"`{_scalar(value)}`"


def _one_line(text: str) -> str:
    return " ".join(str(text).split())
