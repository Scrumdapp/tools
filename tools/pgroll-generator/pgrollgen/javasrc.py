"""A small, dependency-free Java/Kotlin source reader.

The reader understands enough of both languages to extract JPA entity
declarations: classes, annotations (including nested annotations and arrays),
fields, Kotlin properties and getters.  It is not a compiler; it deliberately
ignores method bodies and initialisers.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field as dc_field
from pathlib import Path
from typing import Any


# ---------------------------------------------------------------------------
# Tokens and lexer
# ---------------------------------------------------------------------------

_MULTI_SYMBOLS = (
    "...",
    "::",
    "->",
    "?.",
    "!!",
    "==",
    "!=",
    "<=",
    ">=",
    "&&",
    "||",
    "+=",
    "-=",
    "*=",
    "/=",
    "=>",
    "..",
)


@dataclass(frozen=True)
class Token:
    kind: str
    value: str
    line: int

    def __repr__(self) -> str:  # pragma: no cover - debug helper
        return f"Token({self.kind}, {self.value!r}, line={self.line})"


def tokenize(text: str, *, kotlin: bool = False) -> list[Token]:
    tokens: list[Token] = []
    i = 0
    line = 1
    length = len(text)

    def add(kind: str, value: str, token_line: int = line) -> None:
        tokens.append(Token(kind, value, token_line))

    while i < length:
        char = text[i]

        # whitespace
        if char in " \t\r\f":
            i += 1
            continue
        if char == "\n":
            if kotlin:
                add("NEWLINE", "\n", line)
            line += 1
            i += 1
            continue

        # comments
        if char == "/" and i + 1 < length and text[i + 1] == "/":
            i += 2
            while i < length and text[i] != "\n":
                i += 1
            continue
        if char == "/" and i + 1 < length and text[i + 1] == "*":
            start_line = line
            i += 2
            depth = 1
            while i < length and depth:
                if kotlin and text.startswith("/*", i):
                    depth += 1
                    i += 2
                    continue
                if text.startswith("*/", i):
                    depth -= 1
                    i += 2
                    continue
                if text[i] == "\n":
                    line += 1
                i += 1
            if kotlin and line > start_line:
                add("NEWLINE", "\n", line)
            continue

        # strings
        if text.startswith('"""', i):
            start_line = line
            i += 3
            value_chars: list[str] = []
            while i < length and not text.startswith('"""', i):
                if text[i] == "\n":
                    line += 1
                value_chars.append(text[i])
                i += 1
            i += 3 if i < length else 0
            add("STRING", "".join(value_chars), start_line)
            continue
        if char == '"':
            start_line = line
            i += 1
            value_chars = []
            while i < length and text[i] != '"':
                if text[i] == "\\" and i + 1 < length:
                    chunk, consumed = _escape_chunk(text, i)
                    value_chars.append(_unescape(chunk))
                    i += consumed
                    continue
                if text[i] == "\n":
                    line += 1
                value_chars.append(text[i])
                i += 1
            i += 1 if i < length else 0
            add("STRING", "".join(value_chars), start_line)
            continue
        if char == "'":
            start_line = line
            i += 1
            value_chars = []
            while i < length and text[i] != "'":
                if text[i] == "\\" and i + 1 < length:
                    chunk, consumed = _escape_chunk(text, i)
                    value_chars.append(_unescape(chunk))
                    i += consumed
                    continue
                value_chars.append(text[i])
                i += 1
            i += 1 if i < length else 0
            add("CHAR", "".join(value_chars), start_line)
            continue

        # Kotlin backtick identifiers
        if kotlin and char == "`":
            start_line = line
            i += 1
            start = i
            while i < length and text[i] != "`":
                i += 1
            add("IDENT", text[start:i], start_line)
            i += 1
            continue

        # numbers
        if char.isdigit() or (char == "." and i + 1 < length and text[i + 1].isdigit()):
            start = i
            i += 1
            while i < length and (
                text[i].isalnum() or text[i] in "._" or
                (text[i] in "+-" and i > start and text[i - 1] in "eE")
            ):
                i += 1
            add("NUMBER", text[start:i])
            continue

        # identifiers
        if char.isalpha() or char in "_$":
            start = i
            i += 1
            while i < length and (text[i].isalnum() or text[i] in "_$"):
                i += 1
            add("IDENT", text[start:i])
            continue

        # symbols
        matched = False
        for symbol in _MULTI_SYMBOLS:
            if text.startswith(symbol, i):
                add("SYMBOL", symbol)
                i += len(symbol)
                matched = True
                break
        if matched:
            continue
        add("SYMBOL", char)
        i += 1

    tokens.append(Token("EOF", "", line))
    return tokens


def _escape_chunk(text: str, index: int) -> tuple[str, int]:
    """Return (escape sequence, consumed chars) at *index* (a backslash)."""

    if index + 1 >= len(text):
        return "\\", 1
    if text[index + 1] == "u" and index + 5 < len(text):
        return text[index : index + 6], 6
    return text[index : index + 2], 2


def _unescape(raw: str) -> str:
    mapping = {
        "\\n": "\n",
        "\\r": "\r",
        "\\t": "\t",
        "\\b": "\b",
        "\\f": "\f",
        '\\"': '"',
        "\\'": "'",
        "\\\\": "\\",
    }
    if raw in mapping:
        return mapping[raw]
    if raw.startswith("\\u") and len(raw) == 6:
        try:
            return chr(int(raw[2:], 16))
        except ValueError:
            return raw
    return raw[1:] if raw.startswith("\\") else raw


# ---------------------------------------------------------------------------
# Annotation values and declarations
# ---------------------------------------------------------------------------

@dataclass
class NameRef:
    text: str


@dataclass
class ClassRef:
    name: str


@dataclass
class RawExpr:
    text: str


@dataclass
class Annotation:
    name: str
    values: dict[str, Any] = dc_field(default_factory=dict)
    positional: list[Any] = dc_field(default_factory=list)
    use_site: str | None = None
    line: int = 0

    @property
    def simple_name(self) -> str:
        return self.name.rsplit(".", 1)[-1]

    def has(self, key: str) -> bool:
        return key in self.values or (key == "value" and bool(self.positional))

    def get(self, key: str, default: Any = None) -> Any:
        if key in self.values:
            return self.values[key]
        if key == "value":
            if len(self.positional) == 1:
                return self.positional[0]
            if len(self.positional) > 1:
                # Kotlin vararg annotations: @AttributeOverrides(A(...), B(...))
                return list(self.positional)
        return default

    def __repr__(self) -> str:  # pragma: no cover - debug helper
        return f"@{self.simple_name}({self.values}, {self.positional})"


@dataclass
class JavaField:
    name: str
    type: str
    annotations: list[Annotation] = dc_field(default_factory=list)
    modifiers: set[str] = dc_field(default_factory=set)
    line: int = 0
    kotlin: bool = False
    initializer: str | None = None


