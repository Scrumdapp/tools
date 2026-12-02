"""Java/Kotlin type to PostgreSQL type mapping (Hibernate-flavoured)."""

from __future__ import annotations

import re
from dataclasses import dataclass

from .errors import SourceError


DEFAULT_TYPE_MAPPINGS: dict[str, str] = {
    # primitives and boxes
    "byte": "smallint",
    "java.lang.Byte": "smallint",
    "short": "smallint",
    "java.lang.Short": "smallint",
    "int": "integer",
    "java.lang.Integer": "integer",
    "long": "bigint",
    "java.lang.Long": "bigint",
    "float": "real",
    "java.lang.Float": "real",
    "double": "double precision",
    "java.lang.Double": "double precision",
    "boolean": "boolean",
    "java.lang.Boolean": "boolean",
    "char": "char(1)",
    "java.lang.Character": "char(1)",
    "java.math.BigDecimal": "numeric(38,2)",
    "java.math.BigInteger": "numeric(38,0)",
    "java.lang.String": "varchar(255)",
    "java.lang.CharSequence": "varchar(255)",
    # time
    "java.time.LocalDate": "date",
    "java.time.LocalTime": "time(6)",
    "java.time.LocalDateTime": "timestamp(6)",
    "java.time.Instant": "timestamp(6) with time zone",
    "java.time.OffsetDateTime": "timestamp(6) with time zone",
    "java.time.OffsetTime": "time(6) with time zone",
    "java.time.ZonedDateTime": "timestamp(6) with time zone",
    "java.time.Duration": "interval",
    "java.util.Date": "timestamp(6)",
    "java.util.Calendar": "timestamp(6)",
    "java.sql.Date": "date",
    "java.sql.Time": "time(6)",
    "java.sql.Timestamp": "timestamp(6)",
    # misc
    "java.util.UUID": "uuid",
    "byte[]": "bytea",
    "java.lang.Byte[]": "bytea",
    # Kotlin array types.  ByteArray is binary; the rest map to PostgreSQL
    # arrays of the corresponding element type.
    "ByteArray": "bytea",
    "IntArray": "integer[]",
    "LongArray": "bigint[]",
    "ShortArray": "smallint[]",
    "FloatArray": "real[]",
    "DoubleArray": "double precision[]",
    "BooleanArray": "boolean[]",
    "CharArray": "char(1)[]",
    "java.sql.Blob": "oid",
    "java.sql.Clob": "oid",
    "java.io.Serializable": "bytea",
}

#: Simple names that map to the same type as their fully-qualified name.
_SIMPLE_ALIASES = {
    "Byte": "java.lang.Byte",
    "Short": "java.lang.Short",
    "Int": "java.lang.Integer",
    "Integer": "java.lang.Integer",
    "Long": "java.lang.Long",
    "Float": "java.lang.Float",
    "Double": "java.lang.Double",
    "Boolean": "java.lang.Boolean",
    "Char": "java.lang.Character",
    "Character": "java.lang.Character",
    "String": "java.lang.String",
    "CharSequence": "java.lang.CharSequence",
    "BigDecimal": "java.math.BigDecimal",
    "BigInteger": "java.math.BigInteger",
    "LocalDate": "java.time.LocalDate",
    "LocalTime": "java.time.LocalTime",
    "LocalDateTime": "java.time.LocalDateTime",
    "Instant": "java.time.Instant",
    "OffsetDateTime": "java.time.OffsetDateTime",
    "OffsetTime": "java.time.OffsetTime",
    "ZonedDateTime": "java.time.ZonedDateTime",
    "Duration": "java.time.Duration",
    "Date": "java.util.Date",
    "Calendar": "java.util.Calendar",
    "Time": "java.sql.Time",
    "Timestamp": "java.sql.Timestamp",
    "UUID": "java.util.UUID",
    "Blob": "java.sql.Blob",
    "Clob": "java.sql.Clob",
}

_NUMERIC_TYPES = {
    "smallint",
    "integer",
    "bigint",
    "real",
    "double precision",
    "numeric",
    "decimal",
    "int",
    "int2",
    "int4",
    "int8",
    "float4",
    "float8",
    "numeric(38,0)",
    "numeric(38,2)",
}


@dataclass
class ParsedColumnDefinition:
    """Result of splitting a JPA ``columnDefinition`` into pgroll fields."""

    sql_type: str
    default: str | None = None
    nullable: bool | None = None
    unique: bool | None = None


def _is_identifier_char(char: str) -> bool:
    return char.isalnum() or char in "_$"


def _split_top_level(text: str, keyword: str) -> tuple[str, str] | None:
    """Split ``text`` at the first top-level occurrence of ``keyword``."""

    depth = 0
    quote: str | None = None
    i = 0
    lower = text.lower()
    while i < len(text):
        char = text[i]
        if quote:
            if char == quote:
                if i + 1 < len(text) and text[i + 1] == quote:
                    i += 2
                    continue
                quote = None
            i += 1
            continue
        if char in "'\"":
            quote = char
        elif char == "(":
            depth += 1
        elif char == ")":
            depth = max(0, depth - 1)
        elif depth == 0 and lower.startswith(keyword, i):
            before_ok = i == 0 or not _is_identifier_char(lower[i - 1])
            end = i + len(keyword)
            after_ok = end >= len(text) or not _is_identifier_char(lower[end])
            if before_ok and after_ok:
                return text[:i], text[end:]
        i += 1
    return None


