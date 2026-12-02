"""Compute a pgroll migration plan by diffing two schema snapshots."""

from __future__ import annotations

import copy
from dataclasses import dataclass, field as dc_field
from typing import Any, Iterable

from .config import Config
from .errors import GenerationError
from .model import Column, Constraint, Index, Reference, Schema, Sequence, Table
from .naming import render_pattern, truncate_identifier
from .types import default_up_value, is_numeric_type


@dataclass
class DiffResult:
    schema_operations: list[dict[str, Any]] = dc_field(default_factory=list)
    sql_up: list[str] = dc_field(default_factory=list)
    sql_down: list[str] = dc_field(default_factory=list)
    warnings: list[str] = dc_field(default_factory=list)
    schema_name: str = "update_schema"
    sequence_name: str = "update_sequences"

    @property
    def has_schema_changes(self) -> bool:
        return bool(self.schema_operations)

    @property
    def has_sequence_changes(self) -> bool:
        return bool(self.sql_up)

    @property
    def has_changes(self) -> bool:
        return self.has_schema_changes or self.has_sequence_changes


@dataclass
class _Ctx:
    config: Config
    warnings: list[str] = dc_field(default_factory=list)
    errors: list[str] = dc_field(default_factory=list)
    table_renames: dict[str, str] = dc_field(default_factory=dict)
    column_renames: dict[str, dict[str, str]] = dc_field(default_factory=dict)


def diff_schemas(old: Schema, new: Schema, config: Config) -> DiffResult:
    result = DiffResult()
    ctx = _Ctx(config=config)
    old_schema = copy.deepcopy(old)

    _apply_table_renames(old_schema, new, ctx, result)
    _apply_column_renames(old_schema, new, ctx, result)

    old_tables = old_schema.tables
    new_tables = new.tables

    # Removed tables (unless they were renamed away).  Emit the drop operations
    # after existing-table column changes: dropping a column on a surviving
    # table must happen before the table it references disappears.
    dropped_table_names: list[str] = []
    dropped_tables: dict[str, Table] = {}
    for old_name, old_table in list(old_tables.items()):
        if old_name in new_tables:
            continue
        if config.migrations.allow_drop_table:
            dropped_table_names.append(old_name)
            dropped_tables[old_name] = old_table
            ctx.warnings.append(
                f"table {old_name!r} will be dropped (allow_drop_table = true)"
            )
            # Indexes and columns are dropped with the table.
            del old_tables[old_name]
        else:
            entity_info = f" (entity {old_table.entity})" if old_table.entity else ""
            ctx.errors.append(
                f"table {old_name!r}{entity_info} exists in the existing migrations but "
                "not in the entities. Set migrations.allow_drop_table = true to drop it, "
                "or add the entity back."
            )

    # New tables.
    new_table_names = [name for name in new_tables if name not in old_tables]
    ordered_new = _order_new_tables(new_table_names, new_tables, set(old_tables))
    created: set[str] = set(old_tables)
    deferred_fks: list[tuple[Table, Column, Reference]] = []
    for name in ordered_new:
        table = new_tables[name]
        columns_for_create: list[Column] = []
        for column in table.columns:
            if column.references and column.references.table not in created:
                deferred_fks.append((table, column, column.references))
                clone = copy.copy(column)
                clone.references = None
                columns_for_create.append(clone)
            else:
                columns_for_create.append(column)
        result.schema_operations.append(
            _create_table_op(table, columns_for_create)
        )
        created.add(name)

    # Deferred foreign keys (cycles / self references) after both tables exist.
    for table, column, reference in deferred_fks:
        result.schema_operations.append(
            _deferred_fk_op(table, column, reference)
        )

    # Indexes on new tables.
    for name in ordered_new:
        for index in new_tables[name].indexes:
            result.schema_operations.append(_create_index_op(new_tables[name], index))

    # Existing tables: add/alter/drop columns, constraints and indexes.
    for name in new_tables:
        if name in ordered_new:
            continue
        old_table = old_tables[name]
        new_table = new_tables[name]
        dropped_columns = {
            column.name for column in old_table.columns
        } - {column.name for column in new_table.columns}
        _diff_columns(old_table, new_table, ctx, result)
        _diff_constraints(old_table, new_table, ctx, result, dropped_columns)
        _diff_indexes(old_table, new_table, ctx, result, dropped_columns)

    # Drop tables in reverse dependency order (children before parents), after
    # every surviving table's drop_column so FK references are released first.
    if dropped_table_names:
        creation_order = _order_new_tables(
            list(dropped_table_names), dropped_tables, set()
        )
        for name in reversed(creation_order):
            result.schema_operations.append({"drop_table": {"name": name}})

    _diff_sequences(old_schema, new, ctx, result)

    _check_rename_conflicts(ctx, result)

    if ctx.errors:
        raise GenerationError("\n".join(ctx.errors))

    result.warnings.extend(ctx.warnings)
    result.schema_name = _schema_migration_name(result.schema_operations, new_tables)
    result.sequence_name = _sequence_migration_name(result.sql_up)
    return result


# ---------------------------------------------------------------------------
# Renames
# ---------------------------------------------------------------------------

def _apply_table_renames(
    old: Schema, new: Schema, ctx: _Ctx, result: DiffResult
) -> None:
    if not ctx.config.migrations.allow_renames:
        return
    old_by_entity = {
        table.entity: name
        for name, table in old.tables.items()
        if table.entity
    }
    claimed: set[str] = set()

    def apply_rename(old_name: str, new_name: str) -> None:
        if old_name in claimed or new_name in old.tables or old_name not in old.tables:
            return
        old_table = old.tables.pop(old_name)
        old_table.name = new_name
        old.tables[new_name] = old_table
        claimed.add(old_name)
        ctx.table_renames[old_name] = new_name
        result.schema_operations.append(
            {"rename_table": {"from": old_name, "to": new_name}}
        )
        # Redirect references from other tables.
        for table in old.tables.values():
            for column in table.columns:
                if column.references and column.references.table == old_name:
                    column.references.table = new_name
            for constraint in table.constraints:
                if constraint.references and constraint.references.table == old_name:
                    constraint.references.table = new_name
        for sequence in old.sequences.values():
            if sequence.table == old_name:
                sequence.table = new_name
        ctx.warnings.append(
            f"table renamed from {old_name!r} to {new_name!r}; review the generated "
            "rename_table migration before applying it"
        )

    # First pass: exact entity name match when available.
    for new_name, new_table in new.tables.items():
        if new_name in old.tables:
            continue
        old_name = old_by_entity.get(new_table.entity)
        if old_name and old_name not in claimed:
            apply_rename(old_name, new_name)

    # Second pass: structural column similarity for schemas replayed from migrations.
    for old_name, new_name in _pair_renamed_tables(old, new, claimed):
        apply_rename(old_name, new_name)


