from __future__ import annotations

import json
import unittest
from pathlib import Path

from .helpers import copy_fixture, migration_files, read_yaml, run_cli


class RegressionCliTests(unittest.TestCase):
    def test_global_flags_before_subcommand_are_not_clobbered(self):
        root = copy_fixture("java-app")
        generated = run_cli(root, "generate")
        self.assertEqual(generated.returncode, 0, generated.stderr)
        check = run_cli(root, "-c", "pgrollgen.toml", "-v", "generate", "--check")
        self.assertEqual(check.returncode, 0, check.stdout + check.stderr)
        self.assertIn("up to date", check.stdout)

    def test_dry_run_json_is_json(self):
        root = copy_fixture("java-app")
        result = run_cli(root, "generate", "--dry-run", "--json")
        self.assertEqual(result.returncode, 0, result.stderr)
        payload = json.loads(result.stdout)
        self.assertTrue(payload["dryRun"])
        self.assertEqual(payload["files"][0]["file"], "V001__init.yaml")
        self.assertIn("operations", payload["files"][0]["content"])
        self.assertEqual(migration_files(root), [])

    def test_init_uses_config_parent_and_creates_parents(self):
        root = copy_fixture("java-app")
        (root / "pgrollgen.toml").unlink()
        result = run_cli(root, "-c", "conf/nested/custom.toml", "init")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue((root / "conf/nested/custom.toml").exists())
        self.assertTrue((root / "conf/nested/migrations").is_dir())

    def test_init_rejects_non_toml_config(self):
        root = copy_fixture("java-app")
        (root / "pgrollgen.toml").unlink()
        result = run_cli(root, "-c", "custom.yaml", "init")
        self.assertEqual(result.returncode, 2)
        self.assertIn("TOML", result.stderr)

    def test_status_respects_custom_filename_template(self):
        root = copy_fixture("java-app")
        config_path = root / "pgrollgen.toml"
        config_path.write_text(
            config_path.read_text(encoding="utf-8").replace(
                'filename = "V{version:03d}__{name}.yaml"',
                'filename = "V{version:03d}_{name}.yaml"',
            ),
            encoding="utf-8",
        )
        generated = run_cli(root, "generate")
        self.assertEqual(generated.returncode, 0, generated.stderr)
        files = migration_files(root)
        self.assertTrue(files)
        self.assertTrue(files[0].name.startswith("V001_"))
        self.assertNotIn("__", files[0].name)

        status = run_cli(root, "status")
        self.assertEqual(status.returncode, 0, status.stderr)
        self.assertIn("next V003_migration", status.stdout)

    def test_status_json_reports_scan_errors_structured(self):
        root = copy_fixture("java-app")
        migrations = root / "migrations"
        migrations.mkdir()
        for name in ("V001__a.yaml", "V001__b.yaml"):
            (migrations / name).write_text("operations: []\n", encoding="utf-8")
        result = run_cli(root, "status", "--json")
        self.assertEqual(result.returncode, 2)
        payload = json.loads(result.stdout)
        self.assertIn("duplicate migration version", payload["error"])


