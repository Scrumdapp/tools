from __future__ import annotations

import unittest

from pgrollgen.errors import SourceError
from pgrollgen.types import (
    TypeMapper,
    default_up_value,
    is_numeric_type,
    parse_column_definition,
)


class ColumnDefinitionTests(unittest.TestCase):
    def test_plain_type(self):
        parsed = parse_column_definition("TEXT")
        self.assertEqual(parsed.sql_type, "TEXT")
        self.assertIsNone(parsed.default)

    def test_default_and_not_null(self):
        parsed = parse_column_definition("boolean default false not null")
        self.assertEqual(parsed.sql_type, "boolean")
        self.assertEqual(parsed.default, "false")
        self.assertIs(parsed.nullable, False)

    def test_json_default(self):
        parsed = parse_column_definition("jsonb default '{}'::jsonb")
        self.assertEqual(parsed.sql_type, "jsonb")
        self.assertEqual(parsed.default, "'{}'::jsonb")

    def test_default_with_parentheses(self):
        parsed = parse_column_definition("timestamp default now()")
        self.assertEqual(parsed.sql_type, "timestamp")
        self.assertEqual(parsed.default, "now()")


class TypeMapperTests(unittest.TestCase):
    def setUp(self):
        self.mapper = TypeMapper()

    def test_common_types(self):
        cases = {
            "String": "varchar(255)",
            "Long": "bigint",
            "long": "bigint",
            "Int": "integer",
            "Int?": "integer",
            "Boolean": "boolean",
            "LocalDate": "date",
            "LocalDateTime": "timestamp(6)",
            "Instant": "timestamp(6) with time zone",
            "UUID": "uuid",
            "byte[]": "bytea",
        }
        for java_type, expected in cases.items():
            with self.subTest(java_type=java_type):
                self.assertEqual(self.mapper.map(java_type), expected)

    def test_length_and_precision(self):
        self.assertEqual(self.mapper.map("String", length=100), "varchar(100)")
        self.assertEqual(
            self.mapper.map("BigDecimal", precision=19, scale=4), "numeric(19,4)"
        )
        self.assertEqual(self.mapper.map("BigDecimal"), "numeric(38,2)")

    def test_arrays(self):
        self.assertEqual(self.mapper.map("String[]"), "varchar(255)[]")
        self.assertEqual(self.mapper.map("Long[]"), "bigint[]")

    def test_lob(self):
        self.assertEqual(self.mapper.map("String", lob=True), "oid")

    def test_enum(self):
        self.assertEqual(
            self.mapper.map("UserStatus", enumerated="STRING", length=20, is_enum=True),
            "varchar(20)",
        )
        self.assertEqual(
            self.mapper.map("UserStatus", enumerated="ORDINAL", is_enum=True),
            "smallint",
        )

    def test_column_definition_wins(self):
        self.assertEqual(
            self.mapper.map("String", column_definition="TEXT[]"), "text[]"
        )
        self.assertEqual(
            self.mapper.map("String", column_definition='"CustomType"'),
            '"CustomType"',
        )

    def test_unknown_type_is_actionable(self):
        with self.assertRaises(SourceError) as context:
            self.mapper.map("com.example.Money")
        self.assertIn("types.mappings", str(context.exception))

    def test_custom_mapping(self):
        mapper = TypeMapper({"com.example.Money": "numeric(19,4)"})
        self.assertEqual(mapper.map("com.example.Money"), "numeric(19,4)")


class RegressionTypeTests(unittest.TestCase):
    def test_kotlin_arrays_time_aliases_and_jdbc_array(self):
        mapper = TypeMapper()
        cases = {
            "ByteArray": "bytea",
            "IntArray": "integer[]",
            "LongArray": "bigint[]",
            "ShortArray": "smallint[]",
            "FloatArray": "real[]",
            "DoubleArray": "double precision[]",
            "BooleanArray": "boolean[]",
            "CharArray": "char(1)[]",
            "Array<String>": "varchar(255)[]",
            "Time": "time(6)",
            "Timestamp": "timestamp(6)",
        }
        for java_type, expected in cases.items():
            with self.subTest(java_type=java_type):
                self.assertEqual(mapper.map(java_type), expected)
        self.assertEqual(
            mapper.map("List<String>", jdbc_code="ARRAY"), "varchar(255)[]"
        )
        self.assertEqual(
            mapper.map("Array<Long>", jdbc_code="ARRAY"), "bigint[]"
        )

    def test_custom_generic_mapping_wins(self):
        mapper = TypeMapper({"List<String>": "varchar(255)"})
        self.assertEqual(mapper.map("List<String>"), "varchar(255)")

    def test_default_values_order_and_aliases(self):
        self.assertEqual(default_up_value("int[]"), "'{}'")
        self.assertEqual(default_up_value("timestamp[]"), "'{}'")
        self.assertEqual(default_up_value("time(6)"), "CURRENT_TIME")
        self.assertEqual(default_up_value("int4"), "0")
        self.assertEqual(default_up_value("float8"), "0")
        self.assertEqual(default_up_value("decimal(19,4)"), "0")

    def test_column_definition_identifiers_and_trailing_clauses(self):
        parsed = parse_column_definition("varchar(20) not null unique")
        self.assertEqual(parsed.sql_type, "varchar(20)")
        self.assertIs(parsed.nullable, False)
        self.assertIs(parsed.unique, True)

        parsed = parse_column_definition("varchar(20) NULL")
        self.assertEqual(parsed.sql_type, "varchar(20)")
        self.assertIs(parsed.nullable, True)

        # Underscores are identifier characters, not word boundaries.
        parsed = parse_column_definition("my_not_null_type")
        self.assertEqual(parsed.sql_type, "my_not_null_type")
        self.assertIsNone(parsed.nullable)


class DefaultValueTests(unittest.TestCase):
    def test_defaults(self):
        self.assertEqual(default_up_value("bigint"), "0")
        self.assertEqual(default_up_value("boolean"), "false")
        self.assertEqual(default_up_value("varchar(20)"), "''")
        self.assertEqual(default_up_value("date"), "CURRENT_DATE")
        self.assertEqual(default_up_value("timestamp(6)"), "now()")
        self.assertEqual(default_up_value("uuid"), "gen_random_uuid()")

    def test_numeric(self):
        self.assertTrue(is_numeric_type("numeric(19,4)"))
        self.assertTrue(is_numeric_type("integer"))
        self.assertFalse(is_numeric_type("varchar(20)"))


if __name__ == "__main__":
    unittest.main()
