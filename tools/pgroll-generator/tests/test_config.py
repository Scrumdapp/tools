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

    def test_default_config_parses(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "src/main/java").mkdir(parents=True)
            path = root / "pgrollgen.toml"
            path.write_text(render_default_config(), encoding="utf-8")
            data = tomllib.loads(path.read_text(encoding="utf-8"))
            self.assertIn("source", data)
            self.assertNotIn("ledger", data["migrations"])
            config = load_config(path)
            self.assertEqual(config.naming.strategy, "spring")
            self.assertEqual(config.sequences.allocation_size, 50)
            # `render_default_config` lists both default roots explicitly, and
            # an explicit source.roots list is never narrowed silently.
            self.assertEqual(
                config.source.roots, ["src/main/java", "src/main/kotlin"]
            )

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
            # An explicitly configured mode is never overwritten by detection.
            self.assertEqual(config.sequences.mode, "per-entity")

    def test_spring_boot_2_detection_switches_implicit_mode(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "src/main/java").mkdir(parents=True)
            (root / "build.gradle").write_text(
                "plugins { id 'org.springframework.boot' version '2.7.18' }\n",
                encoding="utf-8",
            )
            path = root / "pgrollgen.toml"
            path.write_text("[source]\nroots = ['src/main/java']\n", encoding="utf-8")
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


class RegressionConfigTests(unittest.TestCase):
    def test_explicit_roots_are_preserved(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "src/main/java").mkdir(parents=True)
            path = root / "pgrollgen.toml"
            path.write_text(
                '[source]\nroots = ["src/main/java", "src/main/missing"]\n',
                encoding="utf-8",
            )
            config = load_config(path)
            self.assertEqual(
                config.source.roots, ["src/main/java", "src/main/missing"]
            )

    def test_explicit_hibernate_major_and_mode_are_preserved(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "src/main/java").mkdir(parents=True)
            (root / "build.gradle").write_text(
                "plugins { id 'org.springframework.boot' version '2.7.18' }\n",
                encoding="utf-8",
            )
            path = root / "pgrollgen.toml"
            path.write_text(
                "[sequences]\nhibernate_major = 6\nmode = 'per-entity'\n",
                encoding="utf-8",
            )
            config = load_config(path)
            self.assertEqual(config.sequences.hibernate_major, 6)
            self.assertEqual(config.sequences.mode, "per-entity")

    def test_mapping_values_must_be_strings(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "src/main/java").mkdir(parents=True)
            path = root / "pgrollgen.toml"
            path.write_text("[types.mappings]\nX = 1\n", encoding="utf-8")
            with self.assertRaises(ConfigError) as context:
                load_config(path)
            self.assertIn("must be a string", str(context.exception))

    def test_non_mapping_tool_table_is_rejected(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "src/main/java").mkdir(parents=True)
            path = root / "pyproject.toml"
            path.write_text('tool = "nope"\n', encoding="utf-8")
            with self.assertRaises(ConfigError):
                load_config(root=root)

    def test_directory_as_config_is_a_config_error(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "pgrollgen.toml"
            path.mkdir()
            with self.assertRaises(ConfigError):
                load_config(path)

    def test_invalid_filename_attribute_is_a_config_error(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "src/main/java").mkdir(parents=True)
            path = root / "pgrollgen.toml"
            path.write_text(
                "[migrations]\nfilename = 'V{version.foo}_{name}.yaml'\n",
                encoding="utf-8",
            )
            with self.assertRaises(ConfigError):
                load_config(path)

    def test_numeric_limits_are_validated(self):
        cases = [
            "[migrations]\nmax_name_length = 0\n",
            "[naming]\nmax_identifier_length = 0\n",
            "[types]\ndecimal_precision = 0\n",
            "[types]\ndecimal_scale = -1\n",
            "[types]\ndecimal_precision = 2\ndecimal_scale = 3\n",
        ]
        for text in cases:
            with TemporaryDirectory() as directory:
                root = Path(directory)
                (root / "src/main/java").mkdir(parents=True)
                path = root / "pgrollgen.toml"
                path.write_text(text, encoding="utf-8")
                with self.subTest(text=text):
                    with self.assertRaises(ConfigError):
                        load_config(path)

    def test_maven_hibernate_dependency_is_detected(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "src/main/java").mkdir(parents=True)
            (root / "pom.xml").write_text(
                """
                <project><dependencies><dependency>
                  <groupId>org.hibernate.orm</groupId>
                  <artifactId>hibernate-core</artifactId>
                  <version>5.6.15.Final</version>
                </dependency></dependencies></project>
                """,
                encoding="utf-8",
            )
            path = root / "pgrollgen.toml"
            path.write_text("[source]\nroots = ['src/main/java']\n", encoding="utf-8")
            config = load_config(path)
            self.assertEqual(config.sequences.hibernate_major, 5)

    def test_default_config_has_real_url_excludes_and_no_dead_option(self):
        text = render_default_config()
        self.assertIn("https://github.com/Scrumdapp/tools", text)
        self.assertIn('"bin/**"', text)
        self.assertIn('"node_modules/**"', text)
        self.assertIn('"generated/**"', text)
        self.assertNotIn("allow_constraint_changes", text)
        from pgrollgen.config import Config

        self.assertNotIn("allow_constraint_changes", Config(root=Path(".")).to_dict()["migrations"])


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
            self.assertEqual(next_version(config, files), 4)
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

    def test_scan_warning_mentions_replay_and_skips_unmatched(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            migrations = root / "migrations"
            migrations.mkdir()
            (migrations / "notes.yaml").write_text("operations: []\n")
            (root / "src/main/java").mkdir(parents=True)
            config = load_config(root=root)
            files, warnings = scan_migrations(config)
            self.assertEqual(files, [])
            self.assertIn("skipped during both version numbering and schema replay", warnings[0])

    def test_scan_rejects_file_in_place_of_directory(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "src/main/java").mkdir(parents=True)
            (root / "migrations").write_text("not a directory", encoding="utf-8")
            config = load_config(root=root)
            with self.assertRaises(ConfigError):
                scan_migrations(config)

    def test_version_regex_without_capture_is_reported_not_crashing(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            migrations = root / "migrations"
            migrations.mkdir()
            (migrations / "V001__a.yaml").write_text("operations: []\n")
            (root / "src/main/java").mkdir(parents=True)
            path = root / "pgrollgen.toml"
            path.write_text(
                "[migrations]\nversion_regex = 'V\\d+'\n", encoding="utf-8"
            )
            config = load_config(path)
            files, warnings = scan_migrations(config)
            self.assertEqual(files, [])
            self.assertTrue(any("capture the version number" in w for w in warnings))


if __name__ == "__main__":
    unittest.main()
