from __future__ import annotations

import copy
import tempfile
import unittest
from pathlib import Path

from pgrollgen.config import Config, load_config
from pgrollgen.diff import diff_schemas, sql_ident
from pgrollgen.errors import GenerationError
from pgrollgen.extract import extract_schema
from pgrollgen.model import Column, Constraint, Index, Reference, Schema, Sequence, Table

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


class RegressionDiffTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.config = Config(root=Path("."))

    def _schema(self, tables: dict[str, Table] | None = None, sequences=None) -> Schema:
        return Schema(tables=tables or {}, sequences=sequences or {})

    def _table(self, name: str, columns: list[Column], entity: str = "") -> Table:
        return Table(entity=entity, name=name, columns=columns)

    def test_unique_constraint_expressions_quote_reserved_columns(self):
        old = self._schema(
            {
                "group": self._table(
                    "group",
                    [Column(name="order", sql_type="bigint", primary_key=True)],
                )
            }
        )
        new = copy.deepcopy(old)
        new.tables["group"].constraints.append(
            Constraint(name="uk_group_order", type="unique", columns=["order"])
        )
        result = diff_schemas(old, new, self.config)
        operation = result.schema_operations[0]["create_constraint"]
        self.assertEqual(operation["up"], {"order": '"order"'})
        self.assertEqual(operation["down"], {"order": '"order"'})

    def test_deferred_foreign_key_expressions_quote_reserved_columns(self):
        old = self._schema({})
        table = Table(
            entity="A",
            name="a",
            columns=[
                Column(name="id", sql_type="bigint", primary_key=True),
                Column(
                    name="order",
                    sql_type="bigint",
                    references=Reference(table="a", column="id", name="fk_a_order"),
                ),
            ],
            constraints=[Constraint(name="pk_a", type="primary_key", columns=["id"])],
        )
        new = self._schema({"a": table})
        result = diff_schemas(old, new, self.config)
        deferred = [
            op["create_constraint"]
            for op in result.schema_operations
            if "create_constraint" in op
        ][0]
        self.assertEqual(deferred["up"], {"order": '"order"'})

    def test_check_expression_edit_drops_before_adding(self):
        old = self._schema(
            {
                "t": self._table(
                    "t",
                    [Column(name="id", sql_type="bigint", primary_key=True)],
                )
            }
        )
        old.tables["t"].constraints = [
            Constraint(name="ck_t", type="check", columns=[], check="id > 0")
        ]
        new = copy.deepcopy(old)
        new.tables["t"].constraints[0].check = "id > 10"
        result = diff_schemas(old, new, self.config)
        self.assertTrue(result.sql_up[0].startswith("ALTER TABLE t DROP CONSTRAINT"))
        self.assertIn("CHECK (id > 10)", result.sql_up[1])
        self.assertTrue(result.sql_down[0].startswith("ALTER TABLE t DROP CONSTRAINT"))
        self.assertIn("CHECK (id > 0)", result.sql_down[1])

    def test_alter_expressions_quote_reserved_and_mixed_case_columns(self):
        old = self._schema(
            {
                "user": self._table(
                    "user",
                    [Column(name="limit", sql_type="integer", nullable=True)],
                )
            }
        )
        new = copy.deepcopy(old)
        column = new.tables["user"].column("limit")
        column.sql_type = "bigint"
        column.nullable = False
        column.default = "'0'"
        result = diff_schemas(old, new, self.config)
        operation = result.schema_operations[0]["alter_column"]
        self.assertEqual(operation["up"], 'COALESCE(CAST("limit" AS bigint), \'0\')')

    def test_changing_an_existing_foreign_key_is_actionable(self):
        old = self._schema(
            {
                "parents": self._table(
                    "parents", [Column(name="id", sql_type="bigint", primary_key=True)]
                ),
                "children": self._table(
                    "children",
                    [
                        Column(name="id", sql_type="bigint", primary_key=True),
                        Column(
                            name="parent_id",
                            sql_type="bigint",
                            nullable=True,
                            references=Reference(
                                name="fk_children_parent",
                                table="parents",
                                column="id",
                                on_delete="CASCADE",
                            ),
                        ),
                    ],
                ),
            }
        )
        new = copy.deepcopy(old)
        new.tables["children"].column("parent_id").references.on_delete = "RESTRICT"
        with self.assertRaises(GenerationError) as context:
            diff_schemas(old, new, self.config)
        self.assertIn("drop_constraint", str(context.exception))

    def test_nullable_relaxation_uses_coalesce_down_and_tightening_prefers_default(self):
        old = self._schema(
            {
                "t": self._table(
                    "t", [Column(name="v", sql_type="varchar(10)", nullable=False)]
                )
            }
        )
        relaxed = copy.deepcopy(old)
        relaxed.tables["t"].column("v").nullable = True
        result = diff_schemas(old, relaxed, self.config)
        self.assertEqual(
            result.schema_operations[0]["alter_column"]["down"],
            "COALESCE(v, '')",
        )

        tightened = copy.deepcopy(old)
        tightened.tables["t"].column("v").nullable = False
        tightened.tables["t"].column("v").default = "'new'"
        # Start from a nullable column to exercise tightening.
        nullable = copy.deepcopy(old)
        nullable.tables["t"].column("v").nullable = True
        result = diff_schemas(nullable, tightened, self.config)
        self.assertEqual(
            result.schema_operations[0]["alter_column"]["up"],
            "COALESCE(v, 'new')",
        )

    def test_dropping_not_null_unmapped_column_requires_down_value(self):
        old = self._schema(
            {
                "t": self._table(
                    "t",
                    [
                        Column(name="id", sql_type="bigint", primary_key=True),
                        Column(name="blob", sql_type="oid", nullable=False),
                    ],
                )
            }
        )
        new = self._schema(
            {"t": self._table("t", [Column(name="id", sql_type="bigint", primary_key=True)])}
        )
        config = copy.deepcopy(self.config)
        config.migrations.allow_drop_column = True
        with self.assertRaises(GenerationError) as context:
            diff_schemas(old, new, config)
        self.assertIn("drop_column_down", str(context.exception))

    def test_configured_down_value_normalizes_type_keys(self):
        old = self._schema(
            {
                "t": self._table(
                    "t",
                    [
                        Column(name="id", sql_type="bigint", primary_key=True),
                        Column(name="amount", sql_type="decimal(19,4)", nullable=False),
                    ],
                )
            }
        )
        new = self._schema(
            {"t": self._table("t", [Column(name="id", sql_type="bigint", primary_key=True)])}
        )
        config = copy.deepcopy(self.config)
        config.migrations.allow_drop_column = True
        config.migrations.drop_column_down = {"numeric": "0"}
        result = diff_schemas(old, new, config)
        self.assertEqual(result.schema_operations[0]["drop_column"]["down"], "0")

    def test_drop_table_order_is_reverse_fk_and_after_drop_column(self):
        old = self._schema(
            {
                "targets": self._table(
                    "targets", [Column(name="id", sql_type="bigint", primary_key=True)]
                ),
                "users": self._table(
                    "users",
                    [
                        Column(name="id", sql_type="bigint", primary_key=True),
                        Column(
                            name="target_id",
                            sql_type="bigint",
                            nullable=True,
                            references=Reference(
                                table="targets", column="id", name="fk_users_target"
                            ),
                        ),
                    ],
                ),
            }
        )
        new = self._schema(
            {"users": self._table("users", [Column(name="id", sql_type="bigint", primary_key=True)])}
        )
        config = copy.deepcopy(self.config)
        config.migrations.allow_drop_table = True
        config.migrations.allow_drop_column = True
        result = diff_schemas(old, new, config)
        kinds = [next(iter(op)) for op in result.schema_operations]
        self.assertEqual(kinds, ["drop_column", "drop_table"])

    def test_unrelated_drop_and_add_is_not_turned_into_a_rename(self):
        old = self._schema(
            {
                "t": self._table(
                    "t",
                    [
                        Column(name="id", sql_type="bigint", primary_key=True),
                        Column(name="legacy", sql_type="varchar(10)", nullable=True),
                    ],
                )
            }
        )
        new = self._schema(
            {
                "t": self._table(
                    "t",
                    [
                        Column(name="id", sql_type="bigint", primary_key=True),
                        Column(name="fresh", sql_type="integer", nullable=False),
                    ],
                )
            }
        )
        config = copy.deepcopy(self.config)
        config.migrations.allow_drop_column = False
        config.migrations.allow_renames = True
        with self.assertRaises(GenerationError) as context:
            diff_schemas(old, new, config)
        self.assertIn("allow_drop_column", str(context.exception))

    def test_rename_plus_change_in_one_migration_is_rejected(self):
        old = self._schema(
            {"old_t": self._table("old_t", [Column(name="id", sql_type="bigint")], entity="Thing")}
        )
        new = self._schema(
            {
                "new_t": self._table(
                    "new_t",
                    [
                        Column(name="id", sql_type="bigint"),
                        Column(name="extra", sql_type="text", nullable=True),
                    ],
                    entity="Thing",
                )
            }
        )
        with self.assertRaises(GenerationError) as context:
            diff_schemas(old, new, self.config)
        self.assertIn("same migration", str(context.exception))

    def test_sequence_rename_preserves_option_changes(self):
        old = self._schema(
            {"users": self._table("users", [Column(name="id", sql_type="bigint")], entity="User")},
            {
                "users_seq": Sequence(
                    name="users_seq", allocation_size=50, initial_value=1,
                    table="users", column="id", explicit=False,
                )
            },
        )
        new = self._schema(
            {"members": self._table("members", [Column(name="id", sql_type="bigint")], entity="User")},
            {
                "members_seq": Sequence(
                    name="members_seq", allocation_size=100, initial_value=5,
                    table="members", column="id", explicit=False,
                )
            },
        )
        result = diff_schemas(old, new, self.config)
        up = "\n".join(result.sql_up)
        self.assertIn('ALTER SEQUENCE users_seq RENAME TO members_seq;', up)
        self.assertIn('ALTER SEQUENCE members_seq INCREMENT BY 100;', up)
        self.assertIn('ALTER SEQUENCE members_seq RESTART WITH 5;', up)

    def test_index_change_with_dropped_column_and_method_predicate(self):
        old = self._schema(
            {
                "t": self._table(
                    "t",
                    [Column(name="id", sql_type="bigint"), Column(name="legacy", sql_type="text", nullable=True)],
                )
            }
        )
        old.tables["t"].indexes = [Index(name="idx_t", columns=["legacy"])]
        new = self._schema(
            {
                "t": self._table(
                    "t",
                    [
                        Column(name="id", sql_type="bigint"),
                        Column(name="other", sql_type="integer", nullable=False),
                    ],
                )
            }
        )
        new.tables["t"].indexes = [
            Index(name="idx_t", columns=["other"], method="hash", predicate="other <> ''")
        ]
        config = copy.deepcopy(self.config)
        config.migrations.allow_drop_column = True
        result = diff_schemas(old, new, config)
        kinds = [next(iter(op)) for op in result.schema_operations]
        self.assertIn("drop_index", kinds)
        self.assertIn("create_index", kinds)


