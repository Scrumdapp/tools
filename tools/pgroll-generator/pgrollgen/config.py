"""Configuration loading for pgroll-generator.

The canonical configuration format is TOML (Python 3.11+ has ``tomllib`` in the
standard library, so the tool has no runtime dependencies).  JSON and YAML work
out of the box too.
"""

from __future__ import annotations

import fnmatch
import json
import os
import re
import tomllib
from dataclasses import dataclass, field as dc_field, fields as dc_fields
from pathlib import Path
from typing import Any

from .errors import ConfigError


#: Default excludes are matched relative to each source root.  They are
#: deliberately anchored so a package such as ``com/example/test`` is not
#: mistaken for a test source set.
DEFAULT_EXCLUDES = [
    ".git/**",
    "build/**",
    "target/**",
    "out/**",
    "bin/**",
    "node_modules/**",
    "generated/**",
    "test/**",
    "tests/**",
]

DEFAULT_SOURCE_ROOTS = ["src/main/java", "src/main/kotlin"]

#: Older configurations wrote the default excludes with a leading ``**/``.
#: Treat those built-ins as source-root-relative so they keep working without
#: excluding packages such as ``com/example/test``.
_LEGACY_DEFAULT_EXCLUDES = {
    "**/.git/**",
    "**/build/**",
    "**/target/**",
    "**/out/**",
    "**/bin/**",
    "**/node_modules/**",
    "**/generated/**",
    "**/test/**",
    "**/tests/**",
}


def _glob_match(path: str, pattern: str) -> bool:
    """Match a POSIX relative path against a glob, case-sensitively.

    ``fnmatch`` itself calls ``os.path.normcase`` (so it is case-insensitive on
    Windows) and its ``**`` handling requires a directory.  This matcher keeps
    its own segment walk so ``**/`` can match zero or more directories while
    literal segments stay case-sensitive on every platform.
    """

    path_parts = tuple(part for part in path.split("/") if part not in {"", "."})
    pattern_parts = tuple(
        part for part in pattern.replace("\\", "/").split("/") if part not in {"", "."}
    )

    memo: dict[tuple[int, int], bool] = {}

    def match(pattern_index: int, path_index: int) -> bool:
        key = (pattern_index, path_index)
        if key in memo:
            return memo[key]
        if pattern_index == len(pattern_parts):
            result = path_index == len(path_parts)
        elif pattern_parts[pattern_index] == "**":
            if pattern_index == len(pattern_parts) - 1:
                result = True
            else:
                result = any(
                    match(pattern_index + 1, next_index)
                    for next_index in range(path_index, len(path_parts) + 1)
                )
        elif path_index >= len(path_parts):
            result = False
        else:
            result = fnmatch.fnmatchcase(
                path_parts[path_index], pattern_parts[pattern_index]
            ) and match(pattern_index + 1, path_index + 1)
        memo[key] = result
        return result

    return match(0, 0)


@dataclass
class SourceConfig:
    roots: list[str] = dc_field(default_factory=lambda: list(DEFAULT_SOURCE_ROOTS))
    include: list[str] = dc_field(default_factory=lambda: ["**/*.java", "**/*.kt"])
    exclude: list[str] = dc_field(default_factory=lambda: list(DEFAULT_EXCLUDES))


@dataclass
class MigrationsConfig:
    directory: str = "migrations"
    filename: str = "V{version:03d}__{name}.yaml"
    version_regex: str = r"(?i)^v?(\d+)(?:__|_|-)"
    start_version: int = 1
    max_name_length: int = 60
    allow_drop_table: bool = False
    allow_drop_column: bool = False
    allow_drop_sequence: bool = False
    allow_drop_index: bool = True
    allow_renames: bool = True
    add_column_up: dict[str, str] = dc_field(default_factory=dict)
    drop_column_down: dict[str, str] = dc_field(default_factory=dict)


