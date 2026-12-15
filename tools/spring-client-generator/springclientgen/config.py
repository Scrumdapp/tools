"""Configuration: ``springclientgen.toml`` plus command line overrides."""

from __future__ import annotations

import re
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .errors import ConfigError

DEFAULT_CONFIG_NAME = "springclientgen.toml"
STYLES = ("rest-client", "http-interface")
GROUPINGS = ("tag", "single")

_PACKAGE = re.compile(r"^[a-z_][a-z0-9_]*(\.[a-z_][a-z0-9_]*)*$", re.IGNORECASE)
_QUALIFIED = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*\.)*[A-Za-z_][A-Za-z0-9_]*$")
_TYPE_MAPPING_KEY = re.compile(r"^(string|integer|number|boolean|array|object)(:[A-Za-z0-9_.-]+)?$")


@dataclass
class Config:
    input: Path
    output: Path
    package: str
    model_package: str = ""
    api_package: str = ""
    style: str = "rest-client"
    name: str | None = None
    service_suffix: str | None = None
    group_by: str = "tag"
    include_tags: list[str] = field(default_factory=list)
    exclude_tags: list[str] = field(default_factory=list)
    response_entity: bool = False
    configuration: bool = True
    base_url_property: str | None = None
    include_nulls: bool = False
    clean: bool = True
    type_mappings: dict[str, str] = field(default_factory=dict)
    schema_mappings: dict[str, str] = field(default_factory=dict)
    config_path: Path | None = None

    def __post_init__(self) -> None:
        if not self.model_package:
            self.model_package = f"{self.package}.model"
        if not self.api_package:
            self.api_package = f"{self.package}.api"

    @property
    def suffix(self) -> str:
        if self.service_suffix is not None:
            return self.service_suffix
        return "Client" if self.style == "rest-client" else "Api"

    def validate(self) -> None:
        for label, package in (
            ("output.package", self.package),
            ("output.model_package", self.model_package),
            ("output.api_package", self.api_package),
        ):
            if not _PACKAGE.match(package):
                raise ConfigError(f"{label} is not a valid Kotlin package name: {package!r}")
        if self.style not in STYLES:
            raise ConfigError(f"generator.style must be one of {', '.join(STYLES)}; got {self.style!r}")
        if self.group_by not in GROUPINGS:
            raise ConfigError(
                f"generator.group_by must be one of {', '.join(GROUPINGS)}; got {self.group_by!r}"
            )
        if self.service_suffix is not None and not re.match(r"^[A-Za-z0-9_]*$", self.service_suffix):
            raise ConfigError(f"generator.service_suffix must be an identifier suffix; got {self.service_suffix!r}")
        for key, value in self.type_mappings.items():
            if not _TYPE_MAPPING_KEY.match(key):
                raise ConfigError(
                    f"type_mappings key {key!r} must look like 'string', 'string:date-time' or 'integer:int64'"
                )
            _check_qualified(f"type_mappings.{key}", value)
        for key, value in self.schema_mappings.items():
            _check_qualified(f"schema_mappings.{key}", value)


def _check_qualified(label: str, value: str) -> None:
    if not isinstance(value, str) or not _QUALIFIED.match(value):
        raise ConfigError(f"{label} must be a fully qualified class name; got {value!r}")
    if "." not in value and not value.startswith("kotlin"):
        raise ConfigError(f"{label} must be fully qualified (for example java.time.Instant); got {value!r}")


_SECTIONS: dict[str, dict[str, type | tuple[type, ...]]] = {
    "": {"input": str},
    "output": {
        "directory": str,
        "package": str,
        "model_package": str,
        "api_package": str,
        "clean": bool,
    },
    "generator": {
        "style": str,
        "name": str,
        "service_suffix": str,
        "group_by": str,
        "include_tags": list,
        "exclude_tags": list,
        "response_entity": bool,
        "configuration": bool,
        "base_url_property": str,
        "include_nulls": bool,
    },
}
_MAP_SECTIONS = ("type_mappings", "schema_mappings")


