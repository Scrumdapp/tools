from __future__ import annotations

import atexit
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
    ".git",
)

_TEMP_DIRS: list[Path] = []


def _cleanup_temp_dirs() -> None:
    for directory in _TEMP_DIRS:
        shutil.rmtree(directory, ignore_errors=True)
    _TEMP_DIRS.clear()


atexit.register(_cleanup_temp_dirs)


def copy_fixture(name: str, *, keep_generated: bool = False) -> Path:
    source = FIXTURES / name
    if not source.exists():
        source = EXAMPLES / name
    if not source.exists():
        raise FileNotFoundError(source)
    target = Path(tempfile.mkdtemp(prefix=f"pgrollgen-{name}-"))
    _TEMP_DIRS.append(target)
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
    from pgrollgen.yamlgen import load_yaml

    return load_yaml(path.read_text(encoding="utf-8"))


def migration_files(root: Path) -> list[Path]:
    migrations = root / "migrations"
    if not migrations.exists():
        return []
    return sorted(
        path
        for path in migrations.iterdir()
        if path.suffix.lower() in {".yaml", ".yml", ".json"}
    )