@dataclass
class NamingConfig:
    strategy: str = "spring"
    apply_to_explicit: bool = True
    table_prefix: str = ""
    primary_key: str = "pk_{table}"
    foreign_key: str = "fk_{table}_{column}"
    unique: str = "uk_{table}_{columns}"
    index: str = "idx_{table}_{columns}"
    check: str = "ck_{table}_{columns}"
    max_identifier_length: int = 63


@dataclass
class SequencesConfig:
    #: per-entity | single | none
    mode: str = "per-entity"
    pattern: str = "{table}_seq"
    allocation_size: int = 50
    initial_value: int = 1
    single_name: str = "hibernate_sequence"
    #: sequence | identity; used for @GeneratedValue without an explicit strategy
    auto_strategy: str = "sequence"
    #: 5 or 6; only used to document/detect Spring Boot 2 vs 3 defaults.
    hibernate_major: int = 6
    create: bool = True
    ownership: bool = False


@dataclass
class TypesConfig:
    mappings: dict[str, str] = dc_field(default_factory=dict)
    decimal_precision: int = 38
    decimal_scale: int = 2
    lob: str = "oid"
    enum_ordinal: str = "smallint"
    enum_string: str = "varchar(255)"
    json: str = "jsonb"
    lowercase_column_definition: bool = True


@dataclass
class Config:
    root: Path
    source: SourceConfig = dc_field(default_factory=SourceConfig)
    migrations: MigrationsConfig = dc_field(default_factory=MigrationsConfig)
    naming: NamingConfig = dc_field(default_factory=NamingConfig)
    sequences: SequencesConfig = dc_field(default_factory=SequencesConfig)
    types: TypesConfig = dc_field(default_factory=TypesConfig)
    ignore_entities: list[str] = dc_field(default_factory=list)
    ignore_fields: list[str] = dc_field(default_factory=list)
    config_path: Path | None = None

    # -- derived paths ------------------------------------------------------

    @property
    def migrations_dir(self) -> Path:
        return (self.root / self.migrations.directory).resolve()

    def source_paths(self) -> list[Path]:
        paths: list[Path] = []
        for root in self.source.roots:
            path = (self.root / root).resolve()
            if path.exists():
                paths.append(path)
        return paths

    def is_included(self, path: Path, root: Path | None = None) -> bool:
        """Return whether *path* is inside the configured include/exclude globs.

        Globs are evaluated relative to the source root that contains the file,
        not to the project root, so a package directory named ``test`` or
        ``generated`` is not treated as a source-set directory.  Matching is
        case-sensitive on every platform (``fnmatch.fnmatch`` normalises case
        on Windows).
        """

        path = path.resolve()
        relative = self._relative_to_source_root(path, root)
        if not any(
            _glob_match(relative, pattern) for pattern in self.source.include
        ):
            return False
        for pattern in self.source.exclude:
            normalized = pattern.replace("\\", "/")
            if normalized in _LEGACY_DEFAULT_EXCLUDES:
                normalized = normalized[3:]
            if _glob_match(relative, normalized):
                return False
        return True

    def _relative_to_source_root(
        self, path: Path, root: Path | None = None
    ) -> str:
        candidates: list[Path] = []
        if root is not None:
            candidate_root = Path(root).expanduser()
            if not candidate_root.is_absolute():
                candidate_root = self.root / candidate_root
            candidates.append(candidate_root.resolve())
        else:
            for configured in self.source.roots:
                candidate = (self.root / configured).resolve()
                try:
                    path.relative_to(candidate)
                except ValueError:
                    continue
                candidates.append(candidate)
            if not candidates:
                candidates.append(self.root.resolve())
        for candidate in sorted(
            candidates, key=lambda item: len(item.parts), reverse=True
        ):
            try:
                return path.relative_to(candidate).as_posix()
            except ValueError:
                continue
        try:
            return path.relative_to(self.root.resolve()).as_posix()
        except ValueError:
            return path.as_posix()

    # -- serialisation ------------------------------------------------------

    def to_dict(self) -> dict[str, Any]:
        return {
            "source": {
                "roots": list(self.source.roots),
                "include": list(self.source.include),
                "exclude": list(self.source.exclude),
            },
            "migrations": {
                "directory": self.migrations.directory,
                "filename": self.migrations.filename,
                "version_regex": self.migrations.version_regex,
                "start_version": self.migrations.start_version,
                "max_name_length": self.migrations.max_name_length,
                "allow_drop_table": self.migrations.allow_drop_table,
                "allow_drop_column": self.migrations.allow_drop_column,
                "allow_drop_sequence": self.migrations.allow_drop_sequence,
                "allow_drop_index": self.migrations.allow_drop_index,
                "allow_renames": self.migrations.allow_renames,
                "add_column_up": dict(self.migrations.add_column_up),
                "drop_column_down": dict(self.migrations.drop_column_down),
            },
            "naming": {
                "strategy": self.naming.strategy,
                "apply_to_explicit": self.naming.apply_to_explicit,
                "table_prefix": self.naming.table_prefix,
                "primary_key": self.naming.primary_key,
                "foreign_key": self.naming.foreign_key,
                "unique": self.naming.unique,
                "index": self.naming.index,
                "check": self.naming.check,
                "max_identifier_length": self.naming.max_identifier_length,
            },
            "sequences": {
                "mode": self.sequences.mode,
                "pattern": self.sequences.pattern,
                "allocation_size": self.sequences.allocation_size,
                "initial_value": self.sequences.initial_value,
                "single_name": self.sequences.single_name,
                "auto_strategy": self.sequences.auto_strategy,
                "hibernate_major": self.sequences.hibernate_major,
                "create": self.sequences.create,
                "ownership": self.sequences.ownership,
            },
            "types": {
                "mappings": dict(self.types.mappings),
                "decimal_precision": self.types.decimal_precision,
                "decimal_scale": self.types.decimal_scale,
                "lob": self.types.lob,
                "enum_ordinal": self.types.enum_ordinal,
                "enum_string": self.types.enum_string,
                "json": self.types.json,
                "lowercase_column_definition": self.types.lowercase_column_definition,
            },
            "ignore_entities": list(self.ignore_entities),
            "ignore_fields": list(self.ignore_fields),
        }


