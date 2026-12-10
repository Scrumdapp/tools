"""Command line interface for pgroll-generator."""

from __future__ import annotations

import argparse
import json
import sys
import traceback
from pathlib import Path

from . import __version__
from .config import Config, load_config, render_default_config
from .errors import ConfigError, GenerationError, MigrationError, PgrollGenError, SourceError
from .extract import extract_schema
from .generate import (
    build_plan,
    print_plan,
    summarize_operations,
    write_plan,
)
from .migrations import next_version, render_filename, scan_migrations


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="pgrollgen",
        description=(
            "Generate pgroll migrations from Spring Data JPA / Hibernate entities."
        ),
    )
    parser.add_argument("--version", action="version", version=__version__)
    _add_common(parser)
    subparsers = parser.add_subparsers(dest="command", required=True)

    generate = subparsers.add_parser(
        "generate",
        help="generate the next pgroll migration(s)",
        description="Generate the next pgroll migration(s) from the current entities.",
    )
    _add_common(generate, suppress=True)
    generate.add_argument(
        "--check",
        action="store_true",
        help="do not write anything; exit 1 when changes are pending",
    )
    generate.add_argument(
        "--dry-run",
        action="store_true",
        help="print the migration(s) instead of writing them",
    )
    generate.add_argument(
        "--name",
        metavar="NAME",
        help="override the generated migration name (slugified)",
    )
    generate.add_argument(
        "--allow-drops",
        action="store_true",
        help="force dropping tables/columns/sequences for this run, "
        "even when disabled in the config",
    )
    generate.add_argument(
        "--json",
        action="store_true",
        help="print a machine-readable summary",
    )

    status = subparsers.add_parser(
        "status",
        help="show pending schema changes against existing migrations",
    )
    _add_common(status, suppress=True)
    status.add_argument("--json", action="store_true", help="machine-readable output")

    init = subparsers.add_parser("init", help="write a pgrollgen.toml configuration file")
    _add_common(init, suppress=True)
    init.add_argument("--force", action="store_true", help="overwrite an existing config")

    models = subparsers.add_parser(
        "models",
        help="print the schema parsed from the JPA entities as JSON",
    )
    _add_common(models, suppress=True)

    return parser


def _add_common(parser: argparse.ArgumentParser, *, suppress: bool = False) -> None:
    default = argparse.SUPPRESS if suppress else None
    parser.add_argument(
        "--config",
        "-c",
        metavar="PATH",
        default=default,
        help="configuration file (default: pgrollgen.toml or pyproject.toml)",
    )
    parser.add_argument(
        "--root",
        metavar="PATH",
        default=default,
        help="project root (default: current directory or config directory)",
    )
    parser.add_argument(
        "--verbose",
        "-v",
        action="store_true",
        default=argparse.SUPPRESS if suppress else False,
        help="show a traceback for unexpected errors",
    )


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return _run(args)
    except PgrollGenError as exc:
        print(f"pgrollgen: error: {exc}", file=sys.stderr)
        if args.verbose:
            traceback.print_exc()
        return 2
    except KeyboardInterrupt:  # pragma: no cover
        print("pgrollgen: interrupted", file=sys.stderr)
        return 130
    except Exception as exc:  # pragma: no cover - defensive
        if args.verbose:
            traceback.print_exc()
        else:
            print(f"pgrollgen: unexpected error: {exc}", file=sys.stderr)
            print("Run with --verbose for a traceback.", file=sys.stderr)
        return 2


def _run(args: argparse.Namespace) -> int:
    if args.command == "init":
        return _cmd_init(args)
    config = load_config(args.config, args.root)
    if args.command == "generate":
        return _cmd_generate(config, args)
    if args.command == "status":
        return _cmd_status(config, args)
    if args.command == "models":
        return _cmd_models(config, args)
    raise ConfigError(f"unknown command: {args.command}")


def _cmd_init(args: argparse.Namespace) -> int:
    if args.config:
        path = Path(args.config).expanduser().resolve()
    else:
        root = Path(args.root).expanduser().resolve() if args.root else Path.cwd().resolve()
        path = root / "pgrollgen.toml"
    if path.suffix.lower() != ".toml":
        raise ConfigError(
            "pgrollgen init only writes TOML configuration; use a .toml path "
            f"or create the {path.suffix or '(extensionless)'} file manually"
        )
    if path.exists() and not args.force:
        raise ConfigError(f"{path} already exists; pass --force to overwrite it")
    # When only --config was given, put migrations/ next to that config file.
    root = Path(args.root).expanduser().resolve() if args.root else path.parent
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(render_default_config(), encoding="utf-8", newline="\n")
    migrations_dir = root / "migrations"
    migrations_dir.mkdir(parents=True, exist_ok=True)
    print(f"created {path}")
    print(f"created {migrations_dir}")
    print("Next: pgrollgen generate")
    return 0


