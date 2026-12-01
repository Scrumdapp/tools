"""In-memory representation of a JPA schema and its pgroll state.

The classes in this module are deliberately plain dataclasses.  They are
serialised into the ledger (``.pgroll-generator.json``) so the next run can
compute a delta without connecting to the database.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field as dc_field
from typing import Any, Iterable


@dataclass
class Reference:
    """A single-column foreign key."""

    table: str
    column: str
    name: str
    on_delete: str | None = None
    on_update: str | None = None
    field: str | None = None

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "table": self.table,
            "column": self.column,
            "name": self.name,
        }
        if self.on_delete:
            data["onDelete"] = self.on_delete
        if self.on_update:
            data["onUpdate"] = self.on_update
        if self.field:
            data["field"] = self.field
        return data

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Reference":
        return cls(
            table=data["table"],
            column=data["column"],
            name=data["name"],
            on_delete=data.get("onDelete"),
            on_update=data.get("onUpdate"),
            field=data.get("field"),
        )


@dataclass
class Identity:
    """``GENERATED ... AS IDENTITY`` information for a column."""

    user_specified_values: str = "BY DEFAULT"
    sequence_options: str | None = None

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "userSpecifiedValues": self.user_specified_values,
        }
        if self.sequence_options:
            data["sequenceOptions"] = self.sequence_options
        return data

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Identity":
        return cls(
            user_specified_values=data.get("userSpecifiedValues", "BY DEFAULT"),
            sequence_options=data.get("sequenceOptions"),
        )


@dataclass
class Column:
    """A database column derived from a JPA persistent property."""

    name: str
    sql_type: str
    nullable: bool = False
    primary_key: bool = False
    unique: bool = False
    default: str | None = None
    references: Reference | None = None
    identity: Identity | None = None
    #: Sequence used by Hibernate for generated values (not an identity column).
    sequence: str | None = None
    #: Stable Java/Kotlin property path (``checkpointSession``, ``audit.createdAt``).
    field: str | None = None
    comment: str | None = None

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "name": self.name,
            "type": self.sql_type,
            "nullable": self.nullable,
            "primaryKey": self.primary_key,
            "unique": self.unique,
        }
        if self.default is not None:
            data["default"] = self.default
        if self.references:
            data["references"] = self.references.to_dict()
        if self.identity:
            data["identity"] = self.identity.to_dict()
        if self.sequence:
            data["sequence"] = self.sequence
        if self.field:
            data["field"] = self.field
        if self.comment:
            data["comment"] = self.comment
        return data

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Column":
        return cls(
            name=data["name"],
            sql_type=data["type"],
            nullable=bool(data.get("nullable", False)),
            primary_key=bool(data.get("primaryKey", False)),
            unique=bool(data.get("unique", False)),
            default=data.get("default"),
            references=Reference.from_dict(data["references"])
            if data.get("references")
            else None,
            identity=Identity.from_dict(data["identity"]) if data.get("identity") else None,
            sequence=data.get("sequence"),
            field=data.get("field"),
            comment=data.get("comment"),
        )


@dataclass
class Constraint:
    """A table-level constraint."""

    name: str
    type: str
    columns: list[str] = dc_field(default_factory=list)
    check: str | None = None
    references: Reference | None = None

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "name": self.name,
            "type": self.type,
            "columns": list(self.columns),
        }
        if self.check:
            data["check"] = self.check
        if self.references:
            data["references"] = self.references.to_dict()
        return data

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Constraint":
        return cls(
            name=data["name"],
            type=data["type"],
            columns=list(data.get("columns", [])),
            check=data.get("check"),
            references=Reference.from_dict(data["references"])
            if data.get("references")
            else None,
        )


@dataclass
class Index:
    """A secondary index."""

    name: str
    columns: list[str]
    unique: bool = False
    method: str | None = None
    predicate: str | None = None

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "name": self.name,
            "columns": list(self.columns),
            "unique": self.unique,
        }
        if self.method:
            data["method"] = self.method
        if self.predicate:
            data["predicate"] = self.predicate
        return data

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Index":
        return cls(
            name=data["name"],
            columns=list(data["columns"]),
            unique=bool(data.get("unique", False)),
            method=data.get("method"),
            predicate=data.get("predicate"),
        )


@dataclass
class Table:
    """A database table derived from a JPA entity."""

    entity: str
    name: str
    columns: list[Column] = dc_field(default_factory=list)
    constraints: list[Constraint] = dc_field(default_factory=list)
    indexes: list[Index] = dc_field(default_factory=list)
    #: property path -> column name, used to detect column renames.
    fields: dict[str, str] = dc_field(default_factory=dict)
    source: str | None = None

    def column(self, name: str) -> Column | None:
        for column in self.columns:
            if column.name == name:
                return column
        return None

    def primary_key_columns(self) -> list[str]:
        for constraint in self.constraints:
            if constraint.type == "primary_key":
                return list(constraint.columns)
        return [c.name for c in self.columns if c.primary_key]

    def primary_key_name(self) -> str | None:
        for constraint in self.constraints:
            if constraint.type == "primary_key":
                return constraint.name
        return None

    def to_dict(self) -> dict[str, Any]:
        return {
            "entity": self.entity,
            "name": self.name,
            "source": self.source,
            "columns": [c.to_dict() for c in self.columns],
            "constraints": [c.to_dict() for c in self.constraints],
            "indexes": [i.to_dict() for i in self.indexes],
            "fields": dict(sorted(self.fields.items())),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Table":
        return cls(
            entity=data["entity"],
            name=data["name"],
            columns=[Column.from_dict(c) for c in data.get("columns", [])],
            constraints=[Constraint.from_dict(c) for c in data.get("constraints", [])],
            indexes=[Index.from_dict(i) for i in data.get("indexes", [])],
            fields=dict(data.get("fields", {})),
            source=data.get("source"),
        )


@dataclass
class Sequence:
    """A PostgreSQL sequence managed outside pgroll (Hibernate's sequence style)."""

    name: str
    allocation_size: int = 50
    initial_value: int = 1
    table: str | None = None
    column: str | None = None
    explicit: bool = False

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "name": self.name,
            "allocationSize": self.allocation_size,
            "initialValue": self.initial_value,
            "explicit": self.explicit,
        }
        if self.table:
            data["table"] = self.table
        if self.column:
            data["column"] = self.column
        return data

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Sequence":
        return cls(
            name=data["name"],
            allocation_size=int(data.get("allocationSize", 50)),
            initial_value=int(data.get("initialValue", 1)),
            table=data.get("table"),
            column=data.get("column"),
            explicit=bool(data.get("explicit", False)),
        )


