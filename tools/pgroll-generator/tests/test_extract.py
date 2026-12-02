from __future__ import annotations

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from pgrollgen.config import Config, load_config
from pgrollgen.extract import extract_schema

from .helpers import FIXTURES


class JavaExtractionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.config = load_config(FIXTURES / "java-app" / "pgrollgen.toml")
        cls.result = extract_schema(cls.config)
        cls.schema = cls.result.schema

    def test_tables(self):
        self.assertEqual(set(self.schema.tables), {"users", "orders"})
        self.assertEqual(self.schema.tables["users"].entity, "User")

    def test_columns_and_types(self):
        users = self.schema.tables["users"]
        columns = {column.name: column for column in users.columns}
        self.assertEqual(columns["id"].sql_type, "bigint")
        self.assertFalse(columns["id"].nullable)
        self.assertEqual(columns["created_at"].sql_type, "timestamp(6) with time zone")
        self.assertEqual(columns["email"].sql_type, "varchar(320)")
        self.assertFalse(columns["email"].nullable)
        self.assertEqual(columns["display_name"].sql_type, "varchar(100)")
        self.assertTrue(columns["display_name"].nullable)
        self.assertEqual(columns["balance"].sql_type, "numeric(19,4)")
        self.assertEqual(columns["status"].sql_type, "varchar(20)")
        self.assertEqual(columns["legacy_date"].sql_type, "date")
        self.assertEqual(columns["avatar"].sql_type, "oid")
        self.assertEqual(columns["settings"].sql_type, "jsonb")
        self.assertEqual(columns["settings"].default, "'{}'::jsonb")

    def test_embedded_columns(self):
        users = self.schema.tables["users"]
        self.assertEqual(users.column("street").sql_type, "varchar(200)")
        self.assertEqual(users.column("postal_code").sql_type, "varchar(12)")
        self.assertEqual(users.column("country").sql_type, "varchar(2)")
        self.assertFalse(users.column("country").nullable)
        self.assertEqual(users.fields["address.postalCode"], "postal_code")

    def test_constraints_and_indexes(self):
        users = self.schema.tables["users"]
        primary_key = [
            constraint for constraint in users.constraints if constraint.type == "primary_key"
        ][0]
        self.assertEqual(primary_key.name, "pk_users")
        self.assertEqual(primary_key.columns, ["id"])
        unique = [
            constraint for constraint in users.constraints if constraint.type == "unique"
        ][0]
        self.assertEqual(unique.name, "uk_users_email_tenant")
        self.assertEqual(unique.columns, ["email", "tenant_id"])
        indexes = {index.name: index for index in users.indexes}
        self.assertEqual(set(indexes), {"idx_users_display_name", "idx_users_email"})
        self.assertTrue(indexes["idx_users_email"].unique)
        self.assertEqual(indexes["idx_users_display_name"].columns, ["display_name"])

    def test_foreign_key(self):
        orders = self.schema.tables["orders"]
        column = orders.column("user_id")
        self.assertEqual(column.sql_type, "bigint")
        self.assertFalse(column.nullable)
        self.assertEqual(column.references.table, "users")
        self.assertEqual(column.references.column, "id")
        self.assertEqual(column.references.name, "fk_orders_user")
        self.assertEqual(column.references.on_delete, "CASCADE")

    def test_shared_sequence_from_mapped_superclass(self):
        self.assertEqual(set(self.schema.sequences), {"users_id_seq"})
        sequence = self.schema.sequences["users_id_seq"]
        self.assertEqual(sequence.allocation_size, 25)
        self.assertEqual(sequence.initial_value, 1)
        self.assertIsNone(sequence.table)  # shared by User and Order

    def test_defaults(self):
        orders = self.schema.tables["orders"]
        self.assertEqual(orders.column("quantity").default, "1")
        self.assertEqual(orders.column("note").sql_type, "text")

    def test_transient_field_ignored(self):
        users = self.schema.tables["users"]
        self.assertIsNone(users.column("cache_key"))


class KotlinExtractionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.config = load_config(
            FIXTURES.parent.parent / "examples" / "checkpoint-service" / "pgrollgen.toml"
        )
        cls.result = extract_schema(cls.config)
        cls.schema = cls.result.schema

    def test_kotlin_inferred_types_and_nullability(self):
        names = self.schema.tables["check_point_names"]
        columns = {column.name: column for column in names.columns}
        self.assertEqual(columns["group_id"].sql_type, "bigint")
        self.assertFalse(columns["group_id"].nullable)
        self.assertTrue(columns["group_id"].unique)
        self.assertEqual(columns["checkpoint_names"].sql_type, "text[]")
        self.assertFalse(columns["checkpoint_names"].nullable)

    def test_sequence_increment(self):
        sessions = self.schema.sequences["checkpoint_sessions_seq"]
        self.assertEqual(sessions.allocation_size, 50)
        explicit = self.schema.sequences["check_point_names_seq"]
        self.assertEqual(explicit.allocation_size, 1)
        self.assertTrue(explicit.explicit)

    def test_relation_and_one_to_many(self):
        checkpoint = self.schema.tables["check_point"]
        self.assertEqual(checkpoint.column("checkpoint_session_id").references.table, "checkpoint_sessions")
        self.assertFalse(checkpoint.column("checkpoint_session_id").nullable)
        sessions = self.schema.tables["checkpoint_sessions"]
        self.assertIsNone(sessions.column("checkpoints"))


