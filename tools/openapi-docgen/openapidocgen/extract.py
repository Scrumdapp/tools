"""Turn an OpenAPI document into :class:`DocFile` objects."""

from __future__ import annotations

import http
import json
import re
import urllib.parse
from dataclasses import dataclass, field
from typing import Any

from .errors import ConfigError
from .model import BodyField, DocFile, Endpoint, Param, StatusCode, sort_key
from .schema import SchemaTools, _one_line
from .spec import Resolver

HTTP_METHODS = ("get", "put", "post", "delete", "options", "head", "patch", "trace")

# springdoc's default ``info.title`` when the service does not configure one.
PLACEHOLDER_TITLES = {"openapi definition", ""}

DEFAULT_ERROR_CODES = {
    400: "BAD_REQUEST",
    401: "NOT_AUTHORIZED",
    403: "ACCESS_DENIED",
    404: "NOT_FOUND",
    405: "METHOD_NOT_ALLOWED",
    409: "CONFLICT",
    413: "PAYLOAD_TOO_LARGE",
    415: "UNSUPPORTED_MEDIA_TYPE",
    422: "UNPROCESSABLE_ENTITY",
    429: "TOO_MANY_REQUESTS",
    500: "INTERNAL_SERVER_ERROR",
    502: "BAD_GATEWAY",
    503: "SERVICE_UNAVAILABLE",
    504: "GATEWAY_TIMEOUT",
}

# Rows every authenticated endpoint gets, mirroring the Obsidian template.
DEFAULT_STATUS_ROWS = [
    StatusCode("401", "NOT_AUTHORIZED"),
    StatusCode("403", "ACCESS_DENIED"),
    StatusCode("500", "INTERNAL_SERVER_ERROR"),
    StatusCode("503", "SERVICE_UNAVAILABLE", "service is down"),
]
PUBLIC_DEFAULT_STATUS_ROWS = [r for r in DEFAULT_STATUS_ROWS if r.code not in ("401", "403")]

SUCCESS_TEXT = "succesvol request"
REASON_PHRASES = {s.phrase.lower() for s in http.HTTPStatus} | {"default response", "ok", ""}
ERROR_CODE_RE = re.compile(r"^[A-Z][A-Z0-9]*(?:_[A-Z0-9]+)+$|^[A-Z]{3,}$")
JSON_TYPES = ("application/json", "application/problem+json", "*/*")


@dataclass
class Options:
    service: str | None = None
    base_url: str = "https://scrumd.app/api"
    strip_prefix: str = ""
    file_names: dict[str, str] = field(default_factory=dict)
    default_status_codes: bool = True
    include_deprecated: bool = True


def service_name(spec: dict[str, Any], options: Options) -> str:
    if options.service:
        return options.service
    title = str((spec.get("info") or {}).get("title", "")).strip()
    if title.lower() in PLACEHOLDER_TITLES:
        raise ConfigError(
            "the spec has no meaningful info.title; pass the service folder name with "
            "--service (e.g. --service 'Checkpoint service')"
        )
    return sentence_case(title.replace("-", " ").replace("_", " "))


def extract(spec: dict[str, Any], options: Options) -> list[DocFile]:
    resolver = Resolver(spec)
    tools = SchemaTools(resolver)
    service = service_name(spec, options)
    files: dict[str, DocFile] = {}
    tag_descriptions = {
        t.get("name"): t for t in spec.get("tags") or [] if isinstance(t, dict)
    }

    for raw_path, path_item in (spec.get("paths") or {}).items():
        path_item = resolver.deref(path_item) or {}
        shared_params = path_item.get("parameters") or []
        for method in HTTP_METHODS:
            operation = path_item.get(method)
            if not isinstance(operation, dict):
                continue
            if operation.get("deprecated") and not options.include_deprecated:
                continue
            if operation.get("x-docgen-ignore") or operation.get("x-internal") is True:
                continue
            path = strip_prefix(raw_path, options.strip_prefix)
            endpoint = build_endpoint(
                tools, resolver, method.upper(), path, operation, shared_params, options
            )
            name = file_name(operation, path, options, tag_descriptions)
            doc = files.setdefault(name, DocFile(service=service, name=name))
            doc.endpoints.append(endpoint)

    for doc in files.values():
        doc.endpoints.sort(key=lambda e: sort_key(e.method, e.path))
    return sorted(files.values(), key=lambda d: d.name.lower())