@dataclass
class JavaMethod:
    name: str
    return_type: str
    annotations: list[Annotation] = dc_field(default_factory=list)
    parameters: list[JavaField] = dc_field(default_factory=list)
    modifiers: set[str] = dc_field(default_factory=set)
    line: int = 0


@dataclass
class JavaType:
    kind: str
    name: str
    annotations: list[Annotation] = dc_field(default_factory=list)
    modifiers: set[str] = dc_field(default_factory=set)
    supertypes: list[str] = dc_field(default_factory=list)
    fields: list[JavaField] = dc_field(default_factory=list)
    methods: list[JavaMethod] = dc_field(default_factory=list)
    inner: list["JavaType"] = dc_field(default_factory=list)
    constructor_params: list[JavaField] = dc_field(default_factory=list)
    line: int = 0
    source: str | None = None
    package: str | None = None
    outer: str | None = None

    @property
    def qualified_name(self) -> str:
        parts: list[str] = []
        if self.package:
            parts.append(self.package)
        if self.outer:
            parts.append(self.outer)
        parts.append(self.name)
        return ".".join(part for part in parts if part)


JAVA_MODIFIERS = {
    "public",
    "private",
    "protected",
    "static",
    "final",
    "abstract",
    "sealed",
    "non-sealed",
    "strictfp",
    "default",
    "synchronized",
    "native",
    "transient",
    "volatile",
    "strictfp",
}

KOTLIN_MODIFIERS = {
    "public",
    "private",
    "protected",
    "internal",
    "open",
    "abstract",
    "final",
    "sealed",
    "data",
    "inline",
    "value",
    "override",
    "lateinit",
    "const",
    "suspend",
    "operator",
    "infix",
    "external",
    "tailrec",
    "vararg",
    "noinline",
    "crossinline",
    "reified",
    "actual",
    "expect",
    "inner",
    "open",
}


