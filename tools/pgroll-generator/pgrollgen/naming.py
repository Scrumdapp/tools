"""Physical naming that mirrors Spring Boot / Hibernate defaults."""

from __future__ import annotations

import hashlib
import re

_IDENTIFIER_RE = re.compile(r"^[a-z_][a-z0-9_$]*$")
_RESERVED_WINDOWS_NAMES = {
    "con",
    "prn",
    "aux",
    "nul",
    *(f"com{i}" for i in range(1, 10)),
    *(f"lpt{i}" for i in range(1, 10)),
}


def is_quoted(name: str) -> bool:
    """Return True when a JPA name opted out of the physical naming strategy."""

    stripped = name.strip()
    return (
        len(stripped) >= 2
        and (
            (stripped[0] == '"' and stripped[-1] == '"')
            or (stripped[0] == "`" and stripped[-1] == "`")
        )
    )


def unquote(name: str) -> str:
    name = name.strip()
    if is_quoted(name):
        return name[1:-1]
    return name


def spring_snake_case(name: str) -> str:
    """Reproduce ``SpringPhysicalNamingStrategy`` / ``CamelCaseToUnderscores``.

    Examples::

        CheckpointSession -> checkpoint_session
        URLValue          -> url_value
        checkPoint        -> check_point
        group2Id          -> group2_id
    """

    chars = list(name.replace(".", "_"))
    i = 1
    while i < len(chars) - 1:
        before, current, after = chars[i - 1], chars[i], chars[i + 1]
        if before == "_":
            # An underscore (or a dot normalised to one above) already
            # separates the words; never turn it into a double underscore.
            i += 1
            continue
        if (before.islower() and current.isupper()) or (
            current.isupper() and after.islower()
        ):
            chars.insert(i, "_")
            i += 1
        i += 1
    return "".join(chars).lower()


class NamingStrategy:
    """Apply the configured physical naming strategy."""

    def __init__(self, strategy: str = "spring", apply_to_explicit: bool = True):
        if strategy not in {"spring", "identity"}:
            raise ValueError(f"unknown naming strategy: {strategy}")
        self.strategy = strategy
        self.apply_to_explicit = apply_to_explicit

    def physical(self, name: str, *, explicit: bool = False) -> str:
        quoted = is_quoted(name)
        value = unquote(name)
        if quoted:
            return value
        if explicit and not self.apply_to_explicit:
            return value
        if self.strategy == "identity":
            return value
        return spring_snake_case(value)

    def table(self, name: str, *, explicit: bool = False) -> str:
        return self.physical(name, explicit=explicit)

    def column(self, name: str, *, explicit: bool = False) -> str:
        return self.physical(name, explicit=explicit)

    def sequence(self, name: str, *, explicit: bool = False) -> str:
        # Sequence names are physical identifiers; Hibernate's implicit naming
        # already goes through the physical naming strategy.
        return self.physical(name, explicit=explicit)


def render_pattern(pattern: str, **values: object) -> str:
    """Render a naming pattern, ignoring unknown placeholders gracefully."""

    class _Missing(dict):
        def __missing__(self, key: str) -> str:  # pragma: no cover - trivial
            return ""

    try:
        return pattern.format_map(_Missing(values))
    except (ValueError, KeyError) as exc:  # pragma: no cover - defensive
        raise ValueError(f"invalid naming pattern {pattern!r}: {exc}") from exc


def _truncate_utf8(text: str, max_bytes: int) -> str:
    """Return the longest prefix of *text* that fits in *max_bytes* UTF-8 bytes."""

    if max_bytes <= 0:
        return ""
    encoded = text.encode("utf-8")
    if len(encoded) <= max_bytes:
        return text
    return encoded[:max_bytes].decode("utf-8", errors="ignore")


def truncate_identifier(name: str, max_length: int = 63) -> str:
    """Shorten a PostgreSQL identifier deterministically.

    PostgreSQL silently truncates identifiers to 63 *bytes* (not characters),
    which can create collisions and split a multi-byte character.  We keep a
    stable hash suffix instead so generated constraint and index names remain
    unique across runs, and truncate on UTF-8 byte boundaries.
    """

    if max_length <= 0:
        return ""
    if len(name.encode("utf-8")) <= max_length:
        return name
    # A suffix needs a separator plus eight hexadecimal digest characters.
    if max_length <= 9:
        return _truncate_utf8(name, max_length)
    digest = hashlib.sha1(name.encode("utf-8")).hexdigest()[:8]
    keep = max_length - len(digest) - 1
    return f"{_truncate_utf8(name, keep)}_{digest}"


def slugify(value: str, max_length: int = 60) -> str:
    """Create a portable, lowercase migration slug."""

    slug = re.sub(r"[^a-zA-Z0-9]+", "_", value)
    slug = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", slug)
    slug = slug.strip("_").lower()
    slug = re.sub(r"_+", "_", slug)
    if not slug:
        slug = "migration"
    if slug.split("_", 1)[0] in _RESERVED_WINDOWS_NAMES:
        slug = f"m_{slug}"
    if len(slug) > max_length:
        digest = hashlib.sha1(slug.encode("utf-8")).hexdigest()[:6]
        slug = f"{slug[: max_length - 7].rstrip('_')}_{digest}"
    return slug


def is_safe_identifier(name: str) -> bool:
    return bool(_IDENTIFIER_RE.match(name))