# ---------------------------------------------------------------------- naming


def file_name(
    operation: dict[str, Any],
    path: str,
    options: Options,
    tag_descriptions: dict[str, Any] | None = None,
) -> str:
    """Which markdown file (without ``.md``) an operation belongs to."""
    explicit = operation.get("x-doc-file")
    if isinstance(explicit, str) and explicit.strip():
        return safe_file_name(explicit.strip())
    tags = operation.get("tags") or []
    tag = str(tags[0]) if tags else None
    if tag is not None:
        if tag in options.file_names:
            return safe_file_name(options.file_names[tag])
        meta = (tag_descriptions or {}).get(tag) or {}
        if isinstance(meta.get("x-doc-file"), str):
            return safe_file_name(meta["x-doc-file"])
        return safe_file_name(tag_to_file_name(tag))
    first = next((s for s in path.strip("/").split("/") if s and not s.startswith("{")), "")
    return safe_file_name(sentence_case(first.replace("-", " ")) or "Endpoints")


def tag_to_file_name(tag: str) -> str:
    """``checkpoint-session-controller`` → ``Checkpoint sessions``.

    springdoc names untagged controllers by kebab-casing the class name. Those
    are turned into a pluralised, sentence-cased name as the docs require.
    Any other (hand-written) tag is kept, only its first letter is capitalised.
    """
    if re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*-controller", tag):
        words = tag.split("-")[:-1]
        words[-1] = pluralize(words[-1])
        return sentence_case(" ".join(words))
    return sentence_case(tag)


def pluralize(word: str) -> str:
    if not word or word.endswith("s"):
        return word
    if word.endswith("y") and len(word) > 1 and word[-2] not in "aeiou":
        return word[:-1] + "ies"
    if word.endswith(("ch", "sh", "x", "z")):
        return word + "es"
    return word + "s"


def sentence_case(text: str) -> str:
    text = " ".join(text.split())
    if not text:
        return text
    words = text.split(" ")
    # Lowercase every word after the first unless it is an acronym (API, JWT).
    rest = [w if w.isupper() and len(w) > 1 else w.lower() for w in words[1:]]
    return " ".join([words[0][:1].upper() + words[0][1:], *rest])


def safe_file_name(name: str) -> str:
    cleaned = re.sub(r'[\\/:*?"<>|#^\[\]]+', " ", name)
    cleaned = " ".join(cleaned.split()).strip(" .")
    return cleaned or "Endpoints"


def strip_prefix(path: str, prefix: str) -> str:
    prefix = prefix.rstrip("/")
    if prefix and (path == prefix or path.startswith(prefix + "/")):
        path = path[len(prefix):] or "/"
    return path


def humanize(identifier: str) -> str:
    """``getSessionsBetweenDates_1`` → ``Get sessions between dates``."""
    identifier = re.sub(r"_\d+$", "", identifier)
    spaced = re.sub(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])", " ", identifier)
    return sentence_case(spaced.replace("_", " ").replace("-", " "))


# -------------------------------------------------------------------- endpoint


