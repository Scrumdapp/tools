"""A tiny dependency-free YAML writer and loader for pgroll migration files."""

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


def _can_use_block_scalar(value: str) -> bool:
    """Block scalars are used for multi-line text that survives normalization."""

    if "\n" not in value or "\r" in value:
        return False
    return not any(
        ord(char) < 0x20 and char not in "\n\t" for char in value
    )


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
    if isinstance(value, str) and _can_use_block_scalar(value):
        header, content_lines = _block_scalar(value)
        lines.append(prefix + " " + header)
        for line in content_lines:
            lines.append(" " * (indent + 2) + line)
        return
    lines.append(prefix + " " + _scalar(value))


def _block_scalar(value: str) -> tuple[str, list[str]]:
    """Return the YAML block-scalar header and its content lines.

    Chooses a chomping indicator that preserves the exact number of trailing
    newlines and an explicit indentation indicator when the first non-empty
    line starts with a space, so leading whitespace survives a round trip.
    """

    trailing = len(value) - len(value.rstrip("\n"))
    if trailing == 0:
        chomp = "-"
    elif trailing == 1:
        chomp = ""
    else:
        chomp = "+"

    # `split("\n")` (not `splitlines()`) keeps `\r` and Unicode separators as
    # literal characters instead of silently turning them into `\n`.
    content_lines = value.split("\n")
    if value.endswith("\n"):
        # The final element is the split artefact from the terminating newline,
        # not an extra blank line.
        content_lines = content_lines[:-1]
    first_non_empty = next(
        (line for line in content_lines if line.strip()), ""
    )
    indent_indicator = "2" if first_non_empty.startswith(" ") else ""
    return f"|{indent_indicator}{chomp}", content_lines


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
        elif isinstance(first_value, str) and _can_use_block_scalar(first_value):
            header, content_lines = _block_scalar(first_value)
            lines.append(first_prefix + " " + header)
            for line in content_lines:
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
    # pgroll keys are all plain identifiers; keep them bare for readability,
    # but quote YAML reserved words (true, null, on, ...) so they stay strings.
    if (
        re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", value)
        and value.lower() not in _RESERVED
    ):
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
    # Non-printable control characters must always be quoted/escaped.
    if any(ord(char) < 0x20 or ord(char) == 0x7F for char in value):
        return False
    # Numbers and dates are safer quoted; pgroll expects strings anyway.
    if re.fullmatch(r"[-+]?(\d+(\.\d*)?|\.\d+)([eE][-+]?\d+)?", value):
        return False
    if re.fullmatch(r"[-+]?0[xX][0-9a-fA-F_]+", value):
        return False
    if re.fullmatch(r"[-+]?0[oO][0-7_]+", value):
        return False
    if re.fullmatch(r"[-+]?0[bB][01_]+", value):
        return False
    if re.fullmatch(r"[-+]?\d[\d_]*", value):
        return False
    if re.fullmatch(r"[-+]?\.(?:inf|Inf|INF|nan|NaN|NAN)", value):
        return False
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}([T ].*)?", value):
        return False
    return True


def _escape_double(value: str) -> str:
    escapes = {
        "\\": "\\\\",
        '"': '\\"',
        "\0": "\\0",
        "\a": "\\a",
        "\b": "\\b",
        "\t": "\\t",
        "\n": "\\n",
        "\v": "\\v",
        "\f": "\\f",
        "\r": "\\r",
        "\x1b": "\\e",
    }
    out: list[str] = []
    for char in value:
        if char in escapes:
            out.append(escapes[char])
        elif ord(char) < 0x20 or ord(char) == 0x7F:
            out.append(f"\\x{ord(char):02x}")
        else:
            out.append(char)
    return "".join(out)