class SourceParser:
    def __init__(self, text: str, *, kotlin: bool, source: str | None = None):
        self.kotlin = kotlin
        self.source = source
        self.tokens = tokenize(text, kotlin=kotlin)
        if not kotlin:
            self.tokens = [t for t in self.tokens if t.kind != "NEWLINE"]
        self.i = 0
        self.package: str | None = None
        self._type_path: list[str] = []

    # -- token helpers ------------------------------------------------------

    def current(self) -> Token:
        return self.tokens[self.i]

    def token_at(self, offset: int) -> Token:
        index = min(self.i + offset, len(self.tokens) - 1)
        return self.tokens[index]

    def advance(self) -> Token:
        token = self.tokens[self.i]
        if token.kind != "EOF":
            self.i += 1
        return token

    def skip_newlines(self) -> None:
        if not self.kotlin:
            return
        while self.current().kind == "NEWLINE":
            self.i += 1

    def skip_separators(self) -> None:
        while True:
            token = self.current()
            if token.kind == "NEWLINE" or token.value == ";":
                self.i += 1
                continue
            break

    def expect(self, value: str) -> Token:
        token = self.current()
        if token.value != value:
            raise SyntaxError(
                f"{self._where()}: expected {value!r}, found {token.value!r}"
            )
        self.i += 1
        return token

    def _where(self) -> str:
        location = self.source or "<source>"
        return f"{location}:{self.current().line}"

    def _collect_prefix(self) -> tuple[list[Annotation], set[str]]:
        annotations: list[Annotation] = []
        modifiers: set[str] = set()
        while True:
            if self.kotlin:
                self.skip_newlines()
            token = self.current()
            if token.value == "@":
                annotations.extend(self._parse_annotation_list())
                continue
            if not self.kotlin and (
                token.value == "non"
                and self.token_at(1).value == "-"
                and self.token_at(2).value == "sealed"
            ):
                modifiers.add("non-sealed")
                self.i += 3
                continue
            if token.kind == "IDENT" and (
                token.value in (KOTLIN_MODIFIERS if self.kotlin else JAVA_MODIFIERS)
            ):
                modifiers.add(token.value)
                self.i += 1
                continue
            break
        return annotations, modifiers

    # -- annotation parsing -------------------------------------------------

    def _parse_annotation(self) -> Annotation:
        annotations = self._parse_annotation_list()
        if not annotations:
            raise SyntaxError(f"{self._where()}: expected an annotation")
        return annotations[0]

    def _parse_annotation_list(self) -> list[Annotation]:
        """Parse one annotation or a Kotlin grouped use-site annotation.

        ``@field:[Id Column(name = "x")]`` expands to two annotations that both
        carry ``use_site = "field"``.
        """

        line = self.current().line
        self.expect("@")
        use_site: str | None = None
        if self.current().kind == "IDENT" and self.token_at(1).value == ":":
            use_site = self.advance().value
            self.expect(":")
            if self.current().value == "[":
                self.i += 1
                grouped: list[Annotation] = []
                while True:
                    self.skip_newlines()
                    if self.current().value == "]":
                        self.i += 1
                        break
                    if self.current().kind == "EOF":
                        raise SyntaxError(
                            f"{self._where()}: unterminated grouped annotation"
                        )
                    if self.current().value == "@":
                        self.i += 1
                    if self.current().kind == "IDENT":
                        grouped.append(
                            self._parse_annotation_after_at(use_site)
                        )
                        continue
                    self.i += 1
                return grouped
        return [self._parse_annotation_after_at(use_site, line=line)]

    def _parse_annotation_after_at(
        self, use_site: str | None, *, line: int | None = None
    ) -> Annotation:
        if line is None:
            line = self.current().line
        name = self._parse_qualified_name()
        values: dict[str, Any] = {}
        positional: list[Any] = []
        if self.current().value == "(":
            values, positional = self._parse_arguments()
        return Annotation(
            name=name,
            values=values,
            positional=positional,
            use_site=use_site,
            line=line,
        )

    def _parse_qualified_name(self) -> str:
        parts: list[str] = []
        if self.current().kind != "IDENT":
            raise SyntaxError(
                f"{self._where()}: expected a name, found {self.current().value!r}"
            )
        parts.append(self.advance().value)
        while self.current().value == "." and self.token_at(1).kind == "IDENT":
            self.i += 1
            parts.append(self.advance().value)
        return ".".join(parts)

    def _parse_arguments(self) -> tuple[dict[str, Any], list[Any]]:
        values: dict[str, Any] = {}
        positional: list[Any] = []
        self.expect("(")
        while True:
            if self.kotlin:
                self.skip_newlines()
            if self.current().value == ")":
                self.i += 1
                break
            if self.current().kind == "EOF":
                raise SyntaxError(f"{self._where()}: unterminated annotation arguments")
            if (
                self.current().kind == "IDENT"
                and self.token_at(1).value == "="
                and self.token_at(2).value != "="
            ):
                key = self.advance().value
                self.expect("=")
                values[key] = self._parse_value()
            else:
                positional.append(self._parse_value())
            if self.kotlin:
                self.skip_newlines()
            if self.current().value == ",":
                self.i += 1
                continue
            if self.current().value == ")":
                self.i += 1
                break
            # JPA annotations occasionally omit commas in Kotlin arrays only;
            # anything else is malformed.  Be forgiving and stop.
            self.i += 1
        return values, positional

    def _parse_value(self) -> Any:
        if self.kotlin:
            self.skip_newlines()
        token = self.current()

        if token.value == "{":
            return self._parse_value_list("}", java_array=True)
        if token.value == "[":
            return self._parse_value_list("]", java_array=False)
        if token.value == "@":
            return self._parse_annotation()
        if token.value == "-" and self.token_at(1).kind == "NUMBER":
            self.i += 1
            return -_parse_number(self.advance().value)
        if token.kind == "STRING":
            self.i += 1
            parts = [token.value]
            while (
                self.current().value == "+"
                and self.token_at(1).kind in {"STRING", "CHAR"}
            ):
                self.i += 1
                parts.append(self.advance().value)
            return "".join(parts)
        if token.kind == "CHAR":
            self.i += 1
            return token.value
        if token.kind == "NUMBER":
            self.i += 1
            return _parse_number(token.value)
        if token.kind == "IDENT":
            text = self._parse_qualified_name()
            if text == "true":
                return True
            if text == "false":
                return False
            if text == "null":
                return None
            simple_name = text.rsplit(".", 1)[-1]
            if self.current().value == "<" and simple_name in {
                "arrayOf",
                "arrayOfNulls",
            }:
                self._skip_angle()
            if self.current().value == "." and self.token_at(1).value == "class":
                self.i += 2
                return ClassRef(text)
            if self.current().value == "::" and self.token_at(1).value == "class":
                self.i += 2
                return ClassRef(text)
            if self.current().value == "(":
                values, positional = self._parse_arguments()
                if simple_name in {
                    "arrayOf",
                    "arrayOfNulls",
                    "listOf",
                    "setOf",
                    "mutableListOf",
                    "mutableSetOf",
                }:
                    result: list[Any] = []
                    result.extend(positional)
                    return result
                return Annotation(name=text, values=values, positional=positional)
            return NameRef(text)
        if token.value == "(":
            # Parenthesised expression; capture it raw.
            start = self.i
            self._skip_balanced("(", ")")
            return RawExpr(render_tokens(self.tokens[start : self.i]))
        if token.kind == "EOF" or token.value in {",", ")", "}", "]"}:
            return RawExpr("")

        # Fallback: consume one token.
        self.i += 1
        return RawExpr(token.value)

    def _parse_value_list(self, closing: str, *, java_array: bool) -> list[Any]:
        opening = "{" if java_array else "["
        self.expect(opening)
        result: list[Any] = []
        while True:
            if self.kotlin:
                self.skip_newlines()
            if self.current().value == closing:
                self.i += 1
                break
            if self.current().kind == "EOF":
                raise SyntaxError(f"{self._where()}: unterminated array value")
            result.append(self._parse_value())
            if self.kotlin:
                self.skip_newlines()
            if self.current().value == ",":
                self.i += 1
                continue
            if self.current().value == closing:
                self.i += 1
                break
            # Be forgiving: skip an unexpected token.
            self.i += 1
        return result

    # -- structural helpers -------------------------------------------------

    def _skip_balanced(self, opening: str, closing: str) -> None:
        if self.current().value != opening:
            return
        depth = 0
        while True:
            token = self.current()
            if token.kind == "EOF":
                return
            if token.value == opening:
                depth += 1
            elif token.value == closing:
                depth -= 1
                self.i += 1
                if depth == 0:
                    return
                continue
            self.i += 1

    def _skip_block(self) -> None:
        self._skip_balanced("{", "}")

    def _find_type_body(self) -> int | None:
        """Find the opening brace of a type body from the current position."""

        angle = 0
        paren = 0
        bracket = 0
        while True:
            token = self.current()
            if token.kind == "EOF":
                return None
            value = token.value
            if value == "<":
                angle += 1
            elif value == ">":
                angle = max(0, angle - 1)
            elif value == "(":
                paren += 1
            elif value == ")":
                paren = max(0, paren - 1)
            elif value == "[":
                bracket += 1
            elif value == "]":
                bracket = max(0, bracket - 1)
            elif angle == 0 and paren == 0 and bracket == 0:
                if value == "{":
                    return self.i
                if value == ";":
                    return None
                if self.kotlin and token.kind == "NEWLINE":
                    # A Kotlin class body may start on the next line.  If the
                    # next significant token is `{`, keep looking; otherwise
                    # the declaration has no body.
                    lookahead = self.i + 1
                    while (
                        lookahead < len(self.tokens)
                        and self.tokens[lookahead].kind == "NEWLINE"
                    ):
                        lookahead += 1
                    if (
                        lookahead < len(self.tokens)
                        and self.tokens[lookahead].value == "{"
                    ):
                        self.i = lookahead
                        return self.i
                    return None
            self.i += 1

    # -- Java ---------------------------------------------------------------

    def parse_java(self) -> list[JavaType]:
        types: list[JavaType] = []
        while self.current().kind != "EOF":
            annotations, modifiers = self._collect_prefix()
            token = self.current()
            if token.value in {"class", "interface", "enum", "record"}:
                types.append(self._parse_java_type(annotations, modifiers))
            elif token.value == "package":
                self.i += 1
                self.package = self._parse_qualified_name()
                self._skip_to_semicolon()
            elif token.value in {"import"}:
                self._skip_to_semicolon()
            else:
                self.i += 1
        return types

    def _parse_java_type(
        self, annotations: list[Annotation], modifiers: set[str]
    ) -> JavaType:
        kind = self.advance().value
        line = self.current().line
        name = self.advance().value
        if self.current().value == "<":
            self._skip_angle()
        record_fields: list[JavaField] = []
        if kind == "record" and self.current().value == "(":
            self.i += 1
            record_fields = self._parse_java_parameters()
        supertypes: list[str] = []
        while self.current().value in {"extends", "implements", "permits"}:
            self.i += 1
            while True:
                if self.current().kind == "IDENT":
                    supertypes.append(self._parse_qualified_name())
                    # Generics are skipped *after* the qualified name.
                    if self.current().value == "<":
                        self._skip_angle()
                if self.current().value == ",":
                    self.i += 1
                    continue
                break

        outer = ".".join(self._type_path) if self._type_path else None
        body_index = self._find_type_body()
        fields: list[JavaField] = list(record_fields)
        methods: list[JavaMethod] = []
        inner: list[JavaType] = []
        if body_index is not None:
            self.i = body_index
            self._skip_block()
            # Reparse the body to collect members.
            self.i = body_index
            self.expect("{")
            self._type_path.append(name)
            try:
                self._parse_java_body(fields, methods, inner)
            finally:
                self._type_path.pop()
        return JavaType(
            kind=kind,
            name=name,
            annotations=annotations,
            modifiers=modifiers,
            supertypes=supertypes,
            fields=fields,
            methods=methods,
            inner=inner,
            line=line,
            source=self.source,
            package=self.package,
            outer=outer,
        )

    def _parse_java_body(
        self,
        fields: list[JavaField],
        methods: list[JavaMethod],
        inner: list[JavaType],
    ) -> None:
        while True:
            self.skip_newlines()
            if self.current().value == "}" or self.current().kind == "EOF":
                if self.current().value == "}":
                    self.i += 1
                return
            annotations, modifiers = self._collect_prefix()
            if self.current().value == "}":
                self.i += 1
                return
            if self.current().value in {"class", "interface", "enum", "record"}:
                inner.append(self._parse_java_type(annotations, modifiers))
                continue
            if self.current().value == ";":
                self.i += 1
                continue
            if self.current().value == "{":
                self._skip_block()
                continue

            start = self.i
            angle = 0
            bracket = 0
            stop = None
            while True:
                token = self.current()
                if token.kind == "EOF":
                    stop = "eof"
                    break
                value = token.value
                if value == "<":
                    angle += 1
                elif value == ">":
                    angle = max(0, angle - 1)
                elif value == "[":
                    bracket += 1
                elif value == "]":
                    bracket = max(0, bracket - 1)
                elif angle == 0 and bracket == 0:
                    if value in {"(", "=", ";", "{"}:
                        stop = value
                        break
                self.i += 1
            header = self.tokens[start : self.i]

            if stop == "(":
                name = _last_ident(header)
                self.i += 1  # (
                params = self._parse_java_parameters()
                # Skip throws and any other clause until body / semicolon.
                while (
                    self.current().value not in {"{", ";", "}"}
                    and self.current().kind != "EOF"
                ):
                    self.i += 1
                if self.current().value == "{":
                    self._skip_block()
                elif self.current().value == ";":
                    self.i += 1
                return_type = render_tokens(header[:-1]) if header else ""
                if name:
                    methods.append(
                        JavaMethod(
                            name=name,
                            return_type=return_type,
                            annotations=annotations,
                            parameters=params,
                            modifiers=modifiers,
                            line=header[0].line if header else 0,
                        )
                    )
                continue

            if stop == "eof":
                return

            if stop == "=":
                declaration = list(header) + self._collect_java_initializer_tokens()
                fields.extend(
                    _parse_java_field_declaration(
                        declaration, annotations, modifiers
                    )
                )
                continue

            if stop == ";":
                parsed_fields = _parse_java_field_header(header, annotations, modifiers)
                fields.extend(parsed_fields)
                self.i += 1
                continue

            # Unexpected token; make progress.
            if self.current().kind != "EOF":
                self.i += 1

    def _parse_java_parameters(self) -> list[JavaField]:
        params: list[JavaField] = []
        depth = 0
        start = self.i
        while True:
            token = self.current()
            if token.kind == "EOF":
                break
            if token.value == "(":
                depth += 1
            elif token.value == ")":
                if depth == 0:
                    break
                depth -= 1
            elif token.value == "," and depth == 0:
                params.append(_parse_parameter(self.tokens[start : self.i]))
                self.i += 1
                start = self.i
                continue
            self.i += 1
        if start != self.i:
            params.append(_parse_parameter(self.tokens[start : self.i]))
        if self.current().value == ")":
            self.i += 1
        return params

    def _skip_java_initializer(self) -> None:
        depth = 0
        while True:
            token = self.current()
            if token.kind == "EOF":
                return
            if token.value in {"(", "{", "["}:
                depth += 1
            elif token.value in {")", "}", "]"}:
                if depth == 0 and token.value == "}":
                    return
                depth = max(0, depth - 1)
            elif token.value == ";" and depth == 0:
                return
            self.i += 1

    def _collect_java_initializer_tokens(self) -> list[Token]:
        """Collect `= ...` through the terminating `;` for a field declaration."""

        tokens: list[Token] = []
        depth = 0
        while True:
            token = self.current()
            if token.kind == "EOF":
                return tokens
            value = token.value
            if value in {"(", "{", "[", "<"}:
                depth += 1
            elif value in {")", "}", "]", ">"}:
                if depth == 0 and value == "}":
                    return tokens
                depth = max(0, depth - 1)
            elif value == ";" and depth == 0:
                self.i += 1
                return tokens
            tokens.append(token)
            self.i += 1

    def _skip_to_semicolon(self) -> None:
        while self.current().kind != "EOF" and self.current().value != ";":
            self.i += 1
        if self.current().value == ";":
            self.i += 1

    def _skip_to_newline(self) -> None:
        while self.current().kind not in {"EOF", "NEWLINE"}:
            self.i += 1
        if self.current().kind == "NEWLINE":
            self.i += 1

    def _skip_angle(self) -> None:
        self._skip_balanced("<", ">")

    # -- Kotlin -------------------------------------------------------------

    def parse_kotlin(self) -> list[JavaType]:
        types: list[JavaType] = []
        while self.current().kind != "EOF":
            self.skip_newlines()
            annotations, modifiers = self._collect_prefix()
            token = self.current()
            if token.value == "package":
                self.i += 1
                self.package = self._parse_qualified_name()
                self._skip_to_newline()
                continue
            if token.value == "import":
                self._skip_to_newline()
                continue
            if token.value in {"class", "interface", "object"} or (
                token.value in {"enum", "annotation"}
                and self.token_at(1).value == "class"
            ):
                types.append(self._parse_kotlin_type(annotations, modifiers))
            elif token.value == "fun":
                self._skip_kotlin_function()
            else:
                if token.kind == "EOF":
                    break
                self.i += 1
        return types

    def _next_significant_index(self, start: int | None = None) -> int:
        index = self.i if start is None else start
        while index < len(self.tokens) and self.tokens[index].kind == "NEWLINE":
            index += 1
        return min(index, len(self.tokens) - 1)

    def _skip_token_group(self, index: int, opening: str, closing: str) -> int:
        if index >= len(self.tokens) or self.tokens[index].value != opening:
            return index
        depth = 0
        while index < len(self.tokens):
            value = self.tokens[index].value
            if value == opening:
                depth += 1
            elif value == closing:
                depth -= 1
                if depth == 0:
                    return index + 1
            index += 1
        return index

    def _modifier_starts_constructor(self, index: int) -> bool:
        while (
            index < len(self.tokens)
            and self.tokens[index].kind == "IDENT"
            and self.tokens[index].value in KOTLIN_MODIFIERS
        ):
            index += 1
        return (
            index < len(self.tokens)
            and self.tokens[index].value in {"constructor", "("}
        )

    def _annotation_belongs_to_constructor(self, start: int | None = None) -> bool:
        """Return whether the annotation at *start* is attached to a constructor.

        This prevents a class with no body (``class Marker``) from swallowing
        the ``@Entity`` annotation of the next declaration as a constructor
        annotation.
        """

        index = self.i if start is None else start
        if index >= len(self.tokens) or self.tokens[index].value != "@":
            return False
        index += 1
        # Use-site target, including grouped annotations.
        if (
            index + 1 < len(self.tokens)
            and self.tokens[index].kind == "IDENT"
            and self.tokens[index + 1].value == ":"
        ):
            index += 2
            if index < len(self.tokens) and self.tokens[index].value == "[":
                index = self._skip_token_group(index, "[", "]")
                index = self._next_significant_index(index)
                return self.tokens[index].value in {"constructor", "("}
        if index < len(self.tokens) and self.tokens[index].kind == "IDENT":
            index += 1
            while (
                index + 1 < len(self.tokens)
                and self.tokens[index].value == "."
                and self.tokens[index + 1].kind == "IDENT"
            ):
                index += 2
        if index < len(self.tokens) and self.tokens[index].value == "(":
            index = self._skip_token_group(index, "(", ")")
        index = self._next_significant_index(index)
        if index >= len(self.tokens):
            return False
        return self.tokens[index].value in {"constructor", "(", ":"} or (
            self.tokens[index].kind == "IDENT"
            and self.tokens[index].value in KOTLIN_MODIFIERS
            and self._modifier_starts_constructor(index)
        )

    def _parse_kotlin_type(
        self, annotations: list[Annotation], modifiers: set[str]
    ) -> JavaType:
        if self.current().value in {"enum", "annotation"}:
            kind = self.advance().value
            if self.current().value == "class":
                self.i += 1
        else:
            kind = self.advance().value
        line = self.current().line
        name = self.advance().value
        if self.current().value == "<":
            self._skip_angle()

        fields: list[JavaField] = []
        constructor_params: list[JavaField] = []
        # `class User protected constructor(...)`, `class User @Inject constructor(...)`
        while True:
            if self.current().kind == "NEWLINE":
                next_index = self._next_significant_index()
                next_token = self.tokens[next_index]
                if next_token.value in {"(", ":", "{"} or (
                    next_token.value == "constructor"
                ) or (
                    next_token.kind == "IDENT"
                    and next_token.value in KOTLIN_MODIFIERS
                    and self._modifier_starts_constructor(next_index)
                ) or (
                    next_token.value == "@"
                    and self._annotation_belongs_to_constructor(next_index)
                ):
                    self.i = next_index
                    continue
                break
            if self.current().value == "@":
                if not self._annotation_belongs_to_constructor():
                    break
                self._parse_annotation_list()
                continue
            if self.current().kind == "IDENT" and (
                self.current().value in KOTLIN_MODIFIERS
                or self.current().value == "constructor"
            ):
                self.i += 1
                continue
            break
        if self.current().value == "(":
            fields, constructor_params = self._parse_kotlin_primary_constructor()

        supertypes: list[str] = []
        next_index = self._next_significant_index()
        if self.tokens[next_index].value in {":", "{"}:
            self.i = next_index
        if self.current().value == ":":
            self.i += 1
            while True:
                self.skip_newlines()
                if self.current().kind == "IDENT":
                    supertypes.append(self._parse_qualified_name())
                    if self.current().value == "<":
                        self._skip_angle()
                # Skip constructor/interface arguments.
                if self.current().value == "(":
                    self._skip_balanced("(", ")")
                if self.current().value == ",":
                    self.i += 1
                    continue
                break

        methods: list[JavaMethod] = []
        inner: list[JavaType] = []
        outer = ".".join(self._type_path) if self._type_path else None
        body_index = self._find_type_body()
        if body_index is not None:
            self.i = body_index
            if kind == "enum":
                self._skip_block()
            else:
                self.i = body_index
                self.expect("{")
                self._type_path.append(name)
                try:
                    self._parse_kotlin_body(fields, methods, inner)
                finally:
                    self._type_path.pop()
        _infer_kotlin_field_types(fields, constructor_params)
        return JavaType(
            kind=kind,
            name=name,
            annotations=annotations,
            modifiers=modifiers,
            supertypes=supertypes,
            fields=fields,
            methods=methods,
            inner=inner,
            constructor_params=constructor_params,
            line=line,
            source=self.source,
            package=self.package,
            outer=outer,
        )

    def _parse_kotlin_primary_constructor(
        self,
    ) -> tuple[list[JavaField], list[JavaField]]:
        fields: list[JavaField] = []
        params: list[JavaField] = []
        self.expect("(")
        while True:
            self.skip_newlines()
            if self.current().kind == "EOF":
                break
            if self.current().value == ")":
                self.i += 1
                break
            annotations, modifiers = self._collect_prefix()
            property_kind = None
            if self.current().value in {"val", "var"}:
                property_kind = self.advance().value
            if self.current().kind != "IDENT":
                self._skip_to_top_level_comma(")")
                if self.current().value == ",":
                    self.i += 1
                continue
            name = self.advance().value
            field_type = "Any"
            if self.current().value == ":":
                self.i += 1
                field_type = self._parse_kotlin_type_until({",", ")", "="})
            if property_kind:
                field = JavaField(
                    name=name,
                    type=field_type,
                    annotations=annotations,
                    modifiers=modifiers,
                    line=self.current().line,
                    kotlin=True,
                )
                fields.append(field)
                params.append(field)
            else:
                params.append(
                    JavaField(
                        name=name,
                        type=field_type,
                        annotations=annotations,
                        modifiers=modifiers,
                        line=self.current().line,
                        kotlin=True,
                    )
                )
            # Optional default value.
            if self.current().value == "=":
                self.i += 1
                self._skip_until_kotlin_separator({",", ")"})
            self.skip_newlines()
            if self.current().value == ",":
                self.i += 1
                continue
            if self.current().value == ")":
                self.i += 1
                break
            if self.current().kind == "EOF":
                break
            self.i += 1
        return fields, params

    def _parse_kotlin_body(
        self,
        fields: list[JavaField],
        methods: list[JavaMethod],
        inner: list[JavaType],
    ) -> None:
        while True:
            self.skip_separators()
            if self.current().value == "}" or self.current().kind == "EOF":
                if self.current().value == "}":
                    self.i += 1
                return
            annotations, modifiers = self._collect_prefix()
            self.skip_newlines()
            token = self.current()

            if token.value == "}":
                self.i += 1
                return
            if token.value == "object" and "companion" in modifiers:
                self.i += 1
                self.skip_newlines()
                if self.current().kind == "IDENT":
                    self.i += 1
                self.skip_newlines()
                if self.current().value == "{":
                    self._skip_block()
                continue
            if token.value in {"class", "interface", "object"} or (
                token.value in {"enum", "annotation"}
                and self.token_at(1).value == "class"
            ):
                inner.append(self._parse_kotlin_type(annotations, modifiers))
                continue
            if token.value == "fun":
                methods.append(self._parse_kotlin_function(annotations, modifiers))
                continue
            if token.value == "constructor":
                self._skip_kotlin_secondary_constructor()
                continue
            if token.value == "init":
                self.i += 1
                self.skip_newlines()
                if self.current().value == "{":
                    self._skip_block()
                continue
            if token.value in {"val", "var"}:
                field = self._parse_kotlin_property(annotations, modifiers)
                if field:
                    fields.append(field)
                continue
            if token.value == "companion":
                self.i += 1
                self.skip_newlines()
                if self.current().value == "object":
                    self.i += 1
                    if self.current().kind == "IDENT":
                        self.i += 1
                    self.skip_newlines()
                    if self.current().value == "{":
                        self._skip_block()
                continue
            if token.value == "get" or token.value == "set":
                self._skip_kotlin_accessor()
                continue

            # Unknown declaration/statement: skip a line safely.
            self._skip_kotlin_statement()

    def _parse_kotlin_property(
        self, annotations: list[Annotation], modifiers: set[str]
    ) -> JavaField | None:
        line = self.current().line
        self.advance()  # val/var
        self.skip_newlines()
        if self.current().kind != "IDENT":
            self._skip_kotlin_statement()
            return None
        name = self.advance().value
        self.skip_newlines()
        field_type = ""
        if self.current().value == ":":
            self.i += 1
            field_type = self._parse_kotlin_type_until({"=", "by", "get", "set"})
        initializer: str | None = None
        # Capture the initializer so a property without an explicit type can be
        # inferred from a constructor parameter or a simple literal.
        if self.current().value in {"=", "by"}:
            self.i += 1
            start = self.i
            self._skip_until_kotlin_separator(set())
            initializer_tokens = self.tokens[start : self.i]
            initializer = render_tokens(initializer_tokens).strip()
            if (
                len(initializer_tokens) == 1
                and initializer_tokens[0].kind == "STRING"
            ):
                initializer = '"' + initializer + '"'
            elif (
                len(initializer_tokens) == 1
                and initializer_tokens[0].kind == "CHAR"
            ):
                initializer = "'" + initializer + "'"
        return JavaField(
            name=name,
            type=field_type,
            annotations=annotations,
            modifiers=modifiers,
            line=line,
            kotlin=True,
            initializer=initializer,
        )

    def _parse_kotlin_type_until(self, terminators: set[str]) -> str:
        start = self.i
        angle = 0
        paren = 0
        bracket = 0
        while True:
            token = self.current()
            if token.kind == "EOF":
                break
            value = token.value
            if value == "<":
                angle += 1
            elif value == ">":
                angle = max(0, angle - 1)
            elif value == "(":
                paren += 1
            elif value == ")":
                if angle == 0 and paren == 0 and bracket == 0:
                    break
                paren = max(0, paren - 1)
            elif value == "[":
                bracket += 1
            elif value == "]":
                bracket = max(0, bracket - 1)
            elif angle == 0 and paren == 0 and bracket == 0:
                if token.kind == "NEWLINE":
                    break
                if value in terminators:
                    break
            self.i += 1
        return render_tokens(self.tokens[start : self.i]).strip()

    def _parse_kotlin_function(
        self, annotations: list[Annotation] | None = None, modifiers: set[str] | None = None
    ) -> JavaMethod:
        annotations = annotations or []
        modifiers = modifiers or set()
        line = self.current().line
        self.expect("fun")
        if self.current().value == "<":
            self._skip_angle()
        # Name is the last identifier before the parameter list.  Receiver
        # types (`fun Foo.bar()`) are ignored.
        header_start = self.i
        while self.current().value not in {"(", ";", "{", "="} and self.current().kind != "EOF":
            self.i += 1
        header = self.tokens[header_start : self.i]
        name = _last_ident(header) or ""
        params: list[JavaField] = []
        if self.current().value == "(":
            self.i += 1
            params = self._parse_kotlin_parameters()
        return_type = ""
        if self.current().value == ":":
            self.i += 1
            return_type = self._parse_kotlin_type_until({"=", "{", ";"})
        # Skip contract/where clauses and body.
        while self.current().kind not in {"EOF"}:
            if self.current().value == "{":
                self._skip_block()
                break
            if self.current().value == "=":
                self.i += 1
                self._skip_until_kotlin_separator(set())
                break
            if self.current().kind == "NEWLINE" or self.current().value == ";":
                break
            self.i += 1
        return JavaMethod(
            name=name,
            return_type=return_type,
            annotations=annotations,
            parameters=params,
            modifiers=modifiers,
            line=line,
        )

    def _parse_kotlin_parameters(self) -> list[JavaField]:
        params: list[JavaField] = []
        start = self.i
        depth = 0
        while True:
            token = self.current()
            if token.kind == "EOF":
                break
            if token.value == "(":
                depth += 1
            elif token.value == ")":
                if depth == 0:
                    break
                depth -= 1
            elif token.value == "," and depth == 0:
                params.append(_parse_parameter(self.tokens[start : self.i], kotlin=True))
                self.i += 1
                start = self.i
                continue
            self.i += 1
        if start != self.i:
            params.append(_parse_parameter(self.tokens[start : self.i], kotlin=True))
        if self.current().value == ")":
            self.i += 1
        return params

    def _skip_kotlin_function(self) -> None:
        self._parse_kotlin_function()

    def _skip_kotlin_secondary_constructor(self) -> None:
        self.expect("constructor")
        self.skip_newlines()
        if self.current().value == "(":
            self._skip_balanced("(", ")")
        while self.current().kind != "EOF":
            if self.current().value == "{":
                self._skip_block()
                return
            if self.current().value == "=":
                self.i += 1
                self._skip_until_kotlin_separator(set())
                return
            if self.current().kind == "NEWLINE" or self.current().value == ";":
                return
            self.i += 1

    def _skip_kotlin_accessor(self) -> None:
        # Custom getter/setter following a property.
        self.i += 1
        self.skip_newlines()
        if self.current().value == "(":
            self._skip_balanced("(", ")")
        if self.current().value == "=":
            self.i += 1
            self._skip_until_kotlin_separator(set())
        elif self.current().value == "{":
            self._skip_block()

    def _skip_kotlin_statement(self) -> None:
        depth = 0
        while True:
            token = self.current()
            if token.kind == "EOF":
                return
            if token.kind == "NEWLINE" and depth == 0:
                self.i += 1
                return
            if token.value == ";":
                self.i += 1
                return
            if token.value in {"(", "["}:
                depth += 1
            elif token.value in {")", "]"}:
                depth = max(0, depth - 1)
            elif token.value == "{":
                self._skip_block()
                continue
            elif token.value == "}" and depth == 0:
                return
            self.i += 1

    def _skip_until_kotlin_separator(self, extra: set[str]) -> None:
        depth = 0
        while True:
            token = self.current()
            if token.kind == "EOF":
                return
            if token.value in {"(", "["}:
                depth += 1
            elif token.value in {")", "]"}:
                if depth == 0 and token.value in extra:
                    return
                depth = max(0, depth - 1)
            elif token.value == "{":
                self._skip_block()
                continue
            elif depth == 0 and (token.kind == "NEWLINE" or token.value == ";" or token.value in extra):
                return
            self.i += 1

    def _skip_to_top_level_comma(self, closing: str) -> None:
        depth = 0
        while True:
            token = self.current()
            if token.kind == "EOF":
                return
            if token.value == "(":
                depth += 1
            elif token.value == ")":
                if depth == 0:
                    return
                depth -= 1
            elif token.value == "," and depth == 0:
                return
            elif token.value == closing and depth == 0:
                return
            self.i += 1