def build_endpoint(
    tools: SchemaTools,
    resolver: Resolver,
    method: str,
    path: str,
    operation: dict[str, Any],
    shared_params: list[Any],
    options: Options,
) -> Endpoint:
    summary = _one_line(operation.get("summary") or "")
    if summary:
        title, explicit_title = summary, True
    elif operation.get("operationId"):
        title, explicit_title = humanize(str(operation["operationId"])), False
    else:
        title, explicit_title = f"{method} {path}", False

    endpoint = Endpoint(
        method=method,
        path=path,
        title=title,
        explicit_title=explicit_title,
        description=str(operation.get("description") or "").strip(),
        deprecated=bool(operation.get("deprecated")),
    )

    public = operation.get("security") == []
    endpoint.access = access_rules(operation, public)

    params = merge_parameters(resolver, shared_params, operation.get("parameters") or [])
    for param in params:
        location = param.get("in")
        if location not in ("path", "query"):
            continue
        description = _one_line(param.get("description") or "")
        hint = tools.hint(param.get("schema", {}))
        explanation = "; ".join(p for p in (description, hint) if p)
        if param.get("deprecated"):
            explanation = "**Deprecated** " + explanation if explanation else "**Deprecated**"
        row = Param(
            name=str(param.get("name")),
            type=tools.type_name(param.get("schema", {}), with_nullable=False),
            required=location == "path" or bool(param.get("required")),
            description=explanation,
        )
        (endpoint.path_params if location == "path" else endpoint.query_params).append(row)

    endpoint.example_request = example_request(tools, path, params, options.base_url)
    endpoint.explicit_example_request = any(
        has_explicit_example(p) for p in params if p.get("in") in ("path", "query")
    )

    body = resolver.deref(operation.get("requestBody"))
    if isinstance(body, dict):
        media_type, media = pick_media(body.get("content") or {})
        if media is not None:
            endpoint.has_body = True
            schema = media.get("schema", {})
            endpoint.body_fields = [
                BodyField(f.name, f.type, f.required, f.validation) for f in tools.fields(schema)
            ]
            if not endpoint.body_fields and schema:
                endpoint.body_fields = [
                    BodyField("(body)", tools.type_name(schema), bool(body.get("required")),
                              tools.validation(schema))
                ]
            if is_json(media_type):
                value, explicit = media_example(tools, resolver, media)
                endpoint.example_body = dump_json(value)
                endpoint.explicit_example_body = explicit

    responses = operation.get("responses") or {}
    endpoint.example_response, endpoint.explicit_example_response = response_example(
        tools, resolver, responses
    )
    endpoint.status_codes = status_codes(resolver, responses, public, options)
    return endpoint


def access_rules(operation: dict[str, Any], public: bool) -> list[str]:
    raw = operation.get("x-access")
    if isinstance(raw, str):
        return [line.strip().lstrip("-").strip() for line in raw.splitlines() if line.strip()]
    if isinstance(raw, list):
        return [str(item).strip() for item in raw if str(item).strip()]
    if public:
        return ["Geen authenticatie nodig"]
    return []


def merge_parameters(resolver: Resolver, shared: list[Any], own: list[Any]) -> list[dict[str, Any]]:
    merged: dict[tuple[str, str], dict[str, Any]] = {}
    for raw in [*shared, *own]:
        param = resolver.deref(raw)
        if isinstance(param, dict) and "name" in param:
            merged[(str(param.get("in")), str(param["name"]))] = param
    return list(merged.values())


def example_request(
    tools: SchemaTools, path: str, params: list[dict[str, Any]], base_url: str
) -> str:
    def substitute(match: re.Match[str]) -> str:
        name = match.group(1)
        param = next((p for p in params if p.get("in") == "path" and p.get("name") == name), None)
        if param is None:
            return match.group(0)
        if has_explicit_example(param):
            value = tools.param_example(param)
        else:
            schema = tools.normalize(param.get("schema", {})).schema
            if tools.kind(schema) not in ("integer", "number"):
                return match.group(0)
            value = tools.example(param.get("schema", {}))
        return urllib.parse.quote(format_value(value), safe="@")

    url = base_url.rstrip("/") + re.sub(r"\{([^}]+)\}", substitute, path)
    query: list[tuple[str, str]] = []
    for param in params:
        if param.get("in") != "query":
            continue
        if not (param.get("required") or has_explicit_example(param)):
            continue
        value = tools.param_example(param)
        if isinstance(value, list):
            query.extend((param["name"], format_value(v)) for v in value)
        elif isinstance(value, dict):
            query.extend((k, format_value(v)) for k, v in value.items())
        else:
            query.append((param["name"], format_value(value)))
    if query:
        url += "?" + urllib.parse.urlencode(query, safe="@:,")
    return url