def _quote(value: str) -> str:
    # Values containing line breaks, tabs or control characters must use YAML
    # double quotes (single quotes cannot represent them safely).
    if any(
        char in value for char in "\n\r\t\0"
    ) or any(ord(char) < 0x20 or ord(char) == 0x7F for char in value):
        return '"' + _escape_double(value) + '"'
    # Prefer double quotes when the value contains single quotes (common in SQL
    # literals) and double quotes are absent; this keeps `up: "''"` readable.
    if "'" in value and '"' not in value and "\\" not in value:
        return '"' + _escape_double(value) + '"'
    return "'" + value.replace("'", "''") + "'"


# ---------------------------------------------------------------------------
# Pure-Python YAML 1.2 loader (dependency-free)
# ---------------------------------------------------------------------------

_INT_RE = re.compile(r"^[-+]?[0-9]+$")
_OCT_RE = re.compile(r"^0o[0-7]+$")
_HEX_RE = re.compile(r"^0x[0-9a-fA-F]+$")
_FLOAT_RE = re.compile(
    r"^[-+]?(?:(?:\.[0-9]+|[0-9]+\.[0-9]*)(?:[eE][-+]?[0-9]+)?|[0-9]+[eE][-+]?[0-9]+)$"
)
_BLOCK_HEADER_RE = re.compile(r"^([|>])([+-]?[1-9]?|[1-9]?[+-]?)\s*(#.*)?$")


def load_yaml(text: str) -> Any:
    """Parse a YAML document using only the Python standard library.

    Supports the YAML 1.2 features used in pgroll migration and config files:
    block mappings and sequences, compact mappings inside sequences, same-indent
    sequences under mapping keys, flow mappings/sequences (single- and
    multi-line), literal and folded block scalars (``|``, ``|-``, ``|+``, ``>``,
    ``>-``, ``>+``), single- and double-quoted strings, comments and ``---`` /
    ``...`` document markers.
    """

    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    parser = _YamlParser(normalized)
    return parser.parse()