# ---------------------------------------------------------------------------
# Helpers for headers/types
# ---------------------------------------------------------------------------

def render_tokens(tokens: list[Token]) -> str:
    if not tokens:
        return ""
    parts: list[str] = []
    previous: Token | None = None
    for token in tokens:
        value = token.value
        if previous is None:
            parts.append(value)
        elif value in {",", ")", "]", ">", ";", "<", "["}:
            parts.append(value)
        elif previous.value in {"(", "[", "<", ".", "@", "::"}:
            parts.append(value)
        elif value == ".":
            parts.append(value)
        elif value == "?":
            parts.append(value)
        elif previous.value == "?":
            parts.append(value)
        else:
            parts.append(" " + value)
        previous = token
    text = "".join(parts)
    text = re.sub(r"\s+", " ", text).strip()
    text = re.sub(r"\s+([,\)\]>\?])", r"\1", text)
    text = re.sub(r"([\(\[<\.])\s+", r"\1", text)
    text = re.sub(r"\s+,", ",", text)
    text = text.replace(" [ ]", "[]").replace("[ ]", "[]")
    return text


def _last_ident(tokens: list[Token]) -> str | None:
    for token in reversed(tokens):
        if token.kind == "IDENT":
            return token.value
    return None


def _parse_java_field_header(
    header: list[Token],
    annotations: list[Annotation],
    modifiers: set[str],
) -> list[JavaField]:
    if not header:
        return []
    segments: list[list[Token]] = []
    current: list[Token] = []
    angle = 0
    paren = 0
    bracket = 0
    for token in header:
        value = token.value
        if value == "<":
            angle += 1
        elif value == ">":
            angle = max(0, angle - 1)
        elif value == "(":
            paren += 1
        elif value == ")":
            paren = max(0, paren - 1)
        elif value == "[":
            bracket += 1
        elif value == "]":
            bracket = max(0, bracket - 1)
        if value == "," and angle == 0 and paren == 0 and bracket == 0:
            segments.append(current)
            current = []
            continue
        current.append(token)
    if current:
        segments.append(current)
    if not segments:
        return []

    first = segments[0]
    name_index = None
    for index in range(len(first) - 1, -1, -1):
        if first[index].kind == "IDENT":
            name_index = index
            break
    if name_index is None:
        return []
    name = first[name_index].value
    type_tokens = first[:name_index]
    trailing = first[name_index + 1 :]
    field_type = render_tokens(type_tokens)
    if trailing:
        field_type += render_tokens(trailing)
    if not field_type:
        return []
    fields = [
        JavaField(
            name=name,
            type=field_type,
            annotations=list(annotations),
            modifiers=set(modifiers),
            line=first[0].line,
        )
    ]
    for segment in segments[1:]:
        segment_name = _last_ident(segment)
        if segment_name:
            fields.append(
                JavaField(
                    name=segment_name,
                    type=field_type,
                    annotations=list(annotations),
                    modifiers=set(modifiers),
                    line=segment[0].line,
                )
            )
    return fields