def _pair_renamed_tables(
    old: Schema, new: Schema, claimed: set[str]
) -> list[tuple[str, str]]:
    """Pair vanished old tables with newly appeared tables by column overlap."""

    removed_old = [
        table
        for name, table in old.tables.items()
        if name not in new.tables and name not in claimed and not table.entity
    ]
    added_new = [
        table
        for name, table in new.tables.items()
        if name not in old.tables
    ]
    if not removed_old or not added_new:
        return []

    # Count FK redirections from surviving tables (old_ref -> new_ref).
    fk_redirects: dict[tuple[str, str], int] = {}
    for table_name in set(old.tables) & set(new.tables):
        old_table = old.tables[table_name]
        new_table = new.tables[table_name]
        for old_col in old_table.columns:
            if not old_col.references:
                continue
            new_col = new_table.column(old_col.name)
            if not new_col or not new_col.references:
                continue
            if old_col.references.table != new_col.references.table:
                key = (old_col.references.table, new_col.references.table)
                fk_redirects[key] = fk_redirects.get(key, 0) + 1

    candidates: list[tuple[tuple[int, float, int, int], str, str]] = []
    for old_t in removed_old:
        old_cols = {c.name: c for c in old_t.columns}
        old_pk = set(old_t.primary_key_columns())
        for new_t in added_new:
            new_cols = {c.name: c for c in new_t.columns}
            new_pk = set(new_t.primary_key_columns())
            union_size = len(set(old_cols) | set(new_cols))
            if union_size == 0:
                continue
            shared_names = set(old_cols) & set(new_cols)
            if not shared_names:
                continue
            shared_non_pk = shared_names - (old_pk & new_pk)
            exact = sum(
                1
                for col_name in shared_names
                if _type_key(old_cols[col_name].sql_type)
                == _type_key(new_cols[col_name].sql_type)
            )
            jaccard = len(shared_names) / union_size
            redirects = fk_redirects.get((old_t.name, new_t.name), 0)

            # Count 1-to-1 shape matches among non-shared columns so a simultaneous
            # table + column rename on a small table is still recognized cleanly.
            rem_old_shapes: dict[tuple[Any, ...], int] = {}
            for col_name in set(old_cols) - shared_names:
                shape = _column_shape(old_cols[col_name])
                rem_old_shapes[shape] = rem_old_shapes.get(shape, 0) + 1
            shape_overlap = 0
            for col_name in set(new_cols) - shared_names:
                shape = _column_shape(new_cols[col_name])
                if rem_old_shapes.get(shape, 0) > 0:
                    rem_old_shapes[shape] -= 1
                    shape_overlap += 1
            max_cols = max(len(old_cols), len(new_cols))
            effective_ratio = (exact + shape_overlap) / max_cols if max_cols else 0.0

            is_match = (
                (redirects > 0 and jaccard >= 0.5)
                or (
                    len(shared_non_pk) >= 1
                    and jaccard >= 0.6
                    and exact * 2 >= len(shared_names)
                )
                or (
                    len(shared_non_pk) >= 1
                    and jaccard >= 0.5
                    and exact == len(shared_names)
                    and shape_overlap >= 1
                    and effective_ratio >= 0.75
                )
                or (
                    redirects > 0
                    and set(old_cols) == set(new_cols)
                    and exact == len(old_cols)
                )
            )
            if is_match:
                score = (redirects, jaccard, exact + shape_overlap, len(shared_non_pk))
                candidates.append((score, old_t.name, new_t.name))

    candidates.sort(key=lambda item: (item[0], item[1], item[2]), reverse=True)
    pairs: list[tuple[str, str]] = []
    used_old: set[str] = set()
    used_new: set[str] = set()
    for _, old_name, new_name in candidates:
        if old_name in used_old or new_name in used_new:
            continue
        pairs.append((old_name, new_name))
        used_old.add(old_name)
        used_new.add(new_name)
    return pairs


