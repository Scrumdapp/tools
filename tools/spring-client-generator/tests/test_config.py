from __future__ import annotations

import unittest
from pathlib import Path

from springclientgen.config import Config, build_config, read_config_file, render_default_config
from springclientgen.errors import ConfigError

from .helpers import TempDirTestCase


class ConfigTests(TempDirTestCase):
    def test_reads_sections_and_resolves_paths(self):
        path = self.write(
            "conf/springclientgen.toml",
            """
            input = "../api.yaml"

            [output]
            directory = "gen"
            package = "com.acme.client"
            clean = false

            [generator]
            style = "http-interface"
            include_tags = ["pets"]
            response_entity = true

            [type_mappings]
            "string:date-time" = "java.time.Instant"

            [schema_mappings]
            Money = "com.acme.Money"
            """,
        )
        values = read_config_file(path)
        config = build_config(values, {})
        self.assertEqual(config.input, (self.tmp / "api.yaml").resolve())
        self.assertEqual(config.output, (self.tmp / "conf" / "gen").resolve())
        self.assertEqual(config.model_package, "com.acme.client.model")
        self.assertEqual(config.api_package, "com.acme.client.api")
        self.assertFalse(config.clean)
        self.assertEqual(config.style, "http-interface")
        self.assertEqual(config.suffix, "Api")
        self.assertTrue(config.response_entity)
        self.assertEqual(config.type_mappings, {"string:date-time": "java.time.Instant"})
        self.assertEqual(config.schema_mappings, {"Money": "com.acme.Money"})

    def test_overrides_win(self):
        path = self.write("c.toml", 'input = "a.yaml"\n[output]\ndirectory = "o"\npackage = "a.b"\n')
        config = build_config(read_config_file(path), {"package": "x.y", "style": None})
        self.assertEqual(config.package, "x.y")
        self.assertEqual(config.style, "rest-client")
        self.assertEqual(config.suffix, "Client")

    def test_unknown_keys_are_errors(self):
        path = self.write("c.toml", "[output]\ndirectry = 'x'\n")
        with self.assertRaisesRegex(ConfigError, "unknown option 'output.directry'"):
            read_config_file(path)
        path = self.write("d.toml", "[outputs]\n")
        with self.assertRaisesRegex(ConfigError, "unknown key or section 'outputs'"):
            read_config_file(path)

    def test_wrong_types(self):
        path = self.write("c.toml", "[generator]\nresponse_entity = 'yes'\n")
        with self.assertRaisesRegex(ConfigError, "must be a bool"):
            read_config_file(path)

    def test_invalid_toml(self):
        path = self.write("c.toml", "input = \n")
        with self.assertRaisesRegex(ConfigError, "invalid TOML"):
            read_config_file(path)

    def test_missing_required(self):
        with self.assertRaisesRegex(ConfigError, "missing required setting.*package"):
            build_config({"input": Path("a"), "output": Path("b")}, {})

    def test_validation(self):
        base = {"input": Path("a"), "output": Path("b")}
        with self.assertRaisesRegex(ConfigError, "not a valid Kotlin package"):
            build_config({**base, "package": "com.1bad"}, {})
        with self.assertRaisesRegex(ConfigError, "generator.style"):
            build_config({**base, "package": "a.b", "style": "feign"}, {})
        with self.assertRaisesRegex(ConfigError, "group_by"):
            build_config({**base, "package": "a.b", "group_by": "path"}, {})
        with self.assertRaisesRegex(ConfigError, "type_mappings key"):
            build_config({**base, "package": "a.b", "type_mappings": {"date": "java.time.LocalDate"}}, {})
        with self.assertRaisesRegex(ConfigError, "fully qualified"):
            build_config({**base, "package": "a.b", "schema_mappings": {"Money": "Money"}}, {})

    def test_default_config_is_valid(self):
        path = self.write("springclientgen.toml", render_default_config("spec.json"))
        config = build_config(read_config_file(path), {})
        self.assertIsInstance(config, Config)
        self.assertEqual(config.input.name, "spec.json")


if __name__ == "__main__":
    unittest.main()
