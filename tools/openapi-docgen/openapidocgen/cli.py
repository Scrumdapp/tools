"""Command line interface for openapi-docgen."""

from __future__ import annotations

import argparse
import datetime as dt
import json
import sys
from dataclasses import dataclass, field
from pathlib import Path

from . import __version__
from .config import (
    DEFAULT_CONFIG_NAME,
    Config,
    ServiceConfig,
    load_config,
    render_default_config,
)
from .document import merge_document
from .errors import ConfigError, DocgenError
from .extract import Options, extract
from .spec import load_spec


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="openapi-docgen",
        description="Generate Scrumdapp API documentation (Obsidian markdown) from OpenAPI specs.",
    )
    parser.add_argument("--version", action="version", version=__version__)
    sub = parser.add_subparsers(dest="command", required=True)

    gen = sub.add_parser(
        "generate",
        help="generate or update the documentation files",
        description=(
            "Generate or update documentation files. Pass a SPEC (file, URL or '-') "
            "for one service, or omit it to generate every [[service]] in the config."
        ),
    )
    gen.add_argument("spec", nargs="?", help="OpenAPI spec: JSON/YAML file, http(s) URL or '-'")
    gen.add_argument("-c", "--config", type=Path, help=f"config file (default: ./{DEFAULT_CONFIG_NAME} if present)")
    gen.add_argument("-o", "--output", type=Path, help="Api folder of the docs vault")
    gen.add_argument("-s", "--service", help="service folder name, e.g. 'Checkpoint service'")
    gen.add_argument("--base-url", help="prefix for example requests (default https://scrumd.app/api)")
    gen.add_argument("--strip-prefix", help="remove this prefix from every path, e.g. /api")
    gen.add_argument("--author", help="Auteur(s) for newly created files")
    gen.add_argument(
        "--file", action="append", default=[], metavar="TAG=NAME",
        help="write operations tagged TAG to NAME.md (repeatable)",
    )
    gen.add_argument("--no-default-status-codes", action="store_true",
                     help="do not add the standard 401/403/500/503 rows")
    gen.add_argument("--exclude-deprecated", action="store_true", help="skip deprecated operations")
    gen.add_argument("--prune", action="store_true",
                     help="remove documented endpoints that are not in the spec")
    gen.add_argument("--sort", action="store_true",
                     help="reorder all endpoints in CRUD order (default: keep the existing order)")
    gen.add_argument("--date", help="date for the properties (YYYY-MM-DD, default today)")
    mode = gen.add_mutually_exclusive_group()
    mode.add_argument("--check", action="store_true",
                      help="write nothing; exit 1 when the docs are out of date")
    mode.add_argument("--dry-run", action="store_true", help="print the files instead of writing them")
    gen.add_argument("--json", action="store_true", help="machine-readable summary")

    init = sub.add_parser("init", help=f"write a {DEFAULT_CONFIG_NAME}")
    init.add_argument("-c", "--config", type=Path, default=Path(DEFAULT_CONFIG_NAME))
    init.add_argument("--force", action="store_true", help="overwrite an existing config")
    return parser


@dataclass
class FileReport:
    path: Path
    status: str  # created | updated | unchanged
    added: list[str] = field(default_factory=list)
    updated: list[str] = field(default_factory=list)
    kept: list[str] = field(default_factory=list)
    removed: list[str] = field(default_factory=list)
    text: str = ""


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        if args.command == "init":
            return cmd_init(args)
        return cmd_generate(args)
    except DocgenError as exc:
        print(f"openapi-docgen: error: {exc}", file=sys.stderr)
        return 2


def cmd_init(args: argparse.Namespace) -> int:
    path: Path = args.config
    if path.exists() and not args.force:
        raise ConfigError(f"{path} already exists (use --force to overwrite)")
    path.write_text(render_default_config(), encoding="utf-8")
    print(f"wrote {path}")
    return 0