def _apply_column_renames(
    old: Schema, new: Schema, ctx: _Ctx, result: DiffResult
) -> None:
    if not ctx.config.migrations.allow_renames:
        return
    for table_name, new_table in new.tables.items():
        old_table = old.tables.get(table_name)
        if old_table is None:
            continue
        claimed: set[str] = set()
        starting_fields = dict(old_table.fields)
        new_field_names = {
            column.field for column in new_table.columns if column.field
        }
        new_column_names = {column.name for column in new_table.columns}

        def apply(old_column_name: str, new_column: Column) -> bool:
            if old_column_name in claimed:
                return False
            old_column = old_table.column(old_column_name)
            if old_column is None:
                return False
            if new_column.name == old_column_name:
                return False
            if old_table.column(new_column.name) is not None:
                return False
            # Rename in the working copy so subsequent diffs compare the new name.
            if new_column.field:
                old_table.fields[new_column.field] = new_column.name
            for key, value in list(old_table.fields.items()):
                if value == old_column_name:
                    if key == new_column.field:
                        old_table.fields[key] = new_column.name
                    else:
                        del old_table.fields[key]
            old_column.name = new_column.name
            claimed.add(old_column_name)
            result.schema_operations.append(
                {
                    "rename_column": {
                        "table": table_name,
                        "from": old_column_name,
                        "to": new_column.name,
                    }
                }
            )
            _rename_column_in_metadata(old_table, old_column_name, new_column.name)
            for other_table in old.tables.values():
                for column in other_table.columns:
                    if (
                        column.references
                        and column.references.table == table_name
                        and column.references.column == old_column_name
                    ):
                        column.references.column = new_column.name
                for constraint in other_table.constraints:
                    if (
                        constraint.references
                        and constraint.references.table == table_name
                        and constraint.references.column == old_column_name
                    ):
                        constraint.references.column = new_column.name
            for sequence in old.sequences.values():
                if sequence.table == table_name and sequence.column == old_column_name:
                    sequence.column = new_column.name
            ctx.column_renames.setdefault(table_name, {})[
                old_column_name
            ] = new_column.name
            ctx.warnings.append(
                f"column {table_name}.{old_column_name} renamed to {new_column.name}; "
                "review the generated rename_column migration"
            )
            return True

        # Same property path, changed @Column(name = ...) (when field metadata exists).
        for new_column in new_table.columns:
            if not new_column.field:
                continue
            old_column_name = old_table.fields.get(new_column.field)
            if old_column_name:
                apply(old_column_name, new_column)

        # Renamed property or replayed schema without field metadata:
        # pair vanished old columns with newly appeared columns by shape & position.
        if starting_fields:
            removed_old = [
                (field, column_name)
                for field, column_name in starting_fields.items()
                if field not in new_field_names
                and column_name not in claimed
                and column_name not in new_column_names
                and old_table.column(column_name) is not None
            ]
            added_new = [
                column
                for column in new_table.columns
                if column.field
                and column.field not in starting_fields
                and column.name not in claimed
                and old_table.column(column.name) is None
            ]
        else:
            removed_old = [
                (column.name, column.name)
                for column in old_table.columns
                if column.name not in claimed
                and column.name not in new_column_names
            ]
            added_new = [
                column
                for column in new_table.columns
                if column.name not in claimed
                and old_table.column(column.name) is None
            ]
        for old_column_name, new_column in _pair_renamed_columns(
            removed_old, added_new, old_table, new_table
        ):
            apply(old_column_name, new_column)


def _pair_renamed_columns(
    old_entries: list[tuple[str, str]],
    new_columns: list[Column],
    old_table: Table,
    new_table: Table,
) -> list[tuple[str, Column]]:
    """Pair vanished old columns with newly appeared columns as renames.

    A renamed JPA property or replayed migration schema has no shared field key
    left between the old and new column names.  Pair the leftovers by column
    shape (type/nullability/default/references/...) and, within a shape group,
    by their position in the table.  A final one-to-one fallback still detects
    a rename that also changed the column type.
    """

    if not old_entries or not new_columns:
        return []

    old_positions = {
        column.name: index for index, column in enumerate(old_table.columns)
    }
    new_positions = {
        id(column): index for index, column in enumerate(new_table.columns)
    }
    old_groups: dict[tuple[Any, ...], list[tuple[str, str, int]]] = {}
    for field, column_name in old_entries:
        column = old_table.column(column_name)
        if column is None:
            continue
        old_groups.setdefault(_column_shape(column), []).append(
            (field, column_name, old_positions.get(column_name, 0))
        )
    new_groups: dict[tuple[Any, ...], list[tuple[Column, int]]] = {}
    for column in new_columns:
        new_groups.setdefault(_column_shape(column), []).append(
            (column, new_positions[id(column)])
        )

    pairs: list[tuple[str, Column]] = []
    for shape, olds in old_groups.items():
        remaining_old = list(olds)
        remaining_new = list(new_groups.get(shape, []))
        while remaining_old and remaining_new:
            best = min(
                (
                    (abs(old[2] - new[1]), old[2], new[1], old, new)
                    for old in remaining_old
                    for new in remaining_new
                ),
                key=lambda item: item[:3],
            )
            old, new = best[3], best[4]
            pairs.append((old[1], new[0]))
            remaining_old.remove(old)
            remaining_new.remove(new)

    # Deliberately no unconditional one-to-one fallback: pairing an unrelated
    # dropped column with a new column of a different type would fabricate a
    # rename_column + CAST and bypass allow_drop_column.  A rename that also
    # changes the type must be written manually.
    return pairs


def _column_shape(column: Column) -> tuple[Any, ...]:
    reference_key = _reference_key(column.references)
    identity = column.identity
    identity_key = (
        None
        if identity is None
        else (identity.user_specified_values, identity.sequence_options)
    )
    return (
        _type_key(column.sql_type),
        column.nullable,
        column.primary_key,
        column.unique,
        column.default,
        reference_key,
        identity_key,
        column.comment,
    )


def _rename_column_in_metadata(table: Table, old: str, new: str) -> None:
    for constraint in table.constraints:
        constraint.columns = [new if column == old else column for column in constraint.columns]
    for index in table.indexes:
        index.columns = [new if column == old else column for column in index.columns]


def _check_rename_conflicts(ctx: _Ctx, result: DiffResult) -> None:
    """Reject a rename and a change to the renamed object in one migration.

    pgroll applies a migration as a single logical unit, so a
    ``rename_table``/``rename_column`` cannot be followed by an operation that
    already uses the new name.  The caller must generate the rename on its own
    and then re-run to emit the follow-up change.
    """

    if not ctx.table_renames and not ctx.column_renames:
        return
    renamed_tables = set(ctx.table_renames.values())
    renamed_columns = {
        (table_name, new_name)
        for table_name, renames in ctx.column_renames.items()
        for new_name in renames.values()
    }

    def conflict(kind: str, target: str) -> None:
        ctx.errors.append(
            f"{kind} targets {target} after it was renamed in the same migration. "
            "pgroll requires rename_table/rename_column to be applied in their own "
            "migration; generate the rename first, then re-run pgrollgen to emit "
            "the remaining change."
        )

    for operation in result.schema_operations:
        if not operation:
            continue
        kind = next(iter(operation))
        value = operation[kind]
        if kind in {"rename_table", "rename_column"}:
            continue
        if kind == "drop_table":
            if value["name"] in renamed_tables:
                conflict(kind, f"table {value['name']!r}")
            continue
        if kind == "create_table":
            if value["name"] in renamed_tables:
                conflict(kind, f"table {value['name']!r}")
            continue

        table_name = value.get("table")
        if table_name in renamed_tables:
            conflict(kind, f"table {table_name!r}")
            continue
        if kind in {"add_column", "alter_column", "drop_column"}:
            column = (
                value["column"]
                if isinstance(value["column"], str)
                else value["column"]["name"]
            )
            if (table_name, column) in renamed_columns:
                conflict(kind, f"column {table_name}.{column}")
            continue
        if kind in {"create_index", "drop_index", "create_constraint", "drop_constraint"}:
            columns = value.get("columns") or []
            for column in columns:
                name = column["column"] if isinstance(column, dict) else column
                if (table_name, name) in renamed_columns:
                    conflict(kind, f"column {table_name}.{name}")
                    break


