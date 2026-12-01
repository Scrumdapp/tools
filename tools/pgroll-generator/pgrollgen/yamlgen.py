"""A tiny deterministic YAML writer for pgroll migration files."""

from __future__ import annotations

import re
from typing import Any


_RESERVED = {
    "null",
    "true",
    "false",
    "yes",
    "no",
    "on",
    "off",
    "~",
    "y",
    "n",
}


def dump_migration(operations: list[dict[str, Any]]) -> str:
    """Serialise one pgroll migration in the checkpoint-service style."""

    return dump_yaml({"operations": operations})


def dump_yaml(data: Any) -> str:
    lines: list[str] = []
    _emit(data, 0, lines)
    return "\n".join(lines) + "\n"


def _emit(value: Any, indent: int, lines: list[str]) -> None:
    if isinstance(value, dict):
        for key, item in value.items():
            _emit_mapping_entry(str(key), item, indent, lines)
        return
    if isinstance(value, list):
        for item in value:
            _emit_list_item(item, indent, lines)
        return
    lines.append(" " * indent + _scalar(value))


def _emit_mapping_entry(key: str, value: Any, indent: int, lines: list[str]) -> None:
    prefix = " " * indent + f"{_key(key)}:"
    if isinstance(value, dict):
        if not value:
            lines.append(prefix + " {}")
        else:
            lines.append(prefix)
            _emit(value, indent + 2, lines)
        return
    if isinstance(value, list):
        if not value:
            lines.append(prefix + " []")
        else:
            lines.append(prefix)
            _emit(value, indent + 2, lines)
        return
    if isinstance(value, str) and "\n" in value:
        lines.append(prefix + " |")
        for line in value.splitlines():
            lines.append(" " * (indent + 2) + line)
        if not value.endswith("\n"):
            # `|` preserves a trailing newline; SQL statements don't need one.
            pass
        return
    lines.append(prefix + " " + _scalar(value))


def _emit_list_item(value: Any, indent: int, lines: list[str]) -> None:
    if isinstance(value, dict):
        if not value:
            lines.append(" " * indent + "- {}")
            return
        items = list(value.items())
        first_key, first_value = items[0]
        first_prefix = " " * indent + f"- {_key(first_key)}:"
        if isinstance(first_value, dict):
            if not first_value:
                lines.append(first_prefix + " {}")
            else:
                lines.append(first_prefix)
                _emit(first_value, indent + 4, lines)
        elif isinstance(first_value, list):
            if not first_value:
                lines.append(first_prefix + " []")
            else:
                lines.append(first_prefix)
                _emit(first_value, indent + 4, lines)
        elif isinstance(first_value, str) and "\n" in first_value:
            lines.append(first_prefix + " |")
            for line in first_value.splitlines():
                lines.append(" " * (indent + 4) + line)
        else:
            lines.append(first_prefix + " " + _scalar(first_value))
        for key, item in items[1:]:
            _emit_mapping_entry(str(key), item, indent + 2, lines)
        return
    if isinstance(value, list):
        lines.append(" " * indent + "-")
        _emit(value, indent + 2, lines)
        return
    lines.append(" " * indent + "- " + _scalar(value))


def _key(value: str) -> str:
    # pgroll keys are all plain identifiers; keep them bare for readability.
    if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", value):
        return value
    return _quote(value)


def _scalar(value: Any) -> str:
    if value is None:
        return "null"
    if value is True:
        return "true"
    if value is False:
        return "false"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        return repr(value)
    if not isinstance(value, str):
        return _quote(str(value))
    if _is_plain_safe(value):
        return value
    return _quote(value)


def _is_plain_safe(value: str) -> bool:
    if value == "" or value != value.strip():
        return False
    if value.lower() in _RESERVED:
        return False
    if value[0] in "-?:,[]{}#&*!|>'\"%@`":
        return False
    if value.startswith("---") or value.startswith("..."):
        return False
    if "\n" in value or "\r" in value or "\t" in value:
        return False
    if ": " in value or " #" in value or value.endswith(":"):
        return False
    # Numbers and dates are safer quoted; pgroll expects strings anyway.
    if re.fullmatch(r"[-+]?(\d+(\.\d*)?|\.\d+)([eE][-+]?\d+)?", value):
        return False
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}([T ].*)?", value):
        return False
    return True


def _quote(value: str) -> str:
    # Prefer double quotes when the value contains single quotes (common in SQL
    # literals) and double quotes are absent; this keeps `up: "''"` readable.
    if "'" in value and '"' not in value and "\\" not in value:
        return '"' + value.replace("\n", "\\n") + '"'
    return "'" + value.replace("'", "''") + "'"