CONFIG_FILENAMES = (
    "pgrollgen.toml",
    "pgrollgen.yaml",
    "pgrollgen.yml",
    "pgrollgen.json",
    ".pgrollgen.toml",
)


def find_config(explicit: str | os.PathLike[str] | None = None, root: str | Path | None = None) -> Path | None:
    if explicit:
        path = Path(explicit).expanduser().resolve()
        if not path.exists():
            raise ConfigError(f"configuration file not found: {path}")
        return path
    base = Path(root).expanduser().resolve() if root else Path.cwd()
    for name in CONFIG_FILENAMES:
        candidate = base / name
        if candidate.exists():
            return candidate
    pyproject = base / "pyproject.toml"
    if pyproject.exists():
        try:
            data = tomllib.loads(pyproject.read_text(encoding="utf-8"))
        except tomllib.TOMLDecodeError as exc:
            raise ConfigError(f"invalid TOML in {pyproject}: {exc}") from exc
        except (OSError, UnicodeDecodeError) as exc:
            raise ConfigError(f"cannot read {pyproject}: {exc}") from exc
        tool = data.get("tool")
        if tool is not None and not isinstance(tool, dict):
            raise ConfigError(f"[tool] in {pyproject} must be a table")
        if isinstance(tool, dict) and "pgrollgen" in tool:
            return pyproject
    return None


def load_config(
    explicit: str | os.PathLike[str] | None = None,
    root: str | Path | None = None,
) -> Config:
    path = find_config(explicit, root)
    if path is None:
        config_root = Path(root).expanduser().resolve() if root else Path.cwd().resolve()
        config = Config(root=config_root)
    else:
        data = _read_config_file(path)
        config_root = path.parent.resolve()
        if root:
            config_root = Path(root).expanduser().resolve()
        config = _config_from_dict(data, config_root, path)
    _apply_detection(config)
    _validate_config(config)
    return config


