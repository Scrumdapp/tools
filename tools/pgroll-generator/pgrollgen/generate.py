"""Generation orchestration: parse, diff, number, write, and record."""

from __future__ import annotations

import json
from dataclasses import dataclass, field as dc_field
from pathlib import Path

from .config import Config
from .diff import DiffResult, diff_schemas
from .errors import GenerationError, LedgerError
from .extract import ExtractionResult, extract_schema
from .ledger import Ledger, fingerprint_source_files
from .migrations import MigrationFile, next_version, render_filename, scan_migrations
from .model import Schema
from .yamlgen import dump_migration


@dataclass
class PlannedFile:
    version: int
    filename: str
    name: str
    content: str
    kind: str  # schema | sql


@dataclass
class GenerationPlan:
    files: list[PlannedFile] = dc_field(default_factory=list)
    diff: DiffResult | None = None
    schema: Schema = dc_field(default_factory=Schema)
    warnings: list[str] = dc_field(default_factory=list)
    existing_files: list[MigrationFile] = dc_field(default_factory=list)
    ledger: Ledger | None = None
    adopted: bool = False
    ledger_path: Path | None = None

    @property
    def has_changes(self) -> bool:
        return bool(self.files)


def build_plan(
    config: Config,
    *,
    allow_adopt_existing: bool = False,
    name: str | None = None,
) -> GenerationPlan:
    files, scan_warnings = scan_migrations(config)
    ledger = Ledger.load(config.ledger_path)
    extraction: ExtractionResult = extract_schema(config)
    schema = extraction.schema
    source_hashes = fingerprint_source_files(config)
    initial = False

    if ledger is None:
        if files:
            if not allow_adopt_existing:
                raise LedgerError(
                    f"{config.migrations_dir} already contains {len(files)} pgroll "
                    "migration(s), but no ledger was found. Run "
                    "`pgrollgen adopt` first (or `pgrollgen generate --adopt-existing`) "
                    "so pgroll-generator records the current entity schema as its "
                    "starting point."
                )
            ledger = Ledger.adopt(schema, files, source_hashes)
            plan = GenerationPlan(
                diff=None,
                schema=schema,
                warnings=scan_warnings + extraction.warnings,
                existing_files=files,
                ledger=ledger,
                adopted=True,
                ledger_path=config.ledger_path,
            )
            return plan
        ledger = Ledger(last_version=config.migrations.start_version - 1)
        initial = True

    warnings = list(scan_warnings) + list(extraction.warnings)
    warnings.extend(_ledger_warnings(config, ledger, files))

    old_schema = ledger.schema
    diff = diff_schemas(old_schema, schema, config)
    warnings.extend(diff.warnings)

    plan = GenerationPlan(
        diff=diff,
        schema=schema,
        warnings=warnings,
        existing_files=files,
        ledger=ledger,
        ledger_path=config.ledger_path,
    )

    version = next_version(config, files, ledger.last_version)
    file_specs: list[tuple[str, str, list[dict[str, object]]]] = []
    if diff.has_schema_changes:
        schema_name = name or ("init" if initial else diff.schema_name)
        file_specs.append(("schema", schema_name, diff.schema_operations))
    if diff.has_sequence_changes:
        sequence_name = diff.sequence_name
        if initial:
            sequence_name = "create_sequences"
        if name and not diff.has_schema_changes:
            sequence_name = name
        up = "\n".join(diff.sql_up)
        if diff.sql_up and not up.endswith("\n"):
            up += "\n"
        sql: dict[str, object] = {"up": up}
        if diff.sql_down:
            down = "\n".join(diff.sql_down)
            if not down.endswith("\n"):
                down += "\n"
            sql["down"] = down
        file_specs.append(("sql", sequence_name, [{"sql": sql}]))

    for kind, migration_name, operations in file_specs:
        filename = render_filename(config, version, migration_name)
        target = config.migrations_dir / filename
        # Extremely unlikely, but never overwrite user files.
        while target.exists():
            version += 1
            filename = render_filename(config, version, migration_name)
            target = config.migrations_dir / filename
        plan.files.append(
            PlannedFile(
                version=version,
                filename=filename,
                name=Path(filename).stem,
                content=_render_migration(operations, filename),
                kind=kind,
            )
        )
        version += 1

    return plan


def _render_migration(operations: list[dict[str, object]], filename: str) -> str:
    if filename.lower().endswith(".json"):
        return json.dumps({"operations": operations}, indent=2) + "\n"
    return dump_migration(operations)


