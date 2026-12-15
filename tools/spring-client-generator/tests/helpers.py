from __future__ import annotations

import json
import shutil
import tempfile
import textwrap
import unittest
from pathlib import Path
from typing import Any

from springclientgen.config import Config
from springclientgen.generate import build_api, render
from springclientgen.model import Api

ROOT = Path(__file__).resolve().parents[1]
EXAMPLES = ROOT / "examples"


def spec(paths: dict | None = None, schemas: dict | None = None, **extra: Any) -> dict:
    """A minimal OpenAPI 3.0 document."""
    document: dict[str, Any] = {
        "openapi": "3.0.3",
        "info": {"title": "Test API", "version": "1"},
        "paths": paths or {},
    }
    if schemas is not None:
        document["components"] = {"schemas": schemas}
    document.update(extra)
    return document


def ok(schema: dict | None = None, content_type: str = "application/json") -> dict:
    """A 200 response, optionally with a body schema."""
    response: dict[str, Any] = {"description": "ok"}
    if schema is not None:
        response["content"] = {content_type: {"schema": schema}}
    return {"200": response}


def ref(name: str) -> dict:
    return {"$ref": f"#/components/schemas/{name}"}


class TempDirTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="springclientgen-test-"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)

    def write(self, name: str, content: str | dict) -> Path:
        path = self.tmp / name
        path.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(content, dict):
            path.write_text(json.dumps(content), encoding="utf-8")
        else:
            path.write_text(textwrap.dedent(content), encoding="utf-8")
        return path

    def config(self, document: str | dict, **options: Any) -> Config:
        name = "openapi.yaml" if isinstance(document, str) else "openapi.json"
        path = self.write(name, document)
        config = Config(input=path, output=self.tmp / "out", package="com.example.api", **options)
        config.validate()
        return config

    def api(self, document: str | dict, **options: Any) -> Api:
        return build_api(self.config(document, **options))

    def generate(self, document: str | dict, **options: Any) -> dict[str, str]:
        """Generated files keyed by simple file name (``Pet.kt``)."""
        config = self.config(document, **options)
        files = render(config, build_api(config))
        result: dict[str, str] = {}
        for file in files:
            key = file.relative_path.rsplit("/", 1)[-1]
            if key in result:
                key = file.relative_path
            result[key] = file.content
        return result

    def assertLines(self, text: str, *lines: str) -> None:
        """Every line appears (stripped) in ``text``."""
        present = {line.strip() for line in text.splitlines()}
        for line in lines:
            self.assertIn(line.strip(), present, f"missing line {line!r} in:\n{text}")