# ---------------------------------------------------------------------------
# Column/constraint/index diff
# ---------------------------------------------------------------------------

def _diff_columns(
    old_table: Table, new_table: Table, ctx: _Ctx, result: DiffResult
) -> None:
    old_columns = {column.name: column for column in old_table.columns}
    new_columns = {column.name: column for column in new_table.columns}

    for name, new_column in new_columns.items():
        if name not in old_columns:
            if new_column.primary_key:
                ctx.errors.append(
                    f"{new_table.name}.{name}: adding a primary-key column to an existing "
                    "table is not supported; create a new table or add it as a normal column "
                    "and add the key manually"
                )
                continue
            result.schema_operations.append(
                _add_column_op(new_table, new_column, ctx)
            )
            continue
        old_column = old_columns[name]
        _alter_column(old_table, new_table, old_column, new_column, ctx, result)

    for name, old_column in old_columns.items():
        if name in new_columns:
            continue
        if not ctx.config.migrations.allow_drop_column:
            ctx.errors.append(
                f"column {old_table.name}.{name} exists in the existing migrations but "
                "not in the entities. Set migrations.allow_drop_column = true to drop it, "
                "or add the field back."
            )
            continue
        down = _down_value(old_column, ctx)
        result.schema_operations.append(
            {"drop_column": {"table": old_table.name, "column": name, "down": down}}
        )
        ctx.warnings.append(
            f"column {old_table.name}.{name} will be dropped (allow_drop_column = true)"
        )


def _alter_column(
    old_table: Table,
    new_table: Table,
    old: Column,
    new: Column,
    ctx: _Ctx,
    result: DiffResult,
) -> None:
    type_changed = _type_key(old.sql_type) != _type_key(new.sql_type)
    nullable_changed = old.nullable != new.nullable
    default_changed = old.default != new.default
    unique_added = new.unique and not old.unique
    unique_removed = old.unique and not new.unique
    references_changed = _reference_key(old.references) != _reference_key(new.references)
    comment_changed = old.comment != new.comment
    identity_changed = old.identity != new.identity
    primary_key_changed = old.primary_key != new.primary_key

    if primary_key_changed:
        ctx.errors.append(
            f"{new_table.name}.{new.name}: changing primary-key membership on an "
            "existing table is not supported"
        )
        return
    if identity_changed:
        ctx.errors.append(
            f"{new_table.name}.{new.name}: changing identity generation on an existing "
            "column is not supported; create a new column/table or write a manual migration"
        )
        return
    if unique_removed:
        ctx.errors.append(
            f"{new_table.name}.{new.name}: removing a UNIQUE constraint is not generated "
            "automatically; write a manual drop_constraint migration"
        )
        return

    reference_removed = old.references is not None and new.references is None
    if reference_removed:
        ctx.errors.append(
            f"{new_table.name}.{new.name}: removing a foreign key is not generated "
            "automatically; write a manual migration"
        )
        return
    reference_modified = (
        old.references is not None
        and new.references is not None
        and references_changed
    )
    if reference_modified:
        ctx.errors.append(
            f"{new_table.name}.{new.name}: changing an existing foreign key is not "
            "generated automatically because pgroll cannot replace it in place. "
            f"Add a manual drop_constraint for {old.references.name!r} before the "
            "alteration (or split the change into a separate migration)."
        )
        return

    if not any(
        [
            type_changed,
            nullable_changed,
            default_changed,
            unique_added,
            references_changed and new.references is not None,
            comment_changed,
        ]
    ):
        return

    operation: dict[str, Any] = {
        "table": new_table.name,
        "column": new.name,
    }
    column_sql = sql_ident(new.name)
    up_expr = (
        f"CAST({column_sql} AS {new.sql_type})" if type_changed else column_sql
    )
    down_expr = (
        f"CAST({column_sql} AS {old.sql_type})" if type_changed else column_sql
    )

    if type_changed:
        operation["type"] = new.sql_type

    if nullable_changed:
        operation["nullable"] = new.nullable
        if not new.nullable:
            # Tightening NOT NULL: an explicit new default is the best backfill.
            fill = (
                new.default
                if new.default is not None
                else _up_value(new, ctx, for_alter=True)
            )
            up_expr = f"COALESCE({up_expr}, {fill})"
        else:
            # Relaxing NOT NULL: the down migration must restore a non-null
            # value, so wrap the expression in COALESCE.
            down_expr = f"COALESCE({down_expr}, {_down_value(old, ctx)})"

    if unique_added:
        operation["unique"] = {
            "name": truncate_identifier(
                render_pattern(
                    ctx.config.naming.unique,
                    table=new_table.name,
                    columns=new.name,
                    column=new.name,
                ),
                ctx.config.naming.max_identifier_length,
            )
        }
        ctx.warnings.append(
            f"{new_table.name}.{new.name}: adding UNIQUE may fail if duplicate values "
            "exist; edit the up expression if needed"
        )

    references_added = references_changed and new.references is not None
    if references_added:
        operation["references"] = _reference_dict(new.references)
        ctx.warnings.append(
            f"{new_table.name}.{new.name}: adding a foreign key may fail if existing "
            "values do not reference a row; edit the up expression if needed"
        )

    if default_changed:
        # `None` means "drop the default" in pgroll.
        operation["default"] = new.default

    if comment_changed:
        operation["comment"] = new.comment

    needs_up_down = type_changed or nullable_changed or unique_added or references_added
    if needs_up_down:
        operation["up"] = up_expr
        operation["down"] = down_expr

    result.schema_operations.append({"alter_column": operation})