def _parse_java_field_declaration(
    tokens: list[Token],
    annotations: list[Annotation],
    modifiers: set[str],
) -> list[JavaField]:
    """Parse a Java field declaration that may contain several declarators.

    Handles ``private int a = 1, b = 2;`` and ``int a[], b[] = ...;``.
    """

    segments: list[list[Token]] = []
    current: list[Token] = []
    angle = 0
    paren = 0
    bracket = 0
    brace = 0
    for token in tokens:
        value = token.value
        if value == "<":
            angle += 1
        elif value == ">":
            angle = max(0, angle - 1)
        elif value == "(":
            paren += 1
        elif value == ")":
            paren = max(0, paren - 1)
        elif value == "{":
            brace += 1
        elif value == "}":
            brace = max(0, brace - 1)
        elif value == "[":
            bracket += 1
        elif value == "]":
            bracket = max(0, bracket - 1)
        if (
            value == ","
            and angle == 0
            and paren == 0
            and bracket == 0
            and brace == 0
        ):
            segments.append(current)
            current = []
            continue
        current.append(token)
    if current:
        segments.append(current)
    if not segments:
        return []

    def before_equals(segment: list[Token]) -> list[Token]:
        depth = 0
        for index, token in enumerate(segment):
            if token.value in {"(", "[", "{"}:
                depth += 1
            elif token.value in {")", "]", "}"}:
                depth = max(0, depth - 1)
            elif token.value == "=" and depth == 0:
                return segment[:index]
        return segment

    first_header = before_equals(segments[0])
    first_fields = _parse_java_field_header(first_header, annotations, modifiers)
    if not first_fields:
        return []
    base_type = first_fields[0].type
    fields = list(first_fields)
    for segment in segments[1:]:
        header = before_equals(segment)
        name_index = None
        for index in range(len(header) - 1, -1, -1):
            if header[index].kind == "IDENT":
                name_index = index
                break
        if name_index is None:
            continue
        name = header[name_index].value
        suffix = "".join(
            token.value for token in header[name_index + 1 :] if token.value in {"[", "]"}
        )
        fields.append(
            JavaField(
                name=name,
                type=base_type + suffix,
                annotations=list(annotations),
                modifiers=set(modifiers),
                line=header[0].line if header else 0,
            )
        )
    return fields


