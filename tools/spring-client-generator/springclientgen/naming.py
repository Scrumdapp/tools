"""Identifier, string and comment helpers for Kotlin output."""

from __future__ import annotations

import re

# Kotlin hard keywords: these can only be used as identifiers inside backticks.
HARD_KEYWORDS = frozenset(
    {
        "as",
        "break",
        "class",
        "continue",
        "do",
        "else",
        "false",
        "for",
        "fun",
        "if",
        "in",
        "interface",
        "is",
        "null",
        "object",
        "package",
        "return",
        "super",
        "this",
        "throw",
        "true",
        "try",
        "typealias",
        "typeof",
        "val",
        "var",
        "when",
        "while",
    }
)

# Class names that would shadow types the generated code relies on.  A model
# with one of these names gets a ``Model`` suffix.
RESERVED_TYPE_NAMES = frozenset(
    {
        "Any",
        "Array",
        "Boolean",
        "Byte",
        "ByteArray",
        "Char",
        "Collection",
        "Deprecated",
        "Double",
        "Enum",
        "Float",
        "Int",
        "Iterable",
        "List",
        "Long",
        "Map",
        "MutableList",
        "MutableMap",
        "Nothing",
        "Number",
        "Pair",
        "Result",
        "Set",
        "Short",
        "String",
        "Unit",
        "Suppress",
    }
)

_IDENTIFIER = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_PASCAL_IDENTIFIER = re.compile(r"^[A-Z][A-Za-z0-9]*$")


def split_words(text: str) -> list[str]:
    """Split ``text`` into words on separators and camel-case boundaries."""
    text = re.sub(r"[^A-Za-z0-9]+", " ", text)
    text = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", text)
    text = re.sub(r"([A-Z]+)([A-Z][a-z])", r"\1 \2", text)
    return [word for word in text.split() if word]


def _capitalize(word: str) -> str:
    return word[:1].upper() + word[1:]


def _prefix_digit(name: str, prefix: str) -> str:
    if name and name[0].isdigit():
        return prefix + name
    return name


def pascal_case(text: str) -> str:
    """``pet_status`` -> ``PetStatus``; existing PascalCase is kept as-is."""
    if _PASCAL_IDENTIFIER.match(text):
        return text
    name = "".join(_capitalize(word) for word in split_words(text))
    return _prefix_digit(name, "N") or "Unnamed"


def camel_case(text: str) -> str:
    """``X-Request-ID`` -> ``xRequestID``; ``pet_id`` -> ``petId``."""
    words = split_words(text)
    if not words:
        return "value"
    first = words[0]
    # Keep an all-caps leading acronym readable: "URLPath" -> "urlPath".
    first = first.lower() if first.isupper() or len(first) == 1 else first[:1].lower() + first[1:]
    name = first + "".join(_capitalize(word) for word in words[1:])
    return _prefix_digit(name, "_")


def constant_case(text: str) -> str:
    """``in-progress`` -> ``IN_PROGRESS``; used for enum constants."""
    words = split_words(text)
    if not words:
        return "EMPTY"
    name = "_".join(word.upper() for word in words)
    return _prefix_digit(name, "_")


def kebab_case(text: str) -> str:
    return "-".join(word.lower() for word in split_words(text)) or "api"


def class_name(text: str) -> str:
    """A valid, non-shadowing Kotlin class name for ``text``."""
    name = pascal_case(text)
    if name in RESERVED_TYPE_NAMES:
        name += "Model"
    return name


def escape_identifier(name: str) -> str:
    """Backtick-quote ``name`` when Kotlin requires it."""
    if name in HARD_KEYWORDS or not _IDENTIFIER.match(name) or name == "_":
        return f"`{name}`"
    return name


def kotlin_string(value: str) -> str:
    """Render ``value`` as a double-quoted Kotlin string literal."""
    out = []
    for char in value:
        if char == "\\":
            out.append("\\\\")
        elif char == '"':
            out.append('\\"')
        elif char == "$":
            out.append("\\$")
        elif char == "\n":
            out.append("\\n")
        elif char == "\r":
            out.append("\\r")
        elif char == "\t":
            out.append("\\t")
        elif ord(char) < 0x20:
            out.append(f"\\u{ord(char):04x}")
        else:
            out.append(char)
    return '"' + "".join(out) + '"'


def doc_comment(lines: list[str], indent: str = "") -> list[str]:
    """Render a KDoc block; blank input yields no lines."""
    text: list[str] = []
    for line in lines:
        for part in str(line).replace("\r\n", "\n").split("\n"):
            text.append(part.rstrip())
    while text and not text[0]:
        text.pop(0)
    while text and not text[-1]:
        text.pop()
    if not text:
        return []
    # Never let user text close the comment early or open a nested one.
    text = [part.replace("*/", "*&#47;").replace("/*", "&#47;*") for part in text]
    out = [f"{indent}/**"]
    for part in text:
        out.append(f"{indent} * {part}".rstrip())
    out.append(f"{indent} */")
    return out


class NameRegistry:
    """Hands out unique names within one namespace.

    With ``case_insensitive`` names that differ only in case are treated as
    equal, so generated files never collide on macOS or Windows.
    """

    def __init__(self, reserved: set[str] | None = None, case_insensitive: bool = False) -> None:
        self._case_insensitive = case_insensitive
        self._used: set[str] = {self._key(name) for name in reserved or ()}

    def _key(self, name: str) -> str:
        return name.lower() if self._case_insensitive else name

    def __contains__(self, name: str) -> bool:
        return self._key(name) in self._used

    def reserve(self, name: str) -> str:
        candidate = name
        counter = 2
        while self._key(candidate) in self._used:
            candidate = f"{name}{counter}"
            counter += 1
        self._used.add(self._key(candidate))
        return candidate
