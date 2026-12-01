from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "tests" / "fixtures"
EXAMPLES = ROOT / "examples"

IGNORE = shutil.ignore_patterns(
    "__pycache__",
    "*.pyc",
    "migrations",
    ".pgroll-generator.json",
    ".git",
)


def copy_fixture(name: str, *, keep_generated: bool = False) -> Path:
    source = FIXTURES / name
    if not source.exists():
        source = EXAMPLES / name
    if not source.exists():
        raise FileNotFoundError(source)
    target = Path(tempfile.mkdtemp(prefix=f"pgrollgen-{name}-"))
    shutil.copytree(
        source,
        target,
        dirs_exist_ok=True,
        ignore=None if keep_generated else IGNORE,
    )
    return target


def run_cli(cwd: Path, *args: str, timeout: int = 90) -> subprocess.CompletedProcess[str]:
    env = dict(os.environ)
    env["PYTHONPATH"] = str(ROOT)
    env["PYTHONUTF8"] = "1"
    return subprocess.run(
        [sys.executable, "-m", "pgrollgen", *args],
        cwd=str(cwd),
        env=env,
        text=True,
        capture_output=True,
        timeout=timeout,
    )


def read_yaml(path: Path) -> dict:
    import yaml

    return yaml.safe_load(path.read_text(encoding="utf-8"))


def migration_files(root: Path) -> list[Path]:
    migrations = root / "migrations"
    if not migrations.exists():
        return []
    return sorted(
        path
        for path in migrations.iterdir()
        if path.suffix.lower() in {".yaml", ".yml", ".json"}
    )


def ledger_data(root: Path) -> dict:
    path = root / ".pgroll-generator.json"
    return json.loads(path.read_text(encoding="utf-8"))