def _diff_constraints(
    old_table: Table,
    new_table: Table,
    ctx: _Ctx,
    result: DiffResult,
    dropped_columns: set[str],
) -> None:
    old_pk = old_table.primary_key_columns()
    new_pk = new_table.primary_key_columns()
    if old_pk != new_pk:
        ctx.errors.append(
            f"{new_table.name}: changing the primary key from {old_pk} to {new_pk} is "
            "not supported automatically"
        )

    old_unique = {
        tuple(constraint.columns)
        for constraint in old_table.constraints
        if constraint.type == "unique"
    }
    new_unique = {
        tuple(constraint.columns): constraint
        for constraint in new_table.constraints
        if constraint.type == "unique"
    }
    for columns, constraint in new_unique.items():
        if columns in old_unique:
            continue
        result.schema_operations.append(
            _create_constraint_op(
                new_table.name,
                constraint,
                {column: column for column in constraint.columns},
            )
        )
    old_unique_by_columns = {
        tuple(constraint.columns): constraint
        for constraint in old_table.constraints
        if constraint.type == "unique"
    }
    for columns, constraint in old_unique_by_columns.items():
        if columns in new_unique:
            continue
        if set(columns) & dropped_columns:
            # Postgres drops the constraint together with the column.
            continue
        ctx.errors.append(
            f"{new_table.name}: removing unique constraint {constraint.name!r} is not "
            "generated automatically"
        )

    old_checks = {
        (constraint.check or ""): constraint
        for constraint in old_table.constraints
        if constraint.type == "check"
    }
    new_checks = {
        (constraint.check or ""): constraint
        for constraint in new_table.constraints
        if constraint.type == "check"
    }
    # Drop old CHECK constraints before adding new ones: editing a @Check
    # expression keeps the same constraint name, and PostgreSQL rejects the
    # ADD while the old name still exists.
    for expression, constraint in old_checks.items():
        if expression in new_checks:
            continue
        if set(constraint.columns) & dropped_columns:
            continue
        _check_constraint_sql(result, new_table.name, constraint, add=False)
    for expression, constraint in new_checks.items():
        if expression in old_checks:
            continue
        _check_constraint_sql(result, new_table.name, constraint, add=True)


def _diff_indexes(
    old_table: Table,
    new_table: Table,
    ctx: _Ctx,
    result: DiffResult,
    dropped_columns: set[str],
) -> None:
    old_indexes = {index.name: index for index in old_table.indexes}
    new_indexes = {index.name: index for index in new_table.indexes}
    for name, index in new_indexes.items():
        if set(index.columns) & dropped_columns:
            ctx.warnings.append(
                f"{new_table.name}: index {name!r} references a column that is being "
                "dropped and is not generated"
            )
            continue
        if name not in old_indexes:
            result.schema_operations.append(_create_index_op(new_table, index))
            continue
        old = old_indexes[name]
        if (
            old.columns != index.columns
            or old.unique != index.unique
            or old.method != index.method
            or old.predicate != index.predicate
        ):
            if not ctx.config.migrations.allow_drop_index:
                ctx.errors.append(
                    f"{new_table.name}: index {name!r} changed but "
                    "migrations.allow_drop_index = false"
                )
                continue
            # pgroll's drop_column does not physically drop an index during
            # `start`, so always drop the old index before recreating it, even
            # when its definition referenced a column that is being dropped.
            result.schema_operations.append({"drop_index": {"name": name}})
            result.schema_operations.append(_create_index_op(new_table, index))
    for name, old in old_indexes.items():
        if name in new_indexes:
            continue
        if set(old.columns) & dropped_columns:
            continue
        if not ctx.config.migrations.allow_drop_index:
            ctx.errors.append(
                f"{new_table.name}: index {name!r} was removed but "
                "migrations.allow_drop_index = false"
            )
            continue
        result.schema_operations.append({"drop_index": {"name": name}})


# ---------------------------------------------------------------------------
# Sequences
# ---------------------------------------------------------------------------