class KotlinEnumExtractionTests(unittest.TestCase):
    def test_enum_property_uses_configured_mapping(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "src/main/kotlin/com/example"
            source.mkdir(parents=True)
            (root / "pgrollgen.toml").write_text(
                '[source]\nroots = ["src/main/kotlin"]\n', encoding="utf-8"
            )
            (source / "Status.kt").write_text(
                "package com.example\n\nenum class Status { ACTIVE, INACTIVE }\n",
                encoding="utf-8",
            )
            (source / "Ticket.kt").write_text(
                """
                package com.example

                import jakarta.persistence.*

                @Entity
                class Ticket(
                    @Id val id: Long = 0,
                    @Enumerated(EnumType.STRING) val status: Status = Status.ACTIVE
                )
                """,
                encoding="utf-8",
            )
            config = load_config(root / "pgrollgen.toml")
            schema = extract_schema(config).schema
            ticket = schema.tables["ticket"]
            self.assertEqual(ticket.column("status").sql_type, "varchar(255)")


class IdentityExtractionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.config = load_config(FIXTURES / "identity-app" / "pgrollgen.toml")
        cls.schema = extract_schema(cls.config).schema

    def test_identity_column(self):
        item = self.schema.tables["identity_items"]
        self.assertIsNotNone(item.column("id").identity)
        self.assertEqual(item.column("id").identity.user_specified_values, "BY DEFAULT")
        self.assertNotIn("identity_items_seq", self.schema.sequences)

    def test_auto_uses_sequence(self):
        auto = self.schema.tables["auto_items"]
        self.assertEqual(auto.column("id").sequence, "auto_items_seq")
        self.assertEqual(self.schema.sequences["auto_items_seq"].allocation_size, 50)

    def test_uuid_has_no_sequence(self):
        uuid_item = self.schema.tables["uuid_items"]
        self.assertEqual(uuid_item.column("id").sql_type, "uuid")
        self.assertIsNone(uuid_item.column("id").sequence)
        self.assertIsNone(uuid_item.column("id").identity)


class RegressionExtractionTests(unittest.TestCase):
    def _extractor(self, sources: list[str], *, kotlin: bool = False):
        from pgrollgen.javasrc import SourceParser
        from pgrollgen.extract import JpaExtractor

        types = []
        for source in sources:
            types.extend(SourceParser(source, kotlin=kotlin).parse_java() if not kotlin
                         else SourceParser(source, kotlin=True).parse_kotlin())
        config = Config(root=Path("."))
        return JpaExtractor(config, types)

    def test_dto_does_not_overwrite_entity_with_same_simple_name(self):
        extractor = self._extractor(
            [
                "package dto; class User { String dtoOnly; }",
                """
                package domain;
                @Entity
                class User { @Id Long id; }
                """,
            ]
        )
        schema = extractor.extract().schema
        self.assertEqual(set(schema.tables), {"user"})
        self.assertIsNotNone(schema.tables["user"].column("id"))
        self.assertIsNone(schema.tables["user"].column("dto_only"))

    def test_nested_classes_are_indexed_by_qualified_name(self):
        extractor = self._extractor(
            [
                "package a; class Outer { class Inner {} }",
                "package b; class Outer { class Inner {} }",
            ]
        )
        self.assertIn("a.Outer.Inner", extractor.type_index)
        self.assertIn("b.Outer.Inner", extractor.type_index)

    def test_enumerated_external_enum_maps_without_source(self):
        extractor = self._extractor(
            [
                """
                package example;
                @Entity
                class Ticket {
                    @Id Long id;
                    @Enumerated(EnumType.STRING) DayOfWeek day;
                }
                """
            ]
        )
        schema = extractor.extract().schema
        self.assertEqual(schema.tables["ticket"].column("day").sql_type, "varchar(255)")

    def test_overridden_fields_are_deduplicated_and_super_getter_is_used(self):
        extractor = self._extractor(
            [
                """
                @MappedSuperclass
                class Base {
                    @Column(name = "display", nullable = false)
                    public String getName() { return null; }
                    @Column(name = "wrong")
                    public String getName(String ignored) { return ignored; }
                }
                @Entity
                class Child extends Base {
                    @Id Long id;
                    String name;
                }
                """
            ]
        )
        schema = extractor.extract().schema
        table = schema.tables["child"]
        self.assertEqual([c.name for c in table.columns], ["id", "display"])
        self.assertFalse(table.column("display").nullable)

    def test_embedded_nullability_and_attribute_override_propagate(self):
        extractor = self._extractor(
            [
                """
                @Embeddable
                data class Inner(val city: String)
                @Embeddable
                data class Outer(@Embedded val inner: Inner)
                @Entity
                data class E(
                    @Id val id: Long,
                    @Embedded
                    @AttributeOverride(name = "inner.city", column = Column(name = "city_name"))
                    val outer: Outer
                )
                """
            ],
            kotlin=True,
        )
        schema = extractor.extract().schema
        column = schema.tables["e"].column("city_name")
        self.assertIsNotNone(column)
        self.assertFalse(column.nullable)

    def test_auto_uuid_and_zero_initial_value(self):
        extractor = self._extractor(
            [
                """
                @Entity
                class U {
                    @Id @GeneratedValue private UUID id;
                }
                @Entity
                class S {
                    @Id
                    @GeneratedValue(strategy = GenerationType.SEQUENCE, generator = "g")
                    @SequenceGenerator(name = "g", sequenceName = "s_seq", initialValue = 0, allocationSize = 1)
                    private Long id;
                }
                """
            ]
        )
        schema = extractor.extract().schema
        self.assertEqual(schema.tables["u"].column("id").sql_type, "uuid")
        self.assertIsNone(schema.tables["u"].column("id").sequence)
        self.assertEqual(schema.sequences["s_seq"].initial_value, 0)

    def test_unresolved_composite_index_is_skipped_with_warning(self):
        extractor = self._extractor(
            [
                """
                @Entity
                @Table(indexes = @Index(name = "idx_x", columnList = "real, missing"))
                class X {
                    @Id Long id;
                    String real;
                }
                """
            ]
        )
        result = extractor.extract()
        self.assertEqual(result.schema.tables["x"].indexes, [])
        self.assertTrue(any("partial index" in warning for warning in result.warnings))


class IgnoreConfigTests(unittest.TestCase):
    def test_ignore_entities_and_fields(self):
        config = load_config(FIXTURES / "java-app" / "pgrollgen.toml")
        config.ignore_entities = ["Order"]
        config.ignore_fields = ["User.displayName"]
        schema = extract_schema(config).schema
        self.assertEqual(set(schema.tables), {"users"})
        self.assertIsNone(schema.tables["users"].column("display_name"))
        self.assertIsNotNone(schema.tables["users"].column("email"))


if __name__ == "__main__":
    unittest.main()
