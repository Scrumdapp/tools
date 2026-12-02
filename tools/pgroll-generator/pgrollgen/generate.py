"""Generation orchestration: replay existing migrations, parse entities, diff, number and write."""

from __future__ import annotations

import json
from dataclasses import dataclass, field as dc_field
from pathlib import Path

from .config import Config
from .diff import DiffResult, diff_schemas
from .errors import GenerationError
from .extract import ExtractionResult, extract_schema
from .migrations import MigrationFile, next_version, render_filename, scan_migrations
from .model import Schema
from .replay import replay_migrations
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
    current_schema: Schema = dc_field(default_factory=Schema)
    warnings: list[str] = dc_field(default_factory=list)
    existing_files: list[MigrationFile] = dc_field(default_factory=list)

    @property
    def has_changes(self) -> bool:
        return bool(self.files)


def build_plan(
    config: Config,
    *,
    name: str | None = None,
) -> GenerationPlan:
    files, scan_warnings = scan_migrations(config)
    replayed = replay_migrations(files, config)
    extraction: ExtractionResult = extract_schema(config)
    schema = extraction.schema
    old_schema = replayed.schema
    initial = not files

    warnings = (
        list(scan_warnings)
        + list(replayed.warnings)
        + list(extraction.warnings)
    )

    diff = diff_schemas(old_schema, schema, config)
    warnings.extend(diff.warnings)

    plan = GenerationPlan(
        diff=diff,
        schema=schema,
        current_schema=old_schema,
        warnings=warnings,
        existing_files=files,
    )

    version = next_version(config, files)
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
    if not plan.files:
        return []

    config.migrations_dir.mkdir(parents=True, exist_ok=True)
    written: list[Path] = []
    for item in plan.files:
        path = config.migrations_dir / item.filename
        if path.exists():
            raise GenerationError(f"refusing to overwrite existing migration {path}")
        path.write_text(item.content, encoding="utf-8", newline="\n")
        written.append(path)
    return written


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