def _read_config_file(path: Path) -> dict[str, Any]:
    suffix = path.suffix.lower()
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise ConfigError(f"cannot read configuration {path}: {exc}") from exc
    if suffix == ".toml":
        try:
            data = tomllib.loads(text)
        except tomllib.TOMLDecodeError as exc:
            raise ConfigError(f"invalid TOML in {path}: {exc}") from exc
        if path.name == "pyproject.toml":
            tool = data.get("tool", {})
            if not isinstance(tool, dict):
                raise ConfigError(f"[tool] in {path} must be a table")
            data = tool.get("pgrollgen", {})
            if not isinstance(data, dict):
                raise ConfigError(f"[tool.pgrollgen] in {path} must be a table")
        return data
    if suffix == ".json":
        try:
            data = json.loads(text)
        except json.JSONDecodeError as exc:
            raise ConfigError(f"invalid JSON in {path}: {exc}") from exc
        return data
    if suffix in {".yaml", ".yml"}:
        from .yamlgen import load_yaml

        try:
            data = load_yaml(text) or {}
        except ValueError as exc:
            raise ConfigError(f"invalid YAML in {path}: {exc}") from exc
        if not isinstance(data, dict):
            raise ConfigError(f"configuration in {path} must be a mapping")
        return data
    raise ConfigError(f"unsupported configuration format: {path.suffix}")


def _config_from_dict(data: dict[str, Any], root: Path, path: Path) -> Config:
    if not isinstance(data, dict):
        raise ConfigError(f"configuration in {path} must be a mapping")
    known = {
        "source",
        "migrations",
        "naming",
        "sequences",
        "types",
        "ignore_entities",
        "ignore_fields",
    }
    unknown = set(data) - known
    if unknown:
        raise ConfigError(
            f"unknown configuration section(s) in {path}: {', '.join(sorted(unknown))}"
        )

    source = _section(data, "source", path)
    migrations = _section(data, "migrations", path)
    naming = _section(data, "naming", path)
    sequences = _section(data, "sequences", path)
    types = _section(data, "types", path)

    config = Config(root=root, config_path=path)
    explicit: set[str] = set()
    _merge_dataclass(config.source, source, "source", explicit)
    _merge_dataclass(config.migrations, migrations, "migrations", explicit)
    _merge_dataclass(config.naming, naming, "naming", explicit)
    _merge_dataclass(config.sequences, sequences, "sequences", explicit)
    _merge_dataclass(config.types, types, "types", explicit)
    # Used by `_apply_detection` to avoid overriding values the user set.
    config._explicit_fields = explicit  # type: ignore[attr-defined]
    config.ignore_entities = _string_list(
        data.get("ignore_entities", []), "ignore_entities"
    )
    config.ignore_fields = _string_list(
        data.get("ignore_fields", []), "ignore_fields"
    )
    return config


def _section(data: dict[str, Any], name: str, path: Path) -> dict[str, Any]:
    value = data.get(name, {})
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise ConfigError(f"[{name}] in {path} must be a table/mapping")
    return value


def _merge_dataclass(
    instance: Any, values: dict[str, Any], section: str, explicit: set[str]
) -> None:
    field_names = {field.name for field in dc_fields(instance)}
    for key, value in values.items():
        field_name = key.replace("-", "_")
        if field_name not in field_names:
            raise ConfigError(f"unknown option {section}.{key}")
        explicit.add(f"{section}.{field_name}")
        current = getattr(instance, field_name)
        if isinstance(current, dict):
            if not isinstance(value, dict):
                raise ConfigError(f"{section}.{key} must be a table/mapping")
            merged = dict(current)
            for map_key, map_value in value.items():
                if not isinstance(map_value, str):
                    raise ConfigError(
                        f"{section}.{key}.{map_key} must be a string"
                    )
                merged[str(map_key)] = map_value
            setattr(instance, field_name, merged)
            continue
        if isinstance(current, list):
            setattr(instance, field_name, _string_list(value, f"{section}.{key}"))
            continue
        if isinstance(current, bool):
            if not isinstance(value, bool):
                raise ConfigError(f"{section}.{key} must be true or false")
            setattr(instance, field_name, value)
            continue
        if isinstance(current, int):
            if isinstance(value, bool) or not isinstance(value, int):
                raise ConfigError(f"{section}.{key} must be an integer")
            setattr(instance, field_name, value)
            continue
        if isinstance(current, str):
            if not isinstance(value, str):
                raise ConfigError(f"{section}.{key} must be a string")
            setattr(instance, field_name, value)
            continue
        setattr(instance, field_name, value)


