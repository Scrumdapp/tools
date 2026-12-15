"""Convert OpenAPI schemas into Kotlin types and model declarations."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .config import Config
from .errors import SpecError
from .ktypes import (
    ANY,
    BOOLEAN,
    BYTE_ARRAY,
    DOUBLE,
    FLOAT,
    FREE_FORM_OBJECT,
    INT,
    LONG,
    STRING,
    KType,
    kt,
    list_of,
    map_of,
    set_of,
)
from .loader import RefKey, Spec
from .model import (
    AliasModel,
    DataClassModel,
    EnumConstant,
    EnumModel,
    Model,
    Property,
    SealedModel,
    SubType,
)
from .naming import NameRegistry, camel_case, class_name, constant_case, kotlin_string, pascal_case

_STRING_FORMATS = {
    "date": "java.time.LocalDate",
    "date-time": "java.time.OffsetDateTime",
    "uuid": "java.util.UUID",
    "uri": "java.net.URI",
    "url": "java.net.URI",
    "duration": "java.time.Duration",
}


def _types(schema: dict[str, Any]) -> list[str]:
    """The non-null JSON types a schema declares (3.0 string or 3.1 list)."""
    declared = schema.get("type")
    if declared is None:
        return []
    if isinstance(declared, str):
        return [] if declared == "null" else [declared]
    if isinstance(declared, list):
        return [item for item in declared if item != "null"]
    raise SpecError(f"invalid schema type {declared!r}")


def is_nullable(schema: Any) -> bool:
    if not isinstance(schema, dict):
        return False
    if schema.get("nullable") is True:
        return True
    declared = schema.get("type")
    if isinstance(declared, list) and "null" in declared:
        return True
    if "enum" in schema and None in (schema.get("enum") or []):
        return True
    return False


def _is_null_schema(schema: Any) -> bool:
    if not isinstance(schema, dict):
        return False
    declared = schema.get("type")
    return declared == "null" or declared == ["null"] or schema.get("enum") == [None]


def _non_null_members(schema: dict[str, Any], keyword: str) -> list[Any]:
    members = schema.get(keyword) or []
    if not isinstance(members, list):
        raise SpecError(f"'{keyword}' must be a list")
    return [member for member in members if not _is_null_schema(member)]


def _has_null_member(schema: dict[str, Any]) -> bool:
    return any(
        _is_null_schema(member)
        for keyword in ("oneOf", "anyOf")
        for member in (schema.get(keyword) or [])
    )


def _meaningful(schema: Any) -> bool:
    """False for annotation-only fragments such as ``{description: ...}``."""
    if not isinstance(schema, dict):
        return schema is not True
    annotation_only = {
        "description",
        "title",
        "nullable",
        "readOnly",
        "writeOnly",
        "deprecated",
        "example",
        "examples",
        "default",
        "externalDocs",
        "xml",
    }
    return any(key not in annotation_only and not key.startswith("x-") for key in schema)


@dataclass
class _SealedPlan:
    discriminator: str | None
    members: list[RefKey]
    mapping: dict[RefKey, str]
    has_own_properties: bool


class SchemaConverter:
    def __init__(self, spec: Spec, config: Config, warnings: list[str]) -> None:
        self.spec = spec
        self.config = config
        self.warnings = warnings
        self.models: dict[str, Model] = {}
        self.names = NameRegistry(case_insensitive=True)
        self._component_types: dict[RefKey, KType] = {}
        self._component_names: dict[RefKey, str] = {}
        self._wire_names: dict[RefKey, str] = {}
        self._pending: list[RefKey] = []
        self._defined: set[RefKey] = set()
        self._inline_cache: dict[int, KType] = {}
        self._keep_alive: list[Any] = []
        self._sealed_plans: dict[RefKey, _SealedPlan] = {}
        self._sealed_base_keys: dict[str, RefKey] = {}

    # -- public API ----------------------------------------------------------

    def model_type(self, name: str) -> KType:
        return kt(f"{self.config.model_package}.{name}")

    def register_components(self) -> None:
        """Name every component schema and work out polymorphic hierarchies."""
        schemas = (self.spec.root.get("components") or {}).get("schemas") or {}
        if not isinstance(schemas, dict):
            raise SpecError("components.schemas must be a mapping")
        for wire_name in schemas:
            key = (self.spec.root_file, "/components/schemas/" + _escape_pointer(wire_name))
            self._register(key, wire_name)
        self._plan_polymorphism()

    def define_all(self) -> None:
        """Define every registered component and anything they pull in."""
        while self._pending:
            key = self._pending.pop(0)
            if key not in self._defined:
                self._define_component(key)

    def type_for(self, schema: Any, file: str, hint: str) -> KType:
        """The Kotlin type for ``schema``; inline objects/enums get ``hint`` as name."""
        if schema is None or schema is True or schema is False:
            return ANY
        if not isinstance(schema, dict):
            raise SpecError(f"expected a schema object, got {schema!r}")
        nullable = is_nullable(schema) or _has_null_member(schema)
        if "$ref" in schema:
            key = self.spec.ref_key(schema["$ref"], file)
            result = self._ref_type(key, hint)
            return result.as_nullable(nullable or result.nullable)
        cached = self._inline_cache.get(id(schema))
        if cached is not None:
            return cached
        result = self._inline_type(schema, file, hint)
        result = result.as_nullable(nullable or result.nullable)
        self._inline_cache[id(schema)] = result
        self._keep_alive.append(schema)
        return result

    def resolve_schema(self, schema: Any, file: str) -> tuple[Any, str]:
        """Follow ``$ref`` chains to the actual schema object."""
        seen: set[RefKey] = set()
        while isinstance(schema, dict) and "$ref" in schema:
            key = self.spec.ref_key(schema["$ref"], file)
            if key in seen:
                raise SpecError(f"circular $ref {schema['$ref']}")
            seen.add(key)
            schema, file = self.spec.lookup(key), key[0]
        return schema, file

    def object_properties(
        self, schema: Any, file: str
    ) -> tuple[dict[str, tuple[Any, str]], set[str]]:
        """Merged properties (following ``$ref`` and ``allOf``) and required names."""
        props: dict[str, tuple[Any, str]] = {}
        required: set[str] = set()
        self._collect(schema, file, props, required, set())
        return props, required

    def finalize(self) -> None:
        """Link sealed interfaces to their subtypes once every model exists."""
        for model in list(self.models.values()):
            if isinstance(model, SealedModel):
                self._link_sealed(model)

    # -- components ----------------------------------------------------------

    def _register(self, key: RefKey, wire_name: str) -> KType:
        mapped = self.config.schema_mappings.get(wire_name)
        if mapped:
            result = kt(mapped)
            self._component_types[key] = result
            self._defined.add(key)
            return result
        name = self.names.reserve(class_name(wire_name))
        result = self.model_type(name)
        self._component_types[key] = result
        self._component_names[key] = name
        self._wire_names[key] = wire_name
        self._pending.append(key)
        return result

    def _ref_type(self, key: RefKey, hint: str) -> KType:
        if key in self._component_types:
            # Declarations are never nullable; a nullable component makes
            # every reference to it nullable instead.
            target = self.spec.lookup(key)
            nullable = is_nullable(target) or (isinstance(target, dict) and _has_null_member(target))
            return self._component_types[key].as_nullable(nullable)
        target = self.spec.lookup(key)
        # A $ref into another file (or to a nested node) names a model only
        # when the target needs a class of its own; plain types stay inline.
        if isinstance(target, dict) and self._needs_class(target):
            segment = key[1].rsplit("/", 1)[-1] if key[1].strip("/") else Path(key[0]).stem
            wire_name = segment.replace("~1", "/").replace("~0", "~")
            result = self._register(key, wire_name)
            self.define_all()
            return result
        return self.type_for(target, key[0], hint)

    def _needs_class(self, schema: dict[str, Any]) -> bool:
        kind = self._kind(schema)
        return kind in {"enum", "object", "union"}

    def _kind(self, schema: dict[str, Any]) -> str:
        if "$ref" in schema and not _meaningful({k: v for k, v in schema.items() if k != "$ref"}):
            return "ref"
        types = _types(schema)
        enum = [value for value in (schema.get("enum") or []) if value is not None]
        if enum and (not types or types[0] in {"string", "integer", "number"}) and len(types) <= 1:
            if all(isinstance(value, bool) for value in enum):
                return "simple"
            return "enum"
        if schema.get("allOf"):
            parts = [part for part in schema["allOf"] if _meaningful(part)]
            if len(parts) == 1 and not schema.get("properties"):
                return "single"
            return "object"
        for keyword in ("oneOf", "anyOf"):
            if schema.get(keyword):
                if len(_non_null_members(schema, keyword)) == 1 and not schema.get("properties"):
                    return "single"
                return "union"
        if schema.get("properties"):
            return "object"
        if types == ["object"] or (not types and "additionalProperties" in schema):
            return "map"
        return "simple"

    def _define_component(self, key: RefKey) -> None:
        self._defined.add(key)
        name = self._component_names[key]
        schema = self.spec.lookup(key)
        file = key[0]
        if not isinstance(schema, dict):
            schema = {} if schema is True else {"not": {}}
        self._inline_cache[id(schema)] = self._component_types[key]
        self._keep_alive.append(schema)

        plan = self._sealed_plans.get(key)
        if plan is not None:
            self._define_sealed(name, schema, file, plan, key)
            return
        kind = self._kind(schema)
        if kind == "enum":
            self._define_enum(name, schema)
        elif kind == "object":
            self._define_object(name, schema, file)
        elif kind == "union":
            self._define_union(name, schema, file)
        else:
            self._define_alias(name, schema, file)

    def _define_alias(self, name: str, schema: dict[str, Any], file: str) -> None:
        qualified = f"{self.config.model_package}.{name}"
        # Compute the target without the cache entry that points at ourselves.
        self._inline_cache.pop(id(schema), None)
        target = self._inline_or_ref(schema, file, name)
        self._inline_cache[id(schema)] = self.model_type(name)
        if any(part.qualified == qualified for part in target.walk()):
            self.warnings.append(f"{name}: recursive alias replaced by Any")
            target = _replace(target, qualified, ANY)
        target = target.as_nullable(False)
        self.models[name] = AliasModel(
            name=name,
            target=target,
            description=_description(schema),
            deprecated=bool(schema.get("deprecated")),
        )

    def _inline_or_ref(self, schema: dict[str, Any], file: str, hint: str) -> KType:
        if "$ref" in schema:
            key = self.spec.ref_key(schema["$ref"], file)
            result = self._ref_type(key, hint)
            return result.as_nullable(is_nullable(schema) or result.nullable)
        return self._inline_type(schema, file, hint).as_nullable(is_nullable(schema))

    # -- inline schemas ------------------------------------------------------

    def _inline_type(self, schema: dict[str, Any], file: str, hint: str) -> KType:
        kind = self._kind(schema)
        if kind == "enum":
            name = self.names.reserve(class_name(hint))
            self._define_enum(name, schema)
            return self.model_type(name)
        if kind == "object":
            name = self.names.reserve(class_name(hint))
            result = self.model_type(name)
            self._inline_cache[id(schema)] = result
            self._keep_alive.append(schema)
            self._define_object(name, schema, file)
            return result
        if kind == "union":
            return self._inline_union(schema, file, hint)
        if kind == "ref":
            return self.type_for({"$ref": schema["$ref"]}, file, hint)
        if kind == "single":
            return self.type_for(_single_part(schema), file, hint)
        if kind == "map":
            return self._map_type(schema, file, hint)
        return self._simple_type(schema, file, hint)

    def _map_type(self, schema: dict[str, Any], file: str, hint: str) -> KType:
        additional = schema.get("additionalProperties")
        if isinstance(additional, dict) and additional:
            return map_of(self.type_for(additional, file, hint + "Value"))
        return FREE_FORM_OBJECT

    def _simple_type(self, schema: dict[str, Any], file: str, hint: str) -> KType:
        types = _types(schema)
        if "const" in schema and not types:
            const = schema["const"]
            types = ["boolean" if isinstance(const, bool) else "integer" if isinstance(const, int) else "string"]
        if not types:
            if "items" in schema:
                types = ["array"]
            elif "additionalProperties" in schema:
                return self._map_type(schema, file, hint)
            else:
                return ANY
        if len(types) > 1:
            return ANY
        kind = types[0]
        fmt = schema.get("format")
        mapped = self._mapped(kind, fmt)
        if mapped is not None:
            return mapped
        if kind == "array":
            item = self.type_for(schema.get("items"), file, hint + "Item")
            return set_of(item) if schema.get("uniqueItems") else list_of(item)
        if kind == "object":
            return self._map_type(schema, file, hint)
        if kind == "string":
            if fmt in _STRING_FORMATS:
                return kt(_STRING_FORMATS[fmt])
            if fmt in {"byte", "binary"}:
                return BYTE_ARRAY
            return STRING
        if kind == "integer":
            return LONG if fmt == "int64" else INT
        if kind == "number":
            if fmt == "float":
                return FLOAT
            if fmt == "double":
                return DOUBLE
            return kt("java.math.BigDecimal")
        if kind == "boolean":
            return BOOLEAN
        raise SpecError(f"unsupported schema type {kind!r}")

    def _mapped(self, kind: str, fmt: Any) -> KType | None:
        mappings = self.config.type_mappings
        if fmt and f"{kind}:{fmt}" in mappings:
            return kt(mappings[f"{kind}:{fmt}"])
        if kind in mappings:
            return kt(mappings[kind])
        return None

    # -- objects -------------------------------------------------------------

    def _collect(
        self,
        schema: Any,
        file: str,
        props: dict[str, tuple[Any, str]],
        required: set[str],
        seen: set[RefKey],
    ) -> None:
        if not isinstance(schema, dict):
            return
        if "$ref" in schema:
            key = self.spec.ref_key(schema["$ref"], file)
            if key in seen:
                return
            seen.add(key)
            self._collect(self.spec.lookup(key), key[0], props, required, seen)
            return
        for part in schema.get("allOf") or []:
            self._collect(part, file, props, required, seen)
        for keyword in ("oneOf", "anyOf"):
            if schema.get(keyword) and (schema.get("allOf") or schema.get("properties")):
                self.warnings.append(
                    f"'{keyword}' next to properties is ignored; only the shared properties are generated"
                )
        for prop_name, prop_schema in (schema.get("properties") or {}).items():
            props[prop_name] = (prop_schema, file)
        required.update(str(name) for name in schema.get("required") or [])

    def _define_object(self, name: str, schema: dict[str, Any], file: str) -> None:
        props, required = self.object_properties(schema, file)
        if not props:
            self.models[name] = AliasModel(name, self._map_type(schema, file, name), _description(schema))
            return
        self.models[name] = DataClassModel(
            name=name,
            properties=self._properties(name, props, required),
            description=_description(schema),
            deprecated=bool(schema.get("deprecated")),
        )

    def _properties(
        self, owner: str, props: dict[str, tuple[Any, str]], required: set[str]
    ) -> list[Property]:
        registry = NameRegistry()
        result: list[Property] = []
        for json_name, (prop_schema, prop_file) in props.items():
            prop_type = self.type_for(prop_schema, prop_file, owner + pascal_case(json_name))
            is_required = json_name in required
            if not is_required:
                prop_type = prop_type.as_nullable()
            resolved, _ = self.resolve_schema(prop_schema, prop_file)
            description = _description(prop_schema) or _description(resolved)
            result.append(
                Property(
                    json_name=json_name,
                    name=registry.reserve(camel_case(json_name)),
                    type=prop_type,
                    required=is_required,
                    description=description,
                    deprecated=bool(isinstance(prop_schema, dict) and prop_schema.get("deprecated")),
                )
            )
        return result

    # -- enums ---------------------------------------------------------------

    def _define_enum(self, name: str, schema: dict[str, Any]) -> None:
        values = [value for value in schema.get("enum") or [] if value is not None]
        types = _types(schema)
        if types == ["integer"] or (not types and all(isinstance(v, int) for v in values)):
            value_type = LONG if schema.get("format") == "int64" else INT
            values = [int(value) for value in values]
        elif types == ["number"]:
            value_type = DOUBLE
            values = [float(value) for value in values]
        else:
            value_type = STRING
            values = [_enum_text(value) for value in values]
        var_names = schema.get("x-enum-varnames") or schema.get("x-enumNames") or []
        registry = NameRegistry({"entries", "values", "valueOf"})
        constants: list[EnumConstant] = []
        seen_values: set[Any] = set()
        for index, value in enumerate(values):
            if value in seen_values:
                continue
            seen_values.add(value)
            if index < len(var_names) and isinstance(var_names[index], str):
                base = constant_case(var_names[index])
            elif isinstance(value, (int, float)):
                base = "VALUE_" + str(value).replace("-", "MINUS_").replace(".", "_")
            else:
                base = constant_case(value)
            constants.append(EnumConstant(name=registry.reserve(base), value=value))
        self.models[name] = EnumModel(
            name=name,
            value_type=value_type,
            constants=constants,
            description=_description(schema),
            deprecated=bool(schema.get("deprecated")),
        )

    # -- polymorphism --------------------------------------------------------

    def _plan_polymorphism(self) -> None:
        components = {
            key: self.spec.lookup(key) for key in list(self._component_names) if key[0] == self.spec.root_file
        }
        for key, schema in components.items():
            if not isinstance(schema, dict):
                continue
            discriminator = schema.get("discriminator")
            members: list[RefKey] = []
            union = schema.get("oneOf") or schema.get("anyOf")
            if union:
                members = self._union_member_keys(schema, key[0])
                if members is None:
                    continue
            elif isinstance(discriminator, dict):
                # allOf inheritance: subtypes reference this schema in allOf.
                for other_key, other in components.items():
                    if other_key == key or not isinstance(other, dict):
                        continue
                    for part in other.get("allOf") or []:
                        if isinstance(part, dict) and "$ref" in part:
                            if self.spec.ref_key(part["$ref"], other_key[0]) == key:
                                members.append(other_key)
            else:
                continue
            mapping = self._discriminator_mapping(discriminator, key[0])
            for target in mapping:
                if target not in members:
                    members.append(target)
            if not members:
                continue
            self._sealed_plans[key] = _SealedPlan(
                discriminator=discriminator.get("propertyName") if isinstance(discriminator, dict) else None,
                members=members,
                mapping=mapping,
                has_own_properties=not union,
            )

    def _union_member_keys(self, schema: dict[str, Any], file: str) -> list[RefKey] | None:
        """Member keys when every member is a ``$ref`` to an object schema."""
        keyword = "oneOf" if schema.get("oneOf") else "anyOf"
        members = _non_null_members(schema, keyword)
        if len(members) < 2:
            return None
        keys: list[RefKey] = []
        for member in members:
            if not isinstance(member, dict) or "$ref" not in member:
                return None
            key = self.spec.ref_key(member["$ref"], file)
            target, _ = self.resolve_schema(member, file)
            if not isinstance(target, dict) or self._kind(target) != "object":
                return None
            if key in self._component_types and key not in self._component_names:
                return None  # schema-mapped classes cannot implement our interface
            keys.append(key)
        return keys

    def _discriminator_mapping(self, discriminator: Any, file: str) -> dict[RefKey, str]:
        mapping: dict[RefKey, str] = {}
        if not isinstance(discriminator, dict):
            return mapping
        for value, target in (discriminator.get("mapping") or {}).items():
            if not isinstance(target, str):
                continue
            ref = target if "#" in target or "/" in target or "." in target else f"#/components/schemas/{target}"
            mapping.setdefault(self.spec.ref_key(ref, file), str(value))
        return mapping

    def _define_sealed(
        self, name: str, schema: dict[str, Any], file: str, plan: _SealedPlan, key: RefKey
    ) -> None:
        subtypes: list[SubType] = []
        for member in plan.members:
            member_type = self._ref_type(member, name)
            value = plan.mapping.get(member)
            if value is None and plan.discriminator:
                value = self._wire_names.get(member) or member_type.simple
            subtypes.append(SubType(class_name=member_type.qualified, discriminator_value=value))
        properties: list[Property] = []
        if plan.has_own_properties:
            props, required = self.object_properties(schema, file)
            properties = self._properties(name, props, required)
        self.models[name] = SealedModel(
            name=name,
            discriminator=plan.discriminator,
            subtypes=subtypes,
            properties=properties,
            description=_description(schema),
            deprecated=bool(schema.get("deprecated")),
        )
        self._sealed_base_keys[name] = key

    def _define_union(self, name: str, schema: dict[str, Any], file: str) -> None:
        self.models[name] = AliasModel(name, ANY, _description(schema), bool(schema.get("deprecated")))

    def _inline_union(self, schema: dict[str, Any], file: str, hint: str) -> KType:
        keys = self._union_member_keys(schema, file)
        if keys is None:
            return ANY
        name = self.names.reserve(class_name(hint))
        discriminator = schema.get("discriminator")
        plan = _SealedPlan(
            discriminator=discriminator.get("propertyName") if isinstance(discriminator, dict) else None,
            members=keys,
            mapping=self._discriminator_mapping(discriminator, file),
            has_own_properties=False,
        )
        result = self.model_type(name)
        self._inline_cache[id(schema)] = result
        self._keep_alive.append(schema)
        self._define_sealed(name, schema, file, plan, (file, f"inline:{name}"))
        return result

    def _link_sealed(self, sealed: SealedModel) -> None:
        prefix = self.config.model_package + "."
        kept: list[SubType] = []
        children: list[DataClassModel] = []
        for subtype in sealed.subtypes:
            child = self.models.get(subtype.class_name[len(prefix):]) if subtype.class_name.startswith(prefix) else None
            if not isinstance(child, DataClassModel):
                self.warnings.append(
                    f"{sealed.name}: subtype {subtype.class_name.rsplit('.', 1)[-1]} is not a generated "
                    "class and was left out"
                )
                continue
            kept.append(subtype)
            children.append(child)
            if sealed.name not in child.implements:
                child.implements.append(sealed.name)
        sealed.subtypes = kept

        # Keep only abstract properties every subtype can override.
        shared: list[Property] = []
        for prop in sealed.properties:
            matches = [_find(child, prop.json_name) for child in children]
            if children and all(
                match is not None and match.type.as_nullable(False) == prop.type.as_nullable(False)
                and (prop.type.nullable or not match.type.nullable)
                for match in matches
            ):
                shared.append(prop)
                for match in matches:
                    match.override = True
                    match.name = prop.name
        sealed.properties = shared

        if sealed.discriminator:
            sealed.existing_property = bool(children) and all(
                _find(child, sealed.discriminator) is not None for child in children
            )
            for subtype, child in zip(kept, children):
                prop = _find(child, sealed.discriminator)
                if (
                    prop is not None
                    and prop.default_literal is None
                    and prop.type.as_nullable(False) == STRING
                    and subtype.discriminator_value is not None
                ):
                    prop.default_literal = kotlin_string(subtype.discriminator_value)


def _single_part(schema: dict[str, Any]) -> Any:
    """The one meaningful member of a wrapper such as ``allOf: [$ref]``."""
    if schema.get("allOf"):
        return next(part for part in schema["allOf"] if _meaningful(part))
    for keyword in ("oneOf", "anyOf"):
        if schema.get(keyword):
            return _non_null_members(schema, keyword)[0]
    raise AssertionError("not a single-part schema")


def _find(model: DataClassModel, json_name: str) -> Property | None:
    return next((prop for prop in model.properties if prop.json_name == json_name), None)


def _replace(t: KType, qualified: str, replacement: KType) -> KType:
    if t.qualified == qualified:
        return replacement.as_nullable(t.nullable)
    return KType(t.qualified, tuple(_replace(arg, qualified, replacement) for arg in t.args), t.nullable)


def _description(schema: Any) -> str:
    if not isinstance(schema, dict):
        return ""
    text = schema.get("description") or schema.get("title") or ""
    return str(text).strip()


def _enum_text(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


def _escape_pointer(name: str) -> str:
    return name.replace("~", "~0").replace("/", "~1")