def _diff_sequences(
    old: Schema, new: Schema, ctx: _Ctx, result: DiffResult
) -> None:
    if not ctx.config.sequences.create:
        return
    old_sequences = {name: copy.deepcopy(seq) for name, seq in old.sequences.items()}
    new_sequences = {name: copy.deepcopy(seq) for name, seq in new.sequences.items()}
    down_actions: list[str] = []

    # Match sequences that were renamed because their table was renamed.
    renamed_sequences: dict[str, str] = {}
    for old_name, old_seq in list(old_sequences.items()):
        if old_name in new_sequences or old_seq.explicit:
            continue
        if old_seq.table is None or old_seq.column is None:
            continue
        for new_name, new_seq in list(new_sequences.items()):
            if new_name in old_sequences or new_seq.explicit:
                continue
            if (
                new_seq.table == old_seq.table
                and new_seq.column == old_seq.column
                and new_name != old_name
            ):
                result.sql_up.append(
                    f"ALTER SEQUENCE {sql_ident(old_name)} RENAME TO {sql_ident(new_name)};"
                )
                down_actions.append(
                    f"ALTER SEQUENCE {sql_ident(new_name)} RENAME TO {sql_ident(old_name)};"
                )
                renamed_sequences[old_name] = new_name
                del old_sequences[old_name]
                del new_sequences[new_name]
                # A rename followed by option changes must still emit the
                # ALTER SEQUENCE statements instead of silently dropping them.
                if old_seq.allocation_size != new_seq.allocation_size:
                    result.sql_up.append(
                        f"ALTER SEQUENCE {sql_ident(new_name)} INCREMENT BY "
                        f"{new_seq.allocation_size};"
                    )
                    down_actions.append(
                        f"ALTER SEQUENCE {sql_ident(new_name)} INCREMENT BY "
                        f"{old_seq.allocation_size};"
                    )
                if old_seq.initial_value != new_seq.initial_value:
                    result.sql_up.append(
                        f"ALTER SEQUENCE {sql_ident(new_name)} RESTART WITH "
                        f"{new_seq.initial_value};"
                    )
                    down_actions.append(
                        f"ALTER SEQUENCE {sql_ident(new_name)} RESTART WITH "
                        f"{old_seq.initial_value};"
                    )
                ctx.warnings.append(
                    f"sequence {old_name!r} renamed to {new_name!r}"
                )
                break

    for name in sorted(new_sequences):
        if name not in old_sequences:
            sequence = new_sequences[name]
            result.sql_up.append(
                f"CREATE SEQUENCE IF NOT EXISTS {sql_ident(name)} "
                f"START WITH {sequence.initial_value} "
                f"INCREMENT BY {sequence.allocation_size};"
            )
            down_actions.append(f"DROP SEQUENCE IF EXISTS {sql_ident(name)};")
            if ctx.config.sequences.ownership and sequence.table and sequence.column:
                result.sql_up.append(
                    f"ALTER SEQUENCE {sql_ident(name)} OWNED BY "
                    f"{sql_ident(sequence.table)}.{sql_ident(sequence.column)};"
                )
                down_actions.append(
                    f"ALTER SEQUENCE IF EXISTS {sql_ident(name)} OWNED BY NONE;"
                )
            continue
        old_sequence = old_sequences[name]
        sequence = new_sequences[name]
        if old_sequence.allocation_size != sequence.allocation_size:
            result.sql_up.append(
                f"ALTER SEQUENCE {sql_ident(name)} INCREMENT BY "
                f"{sequence.allocation_size};"
            )
            down_actions.append(
                f"ALTER SEQUENCE {sql_ident(name)} INCREMENT BY "
                f"{old_sequence.allocation_size};"
            )
        if old_sequence.initial_value != sequence.initial_value:
            result.sql_up.append(
                f"ALTER SEQUENCE {sql_ident(name)} RESTART WITH "
                f"{sequence.initial_value};"
            )
            down_actions.append(
                f"ALTER SEQUENCE {sql_ident(name)} RESTART WITH "
                f"{old_sequence.initial_value};"
            )

    for name in sorted(old_sequences):
        if name in new_sequences:
            continue
        if ctx.config.migrations.allow_drop_sequence:
            result.sql_up.append(f"DROP SEQUENCE IF EXISTS {sql_ident(name)};")
            sequence = old_sequences[name]
            down_actions.append(
                f"CREATE SEQUENCE IF NOT EXISTS {sql_ident(name)} "
                f"START WITH {sequence.initial_value} "
                f"INCREMENT BY {sequence.allocation_size};"
            )
            ctx.warnings.append(
                f"sequence {name!r} will be dropped (allow_drop_sequence = true)"
            )
        else:
            ctx.warnings.append(
                f"sequence {name!r} is no longer used by an entity but is left in place; "
                "set migrations.allow_drop_sequence = true to drop it"
            )

    result.sql_down = list(reversed(down_actions)) + result.sql_down


# ---------------------------------------------------------------------------
# Operation builders
# ---------------------------------------------------------------------------

def _check_constraint_sql(
    result: DiffResult, table: str, constraint: Constraint, *, add: bool
) -> None:
    """Add/drop CHECK constraints with raw SQL.

    pgroll's ``create_constraint`` backfills every covered column by duplicating
    it.  That is not safe for primary-key columns, so table-level CHECK
    constraints on existing tables are emitted as isolated raw SQL instead.
    """

    table_sql = sql_ident(table)
    name_sql = sql_ident(constraint.name)
    expression = constraint.check or ""
    add_sql = (
        f"ALTER TABLE {table_sql} ADD CONSTRAINT {name_sql} "
        f"CHECK ({expression}) NOT VALID;"
    )
    drop_sql = f"ALTER TABLE {table_sql} DROP CONSTRAINT IF EXISTS {name_sql};"
    if add:
        result.sql_up.append(add_sql)
        result.sql_down.insert(0, drop_sql)
    else:
        result.sql_up.append(drop_sql)
        result.sql_down.insert(0, add_sql)

def _create_table_op(table: Table, columns: list[Column]) -> dict[str, Any]:
    operation: dict[str, Any] = {
        "columns": [_column_dict(column) for column in columns],
    }
    constraints = [
        _constraint_dict(constraint)
        for constraint in table.constraints
        if constraint.type != "foreign_key"
    ]
    if constraints:
        operation["constraints"] = constraints
    operation["name"] = table.name
    return {"create_table": operation}


def _add_column_op(table: Table, column: Column, ctx: _Ctx) -> dict[str, Any]:
    operation: dict[str, Any] = {
        "table": table.name,
        "column": _column_dict(column),
    }
    if column.default is not None:
        # Also set `up` for defaults: pgroll needs it when a default is volatile
        # (now(), random(), nextval(), ...), and it is harmless otherwise.
        operation["up"] = column.default
    elif not (
        column.nullable
        or column.identity is not None
        or _is_serial(column.sql_type)
    ):
        operation["up"] = _up_value(column, ctx, for_alter=False)
        if column.unique:
            ctx.warnings.append(
                f"{table.name}.{column.name}: adding a UNIQUE NOT NULL column backfills "
                f"{operation['up']!r} into every row; ensure that value is unique"
            )
    return {"add_column": operation}


def _create_index_op(table: Table, index: Index) -> dict[str, Any]:
    operation: dict[str, Any] = {
        "table": table.name,
        "name": index.name,
        "columns": [{"column": column} for column in index.columns],
    }
    if index.unique:
        operation["unique"] = True
    if index.method:
        operation["method"] = index.method
    if index.predicate:
        operation["predicate"] = index.predicate
    return {"create_index": operation}


def _create_constraint_op(
    table: str, constraint: Constraint, expressions: dict[str, str]
) -> dict[str, Any]:
    operation: dict[str, Any] = {
        "table": table,
        "name": constraint.name,
        "type": constraint.type,
    }
    if constraint.columns:
        operation["columns"] = list(constraint.columns)
    if constraint.check:
        operation["check"] = constraint.check
    up = {
        column: sql_ident(expressions.get(column, column))
        for column in constraint.columns
    }
    down = dict(up)
    operation["up"] = up
    operation["down"] = down
    return {"create_constraint": operation}