@dataclass
class Schema:
    """The complete schema described by the JPA entities."""

    tables: dict[str, Table] = dc_field(default_factory=dict)
    sequences: dict[str, Sequence] = dc_field(default_factory=dict)

    def table_for_entity(self, entity: str) -> Table | None:
        for table in self.tables.values():
            if table.entity == entity:
                return table
        return None

    def to_dict(self) -> dict[str, Any]:
        return {
            "tables": {name: self.tables[name].to_dict() for name in sorted(self.tables)},
            "sequences": {
                name: self.sequences[name].to_dict() for name in sorted(self.sequences)
            },
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Schema":
        return cls(
            tables={
                name: Table.from_dict(table)
                for name, table in data.get("tables", {}).items()
            },
            sequences={
                name: Sequence.from_dict(sequence)
                for name, sequence in data.get("sequences", {}).items()
            },
        )

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), indent=2, sort_keys=False) + "\n"


def find_renamed_table(old: Schema, new_table: Table) -> Table | None:
    """Find the table with the same entity name but a different physical name."""

    for table in old.tables.values():
        if table.entity == new_table.entity and table.name != new_table.name:
            return table
    return None


def iter_columns(tables: Iterable[Table]) -> Iterable[Column]:
    for table in tables:
        yield from table.columns
