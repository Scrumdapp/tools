from __future__ import annotations

import unittest

from pgrollgen.naming import (
    NamingStrategy,
    render_pattern,
    slugify,
    spring_snake_case,
    truncate_identifier,
)


class SpringNamingTests(unittest.TestCase):
    def test_camel_case(self):
        cases = {
            "CheckpointSession": "checkpoint_session",
            "checkPoint": "check_point",
            "groupUserId": "group_user_id",
            "group2Id": "group2_id",
            "URLValue": "url_value",
            "myURLValue": "my_url_value",
            "APIKey": "api_key",
            "checkpoint_names": "checkpoint_names",
        }
        for source, expected in cases.items():
            with self.subTest(source=source):
                self.assertEqual(spring_snake_case(source), expected)

    def test_explicit_names_are_named_by_strategy(self):
        naming = NamingStrategy("spring")
        self.assertEqual(naming.column("MyColumn", explicit=True), "my_column")
        self.assertEqual(naming.table("MY_TABLE", explicit=True), "my_table")

    def test_quoted_names_are_preserved(self):
        naming = NamingStrategy("spring")
        self.assertEqual(naming.column('"MyColumn"', explicit=True), "MyColumn")
        self.assertEqual(naming.table("`MyTable`", explicit=True), "MyTable")

    def test_identity_strategy(self):
        naming = NamingStrategy("identity")
        self.assertEqual(naming.column("camelCase"), "camelCase")

    def test_apply_to_explicit_false(self):
        naming = NamingStrategy("spring", apply_to_explicit=False)
        self.assertEqual(naming.column("MyColumn", explicit=True), "MyColumn")
        self.assertEqual(naming.column("myField"), "my_field")


class RegressionNamingTests(unittest.TestCase):
    def test_underscore_and_dot_do_not_double_up(self):
        self.assertEqual(spring_snake_case("Order_Items"), "order_items")
        self.assertEqual(spring_snake_case("my.URLValue"), "my_url_value")

    def test_truncate_uses_utf8_bytes_and_small_limits(self):
        value = "é" * 40
        truncated = truncate_identifier(value, 63)
        self.assertLessEqual(len(truncated.encode("utf-8")), 63)
        self.assertEqual(truncated, truncate_identifier(value, 63))

        tiny = truncate_identifier(value, 5)
        self.assertLessEqual(len(tiny.encode("utf-8")), 5)
        self.assertNotIn("\ufffd", tiny)

        self.assertEqual(truncate_identifier("identifier", 0), "")



class IdentifierTests(unittest.TestCase):
    def test_truncate_is_stable_and_unique(self):
        long_a = "a" * 70
        long_b = "a" * 69 + "b"
        first = truncate_identifier(long_a, 63)
        second = truncate_identifier(long_b, 63)
        self.assertLessEqual(len(first), 63)
        self.assertLessEqual(len(second), 63)
        self.assertNotEqual(first, second)
        self.assertEqual(first, truncate_identifier(long_a, 63))

    def test_slug(self):
        self.assertEqual(slugify("create_checkpoint_sessions"), "create_checkpoint_sessions")
        self.assertEqual(slugify("Add column: users.name"), "add_column_users_name")
        self.assertEqual(slugify("CON"), "m_con")
        self.assertLessEqual(len(slugify("x" * 200)), 60)

    def test_patterns(self):
        self.assertEqual(
            render_pattern("fk_{table}_{column}", table="orders", column="user_id"),
            "fk_orders_user_id",
        )


if __name__ == "__main__":
    unittest.main()
