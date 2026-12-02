"""Scanning and naming of pgroll migration files."""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

from .config import Config
from .errors import ConfigError, GenerationError
from .naming import slugify

_MIGRATION_SUFFIXES = {".yaml", ".yml", ".json"}


@dataclass(frozen=True)
class MigrationFile:
    version: int
    path: Path
    name: str

    @property
    def relative(self) -> str:
        return self.path.name


def scan_migrations(config: Config) -> tuple[list[MigrationFile], list[str]]:
    directory = config.migrations_dir
    warnings: list[str] = []
    if not directory.exists():
        return [], warnings
    if not directory.is_dir():
        raise ConfigError(
            f"migrations directory {directory} exists but is not a directory"
        )
    try:
        regex = re.compile(config.migrations.version_regex)
    except re.error as exc:
        raise ConfigError(f"invalid migrations.version_regex: {exc}") from exc

    files: list[MigrationFile] = []
    for path in sorted(directory.iterdir(), key=lambda item: item.name):
        if not path.is_file():
            continue
        if path.suffix.lower() not in _MIGRATION_SUFFIXES:
            continue
        match = regex.match(path.stem)
        if not match:
            warnings.append(
                f"{path.name}: does not match migrations.version_regex; the file is "
                "skipped during both version numbering and schema replay"
            )
            continue
        if match.lastindex is None or match.group(1) is None:
            warnings.append(
                f"{path.name}: version regex must capture the version number; "
                "the file is skipped"
            )
            continue
        try:
            version = int(match.group(1))
        except (IndexError, TypeError, ValueError):
            warnings.append(
                f"{path.name}: version regex must capture an integer version number; "
                "the file is skipped"
            )
            continue
        files.append(MigrationFile(version=version, path=path, name=path.stem))

    files.sort(key=lambda item: (item.version, item.path.name))
    by_version: dict[int, list[MigrationFile]] = {}
    for file in files:
        by_version.setdefault(file.version, []).append(file)
    duplicates = {version: items for version, items in by_version.items() if len(items) > 1}
    if duplicates:
        details = "; ".join(
            f"V{version:03d}: {', '.join(item.path.name for item in items)}"
            for version, items in sorted(duplicates.items())
        )
        raise GenerationError(
            "duplicate migration version numbers found in "
            f"{directory}: {details}. Rename one of the files so ordering is unambiguous."
        )
    return files, warnings


def next_version(config: Config, files: list[MigrationFile]) -> int:
    maximum = max(
        [config.migrations.start_version - 1]
        + [file.version for file in files]
    )
    return maximum + 1


def render_filename(config: Config, version: int, name: str) -> str:
    slug = slugify(name, config.migrations.max_name_length)
    try:
        filename = config.migrations.filename.format(
            version=version, name=slug, slug=slug
        )
    except (KeyError, ValueError, IndexError, AttributeError) as exc:
        raise ConfigError(f"invalid migrations.filename: {exc}") from exc
    if "/" in filename or "\\" in filename or filename in {".", ".."}:
        raise ConfigError(
            "migrations.filename must be a file name, not a path: " + filename
        )
    suffix = Path(filename).suffix.lower()
    if suffix not in _MIGRATION_SUFFIXES:
        raise ConfigError(
            "migrations.filename must end in .yaml, .yml or .json; got " + filename
        )
    if any(char in filename for char in '<>:"|?*'):
        raise ConfigError(f"migrations.filename contains an invalid character: {filename}")
    return filename


def migration_sort_key(file: MigrationFile) -> tuple[int, str]:
    return (file.version, file.path.name)