class GenerateCliTests(unittest.TestCase):
    def test_initial_generate_is_idempotent_and_checkable(self):
        root = copy_fixture("java-app")
        result = run_cli(root, "generate")
        self.assertEqual(result.returncode, 0, result.stderr)
        files = migration_files(root)
        self.assertEqual(
            [path.name for path in files],
            ["V001__init.yaml", "V002__create_sequences.yaml"],
        )
        self.assertFalse((root / ".pgroll-generator.json").exists())
        self.assertFalse((root / "migrations" / ".pgroll-generator.json").exists())
        self.assertNotIn(b"\r\n", files[0].read_bytes())

        parsed = read_yaml(files[0])
        self.assertEqual(len(parsed["operations"]), 4)
        self.assertEqual(
            parsed["operations"][0]["create_table"]["name"], "users"
        )

        again = run_cli(root, "generate")
        self.assertEqual(again.returncode, 0, again.stderr)
        self.assertIn("up to date", again.stdout)
        self.assertEqual(len(migration_files(root)), 2)
        self.assertFalse((root / ".pgroll-generator.json").exists())

        check = run_cli(root, "generate", "--check")
        self.assertEqual(check.returncode, 0, check.stderr)

        status = run_cli(root, "status")
        self.assertEqual(status.returncode, 0, status.stderr)
        self.assertIn("pending:     none", status.stdout)
        self.assertNotIn("ledger:", status.stdout)

    def test_all_fixtures_are_idempotent_without_ledger(self):
        for fixture in ("java-app", "cycle-app", "identity-app", "checkpoint-service"):
            with self.subTest(fixture=fixture):
                root = copy_fixture(fixture)
                first = run_cli(root, "generate")
                self.assertEqual(first.returncode, 0, first.stderr)
                self.assertFalse((root / ".pgroll-generator.json").exists())
                count = len(migration_files(root))
                self.assertGreater(count, 0)

                second = run_cli(root, "generate", "--check")
                self.assertEqual(
                    second.returncode,
                    0,
                    f"{fixture} was not idempotent:\n{second.stdout}\n{second.stderr}",
                )
                self.assertIn("up to date", second.stdout)
                self.assertEqual(len(migration_files(root)), count)

    def test_check_reports_pending_without_writing(self):
        root = copy_fixture("java-app")
        run_cli(root, "generate")
        source = root / "src/main/java/com/example/domain/User.java"
        text = source.read_text(encoding="utf-8").replace(
            'name = "display_name", length = 100', 'name = "display_name", length = 120'
        )
        source.write_text(text, encoding="utf-8")
        check = run_cli(root, "generate", "--check")
        self.assertEqual(check.returncode, 1, check.stderr)
        self.assertIn("V003", check.stdout)
        self.assertEqual(len(migration_files(root)), 2)

        generated = run_cli(root, "generate")
        self.assertEqual(generated.returncode, 0, generated.stderr)
        self.assertEqual(
            migration_files(root)[-1].name, "V003__alter_users_display_name.yaml"
        )

        # Re-running after alter_column is idempotent.
        again = run_cli(root, "generate", "--check")
        self.assertEqual(again.returncode, 0, again.stdout + again.stderr)

    def test_diff_warnings_reach_output_and_column_rename_replays(self):
        root = copy_fixture("java-app")
        run_cli(root, "generate")
        source = root / "src/main/java/com/example/domain/User.java"
        text = source.read_text(encoding="utf-8")
        text = text.replace(
            '@Column(name = "display_name", length = 100)',
            '@Column(name = "name", length = 100)',
        )
        text = text.replace(
            '@Index(name = "idx_users_display_name", columnList = "display_name")',
            '@Index(name = "idx_users_display_name", columnList = "name")',
        )
        source.write_text(text, encoding="utf-8")

        check = run_cli(root, "generate", "--check", "--json")
        self.assertEqual(check.returncode, 1, check.stderr)
        payload = json.loads(check.stdout)
        self.assertTrue(
            any("renamed to name" in warning for warning in payload["warnings"]),
            payload["warnings"],
        )

        generated = run_cli(root, "generate")
        self.assertEqual(generated.returncode, 0, generated.stderr)
        self.assertIn(
            "warning: column users.display_name renamed to name", generated.stdout
        )
        latest = read_yaml(migration_files(root)[-1])
        self.assertEqual(
            latest["operations"][0]["rename_column"],
            {"table": "users", "from": "display_name", "to": "name"},
        )

        # Re-running after rename_column is idempotent.
        again = run_cli(root, "generate", "--check")
        self.assertEqual(again.returncode, 0, again.stdout + again.stderr)

    def test_table_and_sequence_rename_end_to_end(self):
        root = copy_fixture("checkpoint-service", keep_generated=True)
        source = (
            root
            / "src/main/kotlin/com/scrumdapp/checkpointservice/entities/CheckpointSession.kt"
        )
        text = source.read_text(encoding="utf-8").replace(
            '@Table(name = "checkpoint_sessions")',
            '@Table(name = "sessions")',
        )
        source.write_text(text, encoding="utf-8")

        generated = run_cli(root, "generate")
        self.assertEqual(generated.returncode, 0, generated.stderr)
        files = migration_files(root)
        self.assertEqual(len(files), 4)
        self.assertEqual(files[2].name, "V003__rename_checkpoint_sessions_to_sessions.yaml")
        schema_doc = read_yaml(files[2])
        self.assertEqual(
            schema_doc["operations"],
            [{"rename_table": {"from": "checkpoint_sessions", "to": "sessions"}}],
        )
        seq_doc = read_yaml(files[3])
        self.assertIn(
            "ALTER SEQUENCE checkpoint_sessions_seq RENAME TO sessions_seq;",
            seq_doc["operations"][0]["sql"]["up"],
        )

        again = run_cli(root, "generate", "--check")
        self.assertEqual(again.returncode, 0, again.stdout + again.stderr)

    def _remove_display_name(self, root: Path) -> None:
        source = root / "src/main/java/com/example/domain/User.java"
        text = source.read_text(encoding="utf-8")
        text = text.replace(
            """    @Column(name = "display_name", length = 100)
    private String displayName;

""",
            "",
        )
        source.write_text(text, encoding="utf-8")

    def test_drops_require_flag(self):
        root = copy_fixture("java-app")
        run_cli(root, "generate")
        self._remove_display_name(root)
        refused = run_cli(root, "generate")
        self.assertEqual(refused.returncode, 2)
        self.assertIn("allow_drop_column", refused.stderr)
        allowed = run_cli(root, "generate", "--allow-drops")
        self.assertEqual(allowed.returncode, 0, allowed.stderr)
        latest = read_yaml(migration_files(root)[-1])
        operation = latest["operations"][0]["drop_column"]
        self.assertEqual(operation["column"], "display_name")
        self.assertEqual(operation["down"], "NULL")

        # Re-running after drop_column is idempotent.
        again = run_cli(root, "generate", "--check")
        self.assertEqual(again.returncode, 0, again.stdout + again.stderr)

    def test_allow_drops_flag_overrides_config(self):
        root = copy_fixture("java-app")
        run_cli(root, "generate")
        config_path = root / "pgrollgen.toml"
        original = config_path.read_text(encoding="utf-8")
        edited = original.replace(
            '[migrations]\ndirectory = "migrations"',
            '[migrations]\nallow_drop_column = false\ndirectory = "migrations"',
        )
        # Fail loudly if the fixture's [migrations] header ever drifts;
        # otherwise the replace could silently become a no-op and the test
        # would only cover the (false) default, not an explicit opt-out.
        self.assertNotEqual(edited, original)
        self.assertIn("allow_drop_column = false", edited)
        config_path.write_text(edited, encoding="utf-8")
        self._remove_display_name(root)
        refused = run_cli(root, "generate")
        self.assertEqual(refused.returncode, 2)
        self.assertIn("allow_drop_column", refused.stderr)
        forced = run_cli(root, "generate", "--allow-drops")
        self.assertEqual(forced.returncode, 0, forced.stderr)
        latest = read_yaml(migration_files(root)[-1])
        operation = latest["operations"][0]["drop_column"]
        self.assertEqual(operation["column"], "display_name")
        self.assertEqual(operation["down"], "NULL")

        # The forced drop replays cleanly and nothing is planned back, even
        # though the config still refuses drops.
        again = run_cli(root, "generate", "--check")
        self.assertEqual(again.returncode, 0, again.stdout + again.stderr)

    def test_json_output_format_and_incremental_replay(self):
        root = copy_fixture("java-app")
        config_path = root / "pgrollgen.toml"
        config_path.write_text(
            config_path.read_text(encoding="utf-8").replace(
                "__{name}.yaml", "__{name}.json"
            ),
            encoding="utf-8",
        )
        result = run_cli(root, "generate")
        self.assertEqual(result.returncode, 0, result.stderr)
        files = migration_files(root)
        self.assertTrue(files[0].name.endswith(".json"))
        parsed = json.loads(files[0].read_text(encoding="utf-8"))
        self.assertIn("operations", parsed)
        self.assertEqual(parsed["operations"][0]["create_table"]["name"], "users")

        check = run_cli(root, "generate", "--check")
        self.assertEqual(check.returncode, 0, check.stdout + check.stderr)

    def test_dry_run_prints_without_writing(self):
        root = copy_fixture("java-app")
        result = run_cli(root, "generate", "--dry-run")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("dry-run: V001__init.yaml", result.stdout)
        self.assertEqual(migration_files(root), [])
        self.assertFalse((root / ".pgroll-generator.json").exists())

    def test_json_output(self):
        root = copy_fixture("java-app")
        result = run_cli(root, "generate", "--json")
        self.assertEqual(result.returncode, 0, result.stderr)
        payload = json.loads(result.stdout)
        self.assertEqual(len(payload["written"]), 2)
        self.assertNotIn("adopted", payload)


