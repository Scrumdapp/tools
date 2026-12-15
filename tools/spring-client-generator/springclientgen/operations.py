"""Turn OpenAPI paths into service operations."""

from __future__ import annotations

import re
from typing import Any

from .config import Config
from .errors import SpecError
from .ktypes import ANY, BYTE_ARRAY, RESOURCE, STRING, KType, is_collection, list_of
from .loader import Spec
from .model import (
    BODY,
    COOKIE,
    FORM,
    HEADER,
    PART,
    PATH,
    QUERY,
    Operation,
    Parameter,
    RequestBody,
    ResponseBody,
    Service,
)
from .naming import NameRegistry, camel_case, class_name, pascal_case, split_words
from .schemas import SchemaConverter

HTTP_METHODS = ("get", "put", "post", "delete", "options", "head", "patch", "trace")

# Names used inside generated method bodies; parameters must not shadow them.
RESERVED_PARAMETER_NAMES = {"restClient", "uriBuilder", "uriVariables", "httpHeaders", "form", "parts"}

_JSON = re.compile(r"^application/([a-z0-9.+-]*\+)?json(;.*)?$", re.IGNORECASE)
FORM_URLENCODED = "application/x-www-form-urlencoded"
QUERY_STYLES = {"form", "deepObject", "spaceDelimited", "pipeDelimited"}
MULTIPART = "multipart/form-data"


def is_json(content_type: str) -> bool:
    return bool(_JSON.match(content_type)) or content_type == "*/*"


def _media_rank(content_type: str) -> int:
    lowered = content_type.lower()
    if _JSON.match(lowered):
        return 0
    if lowered == FORM_URLENCODED:
        return 1
    if lowered == MULTIPART:
        return 2
    if lowered == "*/*":
        return 3
    if lowered.startswith("text/"):
        return 4
    return 5


def _body_kind(content_type: str) -> str:
    lowered = content_type.lower()
    if is_json(lowered):
        return "json"
    if lowered == FORM_URLENCODED:
        return "form"
    if lowered.startswith("multipart/"):
        return "multipart"
    if lowered.startswith("text/"):
        return "text"
    if lowered in {"application/octet-stream"} or lowered.startswith(("image/", "audio/", "video/")) or lowered == "application/pdf":
        return "binary"
    return "other"