def _cmd_generate(config: Config, args: argparse.Namespace) -> int:
    if args.allow_drops:
        config.migrations.allow_drop_table = True
        config.migrations.allow_drop_column = True
        config.migrations.allow_drop_sequence = True
    plan = build_plan(config, name=args.name)
    if args.check:
        if args.json:
            _print_json(
                {
                    "pending": plan.has_changes,
                    "files": [
                        {"version": item.version, "file": item.filename, "kind": item.kind}
                        for item in plan.files
                    ],
                    "operations": summarize_operations(plan),
                    "warnings": plan.warnings,
                }
            )
        else:
            print_plan(plan, dry_run=True)
        return 1 if plan.files else 0
    if args.dry_run:
        if args.json:
            _print_json(
                {
                    "dryRun": True,
                    "pending": plan.has_changes,
                    "files": [
                        {
                            "version": item.version,
                            "file": item.filename,
                            "kind": item.kind,
                            "content": item.content,
                        }
                        for item in plan.files
                    ],
                    "operations": summarize_operations(plan),
                    "warnings": plan.warnings,
                }
            )
        else:
            print_plan(plan, dry_run=True)
        return 0
    written = write_plan(config, plan)
    if args.json:
        _print_json(
            {
                "written": [str(path) for path in written],
                "warnings": plan.warnings,
                "operations": summarize_operations(plan),
            }
        )
        return 0
    print_plan(plan, dry_run=False)
    return 0


def _cmd_status(config: Config, args: argparse.Namespace) -> int:
    files: list = []
    scan_warnings: list[str] = []
    extraction = None
    plan = None
    pending: list[str] = []
    warnings: list[str] = []
    error: str | None = None
    scan_error: Exception | None = None

    try:
        files, scan_warnings = scan_migrations(config)
        extraction = extract_schema(config)
        plan = build_plan(
            config,
            files=files,
            extraction=extraction,
            extra_warnings=scan_warnings,
        )
        warnings = plan.warnings
        pending = summarize_operations(plan)
    except (ConfigError, GenerationError, MigrationError, SourceError) as exc:
        error = str(exc)
        warnings = list(scan_warnings)
        if extraction is not None:
            warnings.extend(extraction.warnings)
        else:
            scan_error = exc

    # Preserve the historical text-mode behaviour: scan/extract failures go to
    # stderr with exit code 2, while --json always emits a structured document.
    if scan_error is not None and not args.json:
        raise scan_error

    last_version = files[-1].version if files else None
    proposed_next = next_version(config, files)
    next_label = _next_migration_label(config, proposed_next)

    if args.json:
        _print_json(
            {
                "root": str(config.root),
                "config": str(config.config_path) if config.config_path else None,
                "migrationsDir": str(config.migrations_dir),
                "existingMigrations": len(files),
                "lastVersion": last_version,
                "nextVersion": proposed_next,
                "nextFile": next_label,
                "tables": len(extraction.schema.tables) if extraction else 0,
                "sequences": len(extraction.schema.sequences) if extraction else 0,
                "pending": pending,
                "error": error,
                "warnings": warnings,
            }
        )
        return 2 if error else 0

    print(f"root:        {config.root}")
    print(f"config:      {config.config_path or '(defaults)'}")
    print(
        f"source:      {len(config.source_paths())} root(s), "
        f"{len(extraction.schema.tables) if extraction else 0} "
        f"entit{'y' if extraction and len(extraction.schema.tables) == 1 else 'ies'}, "
        f"{len(extraction.schema.sequences) if extraction else 0} sequence(s)"
    )
    print(
        f"migrations:  {config.migrations_dir} "
        f"({len(files)} existing, next {next_label})"
    )
    if error:
        print(f"error:       {error}")
    elif pending:
        print(f"pending:     {len(pending)} change(s)")
        for line in pending:
            print(f"  - {line}")
    else:
        print("pending:     none")
    for warning in warnings:
        print(f"warning:     {warning}")
    return 2 if error else 0


def _next_migration_label(config: Config, version: int) -> str:
    default = "V{version:03d}__{name}.yaml"
    if config.migrations.filename == default:
        return f"V{version:03d}"
    filename = render_filename(config, version, "migration")
    return Path(filename).stem


def _cmd_models(config: Config, args: argparse.Namespace) -> int:
    extraction = extract_schema(config)
    _print_json(
        {
            "schema": extraction.schema.to_dict(),
            "warnings": extraction.warnings,
        }
    )
    return 0


def _print_json(value: object) -> None:
    print(json.dumps(value, indent=2, sort_keys=False))


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