def _string_list(value: Any, name: str) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        return [value]
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise ConfigError(f"{name} must be a list of strings")
    return list(value)


def _apply_detection(config: Config) -> None:
    """Use the project build files to fill in sensible defaults."""

    explicit = getattr(config, "_explicit_fields", set())
    # Only use src/main/kotlin when it actually exists; otherwise a Java-only
    # project would warn about a nonexistent root.  An explicitly configured
    # source.roots list is never narrowed, though: a missing entry is an error
    # rather than a silent replacement/drop.
    if "source.roots" in explicit:
        missing = [
            root for root in config.source.roots if not (config.root / root).exists()
        ]
        if missing and len(missing) == len(config.source.roots):
            configured = ", ".join(config.source.roots)
            location = config.config_path or "the configuration"
            raise ConfigError(
                f"none of the configured source.roots exist under {config.root}: "
                f"{configured}. Fix source.roots in {location}."
            )
    else:
        existing = [
            root for root in config.source.roots if (config.root / root).exists()
        ]
        if existing:
            config.source.roots = existing
        else:
            fallback = "src/main/java"
            if (config.root / "src/main/kotlin").exists():
                fallback = "src/main/kotlin"
            config.source.roots = [fallback]

    detected: int | None = None
    if (
        "sequences.hibernate_major" not in explicit
        and config.sequences.hibernate_major == 6
    ):
        detected = _detect_hibernate_major(config.root)
        if detected:
            config.sequences.hibernate_major = detected
    if (
        detected is not None
        and detected < 6
        and "sequences.mode" not in explicit
        and config.sequences.mode == "per-entity"
    ):
        # Hibernate 5 / Spring Boot 2 use one shared sequence by default.
        config.sequences.mode = "single"


def _detect_hibernate_major(root: Path) -> int | None:
    build_files = [root / "pom.xml", root / "build.gradle", root / "build.gradle.kts"]
    for build_file in build_files:
        if not build_file.exists():
            continue
        try:
            text = build_file.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        # Explicit Hibernate dependency or property wins.
        for pattern in (
            r"hibernate-core[:\"'<>\s=/]*([0-9]+)\.",
            r"<artifactId>\s*hibernate-core\s*</artifactId>\s*<version>\s*([0-9]+)\.",
            r"hibernate-core\s*</artifactId>[\s\S]{0,120}?<version>\s*([0-9]+)\.",
            r"<hibernate\.version>\s*([0-9]+)\.",
            r"hibernateVersion\s*[=:]\s*['\"]?([0-9]+)\.",
            r"org\.hibernate\.orm:hibernate-core:([0-9]+)\.",
        ):
            match = re.search(pattern, text)
            if match:
                return int(match.group(1))
        # Spring Boot ships Hibernate 5 in Boot 2 and Hibernate 6+ in Boot 3/4.
        for pattern in (
            r"org\.springframework\.boot['\"]?\s+version\s+['\"]?([0-9]+)\.",
            r"id\(\s*['\"]org\.springframework\.boot['\"]\s*\)\s+version\s+['\"]?([0-9]+)\.",
            r"spring-boot-starter-parent[\s\S]{0,300}?<version>\s*([0-9]+)\.",
            r"<spring-boot\.version>\s*([0-9]+)\.",
            r"springBootVersion\s*[=:]\s*['\"]?([0-9]+)\.",
        ):
            match = re.search(pattern, text)
            if match:
                major = int(match.group(1))
                return 5 if major <= 2 else 6
    return None


