"""Generation orchestration: replay existing migrations, parse entities, diff, number and write."""

from __future__ import annotations

import json
import os
import re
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
    files: list[MigrationFile] | None = None,
    extraction: ExtractionResult | None = None,
    extra_warnings: list[str] | None = None,
) -> GenerationPlan:
    if files is None:
        files, scan_warnings = scan_migrations(config)
    else:
        scan_warnings = list(extra_warnings or [])
    replayed = replay_migrations(files, config)
    if extraction is None:
        extraction = extract_schema(config)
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
    schema_spec: tuple[str, str, list[dict[str, object]]] | None = None
    if diff.has_schema_changes:
        schema_name = name or ("init" if initial else diff.schema_name)
        schema_spec = ("schema", schema_name, diff.schema_operations)

    # Sequences must exist before a new table/column DEFAULT can call
    # nextval(...), but CHECK constraints must run after schema type changes.
    # Split the generated SQL when both constraints apply.
    early_sql_spec: tuple[str, str, list[dict[str, object]]] | None = None
    late_sql_spec: tuple[str, str, list[dict[str, object]]] | None = None
    if diff.has_sequence_changes:
        sequence_name = name if (name and not diff.has_schema_changes) else diff.sequence_name
        if initial and not (name and not diff.has_schema_changes):
            sequence_name = "create_sequences"
        created_sequences = _created_sequence_names(diff.sql_up)
        if schema_spec is not None and created_sequences and _schema_uses_sequences(
            diff.schema_operations, created_sequences
        ):
            early_up = [
                statement
                for statement in diff.sql_up
                if _statement_creates_sequence(statement)
            ]
            early_down = [
                f"DROP SEQUENCE IF EXISTS {_sql_identifier(name)};"
                for name in sorted(created_sequences)
            ]
            remaining_up = [
                statement
                for statement in diff.sql_up
                if statement not in early_up
            ]
            remaining_down = [
                statement
                for statement in diff.sql_down
                if not _statement_drops_sequence(statement, created_sequences)
            ]
            early_sql_spec = (
                "sql",
                "create_sequences",
                [_sql_operation(early_up, early_down)],
            )
            if remaining_up:
                late_sql_spec = (
                    "sql",
                    sequence_name,
                    [_sql_operation(remaining_up, remaining_down)],
                )
        else:
            late_sql_spec = (
                "sql",
                sequence_name,
                [_sql_operation(diff.sql_up, diff.sql_down)],
            )

    if early_sql_spec is not None:
        file_specs.append(early_sql_spec)
    if schema_spec is not None:
        file_specs.append(schema_spec)
    if late_sql_spec is not None:
        file_specs.append(late_sql_spec)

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


def _sql_operation(up: list[str], down: list[str]) -> dict[str, object]:
    up_text = "\n".join(up)
    if up and not up_text.endswith("\n"):
        up_text += "\n"
    sql: dict[str, object] = {"up": up_text}
    if down:
        down_text = "\n".join(down)
        if not down_text.endswith("\n"):
            down_text += "\n"
        sql["down"] = down_text
    return {"sql": sql}


_SEQ_CREATE_NAME_RE = re.compile(
    r'(?is)^CREATE\s+(?:(?:TEMP|TEMPORARY|UNLOGGED)\s+)?SEQUENCE\s+'
    r'(?:IF\s+NOT\s+EXISTS\s+)?'
    r'(?P<name>"(?:[^"]|"")*"|[A-Za-z_][A-Za-z0-9_$]*)'
)
_SEQ_DROP_NAME_RE = re.compile(
    r'(?is)^DROP\s+SEQUENCE\s+(?:IF\s+EXISTS\s+)?'
    r'(?P<name>"(?:[^"]|"")*"|[A-Za-z_][A-Za-z0-9_$]*)'
)
_NEXTVAL_NAME_RE = re.compile(r"(?i)nextval\s*\(\s*'([^']+)'")


def _normalize_sequence_name(raw: str) -> str:
    name = raw.strip()
    if name.startswith('"') and name.endswith('"'):
        name = name[1:-1].replace('""', '"')
    elif "." in name:
        name = name.rsplit(".", 1)[-1]
    return name


def _sql_identifier(name: str) -> str:
    from .diff import sql_ident

    return sql_ident(name)


def _statement_creates_sequence(statement: str) -> bool:
    return _SEQ_CREATE_NAME_RE.match(statement.strip()) is not None


def _statement_drops_sequence(statement: str, names: set[str]) -> bool:
    match = _SEQ_DROP_NAME_RE.match(statement.strip())
    if not match:
        return False
    return _normalize_sequence_name(match.group("name")) in names


def _created_sequence_names(statements: list[str]) -> set[str]:
    names: set[str] = set()
    for statement in statements:
        match = _SEQ_CREATE_NAME_RE.match(statement.strip())
        if match:
            names.add(_normalize_sequence_name(match.group("name")))
    return names


def _iter_strings(value: object):
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for item in value.values():
            yield from _iter_strings(item)
    elif isinstance(value, (list, tuple)):
        for item in value:
            yield from _iter_strings(item)


def _schema_uses_sequences(
    operations: list[dict[str, object]], names: set[str]
) -> bool:
    if not names:
        return False
    for operation in operations:
        for text in _iter_strings(operation):
            for reference in _NEXTVAL_NAME_RE.findall(text):
                if _normalize_sequence_name(reference) in names:
                    return True
    return False


def _render_migration(operations: list[dict[str, object]], filename: str) -> str:
    if filename.lower().endswith(".json"):
        return json.dumps({"operations": operations}, indent=2) + "\n"
    return dump_migration(operations)


def write_plan(config: Config, plan: GenerationPlan) -> list[Path]:
    if not plan.files:
        return []

    targets = [(item, config.migrations_dir / item.filename) for item in plan.files]
    seen: set[Path] = set()
    for _, path in targets:
        if path in seen:
            raise GenerationError(f"refusing to write duplicate migration path {path}")
        seen.add(path)
        if path.exists():
            # Check every target before writing anything, so a multi-file plan
            # never leaves a partial set behind.
            raise GenerationError(f"refusing to overwrite existing migration {path}")

    config.migrations_dir.mkdir(parents=True, exist_ok=True)
    written: list[Path] = []
    for item, path in targets:
        try:
            descriptor = os.open(
                path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644
            )
        except FileExistsError as exc:
            for created in written:
                created.unlink(missing_ok=True)
            raise GenerationError(
                f"refusing to overwrite existing migration {path}"
            ) from exc
        except OSError as exc:
            for created in written:
                created.unlink(missing_ok=True)
            raise GenerationError(f"cannot write migration {path}: {exc}") from exc
        try:
            with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as handle:
                handle.write(item.content)
        except Exception as exc:
            path.unlink(missing_ok=True)
            for created in written:
                created.unlink(missing_ok=True)
            if isinstance(exc, OSError):
                raise GenerationError(f"cannot write migration {path}: {exc}") from exc
            raise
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
