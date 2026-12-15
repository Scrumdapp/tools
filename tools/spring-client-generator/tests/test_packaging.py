from __future__ import annotations

import tomllib
import unittest
from pathlib import Path

from springclientgen import __version__

ROOT = Path(__file__).resolve().parents[1]
REPO = ROOT.parents[1]


class PackagingTests(unittest.TestCase):
    def test_metadata(self):
        data = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
        self.assertEqual(data["project"]["version"], __version__)
        self.assertEqual(data["project"]["dependencies"], ["pyyaml>=6"])
        self.assertEqual(data["project"]["scripts"]["springclientgen"], "springclientgen.cli:main")
        self.assertIn("GPL-3.0", data["project"]["license"]["text"])

    def test_flake(self):
        text = (ROOT / "flake.nix").read_text(encoding="utf-8")
        self.assertIn("licenses.gpl3Only", text)
        self.assertIn(f'version = "{__version__}"', text)
        self.assertIn('mainProgram = "springclientgen"', text)
        for name in (".venv", ".gradle", ".kotlin", "build", "__pycache__"):
            self.assertIn(f'"{name}"', text)

    @unittest.skipUnless((REPO / "flake.nix").exists(), "repository root is not available")
    def test_registered_in_root_flake(self):
        text = (REPO / "flake.nix").read_text(encoding="utf-8")
        self.assertIn('spring-client-generator.url = "path:./tools/spring-client-generator";', text)
        self.assertIn("spring-client-generator = inputs.spring-client-generator;", text)

    @unittest.skipUnless(
        (REPO / ".github/workflows/spring-client-generator.yml").exists(), "repository root is not available"
    )
    def test_ci(self):
        text = (REPO / ".github/workflows/spring-client-generator.yml").read_text(encoding="utf-8")
        self.assertIn("permissions:\n  contents: read", text)
        self.assertIn("allWarningsAsErrors", (ROOT / "examples/petstore/build.gradle.kts").read_text(encoding="utf-8"))
        for boot in ("3.5.16", "4.2.0"):
            self.assertIn(boot, text)
        self.assertIn("nix flake check", text)


if __name__ == "__main__":
    unittest.main()