def _parse_parameter(tokens: list[Token], *, kotlin: bool = False) -> JavaField:
    parser = _ParameterParser(tokens)
    annotations, modifiers, rest = parser.parse()
    # Java parameters are `Type name`; Kotlin parameters are `name: Type`.
    if kotlin:
        rest = _before_top_level(rest, "=")
        colon = _top_level_index(rest, ":")
        if colon is not None:
            name = _last_ident(rest[:colon]) or ""
            field_type = render_tokens(rest[colon + 1 :]).strip()
        else:
            name = _last_ident(rest) or ""
            field_type = ""
    else:
        name_index = None
        for i in range(len(rest) - 1, -1, -1):
            if rest[i].kind == "IDENT":
                name_index = i
                break
        if name_index is None:
            name = ""
            field_type = ""
        else:
            name = rest[name_index].value
            field_type = render_tokens(rest[:name_index])
    return JavaField(
        name=name,
        type=field_type,
        annotations=annotations,
        modifiers=modifiers,
        line=tokens[0].line if tokens else 0,
        kotlin=kotlin,
    )


def _top_level_index(tokens: list[Token], value: str) -> int | None:
    depth = 0
    for index, token in enumerate(tokens):
        if token.value in {"(", "[", "{", "<"}:
            depth += 1
        elif token.value in {")", "]", "}", ">"}:
            depth = max(0, depth - 1)
        elif token.value == value and depth == 0:
            return index
    return None


