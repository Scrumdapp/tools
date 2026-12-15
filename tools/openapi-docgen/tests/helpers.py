from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from openapidocgen.extract import Options, extract
from openapidocgen.model import DocFile, Endpoint
from openapidocgen.schema import SchemaTools
from openapidocgen.spec import Resolver, parse_spec

ROOT = Path(__file__).resolve().parent.parent
FIXTURES = Path(__file__).resolve().parent / "fixtures"
EXAMPLE_SPEC = ROOT / "examples" / "checkpoint-service" / "openapi.json"


def load_fixture(name: str) -> dict[str, Any]:
    return parse_spec((FIXTURES / name).read_text(encoding="utf-8"), name)


def example_spec() -> dict[str, Any]:
    return json.loads(EXAMPLE_SPEC.read_text(encoding="utf-8"))


def tools_for(spec: dict[str, Any] | None = None) -> SchemaTools:
    return SchemaTools(Resolver(spec or {"components": {"schemas": {}}}))


def spec_with(paths: dict[str, Any], schemas: dict[str, Any] | None = None, **extra) -> dict[str, Any]:
    return {
        "openapi": "3.0.3",
        "info": {"title": "Test service", "version": "1"},
        "paths": paths,
        "components": {"schemas": schemas or {}},
        **extra,
    }


def docs_for(spec: dict[str, Any], **options) -> dict[str, DocFile]:
    return {d.name: d for d in extract(spec, Options(**options))}


def one_endpoint(operation: dict[str, Any], path: str = "/things/{thingId}", method: str = "get",
                 schemas: dict[str, Any] | None = None, **options) -> Endpoint:
    spec = spec_with({path: {method: operation}}, schemas)
    docs = list(docs_for(spec, **options).values())
    assert len(docs) == 1 and len(docs[0].endpoints) == 1
    return docs[0].endpoints[0]
