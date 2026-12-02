from __future__ import annotations

import unittest

from pgrollgen.yamlgen import dump_migration, dump_yaml, load_yaml


class YamlEmitterTests(unittest.TestCase):
    def test_create_table_style(self):
        operations = [
            {
                "create_table": {
                    "columns": [
                        {"name": "id", "type": "bigint"},
                        {"name": "name", "nullable": True, "type": "varchar(60)"},
                    ],
                    "constraints": [
                        {
                            "columns": ["id"],
                            "name": "pk_users",
                            "type": "primary_key",
                        }
                    ],
                    "name": "users",
                }
            }
        ]
        text = dump_migration(operations)
        self.assertEqual(
            text,
            """\
operations:
  - create_table:
      columns:
        - name: id
          type: bigint
        - name: name
          nullable: true
          type: varchar(60)
      constraints:
        - columns:
            - id
          name: pk_users
          type: primary_key
      name: users
""",
        )

    def test_multiline_sql(self):
        text = dump_migration(
            [{"sql": {"up": "SELECT 1;\nSELECT 2;\n", "down": "SELECT 0;\n"}}]
        )
        self.assertIn("      up: |\n        SELECT 1;\n        SELECT 2;\n", text)

    def test_default_with_single_quotes(self):
        text = dump_yaml({"default": "'{}'::jsonb", "up": "''"})
        self.assertIn('default: "\'{}\'::jsonb"', text)
        self.assertIn('up: "\'\'"', text)

    def test_yaml_round_trip_when_pyyaml_available(self):
        try:
            import yaml
        except ImportError:  # pragma: no cover - optional
            self.skipTest("PyYAML is not installed")
        operations = [
            {
                "create_table": {
                    "columns": [
                        {"name": "id", "type": "bigint"},
                        {"name": "amount", "nullable": True, "type": "numeric(19,4)"},
                        {"name": "meta", "type": "jsonb", "default": "'{}'::jsonb"},
                        {"name": "flag", "type": "boolean", "default": "false"},
                    ],
                    "constraints": [
                        {"columns": ["id"], "name": "pk_t", "type": "primary_key"}
                    ],
                    "name": "t",
                }
            },
            {
                "add_column": {
                    "table": "t",
                    "column": {"name": "note", "type": "text", "nullable": True},
                    "up": "''",
                }
            },
            {"sql": {"up": "SELECT 1;\nSELECT 2;\n"}},
        ]
        dumped = dump_migration(operations)
        parsed = yaml.safe_load(dumped)
        self.assertEqual(parsed["operations"][0], operations[0])
        self.assertEqual(parsed["operations"][1]["add_column"]["up"], "''")
        self.assertEqual(parsed["operations"][2]["sql"]["up"], "SELECT 1;\nSELECT 2;\n")
        self.assertEqual(load_yaml(dumped), parsed)

    def test_reserved_scalars_are_quoted(self):
        text = dump_yaml({"value": "null", "truth": "true", "number": "123"})
        self.assertIn("value: 'null'", text)
        self.assertIn("truth: 'true'", text)
        self.assertIn("number: '123'", text)


    def test_block_scalar_chomping_and_indent_round_trip(self):
        cases = {
            "first\nsecond": "|-",
            "one trailing\n": "|",
            "two trailing\n\n": "|+",
            "  indented\nbase\n": "|2",
        }
        for value, header in cases.items():
            with self.subTest(value=value):
                text = dump_yaml({"key": value})
                self.assertIn(f"key: {header}", text)
                self.assertEqual(load_yaml(text)["key"], value)

    def test_carriage_return_is_not_silently_converted(self):
        value = "first\r\nsecond"
        text = dump_yaml({"key": value})
        self.assertIn('"first\\r\\nsecond"', text)
        self.assertEqual(load_yaml(text)["key"], value)

    def test_reserved_keys_and_unsafe_scalars_are_quoted(self):
        text = dump_yaml(
            {
                "true": "x",
                "0x10": "0x10",
                "1_000": "1_000",
                ".inf": ".inf",
                "control": "a\x01b",
            }
        )
        self.assertIn("'true': x", text)
        self.assertIn("'0x10'", text)
        self.assertIn("'1_000'", text)
        self.assertIn("'.inf'", text)
        self.assertIn('"a\\x01b"', text)
        parsed = load_yaml(text)
        self.assertEqual(parsed["0x10"], "0x10")
        self.assertEqual(parsed["1_000"], "1_000")

    def test_apostrophes_and_tabs_do_not_enter_quote_mode(self):
        parsed = load_yaml("key: don't # real comment\n")
        self.assertEqual(parsed["key"], "don't")
        parsed = load_yaml("key:\tvalue\n")
        self.assertEqual(parsed["key"], "value")
        parsed = load_yaml("- \tvalue\n")
        self.assertEqual(parsed, ["value"])

    def test_document_marker_inline_value_is_kept(self):
        self.assertEqual(load_yaml("--- key: value\n"), {"key": "value"})
        self.assertEqual(load_yaml("--- value\n"), "value")

    def test_block_scalar_inside_compact_sequence_mapping_does_not_swallow_siblings(self):
        doc = """
operations:
  - sql:
      up: |-
        SELECT 1;
      down: SELECT 0;
"""
        parsed = load_yaml(doc)
        self.assertEqual(
            parsed,
            {"operations": [{"sql": {"up": "SELECT 1;", "down": "SELECT 0;"}}]},
        )

    def test_block_header_trailing_whitespace_without_comment(self):
        parsed = load_yaml("key: |   \n  value\n")
        self.assertEqual(parsed["key"], "value\n")

    def test_tab_after_block_scalar_content_indent(self):
        parsed = load_yaml("key: |\n  \tvalue\n")
        self.assertEqual(parsed["key"], "\tvalue\n")

    def test_trailing_unparsed_lines_are_rejected(self):
        with self.assertRaises(ValueError) as context:
            load_yaml("a: 1\nb:\n    c: 2\n  d: 3\n")
        self.assertIn("line 4", str(context.exception))