class _YamlParser:
    def __init__(self, text: str) -> None:
        self.lines: list[str] = text.split("\n")
        # Drop single trailing empty split artifact from trailing newline.
        if self.lines and self.lines[-1] == "":
            self.lines.pop()
        self.index: int = 0

    def parse(self) -> Any:
        self._skip_ignorable(allow_doc_start=True)
        if self.index >= len(self.lines):
            return None
        line = self.lines[self.index]
        if _is_doc_end(line):
            return None
        indent = _line_indent(line, self.index + 1)
        value = self._parse_block(indent)
        remaining = self._peek_significant()
        if remaining is not None:
            idx, _, raw = remaining
            raise ValueError(
                f"line {idx + 1}: unexpected content after the parsed document: "
                f"{raw.strip()!r}"
            )
        return value

    def _skip_ignorable(self, *, allow_doc_start: bool = False) -> None:
        while self.index < len(self.lines):
            raw = self.lines[self.index]
            stripped = raw.strip()
            if not stripped or stripped.startswith("#"):
                self.index += 1
                continue
            if allow_doc_start and _is_doc_start(raw):
                rest = raw[3:]
                if rest.strip() and not rest.lstrip().startswith("#"):
                    # `--- key: value` is a document marker plus inline content;
                    # keep the content instead of silently discarding it.
                    self.lines[self.index] = rest.lstrip(" \t")
                    break
                self.index += 1
                continue
            break

    def _peek_significant(self) -> tuple[int, int, str] | None:
        idx = self.index
        while idx < len(self.lines):
            raw = self.lines[idx]
            stripped = raw.strip()
            if not stripped or stripped.startswith("#"):
                idx += 1
                continue
            if _is_doc_end(raw):
                return None
            return idx, _line_indent(raw, idx + 1), raw
        return None

    def _parse_block(self, indent: int) -> Any:
        self._skip_ignorable()
        peek = self._peek_significant()
        if peek is None:
            return None
        idx, line_indent, raw = peek
        if line_indent < indent:
            return None
        content = raw[line_indent:]
        if _is_sequence_entry(content):
            return self._parse_sequence(line_indent)
        if _find_mapping_colon(content) is not None:
            return self._parse_mapping(line_indent)
        return self._parse_inline_value(content, line_indent, consume_line=True)

    def _parse_sequence(self, indent: int) -> list[Any]:
        items: list[Any] = []
        while True:
            self._skip_ignorable()
            peek = self._peek_significant()
            if peek is None:
                break
            idx, line_indent, raw = peek
            if line_indent != indent:
                break
            content = raw[line_indent:]
            if not _is_sequence_entry(content):
                break
            self.index = idx + 1
            after_dash = content[1:]
            if not after_dash.strip() or after_dash.lstrip().startswith("#"):
                next_peek = self._peek_significant()
                if next_peek is not None and next_peek[1] > indent:
                    items.append(self._parse_block(next_peek[1]))
                else:
                    items.append(None)
                continue
            spaces = len(after_dash) - len(after_dash.lstrip(" \t"))
            item_indent = indent + 1 + spaces
            item_content = after_dash[spaces:]
            items.append(self._parse_sequence_item(item_content, item_indent, indent))
        return items

    def _parse_sequence_item(
        self, content: str, item_indent: int, dash_indent: int
    ) -> Any:
        if _is_sequence_entry(content):
            # Compact nested sequence: `- - a`
            nested_after = content[1:]
            nested_items: list[Any] = []
            if not nested_after.strip() or nested_after.lstrip().startswith("#"):
                next_peek = self._peek_significant()
                if next_peek is not None and next_peek[1] > item_indent:
                    nested_items.append(self._parse_block(next_peek[1]))
                else:
                    nested_items.append(None)
            else:
                spaces = len(nested_after) - len(nested_after.lstrip(" \t"))
                nested_items.append(
                    self._parse_sequence_item(
                        nested_after[spaces:], item_indent + 1 + spaces, item_indent
                    )
                )
            while True:
                self._skip_ignorable()
                peek = self._peek_significant()
                if peek is None or peek[1] != item_indent:
                    break
                if not _is_sequence_entry(peek[2][item_indent:]):
                    break
                nested_items.extend(self._parse_sequence(item_indent))
            return nested_items

        colon = _find_mapping_colon(content)
        if colon is not None:
            mapping: dict[Any, Any] = {}
            key, val = self._parse_mapping_entry_from_content(
                content, colon, item_indent, parent_indent=item_indent
            )
            mapping[key] = val
            self._parse_mapping_into(mapping, item_indent)
            return mapping

        return self._parse_inline_value(content, dash_indent, consume_line=False)

    def _parse_mapping(self, indent: int) -> dict[Any, Any]:
        mapping: dict[Any, Any] = {}
        self._parse_mapping_into(mapping, indent)
        return mapping

    def _parse_mapping_into(self, mapping: dict[Any, Any], indent: int) -> None:
        while True:
            self._skip_ignorable()
            peek = self._peek_significant()
            if peek is None:
                break
            idx, line_indent, raw = peek
            if line_indent != indent:
                break
            content = raw[line_indent:]
            if _is_sequence_entry(content):
                break
            colon = _find_mapping_colon(content)
            if colon is None:
                raise ValueError(
                    f"line {idx + 1}: expected mapping entry 'key: value', got {content!r}"
                )
            self.index = idx + 1
            key, val = self._parse_mapping_entry_from_content(
                content, colon, indent, parent_indent=indent
            )
            mapping[key] = val

    def _parse_mapping_entry_from_content(
        self,
        content: str,
        colon: int,
        key_indent: int,
        *,
        parent_indent: int,
    ) -> tuple[Any, Any]:
        raw_key = content[:colon].strip()
        key = _parse_scalar_token(raw_key, self.index)
        rest = content[colon + 1 :].lstrip(" \t")
        if not rest or rest.startswith("#"):
            next_peek = self._peek_significant()
            if next_peek is None:
                return key, None
            next_indent = next_peek[1]
            if next_indent > key_indent:
                return key, self._parse_block(next_indent)
            if next_indent == key_indent and _is_sequence_entry(
                next_peek[2][next_indent:]
            ):
                return key, self._parse_sequence(next_indent)
            return key, None
        value = self._parse_inline_value(rest, parent_indent, consume_line=False)
        return key, value

    def _parse_inline_value(
        self, content: str, parent_indent: int, *, consume_line: bool
    ) -> Any:
        if consume_line:
            self.index += 1
        stripped = content.lstrip(" \t")
        if not stripped or stripped.startswith("#"):
            return None
        block_match = _BLOCK_HEADER_RE.match(stripped)
        if block_match:
            return self._parse_block_scalar(
                block_match.group(1), block_match.group(2), parent_indent
            )
        if stripped[0] in "[{":
            return self._parse_flow(stripped)
        if stripped[0] in "'\"":
            return self._parse_quoted_multiline(stripped)
        # Plain scalar (possibly spanning indented continuation lines).
        value_text = _strip_inline_comment(stripped).rstrip()
        parts = [value_text]
        while self.index < len(self.lines):
            raw = self.lines[self.index]
            if not raw.strip():
                break
            if raw.lstrip().startswith("#"):
                break
            next_indent = _line_indent(raw, self.index + 1)
            if next_indent <= parent_indent:
                break
            next_content = raw[next_indent:]
            if _is_sequence_entry(next_content) or _find_mapping_colon(next_content) is not None:
                break
            parts.append(_strip_inline_comment(next_content).rstrip())
            self.index += 1
        return _parse_plain_scalar(" ".join(parts))

    def _parse_block_scalar(
        self, style: str, indicator: str, parent_indent: int
    ) -> str:
        chomp = "clip"
        explicit_indent: int | None = None
        for ch in indicator:
            if ch == "-":
                chomp = "strip"
            elif ch == "+":
                chomp = "keep"
            elif ch.isdigit():
                explicit_indent = int(ch)

        content_indent: int | None = (
            parent_indent + explicit_indent if explicit_indent is not None else None
        )
        collected: list[tuple[bool, str]] = []  # (is_empty, raw_line)
        while self.index < len(self.lines):
            raw = self.lines[self.index]
            if not raw.strip():
                collected.append((True, raw))
                self.index += 1
                continue
            indent = _count_leading_spaces(raw)
            if content_indent is None:
                if indent <= parent_indent:
                    break
                content_indent = indent
            if indent < content_indent:
                break
            # `raw[content_indent:]` may legitimately start with a tab: only the
            # required indentation spaces are structural.
            collected.append((False, raw[content_indent:]))
            self.index += 1

        if content_indent is None:
            # All lines were empty or none belonged to this block.
            if chomp == "keep":
                return "\n" * len(collected)
            return ""

        # Count and trim trailing empty lines for chomping.
        trailing_empty = 0
        while collected and collected[-1][0]:
            collected.pop()
            trailing_empty += 1

        # Remaining empty lines inside the block become empty strings (or extra
        # spaces beyond content_indent if any).
        body_lines = [
            (line[content_indent:] if len(line) > content_indent else "")
            if is_empty
            else line
            for is_empty, line in collected
        ]

        if not body_lines:
            if chomp == "keep":
                return "\n" * trailing_empty
            return ""

        if style == "|":
            text = "\n".join(body_lines)
        else:
            # Folded scalar `>`.
            out: list[str] = []
            i = 0
            while i < len(body_lines):
                line = body_lines[i]
                if line == "":
                    out.append("\n")
                    i += 1
                    continue
                more_indented = line.startswith((" ", "\t"))
                if out:
                    prev = out[-1]
                    if prev.endswith("\n"):
                        out.append(line)
                    elif more_indented:
                        out.append("\n" + line)
                    else:
                        out.append(" " + line)
                else:
                    out.append(line)
                if more_indented:
                    out.append("\n")
                i += 1
            text = "".join(out).rstrip("\n")

        if chomp == "strip":
            return text
        if chomp == "keep":
            return text + "\n" * (1 + trailing_empty)
        return text + "\n"

    def _parse_flow(self, first_line: str) -> Any:
        # Collect lines until flow brackets are balanced (or EOF).
        chunks = [first_line]
        start_line = self.index
        while True:
            combined = "\n".join(chunks)
            reader = _FlowReader(combined, start_line)
            try:
                value = reader.read_value()
            except _IncompleteFlow:
                if self.index >= len(self.lines):
                    raise ValueError(
                        f"line {start_line}: unterminated flow collection"
                    ) from None
                chunks.append(self.lines[self.index])
                self.index += 1
                continue
            reader.skip_ws_and_comments()
            if not reader.at_end():
                raise ValueError(
                    f"line {start_line}: unexpected trailing content after flow collection: "
                    f"{combined[reader.pos:]!r}"
                )
            return value

    def _parse_quoted_multiline(self, first_line: str) -> str:
        quote = first_line[0]
        chunks = [first_line]
        start_line = self.index
        while True:
            combined = "\n".join(chunks)
            reader = _FlowReader(combined, start_line)
            try:
                value = reader.read_single_quoted() if quote == "'" else reader.read_double_quoted()
            except _IncompleteFlow:
                if self.index >= len(self.lines):
                    raise ValueError(
                        f"line {start_line}: unterminated quoted string"
                    ) from None
                chunks.append(self.lines[self.index])
                self.index += 1
                continue
            reader.skip_ws_and_comments()
            if not reader.at_end():
                raise ValueError(
                    f"line {start_line}: unexpected trailing content after quoted string: "
                    f"{combined[reader.pos:]!r}"
                )
            return value