class OperationBuilder:
    def __init__(self, spec: Spec, config: Config, schemas: SchemaConverter, warnings: list[str]) -> None:
        self.spec = spec
        self.config = config
        self.schemas = schemas
        self.warnings = warnings

    def build(self, api_name: str) -> list[Service]:
        services: dict[str, Service] = {}
        operation_names: dict[str, NameRegistry] = {}
        service_names = NameRegistry(case_insensitive=True)
        tag_services: dict[str, str] = {}
        tag_docs = {
            str(tag.get("name")): str(tag.get("description") or "")
            for tag in self.spec.root.get("tags") or []
            if isinstance(tag, dict)
        }

        paths = self.spec.root.get("paths") or {}
        if not isinstance(paths, dict):
            raise SpecError("'paths' must be a mapping")
        for path, raw_item in paths.items():
            item, item_file = self.spec.deref(raw_item, self.spec.root_file)
            if not isinstance(item, dict):
                continue
            for method in HTTP_METHODS:
                op = item.get(method)
                if not isinstance(op, dict):
                    continue
                tags = [str(tag) for tag in op.get("tags") or []] or ["default"]
                if self.config.include_tags and not set(tags) & set(self.config.include_tags):
                    continue
                if set(tags) & set(self.config.exclude_tags):
                    continue
                group = api_name if self.config.group_by == "single" else tags[0]
                if group not in tag_services:
                    tag_services[group] = service_names.reserve(class_name(group) + self.config.suffix)
                    services[group] = Service(
                        name=tag_services[group],
                        description=tag_docs.get(group, "") if self.config.group_by == "tag" else "",
                        operations=[],
                    )
                    operation_names[group] = NameRegistry()
                name = operation_names[group].reserve(self._operation_name(op, method, path))
                services[group].operations.append(
                    self._operation(name, method, path, op, item, item_file)
                )
        return list(services.values())

    # -- naming --------------------------------------------------------------

    def _operation_name(self, op: dict[str, Any], method: str, path: str) -> str:
        operation_id = op.get("operationId")
        if isinstance(operation_id, str) and split_words(operation_id):
            return camel_case(operation_id)
        words = [method] + [
            "By" + pascal_case(segment[1:-1]) if segment.startswith("{") else segment
            for segment in path.split("/")
            if segment
        ]
        return camel_case(" ".join(words))

    # -- operations ----------------------------------------------------------

    def _operation(
        self, name: str, method: str, path: str, op: dict[str, Any], item: dict[str, Any], file: str
    ) -> Operation:
        hint = pascal_case(name)
        names = NameRegistry(RESERVED_PARAMETER_NAMES)
        parameters = self._parameters(item, op, file, hint, names)
        body = self._request_body(op, file, hint, names)
        response = self._response(op, file, hint)
        return Operation(
            name=name,
            method=method.upper(),
            path=path,
            operation_id=op.get("operationId"),
            summary=str(op.get("summary") or "").strip(),
            description=str(op.get("description") or "").strip(),
            deprecated=bool(op.get("deprecated")),
            parameters=parameters,
            body=body,
            response=response,
        )

    def _parameters(
        self, item: dict[str, Any], op: dict[str, Any], file: str, hint: str, names: NameRegistry
    ) -> list[Parameter]:
        merged: dict[tuple[str, str], tuple[dict[str, Any], str]] = {}
        for raw in list(item.get("parameters") or []) + list(op.get("parameters") or []):
            param, param_file = self.spec.deref(raw, file)
            if not isinstance(param, dict) or "name" not in param or "in" not in param:
                raise SpecError(f"invalid parameter definition {raw!r}")
            merged[(str(param["in"]), str(param["name"]))] = (param, param_file)

        result: list[Parameter] = []
        for (location, wire_name), (param, param_file) in merged.items():
            if location not in {PATH, QUERY, HEADER, COOKIE}:
                raise SpecError(f"unsupported parameter location {location!r} for {wire_name}")
            if location == HEADER and wire_name.lower() in {"accept", "content-type", "authorization"}:
                # OpenAPI ignores these as parameters; Spring and security config set them.
                continue
            schema = param.get("schema")
            if schema is None and isinstance(param.get("content"), dict) and param["content"]:
                schema = next(iter(param["content"].values())).get("schema")
            required = location == PATH or bool(param.get("required"))
            ktype = self.schemas.type_for(schema, param_file, hint + pascal_case(wire_name))
            if not required:
                ktype = ktype.as_nullable()
            style = str(param.get("style") or ("form" if location in {QUERY, COOKIE} else "simple"))
            explode = param.get("explode", style == "form")
            if location == QUERY and style not in QUERY_STYLES:
                self.warnings.append(f"{hint}: query parameter style {style!r} for {wire_name} is sent as 'form'")
                style = "form"
            if self.config.style == "http-interface" and location == QUERY:
                if style == "deepObject":
                    self.warnings.append(
                        f"{hint}: @HttpExchange cannot send deepObject parameter {wire_name}; "
                        "use the rest-client style"
                    )
                elif not explode and is_collection(ktype):
                    self.warnings.append(
                        f"{hint}: query parameter {wire_name} uses explode: false, but @HttpExchange "
                        "repeats collection values; use the rest-client style or join the values yourself"
                    )
            result.append(
                Parameter(
                    location=location,
                    wire_name=wire_name,
                    name=names.reserve(camel_case(wire_name)),
                    type=ktype,
                    required=required,
                    description=str(param.get("description") or "").strip(),
                    deprecated=bool(param.get("deprecated")),
                    explode=bool(explode),
                    style=style if location == QUERY else "simple",
                )
            )
        return result

    def _request_body(
        self, op: dict[str, Any], file: str, hint: str, names: NameRegistry
    ) -> RequestBody | None:
        raw = op.get("requestBody")
        if raw is None:
            return None
        body, body_file = self.spec.deref(raw, file)
        content = body.get("content") or {}
        if not content:
            return None
        content_type = min(content, key=_media_rank)
        media = content[content_type] or {}
        schema = media.get("schema")
        required = bool(body.get("required"))
        kind = _body_kind(content_type)
        description = str(body.get("description") or "").strip()

        if kind in {"form", "multipart"}:
            resolved, resolved_file = self.schemas.resolve_schema(schema, body_file)
            props, required_props = self.schemas.object_properties(resolved, resolved_file)
            if props:
                location = PART if kind == "multipart" else FORM
                encoding = media.get("encoding") or {}
                fields = []
                for wire_name, (prop_schema, prop_file) in props.items():
                    ktype = self._field_type(prop_schema, prop_file, hint + pascal_case(wire_name), kind)
                    is_required = wire_name in required_props
                    if not is_required:
                        ktype = ktype.as_nullable()
                    part_encoding = encoding.get(wire_name) or {}
                    style = str(part_encoding.get("style") or "form")
                    if style == "deepObject" and (kind != "form" or self.config.style == "http-interface"):
                        self.warnings.append(
                            f"{hint}: deepObject encoding of {wire_name} is only supported for "
                            "form bodies in the rest-client style"
                        )
                        style = "form"
                    fields.append(
                        Parameter(
                            location=location,
                            wire_name=wire_name,
                            name=names.reserve(camel_case(wire_name)),
                            type=ktype,
                            required=is_required,
                            description=str((prop_schema or {}).get("description") or "").strip()
                            if isinstance(prop_schema, dict)
                            else "",
                            content_type=part_encoding.get("contentType"),
                            style=style,
                            explode=bool(part_encoding.get("explode", True)),
                        )
                    )
                return RequestBody(kind=kind, content_type=content_type, parameter=None, fields=fields)
            kind = "other"

        if kind == "binary":
            ktype = BYTE_ARRAY
        elif kind == "text" and schema is None:
            ktype = STRING
        else:
            ktype = self.schemas.type_for(schema, body_file, hint + "Request") if schema is not None else ANY
        if not required:
            ktype = ktype.as_nullable()
        base_name = "body"
        if isinstance(schema, dict) and "$ref" in schema and ktype.qualified.startswith(self.config.model_package + "."):
            base_name = camel_case(ktype.simple)
        parameter = Parameter(
            location=BODY,
            wire_name="body",
            name=names.reserve(base_name),
            type=ktype,
            required=required,
            description=description,
        )
        return RequestBody(kind=kind, content_type=content_type, parameter=parameter)

    def _field_type(self, schema: Any, file: str, hint: str, kind: str) -> KType:
        if kind == "multipart":
            resolved, _ = self.schemas.resolve_schema(schema, file)
            if _is_binary(resolved):
                return RESOURCE
            if isinstance(resolved, dict) and resolved.get("type") == "array":
                items, _ = self.schemas.resolve_schema(resolved.get("items"), file)
                if _is_binary(items):
                    return list_of(RESOURCE)
        return self.schemas.type_for(schema, file, hint)

    def _response(self, op: dict[str, Any], file: str, hint: str) -> ResponseBody:
        responses = op.get("responses") or {}
        codes = sorted(
            (code for code in responses if str(code).startswith("2")),
            key=lambda code: (str(code).upper().endswith("XX"), str(code)),
        )
        if not codes and "default" in responses:
            codes = ["default"]
        chosen: tuple[dict[str, Any], str, str] | None = None
        empty_success = False
        for code in codes:
            response, response_file = self.spec.deref(responses[code], file)
            content = (response or {}).get("content") or {}
            if content and chosen is None:
                content_type = min(content, key=_media_rank)
                chosen = (content[content_type] or {}, content_type, response_file)
            elif not content:
                empty_success = True
        if chosen is None:
            return ResponseBody(type=None, content_type=None)
        media, content_type, response_file = chosen
        schema = media.get("schema")
        kind = _body_kind(content_type)
        if kind == "binary":
            ktype = BYTE_ARRAY
        elif schema is None:
            ktype = STRING if kind == "text" else ANY
        else:
            ktype = self.schemas.type_for(schema, response_file, hint + "Response")
        if empty_success:
            ktype = ktype.as_nullable()
        return ResponseBody(type=ktype, content_type=content_type)


def _is_binary(schema: Any) -> bool:
    """``format: binary`` (3.0) or a raw ``contentMediaType`` (3.1)."""
    if not isinstance(schema, dict):
        return False
    if schema.get("format") == "binary":
        return True
    return "contentMediaType" in schema and "contentEncoding" not in schema