class ExistingMigrationsCliTests(unittest.TestCase):
    def test_existing_migrations_work_directly_without_ledger(self):
        root = copy_fixture("checkpoint-service", keep_generated=True)
        self.assertFalse((root / ".pgroll-generator.json").exists())

        no_change = run_cli(root, "generate")
        self.assertEqual(no_change.returncode, 0, no_change.stderr)
        self.assertIn("up to date", no_change.stdout)

        source = (
            root
            / "src/main/kotlin/com/scrumdapp/checkpointservice/entities/CheckpointSession.kt"
        )
        text = source.read_text(encoding="utf-8").replace(
            "var name: String? = null",
            'var name: String? = null\n\n    @Column(name = "location")\n    var location: String? = null',
        )
        source.write_text(text, encoding="utf-8")
        generated = run_cli(root, "generate")
        self.assertEqual(generated.returncode, 0, generated.stderr)
        self.assertEqual(
            migration_files(root)[-1].name,
            "V003__add_checkpoint_sessions_location.yaml",
        )
        self.assertFalse((root / ".pgroll-generator.json").exists())

        # Re-running is immediately up to date.
        check = run_cli(root, "generate", "--check")
        self.assertEqual(check.returncode, 0, check.stdout + check.stderr)

    def test_manual_versions_continue_numbering(self):
        root = copy_fixture("java-app")
        migrations = root / "migrations"
        migrations.mkdir()
        (migrations / "V005__previous.yaml").write_text(
            "operations:\n  - sql:\n      up: SELECT 1;\n", encoding="utf-8"
        )

        result = run_cli(root, "generate")
        self.assertEqual(result.returncode, 0, result.stderr)
        files = migration_files(root)
        self.assertEqual(
            [f.name for f in files],
            [
                "V005__previous.yaml",
                "V006__create_2_tables.yaml",
                "V007__create_users_id_seq.yaml",
            ],
        )

        check = run_cli(root, "generate", "--check")
        self.assertEqual(check.returncode, 0, check.stdout + check.stderr)


