"""The local ledger that keeps track of generated migrations.

pgroll itself records applied migrations in the database.  pgroll-generator
also needs a local, committed record of the *schema described by the entities*
at the time the last migration was generated; that is what allows a later run
to emit only the delta.
"""

from __future__ import annotations

import hashlib
import json
import os
from dataclasses import dataclass, field as dc_field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .config import Config
from .errors import LedgerError
from .migrations import MigrationFile
from .model import Schema

LEDGER_FORMAT_VERSION = 1


@dataclass
class LedgerMigration:
    version: int
    file: str
    name: str
    fingerprint: str
    created_at: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "version": self.version,
            "file": self.file,
            "name": self.name,
            "fingerprint": self.fingerprint,
            "createdAt": self.created_at,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "LedgerMigration":
        return cls(
            version=int(data["version"]),
            file=str(data["file"]),
            name=str(data.get("name", Path(str(data["file"])).stem)),
            fingerprint=str(data.get("fingerprint", "")),
            created_at=str(data.get("createdAt", "")),
        )


@dataclass
class Ledger:
    last_version: int = 0
    schema: Schema = dc_field(default_factory=Schema)
    migrations: list[LedgerMigration] = dc_field(default_factory=list)
    source: dict[str, str] = dc_field(default_factory=dict)
    updated_at: str = ""
    format_version: int = LEDGER_FORMAT_VERSION

    # -- persistence --------------------------------------------------------

    @classmethod
    def load(cls, path: Path) -> "Ledger | None":
        if not path.exists():
            return None
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise LedgerError(f"cannot read ledger {path}: {exc}") from exc
        if not isinstance(data, dict):
            raise LedgerError(f"ledger {path} must contain a JSON object")
        version = int(data.get("formatVersion", 0))
        if version > LEDGER_FORMAT_VERSION:
            raise LedgerError(
                f"ledger {path} uses format version {version}, but this tool supports "
                f"up to {LEDGER_FORMAT_VERSION}. Upgrade pgroll-generator."
            )
        try:
            schema = Schema.from_dict(data.get("schema", {}))
            migrations = [
                LedgerMigration.from_dict(item)
                for item in data.get("migrations", [])
            ]
            last_version = int(data.get("lastVersion", 0))
            source = {
                str(key): str(value)
                for key, value in data.get("source", {}).items()
            }
        except (KeyError, TypeError, ValueError) as exc:
            raise LedgerError(f"ledger {path} is corrupt: {exc}") from exc
        if migrations:
            last_version = max(last_version, max(item.version for item in migrations))
        return cls(
            last_version=last_version,
            schema=schema,
            migrations=sorted(migrations, key=lambda item: item.version),
            source=source,
            updated_at=str(data.get("updatedAt", "")),
            format_version=version or LEDGER_FORMAT_VERSION,
        )

    def save(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self.updated_at = _now()
        data = {
            "tool": "pgroll-generator",
            "formatVersion": LEDGER_FORMAT_VERSION,
            "lastVersion": self.last_version,
            "updatedAt": self.updated_at,
            "migrations": [migration.to_dict() for migration in self.migrations],
            "source": dict(sorted(self.source.items())),
            "schema": self.schema.to_dict(),
        }
        text = json.dumps(data, indent=2, sort_keys=False) + "\n"
        temp = path.with_name(path.name + ".tmp")
        temp.write_text(text, encoding="utf-8", newline="\n")
        os.replace(temp, path)

    # -- queries ------------------------------------------------------------

    def migration_files(self) -> set[str]:
        return {migration.file for migration in self.migrations}

    def fingerprint_for(self, filename: str) -> str | None:
        for migration in self.migrations:
            if migration.file == filename:
                return migration.fingerprint
        return None

    def migration_for_version(self, version: int) -> LedgerMigration | None:
        for migration in self.migrations:
            if migration.version == version:
                return migration
        return None

    # -- construction -------------------------------------------------------

    @classmethod
    def adopt(
        cls,
        schema: Schema,
        files: list[MigrationFile],
        source_hashes: dict[str, str],
    ) -> "Ledger":
        migrations = [
            LedgerMigration(
                version=file.version,
                file=file.path.name,
                name=file.name,
                fingerprint=_fingerprint(file.path),
                created_at=_now(),
            )
            for file in files
        ]
        return cls(
            last_version=max([file.version for file in files], default=0),
            schema=schema,
            migrations=migrations,
            source=dict(source_hashes),
            updated_at=_now(),
        )

    def record(
        self,
        version: int,
        filename: str,
        name: str,
        content: str,
        schema: Schema,
        source_hashes: dict[str, str],
    ) -> LedgerMigration:
        migration = LedgerMigration(
            version=version,
            file=filename,
            name=name,
            fingerprint=_fingerprint_text(content),
            created_at=_now(),
        )
        self.migrations.append(migration)
        self.migrations.sort(key=lambda item: item.version)
        self.last_version = max(self.last_version, version)
        self.schema = schema
        self.source = dict(source_hashes)
        return migration


def fingerprint_source_files(config: Config) -> dict[str, str]:
    """Hash every source file considered by the extractor."""

    hashes: dict[str, str] = {}
    for root in config.source_paths():
        for path in sorted(root.rglob("*")):
            if not path.is_file() or path.suffix.lower() not in {".java", ".kt"}:
                continue
            if not config.is_included(path):
                continue
            try:
                relative = path.resolve().relative_to(config.root).as_posix()
            except ValueError:
                relative = path.as_posix()
            hashes[relative] = _fingerprint(path)
    return hashes


def _fingerprint(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return "sha256:" + digest.hexdigest()


def _fingerprint_text(text: str) -> str:
    return "sha256:" + hashlib.sha256(text.encode("utf-8")).hexdigest()


def _now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace(
        "+00:00", "Z"
    )