def _extract_clause(
    text: str, keyword: str
) -> tuple[str, bool]:
    """Remove one top-level *keyword* clause, preserving every other token."""

    split = _split_top_level(text, keyword)
    if split is None:
        return text, False
    before, after = split
    return f"{before} {after}".strip(), True


def parse_column_definition(value: str) -> ParsedColumnDefinition:
    """Parse common DDL fragments used in ``@Column(columnDefinition=...)``.

    Examples::

        TEXT                          -> type=TEXT
        boolean default false         -> type=boolean, default=false
        timestamp default now()       -> type=timestamp, default=now()
        bigint not null               -> type=bigint, nullable=False
        varchar(20) not null unique   -> type=varchar(20), nullable=False, unique=True
    """

    text = value.strip().rstrip(";").strip()
    nullable: bool | None = None
    unique: bool | None = None
    default: str | None = None

    split = _split_top_level(text, "default")
    if split:
        text, default = split[0].strip(), split[1].strip()
        # SQL allows clauses after DEFAULT: `boolean default false not null`.
        # Remove every top-level occurrence, not just the first, so
        # `default false not null unique` keeps both flags.
        while True:
            default, found = _extract_clause(default, "not null")
            if not found:
                break
            nullable = False
        while True:
            default, found = _extract_clause(default, "unique")
            if not found:
                break
            unique = True

    while True:
        text, found = _extract_clause(text, "not null")
        if not found:
            break
        nullable = False
    while True:
        text, found = _extract_clause(text, "unique")
        if not found:
            break
        unique = True

    # Strip a trailing standalone NULL, but never the NULL in NOT NULL
    # (already removed above).
    trailing_null = re.search(r"(?i)\s+null\s*$", text)
    if trailing_null:
        text = text[: trailing_null.start()].strip()
        nullable = True

    # Remove collation clauses that are not part of the type.
    text = re.sub(r"\s+collate\s+\S+$", "", text, flags=re.IGNORECASE).strip()
    return ParsedColumnDefinition(
        sql_type=text,
        default=default,
        nullable=nullable,
        unique=unique,
    )


class TypeMapper:
    """Map Java/Kotlin property types to PostgreSQL types."""

    def __init__(
        self,
        mappings: dict[str, str] | None = None,
        *,
        decimal_precision: int = 38,
        decimal_scale: int = 2,
        lob_type: str = "oid",
        enum_ordinal_type: str = "smallint",
        enum_string_type: str = "varchar(255)",
        json_type: str = "jsonb",
        lowercase_column_definition: bool = True,
    ):
        self.mappings = dict(DEFAULT_TYPE_MAPPINGS)
        #: Only the mappings the user configured; used so an explicit mapping
        #: such as ``"List<String>" = "varchar(255)"`` wins over the built-in
        #: generic/BigDecimal/byte[] handling.
        self.custom_mappings: dict[str, str] = {}
        if mappings:
            for key, value in mappings.items():
                self.mappings[key] = value
                self.custom_mappings[key] = value
        self.decimal_precision = decimal_precision
        self.decimal_scale = decimal_scale
        self.lob_type = lob_type
        self.enum_ordinal_type = enum_ordinal_type
        self.enum_string_type = enum_string_type
        self.json_type = json_type
        self.lowercase_column_definition = lowercase_column_definition

    def lookup(self, java_type: str) -> str | None:
        java_type = java_type.strip()
        if java_type in self.mappings:
            return self.mappings[java_type]
        alias = _SIMPLE_ALIASES.get(java_type)
        if alias and alias in self.mappings:
            return self.mappings[alias]
        if java_type in self.mappings:
            return self.mappings[java_type]
        # Generic types: Map<String, String>, Optional<Foo>, ...
        base = _base_type(java_type)
        if base != java_type:
            mapped = self.lookup(base)
            if mapped:
                return mapped
        return self.mappings.get(base)

    def map(
        self,
        java_type: str,
        *,
        column_definition: str | None = None,
        length: int | None = None,
        precision: int | None = None,
        scale: int | None = None,
        enumerated: str | None = None,
        lob: bool = False,
        jdbc_code: str | None = None,
        is_enum: bool = False,
        array: bool = False,
    ) -> str:
        if column_definition:
            parsed = parse_column_definition(column_definition)
            sql_type = parsed.sql_type
            if self.lowercase_column_definition and '"' not in sql_type:
                sql_type = sql_type.lower()
            if not sql_type:
                raise SourceError(
                    f"cannot determine SQL type from columnDefinition {column_definition!r}"
                )
            return sql_type

        if jdbc_code:
            code = jdbc_code.upper()
            if code in {"JSON", "JSONB"}:
                return self.json_type
            if code == "UUID":
                return "uuid"
            if code in {"ARRAY", "LONG32ARRAY", "LONG64ARRAY", "STRINGARRAY"}:
                array = True

        if lob:
            return self.lob_type

        # Respect an explicit user mapping for the complete, generic-preserving
        # type name before the built-in BigDecimal/BigInteger/byte[] handling.
        exact_name = java_type.strip().rstrip("?").strip()
        if exact_name in self.custom_mappings:
            mapped = self.custom_mappings[exact_name]
            if length and mapped.startswith("varchar("):
                return f"varchar({length})"
            return mapped

        base = _base_type(java_type)
        normalized = base.strip()
        raw_name = java_type.strip().rstrip("?").strip()

        array_element = _array_element(raw_name)
        if array or raw_name.endswith("[]") or array_element is not None:
            element = array_element if array_element is not None else normalized
            if element in {"byte", "Byte", "java.lang.Byte"}:
                return "bytea"
            element_type = self.map(
                element,
                length=length,
                precision=precision,
                scale=scale,
                enumerated=enumerated,
                is_enum=is_enum,
            ).strip()
            return f"{element_type}[]"

        if is_enum:
            if (enumerated or "").upper() == "STRING":
                return self.enum_string_type if length is None else f"varchar({length})"
            return self.enum_ordinal_type

        if normalized in {"BigDecimal", "java.math.BigDecimal"}:
            p = precision if precision and precision > 0 else self.decimal_precision
            s = scale if scale is not None and scale >= 0 else self.decimal_scale
            return f"numeric({p},{s})"
        if normalized in {"BigInteger", "java.math.BigInteger"}:
            p = precision if precision and precision > 0 else self.decimal_precision
            return f"numeric({p},0)"

        if normalized in {"String", "java.lang.String", "CharSequence", "java.lang.CharSequence"}:
            if length and length > 0:
                return f"varchar({length})"
            return self.lookup(normalized) or "varchar(255)"

        mapped = self.lookup(normalized)
        if mapped:
            if length and mapped.startswith("varchar("):
                return f"varchar({length})"
            return mapped

        raise SourceError(
            f"no PostgreSQL mapping for Java type {java_type!r}; "
            f"add it to [types.mappings] (for example "
            f'"{java_type}" = "varchar(255)")'
        )


