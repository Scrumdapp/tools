from __future__ import annotations

import copy
import unittest
from pathlib import Path

from pgrollgen.config import Config, load_config
from pgrollgen.diff import diff_schemas, sql_ident
from pgrollgen.errors import GenerationError
from pgrollgen.extract import extract_schema
from pgrollgen.model import Column, Constraint, Reference, Schema, Sequence, Table

from .helpers import FIXTURES


class InitialDiffTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.config = load_config(FIXTURES / "java-app" / "pgrollgen.toml")
        cls.schema = extract_schema(cls.config).schema

    def test_initial_plan(self):
        result = diff_schemas(Schema(), self.schema, self.config)
        kinds = [next(iter(operation)) for operation in result.schema_operations]
        self.assertEqual(kinds.count("create_table"), 2)
        self.assertEqual(kinds.count("create_index"), 2)
        self.assertEqual(result.schema_name, "create_2_tables")
        self.assertEqual(result.sequence_name, "create_users_id_seq")
        self.assertEqual(len(result.sql_up), 1)
        self.assertIn("CREATE SEQUENCE IF NOT EXISTS users_id_seq", result.sql_up[0])
        self.assertIn("INCREMENT BY 25", result.sql_up[0])

    def test_no_changes(self):
        result = diff_schemas(self.schema, self.schema, self.config)
        self.assertFalse(result.has_changes)
        self.assertEqual(result.schema_operations, [])


class IncrementalDiffTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.config = load_config(FIXTURES / "java-app" / "pgrollgen.toml")
        cls.schema = extract_schema(cls.config).schema

    def _copy(self) -> Schema:
        return copy.deepcopy(self.schema)

    def test_add_not_null_column_has_up_expression(self):
        schema = self._copy()
        schema.tables["users"].columns.append(
            Column(name="nickname", sql_type="varchar(50)", nullable=False, field="nickname")
        )
        result = diff_schemas(self.schema, schema, self.config)
        self.assertEqual(len(result.schema_operations), 1)
        operation = result.schema_operations[0]["add_column"]
        self.assertEqual(operation["column"]["name"], "nickname")
        self.assertEqual(operation["up"], "''")
        self.assertEqual(result.schema_name, "add_users_nickname")

    def test_type_change_uses_casts(self):
        schema = self._copy()
        schema.tables["users"].column("display_name").sql_type = "varchar(200)"
        result = diff_schemas(self.schema, schema, self.config)
        operation = result.schema_operations[0]["alter_column"]
        self.assertEqual(operation["type"], "varchar(200)")
        self.assertEqual(operation["up"], "CAST(display_name AS varchar(200))")
        self.assertEqual(operation["down"], "CAST(display_name AS varchar(100))")

    def test_nullable_change_backfills(self):
        schema = self._copy()
        schema.tables["users"].column("display_name").nullable = False
        result = diff_schemas(self.schema, schema, self.config)
        operation = result.schema_operations[0]["alter_column"]
        self.assertIs(operation["nullable"], False)
        self.assertEqual(operation["up"], "COALESCE(display_name, '')")
        self.assertEqual(operation["down"], "display_name")

    def test_type_and_nullable_change_combine(self):
        schema = self._copy()
        column = schema.tables["users"].column("display_name")
        column.sql_type = "text"
        column.nullable = False
        result = diff_schemas(self.schema, schema, self.config)
        operation = result.schema_operations[0]["alter_column"]
        self.assertEqual(
            operation["up"], "COALESCE(CAST(display_name AS text), '')"
        )
        self.assertEqual(
            operation["down"], "CAST(display_name AS varchar(100))"
        )

    def test_rename_column(self):
        schema = self._copy()
        table = schema.tables["users"]
        column = table.column("display_name")
        column.name = "name"
        table.fields["displayName"] = "name"
        for index in table.indexes:
            index.columns = ["name" if value == "display_name" else value for value in index.columns]
        result = diff_schemas(self.schema, schema, self.config)
        self.assertEqual(
            result.schema_operations[0],
            {"rename_column": {"table": "users", "from": "display_name", "to": "name"}},
        )
        self.assertEqual(len(result.schema_operations), 1)

    def test_renamed_property_is_detected(self):
        schema = self._copy()
        table = schema.tables["users"]
        column = table.column("display_name")
        column.name = "name"
        column.field = "name"
        del table.fields["displayName"]
        table.fields["name"] = "name"
        for index in table.indexes:
            index.columns = [
                "name" if value == "display_name" else value for value in index.columns
            ]
        result = diff_schemas(self.schema, schema, self.config)
        self.assertEqual(
            result.schema_operations,
            [{"rename_column": {"table": "users", "from": "display_name", "to": "name"}}],
        )
        self.assertEqual(result.schema_name, "rename_users_display_name")
        self.assertTrue(
            any("renamed to name" in warning for warning in result.warnings)
        )

    def test_rename_table_and_sequence(self):
        old = self._copy()
        old.sequences["users_id_seq"].explicit = False
        old.sequences["users_id_seq"].table = "users"
        old.sequences["users_id_seq"].column = "id"
        schema = self._copy()
        schema.sequences["users_id_seq"].explicit = False
        schema.sequences["users_id_seq"].table = "users"
        schema.sequences["users_id_seq"].column = "id"
        table = schema.tables.pop("users")
        table.name = "members"
        schema.tables["members"] = table
        for other in schema.tables.values():
            for column in other.columns:
                if column.references and column.references.table == "users":
                    column.references.table = "members"
        sequence = schema.sequences.pop("users_id_seq")
        sequence.name = "members_seq"
        sequence.table = "members"
        sequence.column = "id"
        schema.sequences["members_seq"] = sequence
        result = diff_schemas(old, schema, self.config)
        self.assertEqual(
            result.schema_operations[0],
            {"rename_table": {"from": "users", "to": "members"}},
        )
        self.assertIn(
            "ALTER SEQUENCE users_id_seq RENAME TO members_seq;", result.sql_up
        )

    def test_drop_column_is_refused_by_default(self):
        schema = self._copy()
        table = schema.tables["users"]
        table.columns = [column for column in table.columns if column.name != "display_name"]
        with self.assertRaises(GenerationError) as context:
            diff_schemas(self.schema, schema, self.config)
        self.assertIn("allow_drop_column", str(context.exception))

    def test_drop_column_when_allowed(self):
        config = copy.deepcopy(self.config)
        config.migrations.allow_drop_column = True
        schema = self._copy()
        table = schema.tables["users"]
        table.columns = [column for column in table.columns if column.name != "display_name"]
        result = diff_schemas(self.schema, schema, config)
        operation = result.schema_operations[0]["drop_column"]
        self.assertEqual(operation["column"], "display_name")
        self.assertEqual(operation["down"], "NULL")

    def test_unique_constraint_addition(self):
        schema = self._copy()
        schema.tables["users"].constraints.append(
            Constraint(name="uk_users_display_name", type="unique", columns=["display_name"])
        )
        result = diff_schemas(self.schema, schema, self.config)
        operation = result.schema_operations[0]["create_constraint"]
        self.assertEqual(operation["type"], "unique")
        self.assertEqual(operation["columns"], ["display_name"])
        self.assertEqual(operation["up"], {"display_name": "display_name"})

    def test_check_constraint_uses_raw_sql(self):
        schema = self._copy()
        schema.tables["users"].constraints.append(
            Constraint(
                name="ck_users_balance",
                type="check",
                columns=[],
                check="balance >= 0",
            )
        )
        result = diff_schemas(self.schema, schema, self.config)
        self.assertEqual(result.schema_operations, [])
        self.assertEqual(
            result.sql_up,
            ["ALTER TABLE users ADD CONSTRAINT ck_users_balance CHECK (balance >= 0) NOT VALID;"],
        )
        self.assertEqual(
            result.sql_down,
            ["ALTER TABLE users DROP CONSTRAINT IF EXISTS ck_users_balance;"],
        )
        self.assertEqual(result.sequence_name, "add_constraints")

    def test_refuses_removing_constraint(self):
        schema = self._copy()
        table = schema.tables["users"]
        table.constraints = [
            constraint
            for constraint in table.constraints
            if not (constraint.type == "unique" and constraint.name == "uk_users_email_tenant")
        ]
        with self.assertRaises(GenerationError):
            diff_schemas(self.schema, schema, self.config)


class CycleTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.config = Config(root=Path("."))

    def test_sql_identifiers(self):
        self.assertEqual(sql_ident("checkpoint_sessions"), "checkpoint_sessions")
        self.assertEqual(sql_ident("order"), '"order"')
        self.assertEqual(sql_ident("MyTable"), '"MyTable"')
        self.assertEqual(sql_ident('weird"name'), '"weird""name"')

    def _table(self, name: str, referenced: str | None) -> Table:
        table = Table(entity=name.title(), name=name)
        table.columns.append(Column(name="id", sql_type="bigint", primary_key=True))
        if referenced:
            table.columns.append(
                Column(
                    name=f"{referenced}_id",
                    sql_type="bigint",
                    nullable=True,
                    references=Reference(
                        table=referenced,
                        column="id",
                        name=f"fk_{name}_{referenced}_id",
                    ),
                )
            )
        table.constraints.append(
            Constraint(name=f"pk_{name}", type="primary_key", columns=["id"])
        )
        return table

    def test_mutual_foreign_keys_are_deferred(self):
        schema = Schema(
            tables={
                "a": self._table("a", "b"),
                "b": self._table("b", "a"),
            }
        )
        result = diff_schemas(Schema(), schema, self.config)
        kinds = [next(iter(operation)) for operation in result.schema_operations]
        self.assertEqual(kinds.count("create_table"), 2)
        self.assertEqual(kinds.count("create_constraint"), 1)
        self.assertEqual(kinds[-1], "create_constraint")
        constraint = result.schema_operations[-1]["create_constraint"]
        self.assertEqual(constraint["type"], "foreign_key")
        self.assertEqual(constraint["references"]["table"], "b")
        self.assertNotIn("name", constraint["references"])

    def test_self_reference_is_deferred(self):
        schema = Schema(tables={"a": self._table("a", "a")})
        result = diff_schemas(Schema(), schema, self.config)
        kinds = [next(iter(operation)) for operation in result.schema_operations]
        self.assertEqual(kinds, ["create_table", "create_constraint"])


if __name__ == "__main__":
    unittest.main()