def read_config_file(path: Path) -> dict[str, Any]:
    """Read and validate the raw TOML structure into flat keyword arguments."""
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except OSError as exc:
        raise ConfigError(f"cannot read {path}: {exc.strerror or exc}") from exc
    except tomllib.TOMLDecodeError as exc:
        raise ConfigError(f"{path}: invalid TOML: {exc}") from exc

    base = path.parent
    values: dict[str, Any] = {"config_path": path}
    for key, value in data.items():
        if key in _MAP_SECTIONS:
            if not isinstance(value, dict) or not all(isinstance(v, str) for v in value.values()):
                raise ConfigError(f"{path}: [{key}] must map names to class names")
            values[key] = dict(value)
        elif key in _SECTIONS and key:
            if not isinstance(value, dict):
                raise ConfigError(f"{path}: [{key}] must be a table")
            for option, option_value in value.items():
                _store(path, key, option, option_value, values)
        elif key in _SECTIONS[""]:
            _store(path, "", key, value, values)
        else:
            raise ConfigError(f"{path}: unknown key or section {key!r}")

    for key in ("input", "output"):
        if key in values:
            values[key] = (base / values[key]).resolve()
    return values


def _store(path: Path, section: str, option: str, value: Any, values: dict[str, Any]) -> None:
    allowed = _SECTIONS[section]
    label = f"{section}.{option}" if section else option
    if option not in allowed:
        raise ConfigError(f"{path}: unknown option {label!r}")
    if not isinstance(value, allowed[option]):
        raise ConfigError(f"{path}: {label} must be a {allowed[option].__name__}")
    if allowed[option] is list and not all(isinstance(item, str) for item in value):
        raise ConfigError(f"{path}: {label} must be a list of strings")
    target = {"directory": "output"}.get(option, option)
    values[target] = value


def find_config(start: Path) -> Path | None:
    candidate = start / DEFAULT_CONFIG_NAME
    return candidate if candidate.is_file() else None


def build_config(file_values: dict[str, Any], overrides: dict[str, Any]) -> Config:
    """Merge file values with non-None command line overrides."""
    values = dict(file_values)
    values.update({key: value for key, value in overrides.items() if value is not None})
    missing = [key for key in ("input", "output", "package") if key not in values]
    if missing:
        flags = ", ".join(f"--{key}" for key in missing)
        raise ConfigError(
            f"missing required setting(s): {', '.join(missing)} "
            f"(set them in {DEFAULT_CONFIG_NAME} or pass {flags})"
        )
    config = Config(**values)
    config.validate()
    return config


def render_default_config(input_name: str = "openapi.yaml") -> str:
    return f"""\
# spring-client-generator configuration.
# Paths are relative to this file.

# The OpenAPI 3.0/3.1 document (YAML or JSON).
input = "{input_name}"

[output]
# Directory that receives the generated Kotlin sources (package folders are created inside).
directory = "build/generated/springclientgen/src/main/kotlin"
# Base package; models go to <package>.model and services to <package>.api by default.
package = "com.example.client"
# model_package = "com.example.client.model"
# api_package = "com.example.client.api"
# Delete previously generated files that are no longer produced.
clean = true

[generator]
# "rest-client": classes calling Spring's RestClient.
# "http-interface": @HttpExchange interfaces backed by HttpServiceProxyFactory.
style = "rest-client"
# Name used for the configuration class and bean names (defaults to info.title).
# name = "Petstore"
# Suffix of service names; defaults to "Client" (rest-client) or "Api" (http-interface).
# service_suffix = "Client"
# "tag": one service per OpenAPI tag. "single": one service for the whole API.
group_by = "tag"
# include_tags = ["pets"]
# exclude_tags = ["internal"]
# Return ResponseEntity<T> (status and headers) instead of the plain body.
response_entity = false
# Generate a Spring @Configuration that registers a RestClient and every service.
configuration = true
# Property holding the base URL; defaults to "<kebab-name>.base-url".
# base_url_property = "petstore.base-url"
# Serialize null properties instead of omitting them.
include_nulls = false

# Override the Kotlin type used for an OpenAPI type or "type:format".
[type_mappings]
# "string:date-time" = "java.time.Instant"
# "number" = "java.math.BigDecimal"

# Use an existing class instead of generating a model for a component schema.
[schema_mappings]
# Money = "com.example.shared.Money"
"""
