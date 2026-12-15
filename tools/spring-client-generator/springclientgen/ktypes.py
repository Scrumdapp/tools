"""A small model of Kotlin types plus per-file import management."""

from __future__ import annotations

from dataclasses import dataclass, replace

# Packages whose members Kotlin imports implicitly.
_DEFAULT_IMPORT_PACKAGES = frozenset(
    {
        "kotlin",
        "kotlin.collections",
        "kotlin.annotation",
        "kotlin.ranges",
        "kotlin.sequences",
        "kotlin.text",
        "kotlin.io",
        "kotlin.comparisons",
        "java.lang",
    }
)


@dataclass(frozen=True)
class KType:
    """A Kotlin type reference by fully qualified name."""

    qualified: str
    args: tuple["KType", ...] = ()
    nullable: bool = False

    @property
    def simple(self) -> str:
        return self.qualified.rsplit(".", 1)[-1]

    @property
    def package(self) -> str:
        return self.qualified.rsplit(".", 1)[0] if "." in self.qualified else ""

    def as_nullable(self, nullable: bool = True) -> "KType":
        return replace(self, nullable=nullable)

    def walk(self):
        yield self
        for arg in self.args:
            yield from arg.walk()


def kt(qualified: str, *args: KType, nullable: bool = False) -> KType:
    return KType(qualified, tuple(args), nullable)


ANY = kt("kotlin.Any")
UNIT = kt("kotlin.Unit")
STRING = kt("kotlin.String")
INT = kt("kotlin.Int")
LONG = kt("kotlin.Long")
FLOAT = kt("kotlin.Float")
DOUBLE = kt("kotlin.Double")
BOOLEAN = kt("kotlin.Boolean")
BYTE_ARRAY = kt("kotlin.ByteArray")
RESOURCE = kt("org.springframework.core.io.Resource")


def list_of(item: KType) -> KType:
    return kt("kotlin.collections.List", item)


def set_of(item: KType) -> KType:
    return kt("kotlin.collections.Set", item)


def map_of(value: KType) -> KType:
    return kt("kotlin.collections.Map", STRING, value)


FREE_FORM_OBJECT = map_of(ANY.as_nullable())


def is_collection(t: KType) -> bool:
    return t.qualified in {"kotlin.collections.List", "kotlin.collections.Set"}


def is_map(t: KType) -> bool:
    return t.qualified == "kotlin.collections.Map"


class Imports:
    """Collects the imports of one Kotlin file and renders type names.

    A simple name is imported once.  When two different types share a
    simple name, or a type would clash with a class declared in the file's
    own package, the later one is written fully qualified instead.
    """

    def __init__(self, package: str, local_names: set[str] | None = None) -> None:
        self.package = package
        self._by_simple: dict[str, str] = {}
        self._imports: set[str] = set()
        self._local = set(local_names or ())

    def name(self, qualified: str) -> str:
        """Return how ``qualified`` should be written in this file."""
        if "." not in qualified:
            return qualified
        package, simple = qualified.rsplit(".", 1)
        owner = self._by_simple.get(simple)
        if owner == qualified:
            return simple
        if owner is not None:
            return qualified
        if package == self.package:
            self._by_simple[simple] = qualified
            return simple
        if simple in self._local:
            return qualified
        self._by_simple[simple] = qualified
        if package not in _DEFAULT_IMPORT_PACKAGES:
            self._imports.add(qualified)
        return simple

    def type(self, t: KType) -> str:
        text = self.name(t.qualified)
        if t.args:
            text += "<" + ", ".join(self.type(arg) for arg in t.args) + ">"
        if t.nullable:
            text += "?"
        return text

    def reserve_default(self, qualified: str) -> None:
        """Claim a simple name for a default-imported type before others."""
        self.name(qualified)

    def render(self) -> list[str]:
        return [f"import {name}" for name in sorted(self._imports)]