def has_explicit_example(param: dict[str, Any]) -> bool:
    schema = param.get("schema") or {}
    return (
        "example" in param
        or bool(param.get("examples"))
        or (isinstance(schema, dict) and ("example" in schema or "default" in schema))
    )


def format_value(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if value is None:
        return ""
    return str(value)


def pick_media(content: dict[str, Any]) -> tuple[str | None, dict[str, Any] | None]:
    if not content:
        return None, None
    for media_type in JSON_TYPES:
        if media_type in content:
            return media_type, content[media_type] or {}
    for media_type, media in content.items():
        if is_json(media_type):
            return media_type, media or {}
    media_type = next(iter(content))
    return media_type, content[media_type] or {}


def is_json(media_type: str | None) -> bool:
    return bool(media_type) and (
        media_type in JSON_TYPES or media_type.endswith("+json") or media_type.endswith("/json")
    )


def media_example(
    tools: SchemaTools, resolver: Resolver, media: dict[str, Any]
) -> tuple[Any, bool]:
    if "example" in media:
        return media["example"], True
    examples = media.get("examples")
    if isinstance(examples, dict) and examples:
        first = resolver.deref(next(iter(examples.values())))
        if isinstance(first, dict) and "value" in first:
            return first["value"], True
    schema = media.get("schema", {})
    norm = tools.normalize(schema)
    explicit = "example" in norm.schema or "examples" in norm.schema
    return tools.example(schema), explicit


def response_example(
    tools: SchemaTools, resolver: Resolver, responses: dict[str, Any]
) -> tuple[str | None, bool]:
    success = sorted(c for c in responses if str(c).startswith("2"))
    if not success:
        return None, False
    response = resolver.deref(responses[success[0]]) or {}
    media_type, media = pick_media(response.get("content") or {})
    if media is None:
        return None, False
    if not is_json(media_type):
        return None, False
    value, explicit = media_example(tools, resolver, media)
    return dump_json(value), explicit


def dump_json(value: Any) -> str:
    return json.dumps(value, indent=2, ensure_ascii=False)


def status_codes(
    resolver: Resolver, responses: dict[str, Any], public: bool, options: Options
) -> list[StatusCode]:
    rows: list[StatusCode] = []
    for code, raw in responses.items():
        code = str(code)
        if not re.fullmatch(r"[1-5](\d\d|XX)", code):
            continue  # "default" and friends
        response = resolver.deref(raw) or {}
        description = _one_line(response.get("description") or "")
        explicit_codes = response.get("x-error-code") or response.get("x-error-codes")
        if code.startswith(("1", "2", "3")):
            text = description if description.lower() not in REASON_PHRASES else SUCCESS_TEXT
            rows.append(StatusCode(code, "-", text if code.startswith("2") else description))
            continue
        if isinstance(explicit_codes, str):
            explicit_codes = [explicit_codes]
        if isinstance(explicit_codes, list) and explicit_codes:
            text = description if description.lower() not in REASON_PHRASES else ""
            rows.extend(StatusCode(code, str(ec), text, explicit=True) for ec in explicit_codes)
        elif ERROR_CODE_RE.fullmatch(description):
            rows.append(StatusCode(code, description, "", explicit=True))
        else:
            error_code = DEFAULT_ERROR_CODES.get(int(code), "") if code.isdigit() else ""
            text = description if description.lower() not in REASON_PHRASES else ""
            rows.append(StatusCode(code, error_code, text))
    if options.default_status_codes:
        present = {r.code for r in rows}
        for row in PUBLIC_DEFAULT_STATUS_ROWS if public else DEFAULT_STATUS_ROWS:
            if row.code not in present:
                rows.append(StatusCode(row.code, row.error_code, row.description))
    return sort_status_codes(rows)


def sort_status_codes(rows: list[StatusCode]) -> list[StatusCode]:
    return sorted(rows, key=lambda r: (r.code, r.error_code.lower()))