class _IncompleteFlow(Exception):
    pass


class _FlowReader:
    def __init__(self, text: str, lineno: int) -> None:
        self.text = text
        self.pos = 0
        self.lineno = lineno

    def at_end(self) -> bool:
        return self.pos >= len(self.text)

    def skip_ws_and_comments(self) -> None:
        n = len(self.text)
        while self.pos < n:
            ch = self.text[self.pos]
            if ch in " \t\n\r":
                self.pos += 1
            elif ch == "#":
                while self.pos < n and self.text[self.pos] != "\n":
                    self.pos += 1
            else:
                break

    def read_value(self) -> Any:
        self.skip_ws_and_comments()
        if self.at_end():
            raise _IncompleteFlow()
        ch = self.text[self.pos]
        if ch == "[":
            return self._read_list()
        if ch == "{":
            return self._read_dict()
        if ch == "'":
            return self.read_single_quoted()
        if ch == '"':
            return self.read_double_quoted()
        return self._read_plain(stop_chars=",]}")

    def _read_list(self) -> list[Any]:
        self.pos += 1  # consume '['
        items: list[Any] = []
        while True:
            self.skip_ws_and_comments()
            if self.at_end():
                raise _IncompleteFlow()
            if self.text[self.pos] == "]":
                self.pos += 1
                return items
            items.append(self.read_value())
            self.skip_ws_and_comments()
            if self.at_end():
                raise _IncompleteFlow()
            ch = self.text[self.pos]
            if ch == ",":
                self.pos += 1
                continue
            if ch == "]":
                self.pos += 1
                return items
            raise ValueError(
                f"line {self.lineno}: expected ',' or ']' in flow sequence, got {ch!r}"
            )

    def _read_dict(self) -> dict[Any, Any]:
        self.pos += 1  # consume '{'
        mapping: dict[Any, Any] = {}
        while True:
            self.skip_ws_and_comments()
            if self.at_end():
                raise _IncompleteFlow()
            if self.text[self.pos] == "}":
                self.pos += 1
                return mapping
            ch = self.text[self.pos]
            if ch == "'":
                key: Any = self.read_single_quoted()
            elif ch == '"':
                key = self.read_double_quoted()
            else:
                key = self._read_plain(stop_chars=":,}")
            self.skip_ws_and_comments()
            if self.at_end():
                raise _IncompleteFlow()
            if self.text[self.pos] == ":":
                self.pos += 1
                self.skip_ws_and_comments()
                if self.at_end():
                    raise _IncompleteFlow()
                if self.text[self.pos] in ",}":
                    val: Any = None
                else:
                    val = self.read_value()
            else:
                val = None
            mapping[key] = val
            self.skip_ws_and_comments()
            if self.at_end():
                raise _IncompleteFlow()
            ch = self.text[self.pos]
            if ch == ",":
                self.pos += 1
                continue
            if ch == "}":
                self.pos += 1
                return mapping
            raise ValueError(
                f"line {self.lineno}: expected ',' or '}}' in flow mapping, got {ch!r}"
            )

    def read_single_quoted(self) -> str:
        self.pos += 1  # consume "'"
        out: list[str] = []
        n = len(self.text)
        while self.pos < n:
            ch = self.text[self.pos]
            if ch == "'":
                if self.pos + 1 < n and self.text[self.pos + 1] == "'":
                    out.append("'")
                    self.pos += 2
                    continue
                self.pos += 1
                return "".join(out)
            if ch == "\n":
                # Fold single newlines into space, preserve blank lines.
                self.pos += 1
                newlines = 1
                while self.pos < n and self.text[self.pos] in " \t\n":
                    if self.text[self.pos] == "\n":
                        newlines += 1
                    self.pos += 1
                out.append(" " if newlines == 1 else "\n" * (newlines - 1))
                continue
            out.append(ch)
            self.pos += 1
        raise _IncompleteFlow()

    def read_double_quoted(self) -> str:
        self.pos += 1  # consume '"'
        out: list[str] = []
        n = len(self.text)
        escapes = {
            "0": "\0",
            "a": "\a",
            "b": "\b",
            "t": "\t",
            "\t": "\t",
            "n": "\n",
            "v": "\v",
            "f": "\f",
            "r": "\r",
            "e": "\x1b",
            " ": " ",
            '"': '"',
            "/": "/",
            "\\": "\\",
        }
        while self.pos < n:
            ch = self.text[self.pos]
            if ch == '"':
                self.pos += 1
                return "".join(out)
            if ch == "\\":
                self.pos += 1
                if self.pos >= n:
                    raise _IncompleteFlow()
                esc = self.text[self.pos]
                self.pos += 1
                if esc == "\n":
                    while self.pos < n and self.text[self.pos] in " \t":
                        self.pos += 1
                elif esc in escapes:
                    out.append(escapes[esc])
                elif esc == "x" and self.pos + 2 <= n:
                    out.append(chr(int(self.text[self.pos : self.pos + 2], 16)))
                    self.pos += 2
                elif esc == "u" and self.pos + 4 <= n:
                    out.append(chr(int(self.text[self.pos : self.pos + 4], 16)))
                    self.pos += 4
                elif esc == "U" and self.pos + 8 <= n:
                    out.append(chr(int(self.text[self.pos : self.pos + 8], 16)))
                    self.pos += 8
                else:
                    raise ValueError(
                        f"line {self.lineno}: invalid escape sequence '\\{esc}'"
                    )
                continue
            if ch == "\n":
                self.pos += 1
                newlines = 1
                while self.pos < n and self.text[self.pos] in " \t\n":
                    if self.text[self.pos] == "\n":
                        newlines += 1
                    self.pos += 1
                out.append(" " if newlines == 1 else "\n" * (newlines - 1))
                continue
            out.append(ch)
            self.pos += 1
        raise _IncompleteFlow()

    def _read_plain(self, *, stop_chars: str) -> Any:
        start = self.pos
        n = len(self.text)
        while self.pos < n:
            ch = self.text[self.pos]
            if ch in stop_chars:
                if ch == ":":
                    # In flow context, ':' ends a key if followed by whitespace,
                    # flow delimiter, or end of string.
                    nxt = self.text[self.pos + 1] if self.pos + 1 < n else ""
                    if nxt in ("", " ", "\t", "\n", ",", "}", "]"):
                        break
                else:
                    break
            if ch == "#" and self.pos > start and self.text[self.pos - 1] in " \t":
                break
            if ch == "\n":
                break
            self.pos += 1
        token = self.text[start : self.pos].strip()
        return _parse_plain_scalar(token)