class YamlLoaderTests(unittest.TestCase):
    def test_empty_and_comments_only(self):
        self.assertIsNone(load_yaml(""))
        self.assertIsNone(load_yaml("   # just a comment\n\n# another\n"))
        self.assertIsNone(load_yaml("---\n...\n"))

    def test_scalars_and_quoting(self):
        doc = """
        str_plain: hello world
        str_hash: foo#bar # trailing comment
        str_single: 'it''s ''quoted'''
        str_double: "line1\\nline2\\t\\"q\\"\\\\\\u0041"
        bool_t: true
        bool_f: false
        none_null: null
        none_tilde: ~
        none_empty:
        int_pos: 42
        int_neg: -7
        int_hex: 0x10
        int_oct: 0o10
        float_val: 3.14
        quoted_bool: 'true'
        quoted_null: "null"
        quoted_num: '123'
        """
        parsed = load_yaml(doc)
        self.assertEqual(
            parsed,
            {
                "str_plain": "hello world",
                "str_hash": "foo#bar",
                "str_single": "it's 'quoted'",
                "str_double": 'line1\nline2\t"q"\\A',
                "bool_t": True,
                "bool_f": False,
                "none_null": None,
                "none_tilde": None,
                "none_empty": None,
                "int_pos": 42,
                "int_neg": -7,
                "int_hex": 16,
                "int_oct": 8,
                "float_val": 3.14,
                "quoted_bool": "true",
                "quoted_null": "null",
                "quoted_num": "123",
            },
        )

    def test_same_indent_sequence_under_mapping_key(self):
        doc = """
operations:
- create_table:
    name: users
    columns:
    - name: id
      type: bigint
      pk: true
    constraints:
    - name: pk_users
      type: primary_key
      columns:
      - id
"""
        parsed = load_yaml(doc)
        self.assertEqual(
            parsed,
            {
                "operations": [
                    {
                        "create_table": {
                            "name": "users",
                            "columns": [
                                {"name": "id", "type": "bigint", "pk": True}
                            ],
                            "constraints": [
                                {
                                    "name": "pk_users",
                                    "type": "primary_key",
                                    "columns": ["id"],
                                }
                            ],
                        }
                    }
                ]
            },
        )

    def test_flow_collections_and_multiline_flow(self):
        doc = """
empty_map: {}
empty_list: []
inline: {a: 1, b: [true, null, 'x, y'], c: {nested: "z: 1"}}
multiline_list: [
  "one",
  'two',
  {k: v},
]
"""
        parsed = load_yaml(doc)
        self.assertEqual(
            parsed,
            {
                "empty_map": {},
                "empty_list": [],
                "inline": {"a": 1, "b": [True, None, "x, y"], "c": {"nested": "z: 1"}},
                "multiline_list": ["one", "two", {"k": "v"}],
            },
        )

    def test_block_scalars_literal_and_folded(self):
        doc = """
lit_clip: |
  line 1

  line 2

lit_strip: |-
  line 1
  line 2

lit_keep: |+
  line 1

folded_strip: >-
  hello
  world

  next para
lit_indent: |2
    indented
  base
"""
        parsed = load_yaml(doc)
        self.assertEqual(parsed["lit_clip"], "line 1\n\nline 2\n")
        self.assertEqual(parsed["lit_strip"], "line 1\nline 2")
        self.assertEqual(parsed["lit_keep"], "line 1\n\n")
        self.assertEqual(parsed["folded_strip"], "hello world\nnext para")
        self.assertEqual(parsed["lit_indent"], "  indented\nbase\n")

    def test_document_markers_and_comments(self):
        doc = """---
# leading comment
operations:
  - sql: # comment on mapping key
      up: | # comment after block indicator
        CREATE SEQUENCE foo_seq;
...
"""
        parsed = load_yaml(doc)
        self.assertEqual(
            parsed,
            {"operations": [{"sql": {"up": "CREATE SEQUENCE foo_seq;\n"}}]},
        )

    def test_differential_against_pyyaml(self):
        try:
            import yaml
        except ImportError:  # pragma: no cover - optional
            self.skipTest("PyYAML is not installed")

        samples = [
            """
operations:
  - create_table:
      name: orders
      columns:
        - name: id
          type: bigint
          nullable: false
        - name: total
          type: numeric(19, 4)
          default: "0.00"
        - name: tags
          type: text[]
          default: "'{}'::text[]"
      constraints:
        - name: pk_orders
          type: primary_key
          columns: [id]
  - create_index:
      name: idx_orders_total
      table: orders
      columns:
        total:
          sort: DESC
          nulls: LAST
  - sql:
      up: |
        CREATE SEQUENCE IF NOT EXISTS orders_seq START WITH 1 INCREMENT BY 50;
        ALTER TABLE orders ADD CONSTRAINT chk_orders_total CHECK (total >= 0) NOT VALID;
""",
            """
nested:
  - - a
    - b
  - {}
  - []
""",
            """
a: |-
  first
  second
b: >
  folded
  lines

  paragraph 2
c: "escaped \\"quote\\" and 'single'"
d: 'single ''quote'' and "double"'
""",
        ]
        for sample in samples:
            self.assertEqual(load_yaml(sample), yaml.safe_load(sample))

    def test_invalid_yaml_raises_value_error(self):
        for bad in [
            "\tbad: indent\n",
            'unclosed: "hello\n',
            "unclosed: [1, 2\n",
            "unclosed: {a: 1\n",
        ]:
            with self.assertRaises(ValueError):
                load_yaml(bad)


if __name__ == "__main__":
    unittest.main()