class StatusCliTests(unittest.TestCase):
    def test_status_on_existing_migrations_without_ledger(self):
        root = copy_fixture("checkpoint-service", keep_generated=True)
        result = run_cli(root, "status")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("2 existing, next V003", result.stdout)
        self.assertIn("pending:     none", result.stdout)

    def test_status_json(self):
        root = copy_fixture("java-app")
        run_cli(root, "generate")
        result = run_cli(root, "status", "--json")
        self.assertEqual(result.returncode, 0, result.stderr)
        payload = json.loads(result.stdout)
        self.assertEqual(payload["tables"], 2)
        self.assertEqual(payload["existingMigrations"], 2)
        self.assertEqual(payload["lastVersion"], 2)
        self.assertEqual(payload["nextVersion"], 3)
        self.assertEqual(payload["pending"], [])
        self.assertNotIn("ledger", payload)

    def test_corrupt_migration_reports_error(self):
        root = copy_fixture("java-app")
        migrations = root / "migrations"
        migrations.mkdir()
        (migrations / "V001__broken.yaml").write_text(
            "operations: not-a-list\n", encoding="utf-8"
        )
        result = run_cli(root, "status")
        self.assertEqual(result.returncode, 2)
        self.assertIn("'operations' must be a list", result.stdout)

    def test_duplicate_versions_error(self):
        root = copy_fixture("java-app")
        migrations = root / "migrations"
        migrations.mkdir()
        for name in ("V001__a.yaml", "V001__b.yaml"):
            (migrations / name).write_text("operations: []\n", encoding="utf-8")
        result = run_cli(root, "status")
        self.assertEqual(result.returncode, 2)
        self.assertIn("duplicate migration version", result.stderr)


class InitCliTests(unittest.TestCase):
    def test_init_writes_config_and_directory(self):
        root = copy_fixture("java-app")
        (root / "pgrollgen.toml").unlink()
        result = run_cli(root, "init")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue((root / "pgrollgen.toml").exists())
        self.assertTrue((root / "migrations").is_dir())
        config_text = (root / "pgrollgen.toml").read_text(encoding="utf-8")
        self.assertIn("[sequences]", config_text)
        self.assertNotIn("ledger", config_text)


if __name__ == "__main__":
    unittest.main()
