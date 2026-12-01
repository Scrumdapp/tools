"""Command line interface for pgroll-generator."""

from __future__ import annotations

import argparse
import json
import sys
import traceback
from pathlib import Path

from . import __version__
from .config import Config, load_config, render_default_config
from .errors import ConfigError, GenerationError, LedgerError, PgrollGenError
from .extract import extract_schema
from .generate import (
    adopt as adopt_ledger,
    build_plan,
    print_plan,
    summarize_operations,
    write_plan,
)
from .ledger import Ledger
from .migrations import next_version, scan_migrations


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
    _add_common(generate)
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
        "--adopt-existing",
        action="store_true",
        help="baseline an existing migrations directory without a ledger first",
    )
    generate.add_argument(
        "--allow-drops",
        action="store_true",
        help="allow dropping tables/columns/sequences for this run",
    )
    generate.add_argument(
        "--json",
        action="store_true",
        help="print a machine-readable summary",
    )

    status = subparsers.add_parser(
        "status",
        help="show pending schema changes and ledger state",
    )
    _add_common(status)
    status.add_argument("--json", action="store_true", help="machine-readable output")

    adopt = subparsers.add_parser(
        "adopt",
        help="record the current entities as the baseline for an existing migrations dir",
    )
    _add_common(adopt)
    adopt.add_argument(
        "--force", action="store_true", help="replace an existing ledger"
    )

    init = subparsers.add_parser("init", help="write a pgrollgen.toml configuration file")
    _add_common(init)
    init.add_argument("--force", action="store_true", help="overwrite an existing config")

    models = subparsers.add_parser(
        "models",
        help="print the schema parsed from the JPA entities as JSON",
    )
    _add_common(models)

    return parser


def _add_common(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--config",
        "-c",
        metavar="PATH",
        help="configuration file (default: pgrollgen.toml or pyproject.toml)",
    )
    parser.add_argument(
        "--root",
        metavar="PATH",
        help="project root (default: current directory or config directory)",
    )
    parser.add_argument(
        "--verbose",
        "-v",
        action="store_true",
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
    if args.command == "adopt":
        return _cmd_adopt(config, args)
    if args.command == "models":
        return _cmd_models(config, args)
    raise ConfigError(f"unknown command: {args.command}")


def _cmd_init(args: argparse.Namespace) -> int:
    root = Path(args.root).expanduser().resolve() if args.root else Path.cwd().resolve()
    if args.config:
        path = Path(args.config).expanduser().resolve()
    else:
        path = root / "pgrollgen.toml"
    if path.exists() and not args.force:
        raise ConfigError(f"{path} already exists; pass --force to overwrite it")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(render_default_config(), encoding="utf-8", newline="\n")
    (root / "migrations").mkdir(exist_ok=True)
    print(f"created {path}")
    print(f"created {root / 'migrations'}")
    print("Next: pgrollgen generate")
    return 0


def _cmd_generate(config: Config, args: argparse.Namespace) -> int:
    if args.allow_drops:
        config.migrations.allow_drop_table = True
        config.migrations.allow_drop_column = True
        config.migrations.allow_drop_sequence = True
    plan = build_plan(
        config,
        allow_adopt_existing=args.adopt_existing,
        name=args.name,
    )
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
        print_plan(plan, dry_run=True)
        return 0
    written = write_plan(config, plan)
    if args.json:
        _print_json(
            {
                "written": [str(path) for path in written],
                "adopted": plan.adopted,
                "warnings": plan.warnings,
                "operations": summarize_operations(plan),
            }
        )
        return 0
    print_plan(plan, dry_run=False)
    if written:
        print("ledger: " + str(config.ledger_path))
    return 0


def _cmd_status(config: Config, args: argparse.Namespace) -> int:
    files, scan_warnings = scan_migrations(config)
    ledger = Ledger.load(config.ledger_path)
    extraction = extract_schema(config)
    warnings = list(scan_warnings) + list(extraction.warnings)
    proposed_next = next_version(
        config, files, ledger.last_version if ledger else 0
    )
    pending: list[str] = []
    error: str | None = None

    if ledger is None and files:
        error = (
            f"{len(files)} existing migration(s) found without a ledger; run "
            "`pgrollgen adopt` to baseline them"
        )
    elif ledger is not None:
        try:
            plan = build_plan(config)
            pending = summarize_operations(plan)
            warnings = plan.warnings
        except GenerationError as exc:
            error = str(exc)
    else:
        plan = build_plan(config)
        pending = summarize_operations(plan)
        warnings = plan.warnings

    if args.json:
        _print_json(
            {
                "root": str(config.root),
                "config": str(config.config_path) if config.config_path else None,
                "migrationsDir": str(config.migrations_dir),
                "existingMigrations": len(files),
                "nextVersion": proposed_next,
                "ledger": str(config.ledger_path) if ledger else None,
                "lastVersion": ledger.last_version if ledger else None,
                "tables": len(extraction.schema.tables),
                "sequences": len(extraction.schema.sequences),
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
        f"{len(extraction.schema.tables)} entit{'y' if len(extraction.schema.tables) == 1 else 'ies'}, "
        f"{len(extraction.schema.sequences)} sequence(s)"
    )
    print(
        f"migrations:  {config.migrations_dir} "
        f"({len(files)} existing, next V{proposed_next:03d})"
    )
    if ledger is None:
        print("ledger:      missing")
    else:
        print(f"ledger:      {config.ledger_path} (last V{ledger.last_version:03d})")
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


def _cmd_adopt(config: Config, args: argparse.Namespace) -> int:
    ledger = adopt_ledger(config, force=args.force)
    print(
        f"adopted {len(ledger.migrations)} migration(s) at version "
        f"V{ledger.last_version:03d}"
    )
    print(f"ledger: {config.ledger_path}")
    print(f"tables: {len(ledger.schema.tables)}, sequences: {len(ledger.schema.sequences)}")
    print("Next: pgrollgen generate")
    return 0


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