def _deferred_fk_op(
    table: Table, column: Column, reference: Reference
) -> dict[str, Any]:
    name = reference.name
    operation: dict[str, Any] = {
        "table": table.name,
        "name": name,
        "type": "foreign_key",
        "columns": [column.name],
        "references": {
            "table": reference.table,
            "columns": [reference.column],
        },
        "up": {column.name: sql_ident(column.name)},
        "down": {column.name: sql_ident(column.name)},
    }
    if reference.on_delete:
        operation["references"]["on_delete"] = reference.on_delete
    if reference.on_update:
        operation["references"]["on_update"] = reference.on_update
    return {"create_constraint": operation}


def _column_dict(column: Column) -> dict[str, Any]:
    data: dict[str, Any] = {"name": column.name}
    if column.nullable:
        data["nullable"] = True
    data["type"] = column.sql_type
    if column.unique:
        data["unique"] = True
    if column.default is not None:
        data["default"] = column.default
    if column.references:
        data["references"] = _reference_dict(column.references)
    if column.identity:
        identity: dict[str, Any] = {
            "user_specified_values": column.identity.user_specified_values
        }
        if column.identity.sequence_options:
            identity["sequence_options"] = column.identity.sequence_options
        data["generated"] = {"identity": identity}
    if column.comment:
        data["comment"] = column.comment
    return data


def _reference_dict(reference: Reference) -> dict[str, Any]:
    data: dict[str, Any] = {
        "name": reference.name,
        "table": reference.table,
        "column": reference.column,
    }
    if reference.on_delete:
        data["on_delete"] = reference.on_delete
    if reference.on_update:
        data["on_update"] = reference.on_update
    return data


def _constraint_dict(constraint: Constraint) -> dict[str, Any]:
    data: dict[str, Any] = {"columns": list(constraint.columns)}
    data["name"] = constraint.name
    data["type"] = constraint.type
    if constraint.check:
        data["check"] = constraint.check
    return data


# ---------------------------------------------------------------------------
# Naming and ordering
# ---------------------------------------------------------------------------

def _order_new_tables(
    new_tables: list[str], tables: dict[str, Table], existing: set[str]
) -> list[str]:
    remaining = set(new_tables)
    order: list[str] = []
    while remaining:
        progressed = False
        for name in new_tables:
            if name not in remaining:
                continue
            table = tables[name]
            dependencies = {
                reference.table
                for column in table.columns
                if (reference := column.references) is not None
            }
            dependencies = {
                dep for dep in dependencies if dep in remaining and dep != name
            }
            if dependencies:
                continue
            order.append(name)
            remaining.remove(name)
            progressed = True
        if not progressed:
            # Cycle: append the remaining tables in source order.  FKs between
            # them will be created after all tables exist (see diff_schemas).
            for name in new_tables:
                if name in remaining:
                    order.append(name)
            break
    return order


def _schema_migration_name(operations: list[dict[str, Any]], tables: dict[str, Table]) -> str:
    if not operations:
        return "update_schema"
    kinds = [next(iter(operation)) for operation in operations]
    create_tables = [
        operation["create_table"]["name"]
        for operation in operations
        if "create_table" in operation
    ]
    if create_tables:
        # Indexes and deferred foreign keys belong to the new tables.
        ancillary = {"create_index", "create_constraint"}
        if all(kind in ancillary or kind == "create_table" for kind in kinds):
            return (
                f"create_{create_tables[0]}"
                if len(create_tables) == 1
                else f"create_{len(create_tables)}_tables"
            )
    if all(kind == "add_column" for kind in kinds):
        if len(operations) == 1:
            operation = operations[0]["add_column"]
            return f"add_{operation['table']}_{operation['column']['name']}"
        return "add_columns"
    if all(kind == "alter_column" for kind in kinds):
        if len(operations) == 1:
            operation = operations[0]["alter_column"]
            return f"alter_{operation['table']}_{operation['column']}"
        return "alter_columns"
    if all(kind == "create_index" for kind in kinds):
        if len(operations) == 1:
            operation = operations[0]["create_index"]
            return f"create_{operation['name']}"
        return "create_indexes"
    if all(kind == "drop_index" for kind in kinds):
        return "drop_indexes"
    if len(operations) == 1:
        kind = kinds[0]
        if kind == "rename_table":
            value = operations[0]["rename_table"]
            return f"rename_{value['from']}_to_{value['to']}"
        if kind == "rename_column":
            value = operations[0]["rename_column"]
            return f"rename_{value['table']}_{value['from']}"
        if kind == "drop_column":
            value = operations[0]["drop_column"]
            return f"drop_{value['table']}_{value['column']}"
        if kind == "drop_table":
            value = operations[0]["drop_table"]
            return f"drop_{value['name']}"
        if kind == "create_constraint":
            value = operations[0]["create_constraint"]
            return f"add_{value['name']}"
    return "update_schema"


def _sequence_migration_name(statements: list[str]) -> str:
    if not statements:
        return "update_sequences"
    creates = [
        statement
        for statement in statements
        if statement.upper().startswith("CREATE SEQUENCE")
    ]
    drops = [
        statement
        for statement in statements
        if statement.upper().startswith("DROP SEQUENCE")
    ]
    alters = [
        statement
        for statement in statements
        if statement.upper().startswith("ALTER SEQUENCE")
    ]
    table_constraints = [
        statement
        for statement in statements
        if statement.upper().startswith("ALTER TABLE")
    ]
    if table_constraints and not (creates or drops or alters):
        if all("ADD CONSTRAINT" in statement.upper() for statement in table_constraints):
            return "add_constraints"
        if all("DROP CONSTRAINT" in statement.upper() for statement in table_constraints):
            return "drop_constraints"
        return "update_constraints"
    if table_constraints:
        return "update_sql"
    if creates and not drops and len(creates) == 1 and len(statements) == 1:
        match = _SQL_CREATE_RE.match(creates[0])
        if match:
            return f"create_{match.group(1)}"
    if creates and not drops and len(creates) == len(statements):
        return "create_sequences"
    if drops and not creates and len(drops) == len(statements):
        return "drop_sequences"
    return "update_sequences"


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

