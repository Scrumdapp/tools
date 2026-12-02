from __future__ import annotations

import tomllib
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
REPO = ROOT.parents[1]


class PackagingTests(unittest.TestCase):
    def test_runtime_dependency_free_and_gpl_metadata(self):
        data = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
        self.assertEqual(data["project"]["dependencies"], [])
        self.assertIn("GPL-3.0", data["project"]["license"]["text"])

    def test_flake_license_and_source_filters(self):
        text = (ROOT / "flake.nix").read_text(encoding="utf-8")
        self.assertIn("licenses.gpl3Only", text)
        for name in (".venv", "venv", ".coverage", "htmlcov"):
            self.assertIn(f'"{name}"', text)
        self.assertIn('hasPrefix "result-"', text)

    @unittest.skipUnless(
        (REPO / "flake.nix").exists(), "repository root is not available"
    )
    def test_root_flake_forwards_tool_checks(self):
        text = (REPO / "flake.nix").read_text(encoding="utf-8")
        self.assertIn("tool.checks.${system}.default", text)
        self.assertIn("checks = toolChecks", text)
        self.assertIn('hasPrefix "result-"', text)

    @unittest.skipUnless(
        (REPO / ".github/workflows/pgroll-generator.yml").exists(),
        "repository root is not available",
    )
    def test_ci_hardening(self):
        text = (REPO / ".github/workflows/pgroll-generator.yml").read_text(
            encoding="utf-8"
        )
        self.assertIn("permissions:\n  contents: read", text)
        self.assertIn("branches: [main]", text)
        self.assertIn(
            "e86ccd704f7d99a0794a75a6c1d1095d30c8bc8c21a22b793914db8340bad182",
            text,
        )
        self.assertIn("sha256sum -c -", text)
        self.assertIn("pgrollgen -c examples/checkpoint-service/pgrollgen.toml", text)
        self.assertIn('"flake.nix"', text)
        self.assertIn("nix flake check", text)

    def test_readme_license_and_current_commands(self):
        text = (ROOT / "README.md").read_text(encoding="utf-8")
        self.assertNotIn("devenv", text.lower())
        self.assertIn("GPL-3.0", text)
        self.assertIn("../../LICENSE", text)
        self.assertIn("```java\n@Id", text)
        self.assertIn("varchar(255)", text)
        self.assertIn("edited or removed `@Check`", text)

    def test_docs_and_example_working_directories(self):
        verification = (ROOT / "docs/verification.md").read_text(encoding="utf-8")
        self.assertNotIn("devenv", verification.lower())
        self.assertIn("tools/pgroll-generator", verification)
        example = (ROOT / "examples/checkpoint-service/README.md").read_text(
            encoding="utf-8"
        )
        self.assertIn("rm -rf examples/checkpoint-service/migrations", example)


class HelperTests(unittest.TestCase):
    def test_temp_fixture_directories_are_cleaned_up(self):
        from tests import helpers

        saved = list(helpers._TEMP_DIRS)
        helpers._TEMP_DIRS.clear()
        target = helpers.copy_fixture("java-app")
        self.assertTrue(target.exists())
        try:
            helpers._cleanup_temp_dirs()
            self.assertFalse(target.exists())
        finally:
            helpers._TEMP_DIRS[:] = saved


if __name__ == "__main__":
    unittest.main()
