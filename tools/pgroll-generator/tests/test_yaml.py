from __future__ import annotations

import unittest

from pgrollgen.yamlgen import dump_migration, dump_yaml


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
        parsed = yaml.safe_load(dump_migration(operations))
        self.assertEqual(parsed["operations"][0], operations[0])
        self.assertEqual(parsed["operations"][1]["add_column"]["up"], "''")
        self.assertEqual(parsed["operations"][2]["sql"]["up"], "SELECT 1;\nSELECT 2;\n")

    def test_reserved_scalars_are_quoted(self):
        text = dump_yaml({"value": "null", "truth": "true", "number": "123"})
        self.assertIn("value: 'null'", text)
        self.assertIn("truth: 'true'", text)
        self.assertIn("number: '123'", text)


if __name__ == "__main__":
    unittest.main()