_RE = __import__("re")
_SQL_CREATE_RE = _RE.compile(
    r"CREATE\s+SEQUENCE\s+IF\s+NOT\s+EXISTS\s+[\\\"]?([A-Za-z0-9_$]+)"
)
_TYPE_PARAMS_RE = _RE.compile(r"\s*\(\s*([^)]*?)\s*\)")

_PG_TYPE_ALIASES = {
    "int": "integer",
    "int4": "integer",
    "int8": "bigint",
    "int2": "smallint",
    "bool": "boolean",
    "float4": "real",
    "float8": "double precision",
    "character varying": "varchar",
    "character": "char",
    "bpchar": "char",
    "decimal": "numeric",
    "timestamptz": "timestamp with time zone",
    "timetz": "time with time zone",
}


def _type_key(sql_type: str) -> str:
    text = " ".join(sql_type.lower().split())
    array_suffix = ""
    while text.endswith("[]"):
        array_suffix += "[]"
        text = text[:-2].rstrip()

    # Normalise `timestamp(6) without time zone` -> `timestamp(6)` and
    # `timestamptz(6)` -> `timestamp(6) with time zone`.
    tz_match = _RE.fullmatch(
        r"(timestamp|time|timestamptz|timetz)(?:\s*\(\s*(\d+)\s*\))?"
        r"(?:\s+(with|without)\s+time\s+zone)?",
        text,
    )
    if tz_match:
        base, precision, tz_kind = tz_match.groups()
        prec = f"({precision})" if precision else ""
        if base == "timestamptz":
            return f"timestamp{prec} with time zone{array_suffix}"
        if base == "timetz":
            return f"time{prec} with time zone{array_suffix}"
        if tz_kind == "with":
            return f"{base}{prec} with time zone{array_suffix}"
        return f"{base}{prec}{array_suffix}"

    # Normalise whitespace inside parameter lists: `numeric(38, 2)` -> `numeric(38,2)`.
    params = ""
    param_match = _TYPE_PARAMS_RE.search(text)
    if param_match and param_match.end() == len(text):
        inner = ",".join(part.strip() for part in param_match.group(1).split(","))
        params = f"({inner})"
        text = text[: param_match.start()].strip()

    text = _PG_TYPE_ALIASES.get(text, text)
    return f"{text}{params}{array_suffix}"


def _normalize_fk_action(action: str | None) -> str:
    if not action:
        return ""
    norm = " ".join(action.replace("_", " ").upper().split())
    return "" if norm == "NO ACTION" else norm


def _reference_key(reference: Reference | None) -> tuple[str, str, str, str] | None:
    if reference is None:
        return None
    return (
        reference.table,
        reference.column,
        _normalize_fk_action(reference.on_delete),
        _normalize_fk_action(reference.on_update),
    )


def _is_serial(sql_type: str) -> bool:
    lowered = sql_type.lower()
    return lowered in {"smallserial", "serial", "bigserial"}


def _lookup_configured(mapping: dict[str, str], sql_type: str) -> str | None:
    target = _type_key(sql_type)
    for key, value in mapping.items():
        if _type_key(key) == target:
            return value
    # Fall back to a prefix match for parameterised/alias forms.
    for key, value in mapping.items():
        key_lower = _type_key(key)
        if target == key_lower or target.startswith(key_lower + "(") or target.startswith(
            key_lower + " "
        ):
            return value
    return None


def _up_value(column: Column, ctx: _Ctx, *, for_alter: bool) -> str:
    configured = _lookup_configured(ctx.config.migrations.add_column_up, column.sql_type)
    value = configured if configured is not None else default_up_value(column.sql_type)
    if value == "NULL" and not column.nullable:
        raise GenerationError(
            f"{column.name}: cannot guess an 'up' value for NOT NULL type "
            f"{column.sql_type!r}. Add a default or configure "
            f"[migrations.add_column_up] with \"{_type_key(column.sql_type)}\" = \"...\"."
        )
    return value


def _down_value(column: Column, ctx: _Ctx) -> str:
    configured = _lookup_configured(ctx.config.migrations.drop_column_down, column.sql_type)
    if configured is not None:
        return configured
    if column.nullable:
        return "NULL"
    value = default_up_value(column.sql_type)
    if value == "NULL":
        raise GenerationError(
            f"{column.name}: cannot guess a 'down' value for NOT NULL type "
            f"{column.sql_type!r}. Configure [migrations.drop_column_down] with "
            f"\"{_type_key(column.sql_type)}\" = \"...\"."
        )
    return value


def sql_ident(name: str) -> str:
    import re

    if re.fullmatch(r"[a-z_][a-z0-9_$]*", name) and name not in _SQL_RESERVED:
        return name
    return '"' + name.replace('"', '""') + '"'


_SQL_RESERVED = {
    "all",
    "analyse",
    "analyze",
    "and",
    "any",
    "array",
    "as",
    "asc",
    "asymmetric",
    "authorization",
    "binary",
    "both",
    "case",
    "cast",
    "check",
    "collate",
    "collation",
    "column",
    "concurrently",
    "constraint",
    "create",
    "cross",
    "current_catalog",
    "current_date",
    "current_role",
    "current_schema",
    "current_time",
    "current_timestamp",
    "current_user",
    "default",
    "deferrable",
    "desc",
    "distinct",
    "do",
    "else",
    "end",
    "except",
    "false",
    "fetch",
    "for",
    "foreign",
    "freeze",
    "from",
    "full",
    "grant",
    "group",
    "having",
    "ilike",
    "in",
    "initially",
    "inner",
    "intersect",
    "into",
    "is",
    "isnull",
    "join",
    "lateral",
    "leading",
    "left",
    "like",
    "limit",
    "localtime",
    "localtimestamp",
    "natural",
    "not",
    "notnull",
    "null",
    "offset",
    "on",
    "only",
    "or",
    "order",
    "outer",
    "overlaps",
    "placing",
    "primary",
    "references",
    "returning",
    "right",
    "select",
    "session_user",
    "similar",
    "some",
    "symmetric",
    "table",
    "tablesample",
    "then",
    "to",
    "trailing",
    "true",
    "union",
    "unique",
    "user",
    "using",
    "variadic",
    "verbose",
    "when",
    "where",
    "window",
    "with",
}
