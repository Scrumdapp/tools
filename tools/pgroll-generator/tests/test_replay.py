from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from pgrollgen.config import Config
from pgrollgen.diff import diff_schemas
from pgrollgen.errors import MigrationError
from pgrollgen.migrations import MigrationFile, scan_migrations
from pgrollgen.model import Column, Constraint, Reference, Schema, Sequence, Table
from pgrollgen.replay import replay_migrations


class ReplayMigrationsTests(unittest.TestCase):
    def _replay_docs(self, docs: list[tuple[str, str]]) -> tuple[Schema, list[str]]:
        with tempfile.TemporaryDirectory() as tmp:
            config = Config(root=Path(tmp))
            mig_dir = config.migrations_dir
            mig_dir.mkdir(parents=True, exist_ok=True)
            for name, content in docs:
                (mig_dir / name).write_text(content, encoding="utf-8")
            files, _ = scan_migrations(config)
            result = replay_migrations(files, config)
            return result.schema, result.warnings

    def test_create_table_inline_pk_check_references_identity(self):
        schema, warnings = self._replay_docs(
            [
                (
                    "V001__init.yaml",
                    """
operations:
  - create_table:
      name: parents
      columns:
        - name: id
          type: bigint
          pk: true
          generated:
            identity:
              user_specified_values: BY DEFAULT
        - name: status
          type: varchar(20)
          nullable: false
          unique: true
          default: "'ACTIVE'"
          comment: Current status
          check:
            name: chk_parents_status
            constraint: status IN ('ACTIVE', 'CLOSED')
  - create_table:
      name: children
      columns:
        - name: id
          type: bigint
        - name: parent_id
          type: bigint
          nullable: false
          references:
            name: fk_children_parent
            table: parents
            column: id
            on_delete: CASCADE
            on_update: RESTRICT
      constraints:
        - name: pk_children
          type: primary_key
          columns: [id]
""",
                )
            ]
        )
        self.assertEqual(warnings, [])
        parents = schema.tables["parents"]
        self.assertEqual(parents.primary_key_columns(), ["id"])
        id_col = parents.column("id")
        assert id_col is not None
        self.assertTrue(id_col.primary_key)
        self.assertIsNotNone(id_col.identity)
        assert id_col.identity is not None
        self.assertEqual(id_col.identity.user_specified_values, "BY DEFAULT")

        status_col = parents.column("status")
        assert status_col is not None
        self.assertFalse(status_col.nullable)
        self.assertTrue(status_col.unique)
        self.assertEqual(status_col.default, "'ACTIVE'")
        self.assertEqual(status_col.comment, "Current status")
        self.assertTrue(
            any(
                c.name == "chk_parents_status"
                and c.type == "check"
                and "ACTIVE" in c.check
                for c in parents.constraints
            )
        )

        children = schema.tables["children"]
        parent_id = children.column("parent_id")
        assert parent_id is not None and parent_id.references is not None
        self.assertEqual(parent_id.references.name, "fk_children_parent")
        self.assertEqual(parent_id.references.table, "parents")
        self.assertEqual(parent_id.references.column, "id")
        self.assertEqual(parent_id.references.on_delete, "CASCADE")
        self.assertEqual(parent_id.references.on_update, "RESTRICT")

    def test_add_alter_rename_drop_columns_and_tables(self):
        schema, warnings = self._replay_docs(
            [
                (
                    "V001__init.yaml",
                    """
operations:
  - create_table:
      name: accounts
      columns:
        - name: id
          type: bigint
        - name: title
          type: varchar(50)
          nullable: true
        - name: legacy
          type: text
          nullable: true
      constraints:
        - name: pk_accounts
          type: primary_key
          columns: [id]
  - create_table:
      name: obsolete
      columns:
        - name: id
          type: bigint
          pk: true
""",
                ),
                (
                    "V002__evolve.yaml",
                    """
operations:
  - add_column:
      table: accounts
      column:
        name: email
        type: varchar(120)
        nullable: true
  - alter_column:
      table: accounts
      column: title
      name: label
      type: varchar(100)
      nullable: false
      default: "'untitled'"
      comment: Display label
      unique:
        name: uq_accounts_label
  - alter_column:
      table: accounts
      column: label
      default: null
  - drop_constraint:
      table: accounts
      name: uq_accounts_label
  - rename_column:
      table: accounts
      from: email
      to: contact_email
  - drop_column:
      table: accounts
      column: legacy
  - rename_table:
      from: accounts
      to: user_accounts
  - drop_table:
      name: obsolete
""",
                ),
            ]
        )
        self.assertEqual(warnings, [])
        self.assertNotIn("accounts", schema.tables)
        self.assertNotIn("obsolete", schema.tables)
        table = schema.tables["user_accounts"]
        self.assertEqual([c.name for c in table.columns], ["id", "label", "contact_email"])
        label = table.column("label")
        assert label is not None
        self.assertEqual(label.sql_type, "varchar(100)")
        self.assertFalse(label.nullable)
        self.assertIsNone(label.default)
        self.assertFalse(label.unique)
        self.assertEqual(label.comment, "Display label")

    def test_indexes_and_constraints_formats(self):
        schema, warnings = self._replay_docs(
            [
                (
                    "V001__init.yaml",
                    """
operations:
  - create_table:
      name: parents
      columns:
        - name: id
          type: bigint
          pk: true
  - create_table:
      name: items
      columns:
        - name: id
          type: bigint
          pk: true
        - name: code
          type: varchar(32)
        - name: sku
          type: varchar(32)
        - name: parent_id
          type: bigint
          nullable: true
  - create_index:
      name: idx_items_code
      table: items
      columns: [code]
      unique: true
  - create_index:
      name: idx_items_sku
      table: items
      columns:
        sku:
          sort: DESC
          nulls: LAST
  - create_index:
      name: idx_items_pair
      table: items
      columns:
        - column: code
        - column: sku
  - create_constraint:
      name: fk_items_parent
      table: items
      type: foreign_key
      columns: [parent_id]
      references:
        table: parents
        columns: [id]
        on_delete: SET NULL
  - create_constraint:
      name: uq_items_code_sku
      table: items
      type: unique
      columns: [code, sku]
""",
                ),
                (
                    "V002__cleanup.yaml",
                    """
operations:
  - drop_index:
      name: idx_items_pair
  - drop_multi_column_constraint:
      table: items
      name: uq_items_code_sku
""",
                ),
            ]
        )
        self.assertEqual(warnings, [])
        items = schema.tables["items"]
        self.assertEqual([i.name for i in items.indexes], ["idx_items_code", "idx_items_sku"])
        self.assertTrue(items.indexes[0].unique)
        self.assertEqual(items.indexes[1].columns, ["sku"])
        parent_id = items.column("parent_id")
        assert parent_id is not None and parent_id.references is not None
        self.assertEqual(parent_id.references.table, "parents")
        self.assertEqual(parent_id.references.on_delete, "SET NULL")
        self.assertFalse(any(c.name == "uq_items_code_sku" for c in items.constraints))

    def test_sql_operations_sequences_constraints_comments_and_quoting(self):
        schema, warnings = self._replay_docs(
            [
                (
                    "V001__sql.yaml",
                    """
operations:
  - sql:
      up: |
        -- line comment with ; semicolon
        /* outer /* nested ; comment */ still comment */
        CREATE SEQUENCE IF NOT EXISTS orders_seq START WITH 10 INCREMENT BY 50;
        CREATE SEQUENCE tmp_seq START WITH 1 INCREMENT BY 1;
        ALTER SEQUENCE orders_seq INCREMENT BY 100;
        ALTER SEQUENCE tmp_seq RENAME TO archived_seq;
        CREATE TABLE orders (
            id bigint NOT NULL,
            note text DEFAULT 'a;b''c',
            amount integer NOT NULL,
            CONSTRAINT pk_orders PRIMARY KEY (id)
        );
        ALTER TABLE orders ADD CONSTRAINT chk_orders_amount CHECK (amount >= 0) NOT VALID;
        ALTER TABLE orders VALIDATE CONSTRAINT chk_orders_amount;
        CREATE UNIQUE INDEX idx_orders_note ON orders (note);
        COMMENT ON COLUMN orders.note IS $$User; note$$;
""",
                ),
                (
                    "V002__sql_cleanup.yaml",
                    """
operations:
  - sql:
      up: |
        DROP SEQUENCE IF EXISTS archived_seq;
        ALTER TABLE orders RENAME COLUMN note TO memo;
        ALTER TABLE orders ADD COLUMN extra varchar(20) NULL;
        DROP INDEX idx_orders_note;
""",
                ),
            ]
        )
        self.assertEqual(warnings, [])
        self.assertIn("orders_seq", schema.sequences)
        self.assertNotIn("tmp_seq", schema.sequences)
        self.assertNotIn("archived_seq", schema.sequences)
        seq = schema.sequences["orders_seq"]
        self.assertEqual(seq.initial_value, 10)
        self.assertEqual(seq.allocation_size, 100)
        self.assertEqual(seq.table, "orders")

        orders = schema.tables["orders"]
        self.assertEqual([c.name for c in orders.columns], ["id", "memo", "amount", "extra"])
        memo = orders.column("memo")
        assert memo is not None
        self.assertEqual(memo.default, "'a;b''c'")
        self.assertEqual(memo.comment, "User; note")
        self.assertTrue(
            any(c.name == "chk_orders_amount" and c.type == "check" for c in orders.constraints)
        )
        self.assertEqual(orders.indexes, [])

    def test_json_migration_and_unsupported_op_warning(self):
        doc = json.dumps(
            {
                "operations": [
                    {
                        "create_table": {
                            "name": "events",
                            "columns": [{"name": "id", "type": "bigint", "pk": True}],
                        }
                    },
                    {"future_pgroll_op": {"foo": "bar"}},
                    {"set_replica_identity": {"table": "events", "identity": {"type": "full"}}},
                ]
            }
        )
        schema, warnings = self._replay_docs([("V001__init.json", doc)])
        self.assertIn("events", schema.tables)
        self.assertEqual(len(warnings), 1)
        self.assertIn("future_pgroll_op", warnings[0])

    def test_malformed_migrations_raise_migration_error(self):
        config = Config(root=Path("."))
        cases = [
            ("V001__bad.json", "{not json"),
            ("V001__bad.yaml", "- just a list\n"),
            ("V001__bad.yaml", "operations: not-a-list\n"),
            ("V001__bad.yaml", "operations:\n  - create_table: {}\n"),
        ]
        for filename, content in cases:
            with tempfile.TemporaryDirectory() as tmp:
                path = Path(tmp) / filename
                path.write_text(content, encoding="utf-8")
                mfile = MigrationFile(
                    version=1,
                    path=path,
                    name=path.stem,
                )
                with self.assertRaises(MigrationError):
                    replay_migrations([mfile], config)

    def test_diff_treats_postgres_type_aliases_and_default_fk_actions_as_equal(self):
        old_schema, _ = self._replay_docs(
            [
                (
                    "V001__handwritten.yaml",
                    """
operations:
  - create_table:
      name: parents
      columns:
        - name: id
          type: int8
          pk: true
  - create_table:
      name: records
      columns:
        - name: id
          type: int8
          pk: true
        - name: count
          type: int4
        - name: small
          type: int2
        - name: active
          type: bool
        - name: ratio
          type: float8
        - name: name
          type: character varying(60)
          nullable: true
        - name: amount
          type: decimal(19, 4)
        - name: created_at
          type: timestamptz
        - name: tags
          type: text []
          nullable: true
        - name: parent_id
          type: bigint
          nullable: true
          references:
            name: fk_records_parent
            table: parents
            column: id
            on_delete: NO ACTION
""",
                )
            ]
        )

        new_schema = Schema(
            tables={
                "parents": Table(
                    entity="Parent",
                    name="parents",
                    columns=[Column(name="id", sql_type="bigint", nullable=False, primary_key=True)],
                    constraints=[Constraint(name="pk_parents", type="primary_key", columns=["id"])],
                ),
                "records": Table(
                    entity="Record",
                    name="records",
                    columns=[
                        Column(name="id", sql_type="bigint", nullable=False, primary_key=True),
                        Column(name="count", sql_type="integer", nullable=False),
                        Column(name="small", sql_type="smallint", nullable=False),
                        Column(name="active", sql_type="boolean", nullable=False),
                        Column(name="ratio", sql_type="double precision", nullable=False),
                        Column(name="name", sql_type="varchar(60)", nullable=True),
                        Column(name="amount", sql_type="numeric(19,4)", nullable=False),
                        Column(name="created_at", sql_type="timestamp with time zone", nullable=False),
                        Column(name="tags", sql_type="text[]", nullable=True),
                        Column(
                            name="parent_id",
                            sql_type="bigint",
                            nullable=True,
                            references=Reference(
                                name="fk_records_parent",
                                table="parents",
                                column="id",
                            ),
                        ),
                    ],
                    constraints=[Constraint(name="pk_records", type="primary_key", columns=["id"])],
                ),
            }
        )
        plan = diff_schemas(old_schema, new_schema, Config(root=Path(".")))
        self.assertFalse(plan.has_changes, f"unexpected changes: {plan.schema_operations} {plan.sql_up}")

    def test_quoted_identifiers_round_trip_and_seq_ownership(self):
        schema, warnings = self._replay_docs(
            [
                (
                    "V001__init.yaml",
                    """
operations:
  - create_table:
      name: user
      columns:
        - name: id
          type: bigint
          pk: true
        - name: limit
          type: integer
    """,
                ),
                (
                    "V002__sql.yaml",
                    """
operations:
  - sql:
      up: |
        ALTER TABLE "user" ADD CONSTRAINT "ck_user_limit" CHECK ("limit" >= 0) NOT VALID;
        CREATE SEQUENCE IF NOT EXISTS "OrderSeq" START WITH 5 INCREMENT BY 7;
        ALTER SEQUENCE "OrderSeq" OWNED BY none_items.id;
        CREATE INDEX "idx weird" ON "user" ("limit") INCLUDE (id) WITH (fillfactor=70) TABLESPACE pg_default WHERE "limit" > 0;
    """,
                ),
            ]
        )
        self.assertEqual(warnings, [])
        user = schema.tables["user"]
        self.assertTrue(
            any(c.name == "ck_user_limit" and c.type == "check" for c in user.constraints)
        )
        sequence = schema.sequences["OrderSeq"]
        self.assertEqual(sequence.initial_value, 5)
        self.assertEqual(sequence.allocation_size, 7)
        self.assertEqual(sequence.table, "none_items")
        self.assertEqual(sequence.column, "id")
        index = user.indexes[0]
        self.assertEqual(index.name, "idx weird")
        self.assertEqual(index.columns, ["limit"])
        self.assertEqual(index.predicate, '"limit" > 0')

    def test_unnamed_constraints_and_add_column_if_not_exists(self):
        schema, warnings = self._replay_docs(
            [
                (
                    "V001__init.yaml",
                    """
operations:
  - create_table:
      name: parents
      columns:
        - name: id
          type: bigint
          pk: true
  - create_table:
      name: items
      columns:
        - name: id
          type: bigint
        - name: code
          type: varchar(20)
    """,
                ),
                (
                    "V002__sql.yaml",
                    """
operations:
  - sql:
      up: |
        ALTER TABLE items ADD COLUMN IF NOT EXISTS code varchar(20) NULL;
        ALTER TABLE items ADD COLUMN IF NOT EXISTS code varchar(20) NULL;
        ALTER TABLE items ADD PRIMARY KEY (id);
        ALTER TABLE items ADD UNIQUE (code);
        ALTER TABLE items ADD CHECK (code <> 'x');
        ALTER TABLE items ADD FOREIGN KEY (code) REFERENCES parents(id);
        ALTER TABLE items ADD EXCLUDE USING gist (code WITH =);
    """,
                ),
            ]
        )
        self.assertEqual(warnings, [])
        items = schema.tables["items"]
        self.assertEqual([c.name for c in items.columns], ["id", "code"])
        self.assertTrue(items.column("id").primary_key)
        self.assertIsNotNone(items.column("code").references)
        self.assertFalse(any(c.type == "primary_key" and c.name == "" for c in items.constraints))
        self.assertTrue(any(c.type == "unique" and c.columns == ["code"] for c in items.constraints))
        self.assertTrue(any(c.type == "check" and "x" in (c.check or "") for c in items.constraints))

    def test_drop_primary_key_clears_column_flag_and_rename_updates_references(self):
        schema, _ = self._replay_docs(
            [
                (
                    "V001__init.yaml",
                    """
operations:
  - create_table:
      name: parents
      columns:
        - name: id
          type: bigint
          pk: true
  - create_table:
      name: children
      columns:
        - name: id
          type: bigint
        - name: parent_id
          type: bigint
          references:
            name: fk_children_parent
            table: parents
            column: id
    """,
                ),
                (
                    "V002__rename.yaml",
                    """
operations:
  - rename_column:
      table: parents
      from: id
      to: parent_key
  - create_constraint:
      table: children
      name: fk_children_parent_key
      type: foreign_key
      columns: [parent_id]
      references:
        table: parents
        columns: [parent_key]
    """,
                ),
            ]
        )
        self.assertEqual(schema.tables["children"].column("parent_id").references.column, "parent_key")
        # Dropping a table-level PK constraint must clear the column flag too.
        schema2, _ = self._replay_docs(
            [
                (
                    "V001__init.yaml",
                    """
operations:
  - create_table:
      name: t
      columns:
        - name: id
          type: bigint
          pk: true
      constraints:
        - name: pk_t
          type: primary_key
          columns: [id]
  - sql:
      up: ALTER TABLE t DROP CONSTRAINT pk_t;
""",
                )
            ]
        )
        self.assertFalse(schema2.tables["t"].column("id").primary_key)

    def test_sql_column_def_preserves_clauses_and_resolves_pk(self):
        schema, warnings = self._replay_docs(
            [
                (
                    "V001__init.yaml",
                    """
operations:
  - sql:
      up: |
        CREATE TABLE parents (id bigint PRIMARY KEY);
        CREATE TABLE t (
          id bigint,
          parent_id bigint REFERENCES parents NOT NULL,
          label varchar(10) NOT NULL UNIQUE,
          note text DEFAULT 'PRIMARY KEY REFERENCES x',
          amount integer CHECK (amount > 0)
        );
    """,
                )
            ]
        )
        self.assertEqual(warnings, [])
        table = schema.tables["t"]
        parent = table.column("parent_id")
        assert parent and parent.references
        self.assertEqual(parent.references.column, "id")
        self.assertFalse(parent.nullable)
        label = table.column("label")
        assert label
        self.assertFalse(label.nullable)
        self.assertTrue(label.unique)
        self.assertEqual(table.column("note").default, "'PRIMARY KEY REFERENCES x'")
        self.assertEqual(table.column("amount").sql_type, "integer")

    def test_finalize_only_links_implicit_sequences_in_per_entity_mode(self):
        with tempfile.TemporaryDirectory() as tmp:
            config = Config(root=Path(tmp))
            config.sequences.mode = "none"
            mig_dir = config.migrations_dir
            mig_dir.mkdir(parents=True)
            (mig_dir / "V001__init.yaml").write_text(
                """
operations:
  - create_table:
      name: things
      columns:
        - name: id
          type: bigint
          pk: true
  - sql:
      up: CREATE SEQUENCE IF NOT EXISTS things_seq START WITH 1 INCREMENT BY 50;
""",
                encoding="utf-8",
            )
            files, _ = scan_migrations(config)
            result = replay_migrations(files, config)
            self.assertIsNone(result.schema.tables["things"].column("id").sequence)

    def test_alter_column_check_replaces_same_name(self):
        schema, _ = self._replay_docs(
            [
                (
                    "V001__init.yaml",
                    """
operations:
  - create_table:
      name: t
      columns:
        - name: id
          type: bigint
          pk: true
        - name: amount
          type: integer
""",
                ),
                (
                    "V002__check.yaml",
                    """
operations:
  - alter_column:
      table: t
      column: amount
      check:
        name: ck_t_amount
        constraint: amount >= 0
  - alter_column:
      table: t
      column: amount
      check:
        name: ck_t_amount
        constraint: amount >= 10
""",
                ),
            ]
        )
        checks = [c for c in schema.tables["t"].constraints if c.name == "ck_t_amount"]
        self.assertEqual(len(checks), 1)
        self.assertIn("10", checks[0].check)

    def test_structural_table_column_and_implicit_sequence_rename_without_entity_metadata(self):
        old_schema, _ = self._replay_docs(
            [
                (
                    "V001__init.yaml",
                    """
operations:
  - create_table:
      name: checkpoints
      columns:
        - name: id
          type: bigint
          pk: true
        - name: checkpoint_name
          type: varchar(80)
          nullable: false
        - name: active
          type: boolean
          nullable: false
  - sql:
      up: CREATE SEQUENCE IF NOT EXISTS checkpoints_seq START WITH 1 INCREMENT BY 50;
""",
                )
            ]
        )
        new_schema = Schema(
            tables={
                "check_points": Table(
                    entity="CheckPoint",
                    name="check_points",
                    columns=[
                        Column(name="id", sql_type="bigint", nullable=False, primary_key=True),
                        Column(name="label", sql_type="varchar(80)", nullable=False),
                        Column(name="active", sql_type="boolean", nullable=False),
                    ],
                    constraints=[
                        Constraint(name="pk_check_points", type="primary_key", columns=["id"])
                    ],
                )
            },
            sequences={
                "check_points_seq": Sequence(
                    name="check_points_seq",
                    initial_value=1,
                    allocation_size=50,
                    table="check_points",
                    column="id",
                )
            },
        )
        plan = diff_schemas(old_schema, new_schema, Config(root=Path(".")))
        kinds = [next(iter(op.keys())) for op in plan.schema_operations]
        self.assertIn("rename_table", kinds)
        self.assertIn("rename_column", kinds)
        rename_tbl = next(
            op["rename_table"] for op in plan.schema_operations if "rename_table" in op
        )
        self.assertEqual(rename_tbl, {"from": "checkpoints", "to": "check_points"})
        rename_col = next(
            op["rename_column"] for op in plan.schema_operations if "rename_column" in op
        )
        self.assertEqual(
            rename_col,
            {"table": "check_points", "from": "checkpoint_name", "to": "label"},
        )
        self.assertTrue(
            any(
                "ALTER SEQUENCE checkpoints_seq RENAME TO check_points_seq" in stmt
                for stmt in plan.sql_up
            ),
            f"expected sequence rename in {plan.sql_up}",
        )


if __name__ == "__main__":
    unittest.main()
