from __future__ import annotations

import tomllib
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from pgrollgen.config import (
    ConfigError,
    _glob_match,
    load_config,
    render_default_config,
)
from pgrollgen.migrations import (
    next_version,
    render_filename,
    scan_migrations,
)

from .helpers import FIXTURES


class ConfigTests(unittest.TestCase):
    def test_load_fixture(self):
        config = load_config(FIXTURES / "java-app" / "pgrollgen.toml")
        self.assertEqual(config.root, (FIXTURES / "java-app").resolve())
        self.assertEqual(config.source.roots, ["src/main/java"])
        self.assertEqual(config.migrations.directory, "migrations")
        self.assertEqual(config.ledger_path.name, ".pgroll-generator.json")
        self.assertEqual(config.ledger_path.parent, config.root)
        self.assertNotEqual(config.ledger_path.parent, config.migrations_dir)

    def test_default_config_parses(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "src/main/java").mkdir(parents=True)
            path = root / "pgrollgen.toml"
            path.write_text(render_default_config(), encoding="utf-8")
            data = tomllib.loads(path.read_text(encoding="utf-8"))
            self.assertIn("source", data)
            config = load_config(path)
            self.assertEqual(config.naming.strategy, "spring")
            self.assertEqual(config.sequences.allocation_size, 50)
            self.assertEqual(config.source.roots, ["src/main/java"])

    def test_missing_explicit_source_root_is_not_replaced(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / "pgrollgen.toml"
            path.write_text(
                '[source]\nroots = ["src/main/wrong-module"]\n', encoding="utf-8"
            )
            with self.assertRaises(ConfigError) as context:
                load_config(path)
            self.assertIn("src/main/wrong-module", str(context.exception))

    def test_package_named_test_is_included(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            source_root = root / "src/main/java"
            package = source_root / "com/example/test"
            package.mkdir(parents=True)
            entity = package / "Widget.java"
            entity.write_text("class Widget {}\n", encoding="utf-8")
            config = load_config(root=root)
            self.assertTrue(config.is_included(entity, source_root))
            # The previous default pattern is still treated as source-root
            # relative rather than matching the package name.
            config.source.exclude = ["**/test/**"]
            self.assertTrue(config.is_included(entity, source_root))

    def test_exclude_matching_is_case_sensitive(self):
        self.assertFalse(_glob_match("Test/Foo.java", "test/**"))
        self.assertTrue(_glob_match("test/Foo.java", "test/**"))
        self.assertTrue(_glob_match("Foo.java", "**/*.java"))
        self.assertFalse(_glob_match("com/example/test/Foo.java", "test/**"))

    def test_unknown_option(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "pgrollgen.toml"
            path.write_text("[naming]\nnope = 1\n", encoding="utf-8")
            with self.assertRaises(ConfigError) as context:
                load_config(path)
            self.assertIn("unknown option", str(context.exception))

    def test_invalid_sequence_mode(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "pgrollgen.toml"
            path.write_text("[sequences]\nmode = 'sometimes'\n", encoding="utf-8")
            with self.assertRaises(ConfigError):
                load_config(path)

    def test_invalid_filename_pattern(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "pgrollgen.toml"
            path.write_text("[migrations]\nfilename = 'bad.yaml'\n", encoding="utf-8")
            with self.assertRaises(ConfigError):
                load_config(path)

    def test_ledger_must_be_outside_migrations(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "pgrollgen.toml"
            path.write_text(
                "[migrations]\nledger = 'migrations/ledger.json'\n", encoding="utf-8"
            )
            with self.assertRaises(ConfigError) as context:
                load_config(path)
            self.assertIn("outside", str(context.exception))

    def test_spring_boot_2_detection_uses_single_sequence(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "src/main/java").mkdir(parents=True)
            (root / "build.gradle").write_text(
                "plugins { id 'org.springframework.boot' version '2.7.18' }\n",
                encoding="utf-8",
            )
            path = root / "pgrollgen.toml"
            path.write_text("[sequences]\nmode = 'per-entity'\n", encoding="utf-8")
            config = load_config(path)
            self.assertEqual(config.sequences.hibernate_major, 5)
            self.assertEqual(config.sequences.mode, "single")

    def test_pyproject_section(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "src/main/java").mkdir(parents=True)
            path = root / "pyproject.toml"
            path.write_text(
                "[tool.pgrollgen.migrations]\ndirectory = 'db/migrations'\n",
                encoding="utf-8",
            )
            config = load_config(root=root)
            self.assertEqual(config.migrations.directory, "db/migrations")

    def test_yaml_config(self):
        try:
            import yaml  # noqa: F401
        except ImportError:  # pragma: no cover - optional dependency
            self.skipTest("PyYAML is not installed")
        with TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "src/main/java").mkdir(parents=True)
            path = root / "pgrollgen.yaml"
            path.write_text(
                "migrations:\n  directory: db/migrations\nsequences:\n  allocation_size: 10\n",
                encoding="utf-8",
            )
            config = load_config(path)
            self.assertEqual(config.migrations.directory, "db/migrations")
            self.assertEqual(config.sequences.allocation_size, 10)


class MigrationFileTests(unittest.TestCase):
    def test_scan_and_next_version(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            migrations = root / "migrations"
            migrations.mkdir()
            (migrations / "V001__init.yaml").write_text("operations: []\n")
            (migrations / "V003__add_name.yaml").write_text("operations: []\n")
            (migrations / "README.yaml").write_text("not a migration: true\n")
            (root / "src/main/java").mkdir(parents=True)
            config = load_config(root=root)
            files, warnings = scan_migrations(config)
            self.assertEqual([file.version for file in files], [1, 3])
            self.assertEqual(next_version(config, files, 0), 4)
            self.assertEqual(next_version(config, files, 10), 11)
            self.assertTrue(any("README.yaml" in warning for warning in warnings))

    def test_duplicate_versions_are_rejected(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            migrations = root / "migrations"
            migrations.mkdir()
            (migrations / "V001__a.yaml").write_text("operations: []\n")
            (migrations / "V001__b.yaml").write_text("operations: []\n")
            (root / "src/main/java").mkdir(parents=True)
            config = load_config(root=root)
            from pgrollgen.errors import GenerationError

            with self.assertRaises(GenerationError):
                scan_migrations(config)

    def test_render_filename(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "src/main/java").mkdir(parents=True)
            config = load_config(root=root)
            self.assertEqual(
                render_filename(config, 6, "Add column: users.name"),
                "V006__add_column_users_name.yaml",
            )


if __name__ == "__main__":
    unittest.main()