class WritePlanTests(unittest.TestCase):
    def test_write_plan_prechecks_all_targets_before_writing(self):
        from pgrollgen.generate import GenerationPlan, PlannedFile, write_plan

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "migrations").mkdir()
            config = Config(root=root)
            (root / "migrations" / "V002__second.yaml").write_text("existing\n")
            plan = GenerationPlan(
                files=[
                    PlannedFile(1, "V001__first.yaml", "V001__first", "first\n", "schema"),
                    PlannedFile(2, "V002__second.yaml", "V002__second", "second\n", "schema"),
                ]
            )
            with self.assertRaises(GenerationError):
                write_plan(config, plan)
            self.assertFalse((root / "migrations" / "V001__first.yaml").exists())

    def test_new_table_default_sequence_is_created_first(self):
        from unittest.mock import patch
        from pgrollgen.extract import ExtractionResult
        from pgrollgen.generate import build_plan
        from pgrollgen.replay import ReplayResult

        schema = Schema(
            tables={
                "t": Table(
                    entity="T",
                    name="t",
                    columns=[
                        Column(
                            name="id",
                            sql_type="bigint",
                            primary_key=True,
                            default="nextval('t_seq')",
                        )
                    ],
                    constraints=[Constraint(name="pk_t", type="primary_key", columns=["id"])],
                )
            },
            sequences={
                "t_seq": Sequence(
                    name="t_seq", allocation_size=50, initial_value=1,
                    table="t", column="id", explicit=False,
                )
            },
        )
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "src/main/java").mkdir(parents=True)
            config = Config(root=root)
            with patch(
                "pgrollgen.generate.scan_migrations", return_value=([], [])
            ), patch(
                "pgrollgen.generate.replay_migrations",
                return_value=ReplayResult(Schema(), []),
            ), patch(
                "pgrollgen.generate.extract_schema",
                return_value=ExtractionResult(schema, []),
            ):
                plan = build_plan(config)
        kinds = [item.kind for item in plan.files]
        self.assertEqual(kinds, ["sql", "schema"])
        self.assertIn("CREATE SEQUENCE", plan.files[0].content)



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
