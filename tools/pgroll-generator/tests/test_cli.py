from __future__ import annotations

import json
import unittest
from pathlib import Path

from .helpers import copy_fixture, ledger_data, migration_files, read_yaml, run_cli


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
        self.assertTrue((root / ".pgroll-generator.json").exists())
        self.assertFalse((root / "migrations" / ".pgroll-generator.json").exists())
        self.assertNotIn(b"\r\n", (root / ".pgroll-generator.json").read_bytes())
        self.assertNotIn(b"\r\n", files[0].read_bytes())
        self.assertNotIn(b"\\", json.dumps(ledger_data(root)["source"]).encode())
        ledger = ledger_data(root)
        self.assertEqual(ledger["lastVersion"], 2)
        self.assertEqual(len(ledger["migrations"]), 2)
        self.assertIn("users", ledger["schema"]["tables"])

        parsed = read_yaml(files[0])
        self.assertEqual(len(parsed["operations"]), 4)
        self.assertEqual(
            parsed["operations"][0]["create_table"]["name"], "users"
        )

        ledger_before = (root / ".pgroll-generator.json").read_bytes()
        again = run_cli(root, "generate")
        self.assertEqual(again.returncode, 0, again.stderr)
        self.assertIn("up to date", again.stdout)
        self.assertEqual(len(migration_files(root)), 2)
        self.assertEqual((root / ".pgroll-generator.json").read_bytes(), ledger_before)

        check = run_cli(root, "generate", "--check")
        self.assertEqual(check.returncode, 0, check.stderr)

        status = run_cli(root, "status")
        self.assertEqual(status.returncode, 0, status.stderr)
        self.assertIn("pending:     none", status.stdout)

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
        self.assertEqual(migration_files(root)[-1].name, "V003__alter_users_display_name.yaml")

    def test_diff_warnings_reach_output(self):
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

    def test_drops_require_flag(self):
        root = copy_fixture("java-app")
        run_cli(root, "generate")
        source = root / "src/main/java/com/example/domain/User.java"
        text = source.read_text(encoding="utf-8")
        text = text.replace(
            """    @Column(name = "display_name", length = 100)
    private String displayName;

""",
            "",
        )
        source.write_text(text, encoding="utf-8")
        refused = run_cli(root, "generate")
        self.assertEqual(refused.returncode, 2)
        self.assertIn("allow_drop_column", refused.stderr)
        allowed = run_cli(root, "generate", "--allow-drops")
        self.assertEqual(allowed.returncode, 0, allowed.stderr)
        latest = read_yaml(migration_files(root)[-1])
        operation = latest["operations"][0]["drop_column"]
        self.assertEqual(operation["column"], "display_name")
        self.assertEqual(operation["down"], "NULL")

    def test_json_output_format(self):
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
        self.assertFalse(payload["adopted"])


class AdoptCliTests(unittest.TestCase):
    def test_adopt_existing_then_continue_numbering(self):
        root = copy_fixture("checkpoint-service", keep_generated=True)
        ledger = root / ".pgroll-generator.json"
        ledger.unlink()
        # Existing migrations V001/V002 are present, but no ledger.
        refused = run_cli(root, "generate")
        self.assertEqual(refused.returncode, 2)
        self.assertIn("pgrollgen adopt", refused.stderr)

        adopted = run_cli(root, "adopt")
        self.assertEqual(adopted.returncode, 0, adopted.stderr)
        self.assertTrue(ledger.exists())
        self.assertEqual(ledger_data(root)["lastVersion"], 2)

        no_change = run_cli(root, "generate")
        self.assertEqual(no_change.returncode, 0, no_change.stderr)
        self.assertIn("up to date", no_change.stdout)

        source = root / "src/main/kotlin/com/scrumdapp/checkpointservice/entities/CheckpointSession.kt"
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

    def test_generate_adopt_existing_flag(self):
        root = copy_fixture("checkpoint-service", keep_generated=True)
        (root / ".pgroll-generator.json").unlink()
        result = run_cli(root, "generate", "--adopt-existing")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("adopted 2 existing migration", result.stdout)
        self.assertEqual(ledger_data(root)["lastVersion"], 2)

    def test_manual_versions_continue_numbering(self):
        root = copy_fixture("java-app")
        migrations = root / "migrations"
        migrations.mkdir()
        (migrations / "V005__previous.yaml").write_text(
            "operations:\n  - sql:\n      up: SELECT 1;\n", encoding="utf-8"
        )
        adopted = run_cli(root, "adopt")
        self.assertEqual(adopted.returncode, 0, adopted.stderr)
        self.assertEqual(ledger_data(root)["lastVersion"], 5)

        source = root / "src/main/java/com/example/domain/User.java"
        text = source.read_text(encoding="utf-8").replace(
            '    @Column(name = "display_name", length = 100)',
            '    @Column(name = "display_name", length = 140)',
        )
        source.write_text(text, encoding="utf-8")
        result = run_cli(root, "generate")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            migration_files(root)[-1].name, "V006__alter_users_display_name.yaml"
        )


class StatusCliTests(unittest.TestCase):
    def test_status_without_ledger_and_existing_migrations(self):
        root = copy_fixture("checkpoint-service", keep_generated=True)
        (root / ".pgroll-generator.json").unlink()
        result = run_cli(root, "status")
        self.assertEqual(result.returncode, 2)
        self.assertIn("without a ledger", result.stdout)

    def test_status_json(self):
        root = copy_fixture("java-app")
        run_cli(root, "generate")
        result = run_cli(root, "status", "--json")
        self.assertEqual(result.returncode, 0, result.stderr)
        payload = json.loads(result.stdout)
        self.assertEqual(payload["tables"], 2)
        self.assertEqual(payload["existingMigrations"], 2)
        self.assertEqual(payload["pending"], [])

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
        self.assertIn("[sequences]", (root / "pgrollgen.toml").read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