def write_plan(config: Config, plan: GenerationPlan) -> list[Path]:
    if plan.adopted:
        if plan.ledger is None or plan.ledger_path is None:
            raise GenerationError("internal error: adoption plan has no ledger")
        plan.ledger.save(plan.ledger_path)
        return []

    if not plan.files:
        # Keep the source hashes fresh so `status` stays quiet after whitespace
        # changes, but never bump the schema version or touch the ledger when
        # nothing changed.
        if plan.ledger is not None and plan.ledger_path is not None:
            new_source = fingerprint_source_files(config)
            if plan.ledger.source != new_source:
                plan.ledger.source = new_source
                plan.ledger.save(plan.ledger_path)
        return []

    config.migrations_dir.mkdir(parents=True, exist_ok=True)
    written: list[Path] = []
    ledger = plan.ledger or Ledger()
    for item in plan.files:
        path = config.migrations_dir / item.filename
        if path.exists():
            raise GenerationError(f"refusing to overwrite existing migration {path}")
        path.write_text(item.content, encoding="utf-8", newline="\n")
        ledger.record(
            version=item.version,
            filename=item.filename,
            name=item.name,
            content=item.content,
            schema=plan.schema,
            source_hashes=fingerprint_source_files(config),
        )
        written.append(path)
    if plan.ledger_path is None:
        raise GenerationError("internal error: plan has no ledger path")
    ledger.save(plan.ledger_path)
    return written


def adopt(config: Config, *, force: bool = False) -> Ledger:
    files, _warnings = scan_migrations(config)
    if not files and not force:
        raise GenerationError(
            "there are no existing migrations to adopt. Run `pgrollgen generate` to "
            "create the initial migration instead."
        )
    existing = Ledger.load(config.ledger_path)
    if existing is not None and not force:
        raise GenerationError(
            f"a ledger already exists at {config.ledger_path}; pass --force to replace it"
        )
    extraction = extract_schema(config)
    ledger = Ledger.adopt(
        extraction.schema, files, fingerprint_source_files(config)
    )
    ledger.save(config.ledger_path)
    return ledger


def _ledger_warnings(
    config: Config, ledger: Ledger, files: list[MigrationFile]
) -> list[str]:
    warnings: list[str] = []
    tracked = ledger.migration_files()
    disk = {file.path.name for file in files}
    for missing in sorted(tracked - disk):
        warnings.append(
            f"{missing}: recorded in the ledger but missing from the migrations directory"
        )
    for file in files:
        if file.path.name not in tracked:
            warnings.append(
                f"{file.path.name}: exists on disk but is not recorded in the ledger; "
                "it was not generated by pgroll-generator or the ledger is stale"
            )
        else:
            fingerprint = ledger.fingerprint_for(file.path.name)
            if fingerprint and fingerprint != _fingerprint_path(file.path):
                warnings.append(
                    f"{file.path.name}: contents differ from the fingerprint recorded in "
                    "the ledger (was it edited manually?)"
                )
    return warnings


def _fingerprint_path(path: Path) -> str:
    import hashlib

    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return "sha256:" + digest.hexdigest()


def summarize_operations(plan: GenerationPlan) -> list[str]:
    lines: list[str] = []
    if plan.diff is None:
        return lines
    for operation in plan.diff.schema_operations:
        kind = next(iter(operation))
        value = operation[kind]
        if kind == "create_table":
            lines.append(f"create table {value['name']}")
        elif kind == "add_column":
            lines.append(f"add column {value['table']}.{value['column']['name']}")
        elif kind == "alter_column":
            changes = [
                key
                for key in ("type", "nullable", "default", "unique", "references", "comment")
                if key in value
            ]
            lines.append(
                f"alter column {value['table']}.{value['column']} ({', '.join(changes)})"
            )
        elif kind == "drop_column":
            lines.append(f"drop column {value['table']}.{value['column']}")
        elif kind == "create_index":
            lines.append(f"create index {value['name']} on {value['table']}")
        elif kind == "drop_index":
            lines.append(f"drop index {value['name']}")
        elif kind == "rename_table":
            lines.append(f"rename table {value['from']} -> {value['to']}")
        elif kind == "rename_column":
            lines.append(
                f"rename column {value['table']}.{value['from']} -> {value['to']}"
            )
        elif kind == "create_constraint":
            lines.append(f"create constraint {value['name']} on {value['table']}")
        elif kind == "drop_table":
            lines.append(f"drop table {value['name']}")
        else:
            lines.append(kind.replace("_", " "))
    if plan.diff.sql_up:
        lines.append(f"{len(plan.diff.sql_up)} isolated SQL statement(s)")
    return lines


def print_plan(plan: GenerationPlan, *, dry_run: bool) -> None:
    for warning in plan.warnings:
        print(f"warning: {warning}")
    if plan.adopted:
        print(
            f"adopted {len(plan.existing_files)} existing migration(s) at version "
            f"{plan.ledger.last_version if plan.ledger else 0}; no migration generated"
        )
        return
    if not plan.files:
        print("up to date: no changes")
        return
    for item in plan.files:
        label = "dry-run" if dry_run else "create"
        print(f"{label}: {item.filename}")
        if dry_run:
            print(item.content)
            if not item.content.endswith("\n"):
                print()