def _base_type(java_type: str) -> str:
    """Return the raw type without generics, annotations or nullability."""

    text = java_type.strip()
    if text.endswith("?"):
        text = text[:-1].strip()
    bracket = text.find("<")
    if bracket != -1:
        text = text[:bracket]
    return text.strip()


_ARRAY_CONTAINERS = {
    "Array",
    "List",
    "MutableList",
    "Set",
    "MutableSet",
    "Collection",
    "MutableCollection",
    "Iterable",
    "java.util.List",
    "java.util.Set",
    "java.util.Collection",
    "kotlin.Array",
    "kotlin.collections.List",
    "kotlin.collections.Set",
}


def _array_element(java_type: str) -> str | None:
    """Return the element type for arrays, or ``None`` for scalar types.

    Supports Java ``T[]``, Kotlin ``Array<T>`` and collection types used with
    ``@JdbcTypeCode(SqlTypes.ARRAY)`` (``List<T>``, ``Set<T>``, ...).
    """

    text = java_type.strip().rstrip("?").strip()
    if text.endswith("[]"):
        return text[:-2].strip()
    match = re.fullmatch(r"([A-Za-z_$][A-Za-z0-9_$.]*)\s*<\s*(.+)\s*>", text)
    if match and match.group(1) in _ARRAY_CONTAINERS:
        return match.group(2).strip()
    return None


def is_numeric_type(sql_type: str) -> bool:
    lowered = sql_type.lower()
    return any(
        lowered == t or lowered.startswith(t + "(") or lowered.startswith(t + " ")
        for t in _NUMERIC_TYPES
    )


def is_text_type(sql_type: str) -> bool:
    lowered = sql_type.lower()
    return any(
        lowered.startswith(prefix)
        for prefix in ("char", "varchar", "text", "citext", "bpchar")
    )


def default_up_value(sql_type: str) -> str:
    """A conservative ``up``/``down`` expression for a NOT NULL column."""

    lowered = sql_type.lower()
    # Arrays are checked before every numeric/date/uuid prefix so `int[]`,
    # `timestamp[]`, etc. get the empty-array literal.
    if lowered.endswith("[]"):
        return "'{}'"
    if is_numeric_type(lowered):
        return "0"
    if lowered.startswith("bool"):
        return "false"
    if lowered.startswith("timestamp"):
        return "now()"
    if lowered.startswith("date"):
        return "CURRENT_DATE"
    if lowered.startswith("time"):
        return "CURRENT_TIME"
    if lowered.startswith("uuid"):
        return "gen_random_uuid()"
    if lowered.startswith("json"):
        return "'{}'"
    if lowered == "interval":
        return "'0 seconds'"
    if lowered == "bytea":
        return "'\\x'"
    if is_text_type(lowered):
        return "''"
    return "NULL"
