"""``openapi-docgen.toml`` configuration."""

from __future__ import annotations

import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .errors import ConfigError

DEFAULT_CONFIG_NAME = "openapi-docgen.toml"
DEFAULT_BASE_URL = "https://scrumd.app/api"


@dataclass
class ServiceConfig:
    spec: str
    name: str | None = None
    base_url: str | None = None
    strip_prefix: str = ""
    files: dict[str, str] = field(default_factory=dict)
    default_status_codes: bool | None = None


@dataclass
class Config:
    output: Path = Path(".")
    base_url: str = DEFAULT_BASE_URL
    author: str = ""
    default_status_codes: bool = True
    include_deprecated: bool = True
    prune: bool = False
    sort: bool = False
    services: list[ServiceConfig] = field(default_factory=list)
    base_dir: Path = Path(".")


_TOP_KEYS = {
    "output", "base_url", "author", "default_status_codes",
    "include_deprecated", "prune", "sort", "service",
}
_SERVICE_KEYS = {"spec", "name", "base_url", "strip_prefix", "files", "default_status_codes"}


def load_config(path: Path) -> Config:
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except OSError as exc:
        raise ConfigError(f"cannot read config {path}: {exc.strerror or exc}") from exc
    except tomllib.TOMLDecodeError as exc:
        raise ConfigError(f"{path}: invalid TOML: {exc}") from exc
    return parse_config(data, path.resolve().parent, str(path))


def parse_config(data: dict[str, Any], base_dir: Path, origin: str = "<config>") -> Config:
    unknown = set(data) - _TOP_KEYS
    if unknown:
        raise ConfigError(f"{origin}: unknown key(s): {', '.join(sorted(unknown))}")
    config = Config(base_dir=base_dir)
    if "output" in data:
        config.output = (base_dir / _str(data, "output", origin)).resolve()
    else:
        config.output = base_dir
    config.base_url = _str(data, "base_url", origin, DEFAULT_BASE_URL)
    config.author = _str(data, "author", origin, "")
    config.default_status_codes = _bool(data, "default_status_codes", origin, True)
    config.include_deprecated = _bool(data, "include_deprecated", origin, True)
    config.prune = _bool(data, "prune", origin, False)
    config.sort = _bool(data, "sort", origin, False)

    services = data.get("service", [])
    if not isinstance(services, list):
        raise ConfigError(f"{origin}: 'service' must be an array of tables ([[service]])")
    for index, raw in enumerate(services):
        where = f"{origin}: service #{index + 1}"
        if not isinstance(raw, dict):
            raise ConfigError(f"{where}: must be a table")
        unknown = set(raw) - _SERVICE_KEYS
        if unknown:
            raise ConfigError(f"{where}: unknown key(s): {', '.join(sorted(unknown))}")
        if "spec" not in raw:
            raise ConfigError(f"{where}: missing 'spec'")
        files = raw.get("files", {})
        if not isinstance(files, dict) or not all(
            isinstance(k, str) and isinstance(v, str) for k, v in files.items()
        ):
            raise ConfigError(f"{where}: 'files' must map tag names to file names")
        dsc = raw.get("default_status_codes")
        if dsc is not None and not isinstance(dsc, bool):
            raise ConfigError(f"{where}: 'default_status_codes' must be a boolean")
        config.services.append(
            ServiceConfig(
                spec=_str(raw, "spec", where),
                name=_str(raw, "name", where, None),
                base_url=_str(raw, "base_url", where, None),
                strip_prefix=_str(raw, "strip_prefix", where, ""),
                files=dict(files),
                default_status_codes=dsc,
            )
        )
    return config


def _str(data: dict[str, Any], key: str, origin: str, default: Any = ...) -> Any:
    if key not in data:
        if default is ...:
            raise ConfigError(f"{origin}: missing '{key}'")
        return default
    value = data[key]
    if not isinstance(value, str):
        raise ConfigError(f"{origin}: '{key}' must be a string")
    return value


def _bool(data: dict[str, Any], key: str, origin: str, default: bool) -> bool:
    value = data.get(key, default)
    if not isinstance(value, bool):
        raise ConfigError(f"{origin}: '{key}' must be a boolean")
    return value


def render_default_config() -> str:
    return '''# openapi-docgen configuration.
# Paths are relative to this file.

# The Api folder of the documentation vault. Every service gets a sub folder.
output = "../documentatie/Api"

# Prefix for the "Voorbeeld request" URLs.
base_url = "https://scrumd.app/api"

# Filled into "Auteur(s)" of newly created files.
author = ""

# Add the standard 401/403/500/503 rows to every endpoint.
default_status_codes = true

# Remove endpoints from the docs that are not in the spec anymore. When false
# they are kept (docs are written before the endpoint is built).
prune = false

# Reorder every endpoint in CRUD order on each run. When false the existing
# order is kept and only new endpoints are placed at their CRUD position.
sort = false

[[service]]
# Folder name inside `output`.
name = "Checkpoint service"
# A file path or URL, e.g. the springdoc endpoint of a running service.
spec = "http://localhost:3000/v3/api-docs"
# Removed from every path before it is documented (e.g. "/api").
strip_prefix = ""

# Override the file a tag (controller) is written to. springdoc names untagged
# controllers "<name>-controller"; those become "<Name>s" by default.
[service.files]
# "checkpoint-controller" = "Checkpoints"
'''