def _before_top_level(tokens: list[Token], value: str) -> list[Token]:
    index = _top_level_index(tokens, value)
    return tokens[:index] if index is not None else tokens


class _ParameterParser:
    """Parse annotations/modifiers at the start of a parameter token list."""

    def __init__(self, tokens: list[Token]):
        self.tokens = tokens
        self.i = 0

    def parse(self) -> tuple[list[Annotation], set[str], list[Token]]:
        annotations: list[Annotation] = []
        modifiers: set[str] = set()
        while self.i < len(self.tokens):
            token = self.tokens[self.i]
            if token.value == "@":
                annotation, self.i = _parse_annotation_tokens(self.tokens, self.i)
                annotations.append(annotation)
                continue
            if token.kind == "IDENT" and token.value in (JAVA_MODIFIERS | KOTLIN_MODIFIERS):
                modifiers.add(token.value)
                self.i += 1
                continue
            break
        return annotations, modifiers, self.tokens[self.i :]


def _parse_annotation_tokens(
    tokens: list[Token], start: int
) -> tuple[Annotation, int]:
    """Parse an annotation from a token slice (used for parameter lists)."""

    # Reuse the full parser by constructing a tiny stream.
    parser = SourceParser("", kotlin=False)
    parser.tokens = tokens[start:] + [Token("EOF", "", 0)]
    parser.i = 0
    annotation = parser._parse_annotation()
    return annotation, start + parser.i