def resolve_config(args: argparse.Namespace) -> Config:
    config_path = args.config
    if config_path is None and Path(DEFAULT_CONFIG_NAME).is_file():
        config_path = Path(DEFAULT_CONFIG_NAME)
    config = load_config(config_path) if config_path is not None else Config(base_dir=Path.cwd())

    if args.output is not None:
        config.output = args.output
    elif config_path is None:
        raise ConfigError("no output folder: pass --output or use a config file")
    if args.base_url is not None:
        config.base_url = args.base_url
    if args.author is not None:
        config.author = args.author
    if args.no_default_status_codes:
        config.default_status_codes = False
    if args.exclude_deprecated:
        config.include_deprecated = False
    if args.prune:
        config.prune = True
    if args.sort:
        config.sort = True

    files = {}
    for item in args.file:
        tag, sep, name = item.partition("=")
        if not sep or not tag.strip() or not name.strip():
            raise ConfigError(f"--file expects TAG=NAME, got {item!r}")
        files[tag.strip()] = name.strip()

    if args.spec is not None:
        # A spec on the command line replaces the configured services, but
        # inherits the matching service's settings when the spec is the same.
        base = next((s for s in config.services if s.spec == args.spec), None)
        service = ServiceConfig(
            spec=args.spec,
            name=base.name if base else None,
            base_url=base.base_url if base else None,
            strip_prefix=base.strip_prefix if base else "",
            files=dict(base.files) if base else {},
            default_status_codes=base.default_status_codes if base else None,
        )
        config.services = [service]
        config.base_dir = Path.cwd() if base is None else config.base_dir
    elif not config.services:
        raise ConfigError("no spec given and the config has no [[service]] entries")

    for service in config.services:
        if args.service is not None:
            if len(config.services) > 1:
                raise ConfigError("--service only works with a single spec")
            service.name = args.service
        if args.strip_prefix is not None:
            service.strip_prefix = args.strip_prefix
        service.files.update(files)
    return config


def cmd_generate(args: argparse.Namespace) -> int:
    config = resolve_config(args)
    date = args.date or dt.date.today().isoformat()
    try:
        dt.date.fromisoformat(date)
    except ValueError as exc:
        raise ConfigError(f"--date must be YYYY-MM-DD, got {date!r}") from exc

    reports: list[FileReport] = []
    for service in config.services:
        reports.extend(generate_service(config, service, date))

    changed = [r for r in reports if r.status != "unchanged"]
    if args.dry_run:
        for report in changed:
            print(f"===== {report.path} ({report.status})")
            print(report.text, end="")
    elif not args.check:
        for report in changed:
            report.path.parent.mkdir(parents=True, exist_ok=True)
            report.path.write_text(report.text, encoding="utf-8", newline="\n")

    if args.json:
        print(json.dumps([
            {
                "path": str(r.path), "status": r.status, "added": r.added,
                "updated": r.updated, "kept": r.kept, "removed": r.removed,
            }
            for r in reports
        ], indent=2))
    else:
        print_summary(reports, check=args.check, out=sys.stderr if args.dry_run else sys.stdout)

    if args.check and changed:
        return 1
    return 0


def generate_service(config: Config, service: ServiceConfig, date: str) -> list[FileReport]:
    spec = load_spec(service.spec, config.base_dir)
    options = Options(
        service=service.name,
        base_url=service.base_url or config.base_url,
        strip_prefix=service.strip_prefix,
        file_names=service.files,
        default_status_codes=(
            config.default_status_codes
            if service.default_status_codes is None
            else service.default_status_codes
        ),
        include_deprecated=config.include_deprecated,
    )
    reports = []
    for doc in extract(spec, options):
        path = config.output / doc.service / f"{doc.name}.md"
        existing = path.read_text(encoding="utf-8") if path.is_file() else None
        merged = merge_document(
            doc.endpoints, existing, date=date, author=config.author,
            prune=config.prune, sort=config.sort,
        )
        if existing is None:
            status = "created"
        elif existing.replace("\r\n", "\n") == merged.text:
            status = "unchanged"
        else:
            status = "updated"
        reports.append(FileReport(
            path=path, status=status, added=merged.added, updated=merged.updated,
            kept=merged.kept, removed=merged.removed, text=merged.text,
        ))
    return reports


def print_summary(reports: list[FileReport], *, check: bool, out) -> None:
    verb = {"created": "would create", "updated": "would update"} if check else {}
    for r in reports:
        status = verb.get(r.status, r.status)
        print(f"{status:>12}  {r.path}", file=out)
        for label, items in (("+", r.added), ("~", r.updated), ("-", r.removed)):
            for item in items:
                print(f"{'':>14}{label} {item}", file=out)
        for item in r.kept:
            print(f"{'':>14}! {item} (documented, not in spec; kept)", file=out)
