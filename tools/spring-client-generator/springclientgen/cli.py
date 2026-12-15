"""Command line interface for spring-client-generator."""

from __future__ import annotations

import argparse
import sys
import traceback
from pathlib import Path

from . import __version__
from .config import DEFAULT_CONFIG_NAME, STYLES, build_config, find_config, read_config_file, render_default_config
from .errors import ConfigError, SpringClientGenError
from .generate import apply_plan, build_api, plan_output, render

EXIT_OK = 0
EXIT_PENDING = 1
EXIT_ERROR = 2


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="springclientgen",
        description="Generate Spring (Kotlin) request services from an OpenAPI specification.",
    )
    parser.add_argument("--version", action="version", version=__version__)
    parser.add_argument(
        "-c",
        "--config",
        type=Path,
        help=f"configuration file (default: ./{DEFAULT_CONFIG_NAME} when present)",
    )
    parser.add_argument("--debug", action="store_true", help="show tracebacks for errors")
    subparsers = parser.add_subparsers(dest="command", required=True)

    generate = subparsers.add_parser(
        "generate",
        help="generate the Kotlin sources",
        description="Generate Kotlin models, request services and Spring configuration.",
    )
    generate.add_argument("-i", "--input", type=Path, help="OpenAPI document (YAML or JSON)")
    generate.add_argument("-o", "--output", type=Path, help="output source directory")
    generate.add_argument("-p", "--package", help="base Kotlin package")
    generate.add_argument("--model-package", help="package for models (default: <package>.model)")
    generate.add_argument("--api-package", help="package for services (default: <package>.api)")
    generate.add_argument("--style", choices=STYLES, help="kind of request service to generate")
    generate.add_argument("--name", help="client name for the configuration class and bean names")
    generate.add_argument(
        "--response-entity",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="return ResponseEntity<T> instead of the body",
    )
    generate.add_argument(
        "--configuration",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="generate a Spring @Configuration class",
    )
    generate.add_argument(
        "--check",
        action="store_true",
        help="write nothing; exit 1 when the generated sources are out of date",
    )
    generate.add_argument("--dry-run", action="store_true", help="print the changes instead of writing them")
    generate.add_argument("-q", "--quiet", action="store_true", help="only print errors")

    init = subparsers.add_parser(
        "init",
        help=f"write a starter {DEFAULT_CONFIG_NAME}",
        description=f"Write a commented starter {DEFAULT_CONFIG_NAME}.",
    )
    init.add_argument("--input", default="openapi.yaml", help="OpenAPI document to reference")
    init.add_argument("--force", action="store_true", help="overwrite an existing file")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        if args.command == "init":
            return _init(args)
        return _generate(args)
    except SpringClientGenError as exc:
        if args.debug:
            traceback.print_exc()
        print(f"error: {exc}", file=sys.stderr)
        return EXIT_ERROR


def _init(args: argparse.Namespace) -> int:
    path = args.config or Path(DEFAULT_CONFIG_NAME)
    if path.exists() and not args.force:
        raise ConfigError(f"{path} already exists (use --force to overwrite)")
    path.write_text(render_default_config(args.input), encoding="utf-8", newline="\n")
    print(f"wrote {path}")
    return EXIT_OK


def _generate(args: argparse.Namespace) -> int:
    config_path = args.config or find_config(Path.cwd())
    file_values = read_config_file(config_path) if config_path else {}
    overrides = {
        "input": args.input.resolve() if args.input else None,
        "output": args.output.resolve() if args.output else None,
        "package": args.package,
        "model_package": args.model_package,
        "api_package": args.api_package,
        "style": args.style,
        "name": args.name,
        "response_entity": args.response_entity,
        "configuration": args.configuration,
    }
    config = build_config(file_values, overrides)
    api = build_api(config)
    files = render(config, api)
    plan = plan_output(config, files)

    for warning in api.warnings:
        print(f"warning: {warning}", file=sys.stderr)

    if args.check:
        if plan.has_changes:
            for line in plan.summary():
                print(line)
            print(f"{len(plan.summary())} generated file(s) out of date; run 'springclientgen generate'")
            return EXIT_PENDING
        if not args.quiet:
            print(f"up to date: {len(files)} file(s)")
        return EXIT_OK

    if args.dry_run:
        for line in plan.summary():
            print(line)
        for path, content in sorted({**plan.created, **plan.updated}.items()):
            print(f"\n--- {path}\n{content}", end="")
        return EXIT_OK

    apply_plan(plan)
    if not args.quiet:
        for line in plan.summary():
            print(line)
        services = len(api.services)
        print(
            f"generated {len(api.models)} model(s) and {services} service(s) "
            f"({len(plan.created)} created, {len(plan.updated)} updated, "
            f"{len(plan.deleted)} deleted, {len(plan.unchanged)} unchanged)"
        )
    return EXIT_OK