def _parse_number(text: str) -> int | float:
    cleaned = text.replace("_", "")
    cleaned = cleaned.rstrip("lLfFdD")
    try:
        return int(cleaned)
    except ValueError:
        try:
            return float(cleaned)
        except ValueError:
            return 0


def _infer_kotlin_field_types(
    fields: list[JavaField], params: list[JavaField]
) -> None:
    """Fill in Kotlin properties declared without an explicit type.

    Spring entities often write ``var groupId = group_id`` and rely on the
    constructor parameter's type.  The reference checkpoint-service does exactly
    this, so it is worth supporting.
    """

    param_types = {
        param.name: param.type for param in params if param.name and param.type
    }
    literal_types = {
        "true": "Boolean",
        "false": "Boolean",
        "null": "Any?",
    }
    call_types = {
        "LocalDate.now()": "LocalDate",
        "LocalTime.now()": "LocalTime",
        "LocalDateTime.now()": "LocalDateTime",
        "Instant.now()": "Instant",
        "OffsetDateTime.now()": "OffsetDateTime",
        "UUID.randomUUID()": "UUID",
        "BigDecimal.ZERO": "BigDecimal",
        "BigInteger.ZERO": "BigInteger",
    }
    for field in fields:
        if field.type.strip() not in {"", "Any"}:
            continue
        initializer = (field.initializer or "").strip()
        if not initializer:
            field.type = "Any"
            continue
        if initializer in param_types:
            field.type = param_types[initializer]
            continue
        if initializer in literal_types:
            field.type = literal_types[initializer]
            continue
        compact = re.sub(r"\s+", "", initializer)
        if compact in call_types:
            field.type = call_types[compact]
            continue
        if compact.startswith("mutableListOf") or compact.startswith("listOf"):
            generic = re.search(r"<(.+)>", compact)
            field.type = (
                f"MutableList<{generic.group(1)}>" if generic else "MutableList<Any>"
            )
            continue
        if compact.startswith("mutableSetOf") or compact.startswith("setOf"):
            generic = re.search(r"<(.+)>", compact)
            field.type = f"MutableSet<{generic.group(1)}>" if generic else "MutableSet<Any>"
            continue
        if compact.startswith("mutableMapOf") or compact.startswith("mapOf"):
            field.type = "MutableMap<Any,Any>"
            continue
        if re.fullmatch(r"-?\d+[lL]", compact):
            field.type = "Long"
            continue
        if re.fullmatch(r"-?\d+", compact):
            field.type = "Int"
            continue
        if re.fullmatch(r"-?\d+\.\d+[fF]?", compact):
            field.type = "Double" if not compact.endswith(("f", "F")) else "Float"
            continue
        if compact.startswith('"') or compact.startswith('"""'):
            field.type = "String"
            continue
        if compact.startswith("'") and compact.endswith("'"):
            field.type = "Char"
            continue
        field.type = "Any"


def parse_source(path: str | Path, *, kotlin: bool | None = None) -> list[JavaType]:
    """Parse a Java or Kotlin source file."""

    file_path = Path(path)
    text = file_path.read_text(encoding="utf-8")
    if kotlin is None:
        kotlin = file_path.suffix.lower() in {".kt", ".kts"}
    parser = SourceParser(text, kotlin=kotlin, source=str(file_path))
    types = parser.parse_kotlin() if kotlin else parser.parse_java()
    for type_ in types:
        _attach_source(type_, str(file_path))
    return types


def _attach_source(type_: JavaType, source: str) -> None:
    type_.source = source
    for inner in type_.inner:
        _attach_source(inner, source)


def collect_types(paths: list[Path], *, include_jvm: bool = True) -> list[JavaType]:
    """Parse all ``.java``/``.kt`` files in ``paths``."""

    result: list[JavaType] = []
    for root in paths:
        if root.is_file():
            suffix = root.suffix.lower()
            if suffix in {".java", ".kt"}:
                result.extend(parse_source(root))
            continue
        for path in sorted(root.rglob("*")):
            if not path.is_file():
                continue
            suffix = path.suffix.lower()
            if suffix in {".java", ".kt"}:
                result.extend(parse_source(path))
    return result