def _line_indent(line: str, lineno: int) -> int:
    indent = 0
    for ch in line:
        if ch == " ":
            indent += 1
        elif ch == "\t":
            raise ValueError(f"line {lineno}: tabs are not allowed for indentation")
        else:
            break
    return indent


def _count_leading_spaces(line: str) -> int:
    """Count indentation spaces without treating a later tab as indentation."""

    indent = 0
    for ch in line:
        if ch == " ":
            indent += 1
        else:
            break
    return indent


def _is_doc_start(line: str) -> bool:
    if not line.startswith("---"):
        return False
    rest = line[3:]
    return not rest or rest[0] in " \t#"


def _is_doc_end(line: str) -> bool:
    if not line.startswith("..."):
        return False
    rest = line[3:]
    return not rest or rest[0] in " \t#"


def _is_sequence_entry(content: str) -> bool:
    return content == "-" or (len(content) >= 2 and content[0] == "-" and content[1] in " \t")


def _find_mapping_colon(content: str) -> int | None:
    """Return the index of the mapping key/value ``:`` separator, or ``None``."""

    if not content:
        return None
    if content[0] in "[{":
        return None
    # Quotes are only special at the very start of a scalar.  An apostrophe in
    # an unquoted plain scalar (`don't`) must not start quote mode.
    quote: str | None = content[0] if content[0] in "'\"" else None
    i = 1 if quote else 0
    n = len(content)
    while i < n:
        ch = content[i]
        if quote:
            if quote == "'":
                if ch == "'":
                    if i + 1 < n and content[i + 1] == "'":
                        i += 2
                        continue
                    quote = None
            else:
                if ch == "\\":
                    i += 2
                    continue
                if ch == '"':
                    quote = None
            i += 1
            continue
        if ch == "#" and (i == 0 or content[i - 1] in " \t"):
            return None
        elif ch == ":":
            if i + 1 == n or content[i + 1] in " \t":
                return i
        i += 1
    return None


