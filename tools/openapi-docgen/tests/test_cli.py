import contextlib
import io
import json
import os
import tempfile
import unittest
from pathlib import Path

from openapidocgen.cli import main
from openapidocgen.config import load_config, parse_config
from openapidocgen.errors import ConfigError, SpecError
from openapidocgen.spec import load_spec, parse_spec

from .helpers import EXAMPLE_SPEC, FIXTURES


def run(*argv: str) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = main(list(argv))
    return code, out.getvalue(), err.getvalue()


class CliTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.out = Path(self.tmp.name) / "Api"

    def tearDown(self):
        self.tmp.cleanup()

    def generate(self, *extra: str) -> tuple[int, str, str]:
        return run("generate", str(EXAMPLE_SPEC), "-o", str(self.out),
                   "--service", "Checkpoint service", "--date", "2026-12-15", *extra)

    def test_generate_writes_one_file_per_controller(self):
        code, out, _ = self.generate()
        self.assertEqual(code, 0)
        files = sorted(p.name for p in (self.out / "Checkpoint service").iterdir())
        self.assertEqual(files, ["Checkpoint names.md", "Checkpoint sessions.md", "Checkpoints.md"])
        self.assertIn("created", out)

    def test_check_reports_pending_changes(self):
        self.assertEqual(self.generate("--check")[0], 1)
        self.assertFalse(self.out.exists())
        self.generate()
        code, out, _ = self.generate("--check", "--date", "2030-01-01")
        self.assertEqual(code, 0)
        self.assertIn("unchanged", out)

    def test_dry_run_prints_and_writes_nothing(self):
        code, out, err = self.generate("--dry-run")
        self.assertEqual(code, 0)
        self.assertIn("## Get checkpoints", out)
        self.assertIn("created", err)
        self.assertFalse(self.out.exists())

    def test_json_summary(self):
        code, out, _ = self.generate("--json")
        self.assertEqual(code, 0)
        data = json.loads(out)
        self.assertEqual({d["status"] for d in data}, {"created"})

    def test_file_override(self):
        self.generate("--file", "checkpoint-controller=Checkpoint", "--author", "Ik")
        text = (self.out / "Checkpoint service" / "Checkpoint.md").read_text()
        self.assertIn("Auteur(s): Ik\n", text)

    def test_errors_exit_2(self):
        code, _, err = run("generate", str(EXAMPLE_SPEC), "-o", str(self.out))
        self.assertEqual(code, 2)
        self.assertIn("--service", err)
        self.assertEqual(run("generate", "missing.json", "-o", str(self.out), "-s", "x")[0], 2)
        self.assertEqual(self.generate("--file", "nope")[0], 2)
        self.assertEqual(self.generate("--date", "15-12-2026")[0], 2)

    def test_config_file(self):
        config = Path(self.tmp.name) / "openapi-docgen.toml"
        config.write_text(
            f'output = "Api"\nauthor = "Team"\n\n'
            f'[[service]]\nname = "Trends service"\nspec = "{(FIXTURES / "trends.yaml").as_posix()}"\n'
            f'strip_prefix = "/api"\n\n'
            f'[[service]]\nname = "Checkpoint service"\nspec = "{EXAMPLE_SPEC.as_posix()}"\n'
            f'[service.files]\n"checkpoint-names-controller" = "Namen"\n'
        )
        code, out, err = run("generate", "-c", str(config), "--date", "2026-12-15")
        self.assertEqual(code, 0, err)
        self.assertTrue((self.out / "Trends service" / "Persoonlijke trends.md").is_file())
        self.assertTrue((self.out / "Checkpoint service" / "Namen.md").is_file())
        text = (self.out / "Trends service" / "Persoonlijke trends.md").read_text()
        self.assertIn("#GET /groups/{groupId}/trends/{userId}/summary", text)
        self.assertIn("Auteur(s): Team", text)

    def test_init_writes_a_loadable_config(self):
        path = Path(self.tmp.name) / "openapi-docgen.toml"
        self.assertEqual(run("init", "-c", str(path))[0], 0)
        config = load_config(path)
        self.assertEqual(config.services[0].name, "Checkpoint service")
        self.assertEqual(config.output, Path(self.tmp.name).resolve().parent / "documentatie" / "Api")
        self.assertEqual(run("init", "-c", str(path))[0], 2)
        self.assertEqual(run("init", "-c", str(path), "--force")[0], 0)

    def test_default_config_in_cwd(self):
        (Path(self.tmp.name) / "openapi-docgen.toml").write_text(
            f'output = "Api"\n[[service]]\nname = "S"\nspec = "{EXAMPLE_SPEC.as_posix()}"\n'
        )
        cwd = os.getcwd()
        os.chdir(self.tmp.name)
        try:
            code, _, err = run("generate", "--date", "2026-12-15")
        finally:
            os.chdir(cwd)
        self.assertEqual(code, 0, err)
        self.assertTrue((self.out / "S" / "Checkpoints.md").is_file())


class ConfigTests(unittest.TestCase):
    def test_rejects_unknown_and_invalid_keys(self):
        for data in (
            {"outptu": "x"},
            {"service": {"spec": "x"}},
            {"service": [{"name": "x"}]},
            {"service": [{"spec": "x", "files": {"a": 1}}]},
            {"prune": "yes"},
        ):
            with self.assertRaises(ConfigError, msg=data):
                parse_config(data, Path("."))


class SpecTests(unittest.TestCase):
    def test_versions(self):
        for text in ('{"swagger": "2.0", "paths": {}}', '{"openapi": "2.0"}', '{"paths": {}}', "[1]"):
            with self.assertRaises(SpecError, msg=text):
                load_spec_text(text)

    def test_invalid_documents(self):
        with self.assertRaises(SpecError):
            parse_spec("{not json")
        with self.assertRaises(SpecError):
            parse_spec("a: [unclosed")

    def test_loads_yaml_file(self):
        spec = load_spec(str(FIXTURES / "trends.yaml"))
        self.assertEqual(spec["info"]["title"], "Trends service")


def load_spec_text(text: str):
    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as handle:
        handle.write(text)
    try:
        return load_spec(handle.name)
    finally:
        os.unlink(handle.name)


if __name__ == "__main__":
    unittest.main()