def _validate_config(config: Config) -> None:
    if config.naming.strategy not in {"spring", "identity"}:
        raise ConfigError("naming.strategy must be 'spring' or 'identity'")
    if config.sequences.mode not in {"per-entity", "single", "none"}:
        raise ConfigError("sequences.mode must be 'per-entity', 'single' or 'none'")
    if config.sequences.auto_strategy not in {"sequence", "identity"}:
        raise ConfigError("sequences.auto_strategy must be 'sequence' or 'identity'")
    if config.sequences.allocation_size < 1:
        raise ConfigError("sequences.allocation_size must be >= 1")
    if config.sequences.initial_value < 1:
        raise ConfigError("sequences.initial_value must be >= 1")
    if config.migrations.start_version < 1:
        raise ConfigError("migrations.start_version must be >= 1")
    if config.migrations.max_name_length < 1:
        raise ConfigError("migrations.max_name_length must be >= 1")
    if config.naming.max_identifier_length < 1:
        raise ConfigError("naming.max_identifier_length must be >= 1")
    if config.types.decimal_precision < 1:
        raise ConfigError("types.decimal_precision must be >= 1")
    if config.types.decimal_scale < 0:
        raise ConfigError("types.decimal_scale must be >= 0")
    if config.types.decimal_scale > config.types.decimal_precision:
        raise ConfigError(
            "types.decimal_scale must not be greater than types.decimal_precision"
        )
    if "{version" not in config.migrations.filename or "{name}" not in config.migrations.filename:
        raise ConfigError(
            "migrations.filename must contain {version...} and {name}, "
            "for example V{version:03d}__{name}.yaml"
        )
    try:
        config.migrations.filename.format(version=1, name="x", slug="x")
    except (KeyError, ValueError, IndexError, AttributeError) as exc:
        raise ConfigError(f"invalid migrations.filename: {exc}") from exc
    if not config.migrations.directory:
        raise ConfigError("migrations.directory must not be empty")


def render_default_config() -> str:
    """The contents written by ``pgrollgen init``."""

    return """\
# pgroll-generator configuration
# Docs: https://github.com/Scrumdapp/tools/tree/main/tools/pgroll-generator
#
# All paths are relative to this file.

[source]
# Directories scanned for JPA entities.  Both Java and Kotlin are supported.
roots = ["src/main/java", "src/main/kotlin"]
include = ["**/*.java", "**/*.kt"]
exclude = [".git/**", "build/**", "target/**", "out/**", "bin/**", "node_modules/**", "generated/**", "test/**", "tests/**"]

[migrations]
# pgroll migration directory.  Generated files use the V001__name.yaml format.
directory = "migrations"
filename = "V{version:03d}__{name}.yaml"
start_version = 1

# Destructive changes are refused unless explicitly enabled.
allow_drop_table = false
allow_drop_column = false
allow_drop_sequence = false
allow_drop_index = true

[naming]
# "spring" reproduces SpringPhysicalNamingStrategy (camelCase -> snake_case).
strategy = "spring"
apply_to_explicit = true
primary_key = "pk_{table}"
foreign_key = "fk_{table}_{column}"
unique = "uk_{table}_{columns}"
index = "idx_{table}_{columns}"
check = "ck_{table}_{columns}"
max_identifier_length = 63

[sequences]
# Hibernate 6 creates one sequence per entity: <table>_seq, INCREMENT BY 50.
# Use "single" for Hibernate 5 / Spring Boot 2 (hibernate_sequence).
# Use "none" when sequences are managed outside pgroll.
mode = "per-entity"
pattern = "{table}_seq"
allocation_size = 50
initial_value = 1
single_name = "hibernate_sequence"
auto_strategy = "sequence"
hibernate_major = 6
create = true
ownership = false

[types]
decimal_precision = 38
decimal_scale = 2
lob = "oid"
enum_ordinal = "smallint"
enum_string = "varchar(255)"
json = "jsonb"
lowercase_column_definition = true

# [types.mappings]
# "com.example.Money" = "numeric(19,4)"

# [migrations.add_column_up]
# "integer" = "0"
# "varchar" = "''"
"""