def _strip_inline_comment(text: str) -> str:
    n = len(text)
    start = 0
    while start < n and text[start] in " \t":
        start += 1
    # As with mapping keys, quotes are only special at the start of the scalar.
    quote: str | None = text[start] if start < n and text[start] in "'\"" else None
    i = start + 1 if quote else 0
    while i < n:
        ch = text[i]
        if quote:
            if quote == "'":
                if ch == "'":
                    if i + 1 < n and text[i + 1] == "'":
                        i += 2
                        continue
                    quote = None
            else:
                if ch == "\\":
                    i += 2
                    continue
                if ch == '"':
                    quote = None
            i += 1
            continue
        if ch == "#" and (i == 0 or text[i - 1] in " \t"):
            return text[:i]
        i += 1
    return text


def _parse_scalar_token(token: str, lineno: int) -> Any:
    if not token:
        return None
    if token[0] == "'":
        reader = _FlowReader(token, lineno)
        val = reader.read_single_quoted()
        return val
    if token[0] == '"':
        reader = _FlowReader(token, lineno)
        val = reader.read_double_quoted()
        return val
    return _parse_plain_scalar(token)


def _parse_plain_scalar(token: str) -> Any:
    if token in {"", "~", "null", "Null", "NULL"}:
        return None
    if token in {"true", "True", "TRUE"}:
        return True
    if token in {"false", "False", "FALSE"}:
        return False
    if _INT_RE.match(token):
        return int(token)
    if _OCT_RE.match(token):
        return int(token, 8)
    if _HEX_RE.match(token):
        return int(token, 16)
    if _FLOAT_RE.match(token):
        return float(token)
    return token

