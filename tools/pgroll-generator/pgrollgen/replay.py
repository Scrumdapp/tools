"""Reconstruct the current database schema by replaying pgroll migration files.

Rather than relying on an external state file, ``pgroll-generator`` replays the
existing migration files in version order to determine the current tables,
columns, constraints, indexes and sequences.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field as dc_field
from typing import Any

from .config import Config
from .errors import MigrationError
from .migrations import MigrationFile
from .model import Column, Constraint, Identity, Index, Reference, Schema, Sequence, Table
from .naming import render_pattern, truncate_identifier
from .types import parse_column_definition
from .yamlgen import load_yaml


@dataclass
class ReplayResult:
    schema: Schema
    warnings: list[str] = dc_field(default_factory=list)


def replay_migrations(files: list[MigrationFile], config: Config) -> ReplayResult:
    """Replay *files* in version order and return the resulting schema state."""

    replayer = _MigrationReplayer(config)
    for migration in files:
        replayer.apply_file(migration)
    replayer.finalize()
    return ReplayResult(schema=replayer.schema, warnings=replayer.warnings)


class _MigrationReplayer:
    def __init__(self, config: Config) -> None:
        self.config = config
        self.schema = Schema()
        self.warnings: list[str] = []
        #: Maps (table_name, column_name) -> unique constraint name created via
        #: ``alter_column.unique`` so a later ``drop_constraint`` clears ``unique``.
        self._unique_names: dict[tuple[str, str], str] = {}

    def apply_file(self, migration: MigrationFile) -> None:
        path = migration.path
        try:
            text = path.read_text(encoding="utf-8")
        except OSError as exc:
            raise MigrationError(f"cannot read migration {path}: {exc}") from exc

        suffix = path.suffix.lower()
        try:
            if suffix == ".json":
                data = json.loads(text)
            else:
                data = load_yaml(text)
        except (json.JSONDecodeError, ValueError) as exc:
            raise MigrationError(f"cannot parse migration {path.name}: {exc}") from exc

        if data is None:
            return
        if not isinstance(data, dict):
            raise MigrationError(
                f"{path.name}: migration must be a YAML/JSON object with an 'operations' list"
            )
        operations = data.get("operations")
        if operations is None:
            return
        if not isinstance(operations, list):
            raise MigrationError(f"{path.name}: 'operations' must be a list")

        for index, operation in enumerate(operations):
            if not isinstance(operation, dict) or not operation:
                raise MigrationError(
                    f"{path.name}: operation #{index + 1} must be a mapping"
                )
            for kind, body in operation.items():
                self._apply_operation(path.name, str(kind), body)

    def _apply_operation(self, filename: str, kind: str, body: Any) -> None:
        if not isinstance(body, dict):
            raise MigrationError(
                f"{filename}: operation {kind!r} body must be a mapping"
            )
        handler = getattr(self, f"_op_{kind}", None)
        if handler is None:
            self.warnings.append(
                f"{filename}: unsupported pgroll operation {kind!r} ignored during schema replay"
            )
            return
        handler(filename, body)

    # -- structured pgroll operations ---------------------------------------

    def _op_create_table(self, filename: str, body: dict[str, Any]) -> None:
        name = _require_str(filename, "create_table", body, "name")
        table = Table(entity="", name=name)

        columns_data = body.get("columns") or []
        if not isinstance(columns_data, list):
            raise MigrationError(
                f"{filename}: create_table {name!r} 'columns' must be a list"
            )
        for col_data in columns_data:
            if not isinstance(col_data, dict):
                raise MigrationError(
                    f"{filename}: create_table {name!r} column entry must be a mapping"
                )
            column = _parse_column(filename, name, col_data, table)
            table.columns.append(column)

        constraints_data = body.get("constraints") or []
        if not isinstance(constraints_data, list):
            raise MigrationError(
                f"{filename}: create_table {name!r} 'constraints' must be a list"
            )
        for constraint_data in constraints_data:
            if isinstance(constraint_data, dict):
                self._apply_table_constraint(filename, table, constraint_data)

        # Synthesize primary_key constraint if columns used inline `pk: true`.
        has_pk_constraint = any(c.type == "primary_key" for c in table.constraints)
        if not has_pk_constraint:
            pk_cols = [c.name for c in table.columns if c.primary_key]
            if pk_cols:
                table.constraints.append(
                    Constraint(
                        name=f"{name}_pkey",
                        type="primary_key",
                        columns=pk_cols,
                    )
                )

        self.schema.tables[name] = table

    def _op_drop_table(self, filename: str, body: dict[str, Any]) -> None:
        name = _require_str(filename, "drop_table", body, "name")
        self._drop_table(name)

    def _op_rename_table(self, filename: str, body: dict[str, Any]) -> None:
        old_name = _require_str(filename, "rename_table", body, "from")
        new_name = _require_str(filename, "rename_table", body, "to")
        self._rename_table(filename, old_name, new_name)

    def _op_add_column(self, filename: str, body: dict[str, Any]) -> None:
        table_name = _require_str(filename, "add_column", body, "table")
        col_data = body.get("column")
        if not isinstance(col_data, dict):
            raise MigrationError(
                f"{filename}: add_column on {table_name!r} requires a 'column' mapping"
            )
        table = self.schema.tables.get(table_name)
        if table is None:
            self.warnings.append(
                f"{filename}: add_column references unknown table {table_name!r}"
            )
            return
        column = _parse_column(filename, table_name, col_data, table)
        # Replace if re-added with the same name, otherwise append.
        existing = table.column(column.name)
        if existing is not None:
            idx = table.columns.index(existing)
            table.columns[idx] = column
        else:
            table.columns.append(column)

    def _op_drop_column(self, filename: str, body: dict[str, Any]) -> None:
        table_name = _require_str(filename, "drop_column", body, "table")
        col_name = _require_str(filename, "drop_column", body, "column")
        self._drop_column(table_name, col_name)

    def _op_rename_column(self, filename: str, body: dict[str, Any]) -> None:
        table_name = _require_str(filename, "rename_column", body, "table")
        old_col = _require_str(filename, "rename_column", body, "from")
        new_col = _require_str(filename, "rename_column", body, "to")
        self._rename_column(filename, table_name, old_col, new_col)

    def _op_alter_column(self, filename: str, body: dict[str, Any]) -> None:
        table_name = _require_str(filename, "alter_column", body, "table")
        col_name = _require_str(filename, "alter_column", body, "column")
        table = self.schema.tables.get(table_name)
        if table is None:
            self.warnings.append(
                f"{filename}: alter_column references unknown table {table_name!r}"
            )
            return
        column = table.column(col_name)
        if column is None:
            self.warnings.append(
                f"{filename}: alter_column references unknown column {table_name}.{col_name}"
            )
            return

        if body.get("name") and str(body["name"]) != col_name:
            new_col = str(body["name"])
            self._rename_column(filename, table_name, col_name, new_col)
            col_name = new_col

        if "type" in body and body["type"] is not None:
            column.sql_type = str(body["type"])
        if "nullable" in body and body["nullable"] is not None:
            column.nullable = bool(body["nullable"])
        if "default" in body:
            column.default = _as_default(body["default"])
        if "unique" in body and body["unique"]:
            column.unique = True
            if isinstance(body["unique"], dict) and body["unique"].get("name"):
                self._unique_names[(table_name, column.name)] = str(
                    body["unique"]["name"]
                )
        if "references" in body:
            if body["references"] is None:
                column.references = None
            elif isinstance(body["references"], dict):
                column.references = _parse_reference(body["references"])
        if "comment" in body:
            column.comment = (
                None if body["comment"] is None else str(body["comment"])
            )
        if "check" in body and isinstance(body["check"], dict):
            check = body["check"]
            expr = check.get("constraint") or check.get("check")
            if expr is not None:
                check_name = str(check.get("name", f"ck_{table_name}_{column.name}"))
                # Replace an existing check with the same name instead of
                # accumulating duplicates across replay.
                table.constraints = [
                    c
                    for c in table.constraints
                    if not (c.type == "check" and c.name == check_name)
                ]
                table.constraints.append(
                    Constraint(
                        name=check_name,
                        type="check",
                        columns=[column.name],
                        check=str(expr),
                    )
                )

    def _op_create_index(self, filename: str, body: dict[str, Any]) -> None:
        table_name = _require_str(filename, "create_index", body, "table")
        index_name = _require_str(filename, "create_index", body, "name")
        table = self.schema.tables.get(table_name)
        if table is None:
            self.warnings.append(
                f"{filename}: create_index references unknown table {table_name!r}"
            )
            return
        columns = _parse_index_columns(body.get("columns"))
        index = Index(
            name=index_name,
            columns=columns,
            unique=bool(body.get("unique", False)),
            method=str(body["method"]) if body.get("method") else None,
            predicate=str(body["predicate"]) if body.get("predicate") else None,
        )
        table.indexes = [i for i in table.indexes if i.name != index_name]
        table.indexes.append(index)

    def _op_drop_index(self, filename: str, body: dict[str, Any]) -> None:
        index_name = _require_str(filename, "drop_index", body, "name")
        self._drop_index(index_name)

    def _op_create_constraint(self, filename: str, body: dict[str, Any]) -> None:
        table_name = _require_str(filename, "create_constraint", body, "table")
        table = self.schema.tables.get(table_name)
        if table is None:
            self.warnings.append(
                f"{filename}: create_constraint references unknown table {table_name!r}"
            )
            return
        self._apply_table_constraint(filename, table, body)

    def _op_drop_constraint(self, filename: str, body: dict[str, Any]) -> None:
        table_name = _require_str(filename, "drop_constraint", body, "table")
        cname = _require_str(filename, "drop_constraint", body, "name")
        self._drop_constraint(table_name, cname)

    def _op_drop_multi_column_constraint(
        self, filename: str, body: dict[str, Any]
    ) -> None:
        self._op_drop_constraint(filename, body)

    def _op_set_replica_identity(self, filename: str, body: dict[str, Any]) -> None:
        pass

    def _op_create_view(self, filename: str, body: dict[str, Any]) -> None:
        pass

    def _op_drop_view(self, filename: str, body: dict[str, Any]) -> None:
        pass

    def _op_sql(self, filename: str, body: dict[str, Any]) -> None:
        up = body.get("up")
        if not isinstance(up, str) or not up.strip():
            return
        for statement in _split_sql_statements(up):
            self._apply_sql(filename, statement)

    def _op_raw_sql(self, filename: str, body: dict[str, Any]) -> None:
        self._op_sql(filename, body)

    # -- shared state mutations ---------------------------------------------

    def _apply_table_constraint(
        self, filename: str, table: Table, data: dict[str, Any]
    ) -> None:
        ctype = str(data.get("type", "")).lower()
        name = str(data.get("name", ""))
        columns = [str(c) for c in (data.get("columns") or [])]

        if ctype == "primary_key":
            table.constraints = [
                c for c in table.constraints if c.type != "primary_key"
            ]
            table.constraints.append(
                Constraint(name=name, type="primary_key", columns=columns)
            )
            for col in table.columns:
                col.primary_key = col.name in columns
            return

        if ctype == "foreign_key":
            ref_data = data.get("references")
            if isinstance(ref_data, dict):
                ref_table = str(ref_data.get("table", ""))
                ref_cols = [
                    str(c)
                    for c in (
                        ref_data.get("columns")
                        or ([ref_data["column"]] if ref_data.get("column") else [])
                    )
                ]
                on_delete = _normalize_fk_action(ref_data.get("on_delete"))
                on_update = _normalize_fk_action(ref_data.get("on_update"))
                if len(columns) == 1 and len(ref_cols) == 1:
                    col = table.column(columns[0])
                    if col is not None:
                        col.references = Reference(
                            table=ref_table,
                            column=ref_cols[0],
                            name=name,
                            on_delete=on_delete,
                            on_update=on_update,
                        )
                        return
                table.constraints.append(
                    Constraint(
                        name=name,
                        type="foreign_key",
                        columns=columns,
                        references=Reference(
                            table=ref_table,
                            column=ref_cols[0] if ref_cols else "",
                            name=name,
                            on_delete=on_delete,
                            on_update=on_update,
                        ),
                    )
                )
            return

        if ctype == "unique":
            table.constraints = [
                c
                for c in table.constraints
                if not (c.type == "unique" and c.name == name and name)
            ]
            table.constraints.append(
                Constraint(name=name, type="unique", columns=columns)
            )
            return

        if ctype == "check":
            expr = data.get("check")
            table.constraints = [
                c
                for c in table.constraints
                if not (c.type == "check" and c.name == name and name)
            ]
            table.constraints.append(
                Constraint(
                    name=name,
                    type="check",
                    columns=columns,
                    check=str(expr) if expr is not None else None,
                )
            )
            return

        if ctype:
            table.constraints.append(
                Constraint(name=name, type=ctype, columns=columns)
            )

    def _drop_table(self, name: str) -> None:
        self.schema.tables.pop(name, None)
        for key in [k for k in self._unique_names if k[0] == name]:
            del self._unique_names[key]

    def _rename_table(self, filename: str, old_name: str, new_name: str) -> None:
        table = self.schema.tables.pop(old_name, None)
        if table is None:
            self.warnings.append(
                f"{filename}: rename_table references unknown table {old_name!r}"
            )
            return
        table.name = new_name
        self.schema.tables[new_name] = table
        for other in self.schema.tables.values():
            for col in other.columns:
                if col.references and col.references.table == old_name:
                    col.references.table = new_name
            for constraint in other.constraints:
                if constraint.references and constraint.references.table == old_name:
                    constraint.references.table = new_name
        for seq in self.schema.sequences.values():
            if seq.table == old_name:
                seq.table = new_name
        updated_unique: dict[tuple[str, str], str] = {}
        for (tname, cname), uname in self._unique_names.items():
            updated_unique[(new_name if tname == old_name else tname, cname)] = uname
        self._unique_names = updated_unique

    def _drop_column(self, table_name: str, col_name: str) -> None:
        table = self.schema.tables.get(table_name)
        if table is None:
            return
        table.columns = [c for c in table.columns if c.name != col_name]
        table.constraints = [
            c for c in table.constraints if col_name not in c.columns
        ]
        table.indexes = [i for i in table.indexes if col_name not in i.columns]
        self._unique_names.pop((table_name, col_name), None)

    def _rename_column(
        self, filename: str, table_name: str, old_col: str, new_col: str
    ) -> None:
        table = self.schema.tables.get(table_name)
        if table is None:
            self.warnings.append(
                f"{filename}: rename_column references unknown table {table_name!r}"
            )
            return
        column = table.column(old_col)
        if column is None:
            self.warnings.append(
                f"{filename}: rename_column references unknown column {table_name}.{old_col}"
            )
            return
        column.name = new_col
        for constraint in table.constraints:
            constraint.columns = [
                new_col if c == old_col else c for c in constraint.columns
            ]
        for index in table.indexes:
            index.columns = [new_col if c == old_col else c for c in index.columns]
        for other in self.schema.tables.values():
            for col in other.columns:
                if (
                    col.references
                    and col.references.table == table_name
                    and col.references.column == old_col
                ):
                    col.references.column = new_col
            for constraint in other.constraints:
                if (
                    constraint.references
                    and constraint.references.table == table_name
                    and constraint.references.column == old_col
                ):
                    constraint.references.column = new_col
        for seq in self.schema.sequences.values():
            if seq.table == table_name and seq.column == old_col:
                seq.column = new_col
        if (table_name, old_col) in self._unique_names:
            self._unique_names[(table_name, new_col)] = self._unique_names.pop(
                (table_name, old_col)
            )

    def _drop_index(self, index_name: str) -> None:
        for table in self.schema.tables.values():
            table.indexes = [i for i in table.indexes if i.name != index_name]

    def _drop_constraint(self, table_name: str, cname: str) -> None:
        table = self.schema.tables.get(table_name)
        if table is None:
            return
        dropped = [c for c in table.constraints if c.name == cname]
        if any(c.type == "primary_key" for c in dropped):
            pk_columns = {
                column for c in dropped if c.type == "primary_key" for column in c.columns
            }
            for col in table.columns:
                if col.name in pk_columns:
                    col.primary_key = False
        table.constraints = [c for c in table.constraints if c.name != cname]
        for col in table.columns:
            if col.references and col.references.name == cname:
                col.references = None
            if self._unique_names.get((table_name, col.name)) == cname:
                col.unique = False
                del self._unique_names[(table_name, col.name)]
            elif col.unique:
                default_uk = truncate_identifier(
                    render_pattern(
                        self.config.naming.unique,
                        table=table_name,
                        columns=col.name,
                        column=col.name,
                    ),
                    self.config.naming.max_identifier_length,
                )
                if cname in {default_uk, f"{table_name}_{col.name}_key"}:
                    col.unique = False

    # -- raw SQL replay -----------------------------------------------------

    def _apply_sql(self, filename: str, statement: str) -> None:
        text = statement.strip()
        if not text:
            return

        if _CREATE_SEQ_RE.match(text):
            self._sql_create_sequence(text)
            return
        if _ALTER_SEQ_RE.match(text):
            self._sql_alter_sequence(text)
            return
        if _DROP_SEQ_RE.match(text):
            self._sql_drop_sequence(text)
            return
        if _ALTER_TABLE_RE.match(text):
            self._sql_alter_table(filename, text)
            return
        if _CREATE_TABLE_RE.match(text):
            self._sql_create_table(filename, text)
            return
        if _DROP_TABLE_RE.match(text):
            self._sql_drop_table(text)
            return
        if _CREATE_INDEX_RE.match(text):
            self._sql_create_index(text)
            return
        if _DROP_INDEX_RE.match(text):
            self._sql_drop_index(text)
            return
        if _COMMENT_COL_RE.match(text):
            self._sql_comment_column(text)
            return

    def _sql_create_sequence(self, text: str) -> None:
        match = _CREATE_SEQ_RE.match(text)
        if not match:
            return
        if_not_exists = bool(match.group("ine"))
        name = _unquote_ident(match.group("name"))
        rest = text[match.end() :]
        if if_not_exists and name in self.schema.sequences:
            return
        initial_value = 1
        allocation_size = 1
        table_name: str | None = None
        column_name: str | None = None

        inc_match = _SEQ_INCREMENT_RE.search(rest)
        if inc_match:
            allocation_size = int(inc_match.group(1))
        start_match = _SEQ_START_RE.search(rest)
        if start_match:
            initial_value = int(start_match.group(1))
        owned_match = _SEQ_OWNED_RE.search(rest)
        if owned_match:
            target = owned_match.group("target").strip()
            if target.upper() != "NONE":
                table_name, column_name = _split_table_column(target)

        self.schema.sequences[name] = Sequence(
            name=name,
            allocation_size=allocation_size,
            initial_value=initial_value,
            table=table_name,
            column=column_name,
            explicit=True,
        )

    def _sql_alter_sequence(self, text: str) -> None:
        match = _ALTER_SEQ_RE.match(text)
        if not match:
            return
        name = _unquote_ident(match.group("name"))
        rest = text[match.end() :].strip()
        seq = self.schema.sequences.get(name)
        if seq is None:
            return

        rename_match = _SEQ_RENAME_RE.match(rest)
        if rename_match:
            new_name = _unquote_ident(rename_match.group(1))
            del self.schema.sequences[name]
            seq.name = new_name
            self.schema.sequences[new_name] = seq
            return

        inc_match = _SEQ_INCREMENT_RE.search(rest)
        if inc_match:
            seq.allocation_size = int(inc_match.group(1))
        restart_match = _SEQ_RESTART_RE.search(rest)
        if restart_match:
            seq.initial_value = int(restart_match.group(1))
        else:
            start_match = _SEQ_START_RE.search(rest)
            if start_match:
                seq.initial_value = int(start_match.group(1))
        owned_match = _SEQ_OWNED_RE.search(rest)
        if owned_match:
            target = owned_match.group("target").strip()
            if target.upper() == "NONE":
                seq.table = None
                seq.column = None
            else:
                seq.table, seq.column = _split_table_column(target)

    def _sql_drop_sequence(self, text: str) -> None:
        match = _DROP_SEQ_RE.match(text)
        if not match:
            return
        names_part = _strip_trailing_cascade(match.group("names"))
        for raw_name in _split_top_level_commas(names_part):
            name = _unquote_ident(raw_name.strip())
            if name:
                self.schema.sequences.pop(name, None)

    def _sql_alter_table(self, filename: str, text: str) -> None:
        match = _ALTER_TABLE_RE.match(text)
        if not match:
            return
        table_name = _unquote_ident(match.group("table"))
        rest = text[match.end() :].strip()

        # Table/column renames cannot be combined with comma-separated actions.
        rename_table = _AT_RENAME_TABLE_RE.match(rest)
        if rename_table:
            self._rename_table(
                filename, table_name, _unquote_ident(rename_table.group(1))
            )
            return

        rename_col = _AT_RENAME_COL_RE.match(rest)
        if rename_col:
            self._rename_column(
                filename,
                table_name,
                _unquote_ident(rename_col.group(1)),
                _unquote_ident(rename_col.group(2)),
            )
            return

        for action in _split_top_level_commas(rest):
            action = action.strip()
            if not action:
                continue
            if _AT_VALIDATE_RE.match(action):
                continue
            drop_c = _AT_DROP_CONSTRAINT_RE.match(action)
            if drop_c:
                self._drop_constraint(table_name, _unquote_ident(drop_c.group(1)))
                continue
            add_c = _AT_ADD_CONSTRAINT_RE.match(action)
            if add_c:
                table = self.schema.tables.get(table_name)
                if table is not None:
                    cname = _unquote_ident(add_c.group(1))
                    self._parse_sql_constraint(
                        filename, table, cname, action[add_c.end() :].strip()
                    )
                continue
            # Unnamed `ADD PRIMARY KEY`, `ADD UNIQUE`, `ADD CHECK`,
            # `ADD FOREIGN KEY` and `ADD EXCLUDE` must never be mistaken for
            # `ADD COLUMN <constraint-kind>`.
            add_unnamed = _AT_ADD_UNNAMED_RE.match(action)
            if add_unnamed and _SQL_UNNAMED_CONSTRAINT_RE.match(
                add_unnamed.group("clause")
            ):
                table = self.schema.tables.get(table_name)
                if table is not None:
                    self._parse_sql_constraint(
                        filename, table, "", add_unnamed.group("clause").strip()
                    )
                continue
            drop_col = _AT_DROP_COL_RE.match(action)
            if drop_col:
                self._drop_column(table_name, _unquote_ident(drop_col.group(1)))
                continue
            add_col = _AT_ADD_COL_RE.match(action)
            if add_col:
                table = self.schema.tables.get(table_name)
                if table is not None:
                    col_name = _unquote_ident(add_col.group("name"))
                    col = _parse_sql_column_def(
                        col_name,
                        action[add_col.end() :].strip(),
                        table,
                        self.schema,
                    )
                    if col is not None:
                        existing = table.column(col.name)
                        if existing is not None:
                            if add_col.group("ine"):
                                # ADD COLUMN IF NOT EXISTS on an existing column
                                # is a no-op.
                                continue
                            table.columns[table.columns.index(existing)] = col
                        else:
                            table.columns.append(col)
                continue

    def _sql_create_table(self, filename: str, text: str) -> None:
        match = _CREATE_TABLE_RE.match(text)
        if not match:
            return
        if_not_exists = bool(match.group("ine"))
        name = _unquote_ident(match.group("table"))
        if if_not_exists and name in self.schema.tables:
            return
        body_start = text.find("(", match.end())
        if body_start == -1:
            return
        body, _ = _extract_balanced_parens(text, body_start)
        if body is None:
            return

        table = Table(entity="", name=name)
        for item in _split_top_level_commas(body):
            item = item.strip()
            if not item:
                continue
            named_c = _SQL_NAMED_CONSTRAINT_RE.match(item)
            if named_c:
                cname = _unquote_ident(named_c.group(1))
                self._parse_sql_constraint(
                    filename, table, cname, item[named_c.end() :].strip()
                )
                continue
            if _SQL_UNNAMED_CONSTRAINT_RE.match(item):
                self._parse_sql_constraint(filename, table, "", item)
                continue
            col_match = _SQL_IDENT_LEAD_RE.match(item)
            if col_match:
                col_name = _unquote_ident(col_match.group(1))
                col_rest = item[col_match.end() :].strip()
                col = _parse_sql_column_def(col_name, col_rest, table, self.schema)
                if col is not None:
                    table.columns.append(col)

        if not any(c.type == "primary_key" for c in table.constraints):
            pk_cols = [c.name for c in table.columns if c.primary_key]
            if pk_cols:
                table.constraints.append(
                    Constraint(name=f"{name}_pkey", type="primary_key", columns=pk_cols)
                )
        self.schema.tables[name] = table

    def _sql_drop_table(self, text: str) -> None:
        match = _DROP_TABLE_RE.match(text)
        if not match:
            return
        names_part = _strip_trailing_cascade(match.group("names"))
        for raw_name in _split_top_level_commas(names_part):
            name = _unquote_ident(raw_name.strip())
            if name:
                self._drop_table(name)

    def _sql_create_index(self, text: str) -> None:
        match = _CREATE_INDEX_RE.match(text)
        if not match:
            return
        unique = bool(match.group("unique"))
        name = _unquote_ident(match.group("name") or "")
        table_name = _unquote_ident(match.group("table"))
        method = match.group("method").lower() if match.group("method") else None
        table = self.schema.tables.get(table_name)
        if table is None:
            return
        paren_start = text.find("(", match.end())
        if paren_start == -1:
            return
        cols_body, after_pos = _extract_balanced_parens(text, paren_start)
        if cols_body is None:
            return
        columns: list[str] = []
        for entry in _split_top_level_commas(cols_body):
            entry = entry.strip()
            if not entry:
                continue
            # `"quoted column"`, `"quoted column" DESC`, `name COLLATE ...`.
            col_match = _INDEX_COL_RE.match(entry)
            if col_match:
                columns.append(_unquote_ident(col_match.group("ident")))
                continue
            # Expression index: fall back to the first whitespace-delimited
            # token so replay at least records something sensible.
            col_token = entry.split()[0] if entry.split() else ""
            if col_token:
                columns.append(_unquote_ident(col_token))
        if not name:
            name = f"idx_{table_name}_{'_'.join(columns)}"
        rest = text[after_pos:].strip()
        predicate = None
        # The predicate may follow INCLUDE/WITH/TABLESPACE clauses.
        where_match = re.search(r"(?is)\bWHERE\s+(.+)$", rest)
        if where_match:
            predicate = where_match.group(1).strip()
        table.indexes = [i for i in table.indexes if i.name != name]
        table.indexes.append(
            Index(
                name=name,
                columns=columns,
                unique=unique,
                method=method,
                predicate=predicate,
            )
        )

    def _sql_drop_index(self, text: str) -> None:
        match = _DROP_INDEX_RE.match(text)
        if not match:
            return
        names_part = _strip_trailing_cascade(match.group("names"))
        for raw_name in _split_top_level_commas(names_part):
            name = _unquote_ident(raw_name.strip())
            if name:
                self._drop_index(name)

    def _sql_comment_column(self, text: str) -> None:
        match = _COMMENT_COL_RE.match(text)
        if not match:
            return
        table_name, col_name = _split_table_column(match.group("target"))
        if not table_name or not col_name:
            return
        table = self.schema.tables.get(table_name)
        if table is None:
            return
        col = table.column(col_name)
        if col is None:
            return
        raw_val = match.group("value").strip()
        if raw_val.upper() == "NULL":
            col.comment = None
        elif len(raw_val) >= 2 and raw_val[0] == "'" and raw_val[-1] == "'":
            col.comment = raw_val[1:-1].replace("''", "'")
        else:
            dq = re.fullmatch(
                r"\$([A-Za-z_][A-Za-z0-9_]*|)\$(.*)\$\1\$", raw_val, re.DOTALL
            )
            if dq:
                col.comment = dq.group(2)

    def _parse_sql_constraint(
        self, filename: str, table: Table, name: str, clause: str
    ) -> None:
        check_m = re.match(r"(?is)^CHECK\s*\(", clause)
        if check_m:
            expr, _ = _extract_balanced_parens(clause, check_m.end() - 1)
            if expr is not None:
                self._apply_table_constraint(
                    filename,
                    table,
                    {
                        "name": name or f"ck_{table.name}",
                        "type": "check",
                        "columns": [],
                        "check": expr.strip(),
                    },
                )
            return

        unique_m = re.match(r"(?is)^UNIQUE\s*\(", clause)
        if unique_m:
            cols_body, _ = _extract_balanced_parens(clause, unique_m.end() - 1)
            if cols_body is not None:
                cols = [
                    _unquote_ident(c.strip())
                    for c in _split_top_level_commas(cols_body)
                    if c.strip()
                ]
                self._apply_table_constraint(
                    filename,
                    table,
                    {
                        "name": name or f"uk_{table.name}_{'_'.join(cols)}",
                        "type": "unique",
                        "columns": cols,
                    },
                )
            return

        pk_m = re.match(r"(?is)^PRIMARY\s+KEY\s*\(", clause)
        if pk_m:
            cols_body, _ = _extract_balanced_parens(clause, pk_m.end() - 1)
            if cols_body is not None:
                cols = [
                    _unquote_ident(c.strip())
                    for c in _split_top_level_commas(cols_body)
                    if c.strip()
                ]
                self._apply_table_constraint(
                    filename,
                    table,
                    {
                        "name": name or f"{table.name}_pkey",
                        "type": "primary_key",
                        "columns": cols,
                    },
                )
            return

        fk_m = re.match(r"(?is)^FOREIGN\s+KEY\s*\(", clause)
        if fk_m:
            cols_body, after_cols = _extract_balanced_parens(clause, fk_m.end() - 1)
            if cols_body is None:
                return
            cols = [
                _unquote_ident(c.strip())
                for c in _split_top_level_commas(cols_body)
                if c.strip()
            ]
            ref_tail = clause[after_cols:].strip()
            ref_m = _SQL_REFERENCES_RE.match(ref_tail)
            if not ref_m:
                return
            ref_table = _unquote_ident(ref_m.group("table"))
            ref_cols: list[str] = []
            tail = ref_tail[ref_m.end() :].strip()
            if tail.startswith("("):
                ref_body, after_ref = _extract_balanced_parens(tail, 0)
                if ref_body is not None:
                    ref_cols = [
                        _unquote_ident(c.strip())
                        for c in _split_top_level_commas(ref_body)
                        if c.strip()
                    ]
                    tail = tail[after_ref:].strip()
            if not ref_cols:
                target_table = self.schema.tables.get(ref_table)
                if target_table is not None:
                    ref_cols = target_table.primary_key_columns()
            on_delete, on_update = _parse_sql_fk_actions(tail)
            self._apply_table_constraint(
                filename,
                table,
                {
                    "name": name or f"fk_{table.name}_{'_'.join(cols)}",
                    "type": "foreign_key",
                    "columns": cols,
                    "references": {
                        "table": ref_table,
                        "columns": ref_cols,
                        "on_delete": on_delete,
                        "on_update": on_update,
                    },
                },
            )

    # -- post-replay inference ----------------------------------------------

    def finalize(self) -> None:
        """Infer implicit sequence ownership from table names and defaults."""

        single_name = (
            self.config.sequences.single_name
            if self.config.sequences.mode == "single"
            else None
        )
        if single_name and single_name in self.schema.sequences:
            seq = self.schema.sequences[single_name]
            seq.explicit = False
            seq.table = None
            seq.column = None

        for table in self.schema.tables.values():
            if self.config.sequences.mode == "per-entity":
                pk_cols = table.primary_key_columns()
                if len(pk_cols) == 1:
                    pk_col = table.column(pk_cols[0])
                    if pk_col is not None and pk_col.identity is None:
                        implicit_name = truncate_identifier(
                            render_pattern(
                                self.config.sequences.pattern, table=table.name
                            ),
                            self.config.naming.max_identifier_length,
                        )
                        seq = self.schema.sequences.get(implicit_name)
                        if seq is not None and implicit_name != single_name:
                            if seq.table is None:
                                seq.table = table.name
                                seq.column = pk_col.name
                                seq.explicit = False
                            elif seq.table == table.name:
                                seq.explicit = False
                            pk_col.sequence = seq.name

            # Also link sequences referenced via `nextval('seq_name'...)` defaults.
            for col in table.columns:
                if not col.default:
                    continue
                nv = _NEXTVAL_RE.search(col.default)
                if not nv:
                    continue
                seq_name = _unquote_ident(nv.group(1))
                seq = self.schema.sequences.get(seq_name)
                if seq is not None:
                    col.sequence = seq.name
                    if seq.table is None and seq_name != single_name:
                        seq.table = table.name
                        seq.column = col.name


# ---------------------------------------------------------------------------
# Column / reference / index helpers
# ---------------------------------------------------------------------------

def _require_str(
    filename: str, op: str, body: dict[str, Any], key: str
) -> str:
    value = body.get(key)
    if value is None or not str(value).strip():
        raise MigrationError(
            f"{filename}: {op} operation is missing required field {key!r}"
        )
    return str(value)


def _parse_column(
    filename: str, table_name: str, data: dict[str, Any], table: Table
) -> Column:
    name = _require_str(filename, f"column in {table_name}", data, "name")
    sql_type = _require_str(filename, f"column {table_name}.{name}", data, "type")
    # pgroll defaults nullable to false in create_table / add_column.
    nullable = bool(data.get("nullable", False))
    primary_key = bool(data.get("pk", False))
    unique = bool(data.get("unique", False))
    default = _as_default(data["default"]) if "default" in data else None
    comment = (
        None if data.get("comment") is None else str(data["comment"])
    )

    references = None
    if isinstance(data.get("references"), dict):
        references = _parse_reference(data["references"])

    identity = None
    generated = data.get("generated")
    if isinstance(generated, dict) and isinstance(generated.get("identity"), dict):
        id_data = generated["identity"]
        identity = Identity(
            user_specified_values=str(
                id_data.get("user_specified_values", "BY DEFAULT")
            ),
            sequence_options=(
                str(id_data["sequence_options"])
                if id_data.get("sequence_options")
                else None
            ),
        )

    check = data.get("check")
    if isinstance(check, dict):
        expr = check.get("constraint") or check.get("check")
        if expr is not None:
            table.constraints.append(
                Constraint(
                    name=str(check.get("name", f"ck_{table_name}_{name}")),
                    type="check",
                    columns=[name],
                    check=str(expr),
                )
            )

    return Column(
        name=name,
        sql_type=sql_type,
        nullable=nullable,
        primary_key=primary_key,
        unique=unique,
        default=default,
        references=references,
        identity=identity,
        comment=comment,
    )


def _parse_reference(data: dict[str, Any]) -> Reference:
    return Reference(
        table=str(data.get("table", "")),
        column=str(data.get("column", "")),
        name=str(data.get("name", "")),
        on_delete=_normalize_fk_action(data.get("on_delete")),
        on_update=_normalize_fk_action(data.get("on_update")),
    )


def _normalize_fk_action(value: Any) -> str | None:
    if value is None:
        return None
    text = " ".join(str(value).replace("_", " ").upper().split())
    return text or None


def _as_default(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return str(value)
    return str(value)


def _parse_index_columns(raw: Any) -> list[str]:
    if isinstance(raw, list):
        columns: list[str] = []
        for item in raw:
            if isinstance(item, dict):
                col = item.get("column")
                if col:
                    columns.append(str(col))
            elif isinstance(item, str):
                columns.append(item)
        return columns
    if isinstance(raw, dict):
        return [str(k) for k in raw]
    return []


# ---------------------------------------------------------------------------
# SQL statement splitting and DDL helpers
# ---------------------------------------------------------------------------

_IDENT_PART = r'(?:"(?:[^"]|"")+"|[A-Za-z_][A-Za-z0-9_$]*)'
_QUAL_IDENT = rf"(?:{_IDENT_PART}\s*\.\s*)?{_IDENT_PART}"
#: A PostgreSQL identifier may be quoted, so a `\b` is wrong after it (the
#: closing `"` is a non-word character).  Accept the characters that can follow
#: an identifier in the DDL we replay.
_IDENT_END = r"(?=$|[\s,(;])"

_CREATE_SEQ_RE = re.compile(
    rf"(?is)^CREATE\s+(?:(?:TEMP|TEMPORARY|UNLOGGED)\s+)?SEQUENCE\s+"
    rf"(?P<ine>IF\s+NOT\s+EXISTS\s+)?(?P<name>{_QUAL_IDENT}){_IDENT_END}"
)
_ALTER_SEQ_RE = re.compile(
    rf"(?is)^ALTER\s+SEQUENCE\s+(?:IF\s+EXISTS\s+)?(?P<name>{_QUAL_IDENT}){_IDENT_END}"
)
_DROP_SEQ_RE = re.compile(
    r"(?is)^DROP\s+SEQUENCE\s+(?:IF\s+EXISTS\s+)?(?P<names>.+)$"
)
_SEQ_INCREMENT_RE = re.compile(r"(?i)\bINCREMENT\s+(?:BY\s+)?([-+]?\d+)\b")
_SEQ_START_RE = re.compile(r"(?i)\bSTART\s+(?:WITH\s+)?([-+]?\d+)\b")
_SEQ_RESTART_RE = re.compile(r"(?i)\bRESTART\s+(?:WITH\s+)?([-+]?\d+)\b")
_SEQ_OWNED_RE = re.compile(
    rf"(?i)\bOWNED\s+BY\s+(?P<target>NONE(?![A-Za-z0-9_$])|"
    rf"{_IDENT_PART}(?:\s*\.\s*{_IDENT_PART}){{1,2}})"
)
_SEQ_RENAME_RE = re.compile(rf"(?is)^RENAME\s+TO\s+({_IDENT_PART}){_IDENT_END}")

_ALTER_TABLE_RE = re.compile(
    rf"(?is)^ALTER\s+TABLE\s+(?:IF\s+EXISTS\s+)?(?:ONLY\s+)?"
    rf"(?P<table>{_QUAL_IDENT}){_IDENT_END}"
)
_AT_RENAME_TABLE_RE = re.compile(rf"(?is)^RENAME\s+TO\s+({_IDENT_PART}){_IDENT_END}")
_AT_RENAME_COL_RE = re.compile(
    rf"(?is)^RENAME\s+(?:COLUMN\s+)?({_IDENT_PART})\s+TO\s+({_IDENT_PART}){_IDENT_END}"
)
_AT_ADD_CONSTRAINT_RE = re.compile(
    rf"(?is)^ADD\s+CONSTRAINT\s+({_IDENT_PART})\s+"
)
_AT_DROP_CONSTRAINT_RE = re.compile(
    rf"(?is)^DROP\s+CONSTRAINT\s+(?:IF\s+EXISTS\s+)?({_IDENT_PART}){_IDENT_END}"
)
_AT_VALIDATE_RE = re.compile(
    rf"(?is)^VALIDATE\s+CONSTRAINT\s+{_IDENT_PART}{_IDENT_END}"
)
_AT_ADD_COL_RE = re.compile(
    rf"(?is)^ADD\s+(?:COLUMN\s+)?(?P<ine>IF\s+NOT\s+EXISTS\s+)?"
    rf"(?P<name>{_IDENT_PART})\s+"
)
_AT_DROP_COL_RE = re.compile(
    rf"(?is)^DROP\s+(?:COLUMN\s+)?(?:IF\s+EXISTS\s+)?({_IDENT_PART}){_IDENT_END}"
)
_AT_ADD_UNNAMED_RE = re.compile(r"(?is)^ADD\s+(?P<clause>.+)$")

_CREATE_TABLE_RE = re.compile(
    rf"(?is)^CREATE\s+(?:(?:TEMP|TEMPORARY|UNLOGGED)\s+)?TABLE\s+"
    rf"(?P<ine>IF\s+NOT\s+EXISTS\s+)?(?P<table>{_QUAL_IDENT}){_IDENT_END}"
)
_DROP_TABLE_RE = re.compile(
    r"(?is)^DROP\s+TABLE\s+(?:IF\s+EXISTS\s+)?(?P<names>.+)$"
)
_CREATE_INDEX_RE = re.compile(
    rf"(?is)^CREATE\s+(?P<unique>UNIQUE\s+)?INDEX\s+(?:CONCURRENTLY\s+)?"
    rf"(?:IF\s+NOT\s+EXISTS\s+)?(?:(?P<name>{_IDENT_PART})\s+)?"
    rf"ON\s+(?:ONLY\s+)?(?P<table>{_QUAL_IDENT})\s*"
    rf"(?:USING\s+(?P<method>{_IDENT_PART})\s*)?"
)
_DROP_INDEX_RE = re.compile(
    r"(?is)^DROP\s+INDEX\s+(?:CONCURRENTLY\s+)?(?:IF\s+EXISTS\s+)?(?P<names>.+)$"
)
_COMMENT_COL_RE = re.compile(
    rf"(?is)^COMMENT\s+ON\s+COLUMN\s+"
    rf"(?P<target>{_IDENT_PART}(?:\s*\.\s*{_IDENT_PART}){{1,2}})\s+IS\s+(?P<value>.+)$"
)
_SQL_NAMED_CONSTRAINT_RE = re.compile(rf"(?is)^CONSTRAINT\s+({_IDENT_PART})\s+")
_SQL_UNNAMED_CONSTRAINT_RE = re.compile(
    r"(?is)^(?:PRIMARY\s+KEY|UNIQUE|CHECK|FOREIGN\s+KEY|EXCLUDE)\b"
)
_SQL_IDENT_LEAD_RE = re.compile(rf"^({_IDENT_PART})\s+")
_SQL_REFERENCES_RE = re.compile(
    rf"(?is)^REFERENCES\s+(?P<table>{_QUAL_IDENT}){_IDENT_END}"
)
_NEXTVAL_RE = re.compile(r"(?i)\bnextval\s*\(\s*'([^']+)'")
_INDEX_COL_RE = re.compile(
    rf'^\s*(?P<ident>"(?:[^"]|"")*"|[A-Za-z_][A-Za-z0-9_$]*)'
)


def _split_sql_statements(sql: str) -> list[str]:
    """Split a SQL script into individual statements, stripping comments."""

    statements: list[str] = []
    buf: list[str] = []
    i = 0
    n = len(sql)
    while i < n:
        ch = sql[i]
        # Line comment `-- ...`
        if ch == "-" and i + 1 < n and sql[i + 1] == "-":
            i += 2
            while i < n and sql[i] != "\n":
                i += 1
            buf.append(" ")
            continue
        # Block comment `/* ... */` (nestable in PostgreSQL)
        if ch == "/" and i + 1 < n and sql[i + 1] == "*":
            depth = 1
            i += 2
            while i < n and depth > 0:
                if sql[i] == "/" and i + 1 < n and sql[i + 1] == "*":
                    depth += 1
                    i += 2
                elif sql[i] == "*" and i + 1 < n and sql[i + 1] == "/":
                    depth -= 1
                    i += 2
                else:
                    i += 1
            buf.append(" ")
            continue
        # Single-quoted string
        if ch == "'":
            start = i
            i += 1
            while i < n:
                if sql[i] == "'":
                    if i + 1 < n and sql[i + 1] == "'":
                        i += 2
                        continue
                    i += 1
                    break
                i += 1
            buf.append(sql[start:i])
            continue
        # Double-quoted identifier
        if ch == '"':
            start = i
            i += 1
            while i < n:
                if sql[i] == '"':
                    if i + 1 < n and sql[i + 1] == '"':
                        i += 2
                        continue
                    i += 1
                    break
                i += 1
            buf.append(sql[start:i])
            continue
        # Dollar-quoted string `$tag$...$tag$`
        if ch == "$":
            tag_m = re.match(r"\$[A-Za-z0-9_]*\$", sql[i:])
            if tag_m:
                tag = tag_m.group(0)
                end = sql.find(tag, i + len(tag))
                if end == -1:
                    buf.append(sql[i:])
                    i = n
                else:
                    buf.append(sql[i : end + len(tag)])
                    i = end + len(tag)
                continue
        if ch == ";":
            stmt = "".join(buf).strip()
            if stmt:
                statements.append(stmt)
            buf = []
            i += 1
            continue
        buf.append(ch)
        i += 1
    stmt = "".join(buf).strip()
    if stmt:
        statements.append(stmt)
    return statements


def _unquote_ident(raw: str) -> str:
    text = raw.strip()
    if not text:
        return ""
    # Strip schema qualification if present (e.g. `public.users` -> `users`).
    parts = _split_ident_parts(text)
    part = parts[-1] if parts else text
    if len(part) >= 2 and part[0] == '"' and part[-1] == '"':
        return part[1:-1].replace('""', '"')
    return part.lower()


def _split_ident_parts(text: str) -> list[str]:
    parts: list[str] = []
    buf: list[str] = []
    in_quote = False
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if in_quote:
            buf.append(ch)
            if ch == '"':
                if i + 1 < n and text[i + 1] == '"':
                    buf.append('"')
                    i += 2
                    continue
                in_quote = False
            i += 1
            continue
        if ch == '"':
            in_quote = True
            buf.append(ch)
        elif ch == ".":
            part = "".join(buf).strip()
            if part:
                parts.append(part)
            buf = []
        else:
            buf.append(ch)
        i += 1
    part = "".join(buf).strip()
    if part:
        parts.append(part)
    return parts


def _split_table_column(target: str) -> tuple[str | None, str | None]:
    parts = _split_ident_parts(target)
    if len(parts) < 2:
        return None, None
    return _unquote_ident(parts[-2]), _unquote_ident(parts[-1])


def _strip_trailing_cascade(text: str) -> str:
    return re.sub(r"(?i)\s+(?:CASCADE|RESTRICT)\s*$", "", text.strip())


def _split_top_level_commas(text: str) -> list[str]:
    parts: list[str] = []
    buf: list[str] = []
    depth = 0
    quote: str | None = None
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if quote:
            buf.append(ch)
            if ch == quote:
                if i + 1 < n and text[i + 1] == quote:
                    buf.append(quote)
                    i += 2
                    continue
                quote = None
            i += 1
            continue
        if ch in "'\"":
            quote = ch
            buf.append(ch)
        elif ch == "(":
            depth += 1
            buf.append(ch)
        elif ch == ")":
            depth = max(0, depth - 1)
            buf.append(ch)
        elif ch == "," and depth == 0:
            parts.append("".join(buf))
            buf = []
        else:
            buf.append(ch)
        i += 1
    if buf:
        parts.append("".join(buf))
    return parts


def _extract_balanced_parens(text: str, open_index: int) -> tuple[str | None, int]:
    if open_index < 0 or open_index >= len(text) or text[open_index] != "(":
        return None, open_index
    depth = 0
    quote: str | None = None
    i = open_index
    n = len(text)
    while i < n:
        ch = text[i]
        if quote:
            if ch == quote:
                if i + 1 < n and text[i + 1] == quote:
                    i += 2
                    continue
                quote = None
            i += 1
            continue
        if ch in "'\"":
            quote = ch
        elif ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
            if depth == 0:
                return text[open_index + 1 : i], i + 1
        i += 1
    return None, open_index


def _parse_sql_fk_actions(text: str) -> tuple[str | None, str | None]:
    action_pat = r"(NO\s+ACTION|RESTRICT|CASCADE|SET\s+NULL|SET\s+DEFAULT)"
    del_m = re.search(rf"(?i)\bON\s+DELETE\s+{action_pat}\b", text)
    upd_m = re.search(rf"(?i)\bON\s+UPDATE\s+{action_pat}\b", text)
    on_delete = _normalize_fk_action(del_m.group(1)) if del_m else None
    on_update = _normalize_fk_action(upd_m.group(1)) if upd_m else None
    return on_delete, on_update


def _mask_string_literals(text: str) -> str:
    """Blank out SQL string literals while preserving character positions."""

    chars = list(text)
    i = 0
    n = len(text)
    while i < n:
        if text[i] == "'":
            chars[i] = " "
            i += 1
            while i < n:
                if text[i] == "'":
                    if i + 1 < n and text[i + 1] == "'":
                        chars[i] = chars[i + 1] = " "
                        i += 2
                        continue
                    chars[i] = " "
                    i += 1
                    break
                chars[i] = " "
                i += 1
            continue
        if text[i] == "$":
            match = re.match(r"\$[A-Za-z0-9_]*\$", text[i:])
            if match:
                tag = match.group(0)
                end = text.find(tag, i + len(tag))
                if end == -1:
                    end = n - len(tag)
                stop = min(end + len(tag), n)
                for index in range(i, stop):
                    chars[index] = " "
                i = stop
                continue
        i += 1
    return "".join(chars)


def _remove_matching(text: str, pattern: re.Pattern[str]) -> tuple[str, list[re.Match[str]]]:
    """Remove every match of *pattern*, ignoring matches inside string literals."""

    matches: list[re.Match[str]] = []
    result = text
    while True:
        mask = _mask_string_literals(result)
        match = pattern.search(mask)
        if match is None:
            break
        matches.append(match)
        result = (result[: match.start()] + " " + result[match.end() :]).strip()
    return result, matches


_CHECK_START_RE = re.compile(r"(?i)\bCHECK\s*\(")
_CONSTRAINT_BEFORE_CHECK_RE = re.compile(
    rf"(?i)\bCONSTRAINT\s+{_IDENT_PART}\s*$"
)
_CONSTRAINT_PREFIX_RE = re.compile(rf"(?i)\bCONSTRAINT\s+{_IDENT_PART}\s*")
_REFERENCES_INLINE_RE = re.compile(
    rf"(?i)\bREFERENCES\s+(?P<table>{_QUAL_IDENT}){_IDENT_END}"
)
_PRIMARY_KEY_RE = re.compile(r"(?i)\bPRIMARY\s+KEY\b")
_FK_ACTION_CLAUSE_RE = re.compile(
    r"(?i)\bON\s+(?:DELETE|UPDATE)\s+"
    r"(?:NO\s+ACTION|RESTRICT|CASCADE|SET\s+NULL|SET\s+DEFAULT)"
)
_FK_TAIL_CLAUSE_RE = re.compile(
    r"(?i)\b(?:MATCH\s+(?:FULL|PARTIAL|SIMPLE)|NOT\s+DEFERRABLE|DEFERRABLE|"
    r"INITIALLY\s+(?:DEFERRED|IMMEDIATE))\b"
)


def _strip_inline_check_clauses(text: str) -> str:
    """Remove inline ``CHECK (...)`` / ``CONSTRAINT name CHECK (...)`` clauses."""

    while True:
        mask = _mask_string_literals(text)
        match = _CHECK_START_RE.search(mask)
        if match is None:
            break
        paren_index = match.end() - 1
        body, after = _extract_balanced_parens(text, paren_index)
        if body is None:
            break
        start = match.start()
        prefix = _CONSTRAINT_BEFORE_CHECK_RE.search(text[:start])
        if prefix:
            start = prefix.start()
        text = (text[:start] + " " + text[after:]).strip()
    # A leftover `CONSTRAINT name` (for example before UNIQUE) is not part of
    # the column type either.
    text, _ = _remove_matching(text, _CONSTRAINT_PREFIX_RE)
    return text


def _parse_sql_column_def(
    col_name: str, definition: str, table: Table, schema: Schema | None = None
) -> Column | None:
    """Parse a PostgreSQL column definition inside raw CREATE/ALTER TABLE SQL."""

    text = definition.strip()
    if not text:
        return None

    primary_key = False
    nullable = True
    unique = False
    identity: Identity | None = None
    references: Reference | None = None

    # Extract GENERATED ... AS IDENTITY if present.
    mask = _mask_string_literals(text)
    gen_m = re.search(
        r"(?i)\bGENERATED\s+(ALWAYS|BY\s+DEFAULT)\s+AS\s+IDENTITY(?:\s*\(([^)]*)\))?",
        mask,
    )
    if gen_m:
        identity = Identity(
            user_specified_values=" ".join(gen_m.group(1).upper().split()),
            sequence_options=(
                text[gen_m.start(2) : gen_m.end(2)].strip()
                if gen_m.group(2) is not None
                else None
            ),
        )
        nullable = False
        text = (text[: gen_m.start()] + " " + text[gen_m.end() :]).strip()

    text = _strip_inline_check_clauses(text)

    # Extract inline REFERENCES, preserving clauses that follow it
    # (`REFERENCES users(id) NOT NULL`).
    mask = _mask_string_literals(text)
    ref_m = _REFERENCES_INLINE_RE.search(mask)
    if ref_m:
        ref_table = _unquote_ident(ref_m.group("table"))
        tail = text[ref_m.end() :]
        mask_tail = _mask_string_literals(tail)
        ref_col: str | None = None
        if tail.lstrip().startswith("("):
            paren_index = ref_m.end() + (len(tail) - len(tail.lstrip()))
            body, after = _extract_balanced_parens(text, paren_index)
            if body is not None:
                ref_cols = [
                    _unquote_ident(part.strip())
                    for part in _split_top_level_commas(body)
                    if part.strip()
                ]
                if ref_cols:
                    ref_col = ref_cols[0]
                tail = text[after:]
                mask_tail = _mask_string_literals(tail)
        on_delete, on_update = _parse_sql_fk_actions(mask_tail)
        references = Reference(
            table=ref_table,
            column=ref_col or "",
            name=f"fk_{table.name}_{col_name}",
            on_delete=on_delete,
            on_update=on_update,
        )
        # Remove only the foreign-key clauses; keep NOT NULL / UNIQUE / DEFAULT.
        tail, _ = _remove_matching(tail, _FK_ACTION_CLAUSE_RE)
        tail, _ = _remove_matching(tail, _FK_TAIL_CLAUSE_RE)
        text = (text[: ref_m.start()] + " " + tail).strip()

    if references is not None and not references.column:
        target_table = schema.tables.get(references.table) if schema else None
        if target_table is not None:
            pk_columns = target_table.primary_key_columns()
            if len(pk_columns) == 1:
                references.column = pk_columns[0]
        if not references.column:
            references.column = "id"

    mask = _mask_string_literals(text)
    if _PRIMARY_KEY_RE.search(mask):
        primary_key = True
        nullable = False
        text, _ = _remove_matching(text, _PRIMARY_KEY_RE)

    parsed = parse_column_definition(text)
    sql_type = parsed.sql_type.strip()
    if not sql_type:
        return None
    if parsed.nullable is not None:
        nullable = parsed.nullable
    if parsed.unique:
        unique = True
    # Strip trailing NULL keyword if present (`varchar(255) NULL`).  The
    # keyword must not be inside a string literal.
    mask = _mask_string_literals(sql_type)
    null_m = re.search(r"(?i)(\s+)NULL\s*$", mask)
    if null_m:
        sql_type = sql_type[: null_m.start()].strip()
        nullable = True

    return Column(
        name=col_name,
        sql_type=sql_type.lower() if '"' not in sql_type else sql_type,
        nullable=nullable,
        primary_key=primary_key,
        unique=unique,
        default=parsed.default,
        references=references,
        identity=identity,
    )
