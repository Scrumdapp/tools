"""Turn parsed JPA entities into a database schema model."""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable

from .config import Config
from .errors import SourceError
from .javasrc import (
    Annotation,
    ClassRef,
    JavaField,
    JavaMethod,
    JavaType,
    NameRef,
    collect_types,
)
from .model import Column, Constraint, Identity, Index, Reference, Schema, Sequence, Table
from .naming import NamingStrategy, render_pattern, truncate_identifier
from .types import TypeMapper, parse_column_definition

_PERSISTENCE_PACKAGES = ("jakarta.persistence", "javax.persistence")

_RELATION_ANNOTATIONS = {
    "ManyToOne",
    "OneToOne",
    "OneToMany",
    "ManyToMany",
    "ElementCollection",
    "OneToMany",
}

_GENERATION_STRATEGIES = {
    "AUTO",
    "IDENTITY",
    "SEQUENCE",
    "TABLE",
    "UUID",
    "NONE",
}


@dataclass
class ExtractionResult:
    schema: Schema
    warnings: list[str]


@dataclass
class _IdColumn:
    name: str
    sql_type: str
    field: str


class JpaExtractor:
    def __init__(self, config: Config, types: list[JavaType] | None = None):
        self.config = config
        self.naming = NamingStrategy(
            config.naming.strategy,
            apply_to_explicit=config.naming.apply_to_explicit,
        )
        self.types = types or []
        self.type_index: dict[str, JavaType] = {}
        self._simple_index: dict[str, JavaType] = {}
        self._all_types: list[JavaType] = []
        for type_ in self.types:
            self._index_type(type_)
        self.mapper = TypeMapper(
            config.types.mappings,
            decimal_precision=config.types.decimal_precision,
            decimal_scale=config.types.decimal_scale,
            lob_type=config.types.lob,
            enum_ordinal_type=config.types.enum_ordinal,
            enum_string_type=config.types.enum_string,
            json_type=config.types.json,
            lowercase_column_definition=config.types.lowercase_column_definition,
        )
        self.warnings: list[str] = []
        self.schema = Schema()
        self._sequence_generators: dict[str, Annotation] = {}
        self._collect_sequence_generators()
        self._building: set[str] = set()

    # -- type index ---------------------------------------------------------

    def _index_type(self, type_: JavaType) -> None:
        self._all_types.append(type_)
        # Qualified names (package + enclosing classes) are the primary key so
        # a DTO cannot overwrite an @Entity with the same simple name, and two
        # nested classes with the same name in different entities do not clash.
        self.type_index.setdefault(type_.qualified_name, type_)
        existing = self._simple_index.get(type_.name)
        if existing is None or (_has(type_, "Entity") and not _has(existing, "Entity")):
            self._simple_index[type_.name] = type_
        for inner in type_.inner:
            self._index_type(inner)

    def _find_type(self, name: str) -> JavaType | None:
        raw = name.strip().rstrip("?").strip()
        if raw in self.type_index:
            return self.type_index[raw]
        if "." in raw:
            suffix = "." + raw
            for candidate, type_ in self.type_index.items():
                if candidate.endswith(suffix):
                    return type_
        simple = _simple_type_name(raw)
        if simple in self._simple_index:
            return self._simple_index[simple]
        # Fall back to a case-insensitive lookup for odd source layouts.
        lowered = simple.lower()
        for candidate, type_ in self._simple_index.items():
            if candidate.lower() == lowered:
                return type_
        return None

    def _collect_sequence_generators(self) -> None:
        for type_ in self.type_index.values():
            candidates: list[Annotation] = list(type_.annotations)
            for field in type_.fields:
                candidates.extend(field.annotations)
            for method in type_.methods:
                candidates.extend(method.annotations)
            for annotation in candidates:
                if annotation.simple_name != "SequenceGenerator":
                    continue
                name = _string(annotation.get("name"))
                if name:
                    self._sequence_generators[name] = annotation

    # -- public API ---------------------------------------------------------

    def extract(self) -> ExtractionResult:
        entities = [
            type_
            for type_ in self.type_index.values()
            if _has(type_, "Entity") and not self._ignored_entity(type_)
        ]
        if not entities:
            roots = ", ".join(str(path) for path in self.config.source_paths()) or "<none>"
            raise SourceError(
                "no @Entity classes found under " + roots + ". "
                "Check source.roots / source.include in your configuration."
            )

        for entity in sorted(entities, key=lambda item: (item.name, item.source or "")):
            self._build_table(entity)

        # Sequence names must be consistent across entities.
        return ExtractionResult(schema=self.schema, warnings=self.warnings)

    # -- entity/table -------------------------------------------------------

    def _ignored_entity(self, type_: JavaType) -> bool:
        names = {type_.name, type_.name.rsplit(".", 1)[-1]}
        return any(
            any(_match_pattern(name, pattern) for pattern in self.config.ignore_entities)
            for name in names
        )

    def _ignored_field(self, entity: JavaType, field: JavaField) -> bool:
        candidates = {
            field.name,
            f"{entity.name}.{field.name}",
            f"{entity.name.rsplit('.', 1)[-1]}.{field.name}",
        }
        return any(
            any(_match_pattern(candidate, pattern) for pattern in self.config.ignore_fields)
            for candidate in candidates
        )

    def _build_table(self, entity: JavaType) -> Table:
        entity_name = _entity_name(entity)
        table_annotation = _find(entity.annotations, "Table")
        explicit_table = None
        if table_annotation is not None:
            explicit_table = _string(table_annotation.get("name"))
        logical_table = explicit_table or entity_name
        table_name = self.naming.table(logical_table, explicit=bool(explicit_table))
        if self.config.naming.table_prefix:
            table_name = f"{self.config.naming.table_prefix}{table_name}"
        table_name = truncate_identifier(
            table_name, self.config.naming.max_identifier_length
        )

        table = Table(
            entity=entity_name,
            name=table_name,
            source=self._relative_source(entity.source),
        )

        if _has(entity, "Inheritance"):
            self.warnings.append(
                f"{entity.name}: @Inheritance is not expanded; only the entity's own "
                "table and @MappedSuperclass fields are generated"
            )
        if _has(entity, "SecondaryTable"):
            self.warnings.append(
                f"{entity.name}: @SecondaryTable is not supported; extra tables are ignored"
            )

        pk_columns: list[str] = []
        fields = list(self._all_fields(entity))
        for field in fields:
            if self._ignored_field(entity, field):
                continue
            annotations = self._merged_annotations(entity, field)
            if _skip_field(field, annotations):
                continue
            if _has_annotation(annotations, "EmbeddedId"):
                embedded = self._find_type(field.type)
                if embedded is None:
                    raise SourceError(
                        f"{entity.name}.{field.name}: cannot resolve embedded id type "
                        f"{field.type!r}"
                    )
                columns = self._embedded_columns(
                    table,
                    entity,
                    embedded,
                    prefix=field.name,
                    annotations=annotations,
                    inherited_nullable=None,
                )
                for column in columns:
                    column.primary_key = True
                    column.nullable = False
                    table.columns.append(column)
                    table.fields[column.field or ""] = column.name
                    pk_columns.append(column.name)
                continue
            if _has_annotation(annotations, "Embedded"):
                embedded = self._find_type(field.type)
                if embedded is None:
                    raise SourceError(
                        f"{entity.name}.{field.name}: cannot resolve embedded type "
                        f"{field.type!r}"
                    )
                columns = self._embedded_columns(
                    table,
                    entity,
                    embedded,
                    prefix=field.name,
                    annotations=annotations,
                    inherited_nullable=_kotlin_nullable(field),
                )
                for column in columns:
                    table.columns.append(column)
                    table.fields[column.field or ""] = column.name
                continue

            relation = _relation_kind(annotations)
            if relation is not None:
                if relation in {"OneToMany", "ManyToMany", "ElementCollection"}:
                    if relation == "ManyToMany":
                        self.warnings.append(
                            f"{entity.name}.{field.name}: @ManyToMany join table is not generated"
                        )
                    elif relation == "ElementCollection":
                        self.warnings.append(
                            f"{entity.name}.{field.name}: @ElementCollection table is not generated"
                        )
                    continue
                if _string(_find(annotations, relation).get("mappedBy") if _find(annotations, relation) else None):
                    continue
                columns = self._relation_columns(
                    table, entity, field, annotations, relation
                )
                for column in columns:
                    if _has_annotation(annotations, "Id"):
                        column.primary_key = True
                        column.nullable = False
                        pk_columns.append(column.name)
                    table.columns.append(column)
                    table.fields[column.field or ""] = column.name
                continue

            column = self._basic_column(
                table,
                entity,
                field.name,
                field.type,
                annotations,
                source_field=field.name,
                entity_field_name=f"{field.name}",
                inherited_nullable=_kotlin_nullable(field),
            )
            if _has_annotation(annotations, "Id"):
                column.primary_key = True
                column.nullable = False
                pk_columns.append(column.name)
            table.columns.append(column)
            table.fields[column.field or ""] = column.name

        if not pk_columns:
            raise SourceError(
                f"{entity.name}: no @Id property found. pgroll-generator needs a "
                "primary key (or @EmbeddedId) to generate a pgroll migration."
            )

        pk_name = truncate_identifier(
            render_pattern(
                self.config.naming.primary_key,
                table=table.name,
                entity=entity_name,
                columns="_".join(pk_columns),
            ),
            self.config.naming.max_identifier_length,
        )
        table.constraints.append(
            Constraint(name=pk_name, type="primary_key", columns=list(pk_columns))
        )

        self._add_table_constraints(table, entity)
        self._add_indexes(table, entity)
        self.schema.tables[table.name] = table
        return table

    # -- field collection ---------------------------------------------------

    def _all_fields(self, entity: JavaType, seen: set[str] | None = None) -> list[JavaField]:
        seen = seen or set()
        if entity.name in seen:
            return []
        seen.add(entity.name)
        fields: dict[str, JavaField] = {}
        for supertype_name in entity.supertypes:
            supertype = self._find_type(supertype_name)
            if supertype is None:
                continue
            if _has(supertype, "MappedSuperclass") or _has(supertype, "Entity"):
                for field in self._all_fields(supertype, seen):
                    fields[field.name] = field
        # Subclass fields override superclass fields with the same name while
        # keeping the inherited ordering.
        for field in entity.fields:
            fields[field.name] = field
        return list(fields.values())

    def _relevant_types(self, entity: JavaType) -> list[JavaType]:
        types: list[JavaType] = []
        seen: set[str] = set()

        def visit(type_: JavaType) -> None:
            if type_.name in seen:
                return
            seen.add(type_.name)
            types.append(type_)
            for supertype_name in type_.supertypes:
                supertype = self._find_type(supertype_name)
                if supertype is not None and (
                    _has(supertype, "MappedSuperclass") or _has(supertype, "Entity")
                ):
                    visit(supertype)

        visit(entity)
        return types

    def _merged_annotations(self, entity: JavaType, field: JavaField) -> list[Annotation]:
        annotations = list(field.annotations)
        existing = {annotation.simple_name for annotation in annotations}
        for type_ in self._relevant_types(entity):
            for method in type_.methods:
                if not _is_getter_for(method, field.name):
                    continue
                for annotation in method.annotations:
                    if annotation.simple_name not in existing:
                        annotations.append(annotation)
                        existing.add(annotation.simple_name)
        return annotations

    def _embedded_columns(
        self,
        table: Table,
        entity: JavaType,
        embedded: JavaType,
        *,
        prefix: str,
        annotations: list[Annotation],
        inherited_nullable: bool | None,
        inherited_overrides: dict[str, list[Annotation]] | None = None,
    ) -> list[Column]:
        overrides = dict(inherited_overrides or {})
        overrides.update(_attribute_overrides(annotations))
        columns: list[Column] = []
        for field in self._all_fields(embedded):
            nested_annotations = self._merged_annotations(embedded, field)
            if _skip_field(field, nested_annotations):
                continue
            nested_prefix = f"{prefix}.{field.name}"
            field_nullable = _combine_nullable(
                _kotlin_nullable(field), inherited_nullable
            )
            if _has_annotation(nested_annotations, "Embedded"):
                nested_type = self._find_type(field.type)
                if nested_type is None:
                    raise SourceError(
                        f"{embedded.name}.{field.name}: cannot resolve embedded type "
                        f"{field.type!r}"
                    )
                columns.extend(
                    self._embedded_columns(
                        table,
                        embedded,
                        nested_type,
                        prefix=nested_prefix,
                        annotations=nested_annotations,
                        inherited_nullable=field_nullable,
                        inherited_overrides=overrides,
                    )
                )
                continue
            relative_prefix = nested_prefix.split(".", 1)[-1]
            override = (
                overrides.get(nested_prefix)
                or overrides.get(relative_prefix)
                or overrides.get(field.name)
                or overrides.get(nested_prefix.rsplit(".", 1)[-1])
            )
            column = self._basic_column(
                table,
                entity,
                nested_prefix,
                field.type,
                override + nested_annotations if override else nested_annotations,
                source_field=field.name,
                entity_field_name=nested_prefix,
                inherited_nullable=field_nullable,
            )
            columns.append(column)
        return columns

    # -- columns ------------------------------------------------------------

    def _basic_column(
        self,
        table: Table,
        entity: JavaType,
        logical_name: str,
        java_type: str,
        annotations: list[Annotation],
        *,
        source_field: str,
        entity_field_name: str,
        inherited_nullable: bool | None,
    ) -> Column:
        column_annotation = _find(annotations, "Column")
        explicit_name = _string(column_annotation.get("name")) if column_annotation else None
        if explicit_name:
            column_name = self.naming.column(explicit_name, explicit=True)
        else:
            column_name = self.naming.column(logical_name.replace(".", "_"), explicit=False)
        column_name = truncate_identifier(
            column_name, self.config.naming.max_identifier_length
        )

        column_definition = (
            _string(column_annotation.get("columnDefinition")) if column_annotation else None
        )
        parsed_definition = (
            parse_column_definition(column_definition) if column_definition else None
        )
        length = _int(column_annotation.get("length")) if column_annotation else None
        precision = _int(column_annotation.get("precision")) if column_annotation else None
        scale = _int(column_annotation.get("scale")) if column_annotation else None
        enumerated = _enum_name(
            _find(annotations, "Enumerated").get("value")
            if _find(annotations, "Enumerated")
            else None
        )
        jdbc_code = _jdbc_code(annotations)
        is_enum = _has_annotation(annotations, "Enumerated") or (
            _simple_type_name(java_type) in self._simple_index
            and self._simple_index[_simple_type_name(java_type)].kind == "enum"
        )
        lob = _has_annotation(annotations, "Lob")
        array = _simple_type_name(java_type).endswith("[]")

        sql_type = self.mapper.map(
            java_type,
            column_definition=column_definition,
            length=length,
            precision=precision,
            scale=scale,
            enumerated=enumerated,
            lob=lob,
            jdbc_code=jdbc_code,
            is_enum=is_enum,
            array=array,
        )
        temporal = _enum_name(
            _find(annotations, "Temporal").get("value")
            if _find(annotations, "Temporal")
            else None
        )
        if temporal and not column_definition:
            sql_type = {
                "DATE": "date",
                "TIME": "time(6)",
                "TIMESTAMP": "timestamp(6)",
            }.get(temporal.upper(), sql_type)

        nullable = self._resolve_nullable(
            entity,
            java_type,
            annotations,
            inherited_nullable=inherited_nullable,
            parsed_definition=parsed_definition,
        )

        default = None
        column_default = _find(annotations, "ColumnDefault")
        if column_default is not None:
            default = _string(column_default.get("value"))
        if default is None and parsed_definition is not None:
            default = parsed_definition.default
        if parsed_definition is not None and parsed_definition.nullable is not None:
            nullable = parsed_definition.nullable

        unique = bool(_bool(column_annotation.get("unique")) if column_annotation else False)
        if parsed_definition is not None and parsed_definition.unique:
            unique = True

        column = Column(
            name=column_name,
            sql_type=sql_type,
            nullable=nullable,
            unique=unique,
            default=default,
            field=entity_field_name,
        )

        comment = _find(annotations, "Comment")
        if comment is not None:
            column.comment = _string(comment.get("value"))

        self._apply_generation(entity, column, annotations, table)
        return column

    def _resolve_nullable(
        self,
        entity: JavaType,
        java_type: str,
        annotations: list[Annotation],
        *,
        inherited_nullable: bool | None,
        parsed_definition: Any,
    ) -> bool:
        explicit: bool | None = None
        column = _find(annotations, "Column")
        if column is not None:
            value = column.get("nullable")
            if value is not None:
                explicit = _bool(value)
        basic = _find(annotations, "Basic")
        if basic is not None:
            value = basic.get("optional")
            if value is not None:
                explicit = _bool(value)
        if explicit is not None:
            return explicit
        if _has_annotation(annotations, "Id") or _has_annotation(annotations, "EmbeddedId"):
            return False
        if _has_annotation(annotations, "Version"):
            return False
        if inherited_nullable is not None:
            return inherited_nullable
        return not _is_primitive(java_type)

    def _apply_generation(
        self,
        entity: JavaType,
        column: Column,
        annotations: list[Annotation],
        table: Table,
    ) -> None:
        generated = _find(annotations, "GeneratedValue")
        if generated is None:
            return
        if not (
            _has_annotation(annotations, "Id")
            or _has_annotation(annotations, "EmbeddedId")
        ):
            # @GeneratedValue is only meaningful on the identifier.  Ignore it
            # elsewhere instead of creating an unexpected sequence.
            return
        strategy = _enum_name(generated.get("strategy")) or "AUTO"
        if strategy not in _GENERATION_STRATEGIES:
            strategy = strategy.upper()
        if strategy not in _GENERATION_STRATEGIES:
            raise SourceError(
                f"{entity.name}.{column.field}: unknown GenerationType {strategy!r}"
            )
        if strategy == "NONE":
            return
        if strategy == "AUTO" and column.sql_type.lower() == "uuid":
            # Hibernate's AUTO strategy uses UUID generation for UUID ids
            # rather than a database sequence.
            column.sql_type = "uuid"
            return
        if strategy == "UUID":
            column.sql_type = column.sql_type if column.sql_type.lower() == "uuid" else "uuid"
            return
        if strategy == "TABLE":
            raise SourceError(
                f"{entity.name}.{column.field}: GenerationType.TABLE is not supported by "
                "Hibernate on PostgreSQL in this generator; use SEQUENCE or IDENTITY"
            )
        if strategy == "AUTO":
            strategy = self.config.sequences.auto_strategy.upper()

        generator_name = _string(generated.get("generator"))
        sequence_generator = None
        if generator_name:
            sequence_generator = self._find_sequence_generator(
                entity, annotations, generator_name
            )
        if strategy == "IDENTITY":
            column.identity = Identity(
                user_specified_values="BY DEFAULT",
                sequence_options=None,
            )
            return

        # SEQUENCE (including AUTO mapped to sequence)
        if self.config.sequences.mode == "none":
            return
        allocation_size = self.config.sequences.allocation_size
        initial_value = self.config.sequences.initial_value
        explicit_sequence = False
        if sequence_generator is not None:
            configured_allocation = _int(sequence_generator.get("allocationSize"))
            if configured_allocation is not None:
                allocation_size = configured_allocation
            configured_initial = _int(sequence_generator.get("initialValue"))
            if configured_initial is not None:
                initial_value = configured_initial
            sequence_name = _string(sequence_generator.get("sequenceName"))
            if sequence_name:
                explicit_sequence = True
            elif generator_name:
                sequence_name = generator_name
                explicit_sequence = True
            else:
                sequence_name = self._implicit_sequence_name(table.name)
        else:
            if generator_name:
                self.warnings.append(
                    f"{entity.name}.{column.field}: @GeneratedValue(generator={generator_name!r}) "
                    "has no matching @SequenceGenerator; using it as the sequence name"
                )
                sequence_name = generator_name
                explicit_sequence = True
            else:
                sequence_name = self._implicit_sequence_name(table.name)

        sequence_name = self.naming.sequence(
            sequence_name, explicit=explicit_sequence
        )
        sequence_name = truncate_identifier(
            sequence_name, self.config.naming.max_identifier_length
        )
        column.sequence = sequence_name
        existing = self.schema.sequences.get(sequence_name)
        if existing is None:
            self.schema.sequences[sequence_name] = Sequence(
                name=sequence_name,
                allocation_size=allocation_size,
                initial_value=initial_value,
                table=table.name,
                column=column.name,
                explicit=explicit_sequence,
            )
        else:
            if (
                existing.allocation_size != allocation_size
                or existing.initial_value != initial_value
            ):
                raise SourceError(
                    f"sequence {sequence_name!r} is declared with conflicting options "
                    f"({existing.allocation_size}/{existing.initial_value} vs "
                    f"{allocation_size}/{initial_value}); make the @SequenceGenerator "
                    "definitions consistent"
                )
            if existing.table and (
                existing.table != table.name or existing.column != column.name
            ):
                # The sequence is shared (for example a @SequenceGenerator on a
                # @MappedSuperclass).  It is not owned by a single table/column,
                # so do not use it for table-rename detection.
                existing.table = None
                existing.column = None

    def _implicit_sequence_name(self, table_name: str) -> str:
        if self.config.sequences.mode == "single":
            return self.config.sequences.single_name
        return render_pattern(self.config.sequences.pattern, table=table_name)

    def _find_sequence_generator(
        self,
        entity: JavaType,
        annotations: list[Annotation],
        name: str,
    ) -> Annotation | None:
        for annotation in annotations:
            if annotation.simple_name == "SequenceGenerator" and _string(annotation.get("name")) == name:
                return annotation
        for annotation in entity.annotations:
            if annotation.simple_name == "SequenceGenerator" and _string(annotation.get("name")) == name:
                return annotation
        return self._sequence_generators.get(name)

    # -- relations ----------------------------------------------------------

    def _relation_columns(
        self,
        table: Table,
        entity: JavaType,
        field: JavaField,
        annotations: list[Annotation],
        relation: str,
    ) -> list[Column]:
        target = self._find_type(field.type)
        if target is None or not _has(target, "Entity"):
            raise SourceError(
                f"{entity.name}.{field.name}: relation target {_simple_type_name(field.type)!r} "
                "is not an @Entity found in the configured source roots. Add its source "
                "root or ignore this field with ignore_fields."
            )
        target_table = self._table_name_for(target)
        target_ids = self._id_columns(target)
        if not target_ids:
            raise SourceError(
                f"{entity.name}.{field.name}: relation target {target.name} has no @Id"
            )
        if len(target_ids) > 1:
            raise SourceError(
                f"{entity.name}.{field.name}: relation target {target.name} has a "
                "composite primary key; composite foreign keys are not supported yet"
            )

        join_columns = _join_columns(annotations)
        if len(join_columns) > 1 and len(target_ids) > 1 and len(join_columns) != len(target_ids):
            raise SourceError(
                f"{entity.name}.{field.name}: composite @JoinColumns are not supported "
                "yet; use a single @JoinColumn"
            )
        if len(join_columns) > 1:
            raise SourceError(
                f"{entity.name}.{field.name}: composite foreign keys are not supported yet"
            )
        join = join_columns[0] if join_columns else None

        fk_annotation = _find(annotations, "OnDelete")
        on_delete = None
        if fk_annotation is not None:
            action = _enum_name(fk_annotation.get("action"))
            on_delete = {
                "CASCADE": "CASCADE",
                "SET_NULL": "SET NULL",
                "SET_DEFAULT": "SET DEFAULT",
                "RESTRICT": "RESTRICT",
                "NO_ACTION": "NO ACTION",
            }.get(action or "")
        on_update = None

        nullable = self._relation_nullable(entity, field, annotations, join, relation)
        unique = bool(_bool(join.get("unique")) if join else False)
        foreign_key_names = _foreign_key_names(join)

        columns: list[Column] = []
        for target_id in target_ids:
            referenced_column = target_id.name
            if join is not None:
                referenced = _string(join.get("referencedColumnName"))
                if referenced:
                    referenced_column = referenced
            explicit_name = _string(join.get("name")) if join else None
            if explicit_name:
                column_name = self.naming.column(explicit_name, explicit=True)
            else:
                base = f"{field.name}_{referenced_column}"
                column_name = self.naming.column(base, explicit=False)
            column_name = truncate_identifier(
                column_name, self.config.naming.max_identifier_length
            )
            fk_name = None
            if foreign_key_names:
                fk_name = foreign_key_names[0]
            if not fk_name:
                fk_name = render_pattern(
                    self.config.naming.foreign_key,
                    table=table.name,
                    column=column_name,
                    target=target_table,
                    field=field.name,
                )
            fk_name = truncate_identifier(
                fk_name, self.config.naming.max_identifier_length
            )
            columns.append(
                Column(
                    name=column_name,
                    sql_type=target_id.sql_type,
                    nullable=nullable,
                    unique=unique,
                    references=Reference(
                        table=target_table,
                        column=referenced_column,
                        name=fk_name,
                        on_delete=on_delete,
                        on_update=on_update,
                        field=field.name,
                    ),
                    field=field.name,
                )
            )
        return columns

    def _relation_nullable(
        self,
        entity: JavaType,
        field: JavaField,
        annotations: list[Annotation],
        join: Annotation | None,
        relation: str,
    ) -> bool:
        if join is not None and join.get("nullable") is not None:
            return _bool(join.get("nullable"))
        relation_annotation = _find(annotations, relation)
        if relation_annotation is not None and relation_annotation.get("optional") is not None:
            return _bool(relation_annotation.get("optional"))
        kotlin_nullable = _kotlin_nullable(field)
        if kotlin_nullable is not None:
            return kotlin_nullable
        return True

    def _table_name_for(self, entity: JavaType) -> str:
        entity_name = _entity_name(entity)
        table_annotation = _find(entity.annotations, "Table")
        explicit = _string(table_annotation.get("name")) if table_annotation else None
        logical = explicit or entity_name
        table_name = self.naming.table(logical, explicit=bool(explicit))
        if self.config.naming.table_prefix:
            table_name = f"{self.config.naming.table_prefix}{table_name}"
        return truncate_identifier(table_name, self.config.naming.max_identifier_length)

    def _relative_source(self, source: str | None) -> str | None:
        if not source:
            return None
        try:
            return Path(source).resolve().relative_to(self.config.root).as_posix()
        except ValueError:
            return Path(source).as_posix()

    def _id_columns(self, entity: JavaType) -> list[_IdColumn]:
        result: list[_IdColumn] = []
        for field in self._all_fields(entity):
            annotations = self._merged_annotations(entity, field)
            if _has_annotation(annotations, "EmbeddedId"):
                embedded = self._find_type(field.type)
                if embedded is None:
                    continue
                for inner in self._all_fields(embedded):
                    inner_annotations = self._merged_annotations(embedded, inner)
                    if _skip_field(inner, inner_annotations):
                        continue
                    column = self._basic_column_for_id(
                        entity, field.name, inner, inner_annotations
                    )
                    if column:
                        result.append(column)
                continue
            if _has_annotation(annotations, "Id"):
                column = self._basic_column_for_id(
                    entity, field.name, field, annotations
                )
                if column:
                    result.append(column)
        return result

    def _basic_column_for_id(
        self,
        entity: JavaType,
        logical_prefix: str,
        field: JavaField,
        annotations: list[Annotation],
    ) -> _IdColumn | None:
        column_annotation = _find(annotations, "Column")
        explicit_name = _string(column_annotation.get("name")) if column_annotation else None
        if explicit_name:
            column_name = self.naming.column(explicit_name, explicit=True)
        else:
            column_name = self.naming.column(
                f"{logical_prefix}_{field.name}" if logical_prefix != field.name else field.name,
                explicit=False,
            )
        column_name = truncate_identifier(
            column_name, self.config.naming.max_identifier_length
        )
        column_definition = (
            _string(column_annotation.get("columnDefinition")) if column_annotation else None
        )
        try:
            sql_type = self.mapper.map(
                field.type,
                column_definition=column_definition,
                length=_int(column_annotation.get("length")) if column_annotation else None,
                precision=_int(column_annotation.get("precision")) if column_annotation else None,
                scale=_int(column_annotation.get("scale")) if column_annotation else None,
                enumerated=_enum_name(
                    _find(annotations, "Enumerated").get("value")
                    if _find(annotations, "Enumerated")
                    else None
                ),
                lob=_has_annotation(annotations, "Lob"),
                jdbc_code=_jdbc_code(annotations),
                is_enum=False,
            )
        except SourceError:
            return None
        return _IdColumn(name=column_name, sql_type=sql_type, field=field.name)

    # -- table constraints/indexes -----------------------------------------

    def _add_table_constraints(self, table: Table, entity: JavaType) -> None:
        table_annotation = _find(entity.annotations, "Table")
        if table_annotation is not None:
            unique_constraints = _annotation_list(table_annotation.get("uniqueConstraints"))
            for unique in unique_constraints:
                columns = _string_list(unique.get("columnNames"))
                if not columns:
                    continue
                physical = [
                    self._physical_column(table, column_name) for column_name in columns
                ]
                if any(name is None for name in physical):
                    self.warnings.append(
                        f"{entity.name}: unique constraint references unknown column(s) "
                        f"{columns}"
                    )
                    continue
                name = _string(unique.get("name")) or render_pattern(
                    self.config.naming.unique,
                    table=table.name,
                    columns="_".join(physical),
                )
                name = truncate_identifier(
                    name, self.config.naming.max_identifier_length
                )
                if any(
                    constraint.type == "unique"
                    and constraint.columns == physical
                    for constraint in table.constraints
                ):
                    continue
                table.constraints.append(
                    Constraint(name=name, type="unique", columns=physical)
                )
        # Hibernate @Check is a type-level annotation.
        for check in _all_annotations(entity, "Check"):
            expression = _string(check.get("constraints"))
            if not expression:
                continue
            columns = _string_list(check.get("columns"))
            physical = [
                self._physical_column(table, column) for column in columns
            ]
            name = render_pattern(
                self.config.naming.check,
                table=table.name,
                columns="_".join(column for column in physical if column) or "table",
            )
            table.constraints.append(
                Constraint(
                    name=truncate_identifier(
                        name, self.config.naming.max_identifier_length
                    ),
                    type="check",
                    columns=[column for column in physical if column],
                    check=expression,
                )
            )

    def _add_indexes(self, table: Table, entity: JavaType) -> None:
        table_annotation = _find(entity.annotations, "Table")
        if table_annotation is None:
            return
        self._append_indexes(
            table, _annotation_list(table_annotation.get("indexes")), entity
        )

    def _append_indexes(
        self, table: Table, annotations: list[Annotation], entity: JavaType
    ) -> None:
        for index in annotations:
            if index.simple_name != "Index":
                continue
            column_list = _string(index.get("columnList")) or ""
            columns: list[str] = []
            unsupported = False
            unresolved = False
            for raw in column_list.split(","):
                raw = raw.strip()
                if not raw:
                    continue
                raw = re.sub(r"\s+(asc|desc)$", "", raw, flags=re.IGNORECASE)
                physical = self._physical_column(table, raw)
                if physical is None:
                    if any(char in raw for char in "()"):
                        unsupported = True
                    else:
                        unresolved = True
                        self.warnings.append(
                            f"{entity.name}: index {index.get('name')!r} references "
                            f"unknown column {raw!r}"
                        )
                    continue
                columns.append(physical)
            if unsupported or unresolved or not columns:
                if unsupported:
                    reason = "expression index is not generated; create it with a raw SQL migration"
                elif unresolved:
                    reason = (
                        "references an unknown column and is skipped rather than emitting "
                        "a partial index"
                    )
                else:
                    reason = "has no resolvable columns and is skipped"
                self.warnings.append(
                    f"{entity.name}: index {column_list!r} {reason}"
                )
                continue
            name = _string(index.get("name")) or render_pattern(
                self.config.naming.index,
                table=table.name,
                columns="_".join(columns),
            )
            name = truncate_identifier(name, self.config.naming.max_identifier_length)
            if any(existing.name == name for existing in table.indexes):
                continue
            table.indexes.append(
                Index(
                    name=name,
                    columns=columns,
                    unique=_bool(index.get("unique")),
                )
            )

    def _physical_column(self, table: Table, logical_name: str) -> str | None:
        for column in table.columns:
            if column.name == logical_name:
                return column.name
        physical = self.naming.column(logical_name, explicit=False)
        for column in table.columns:
            if column.name == physical:
                return column.name
        return None


# ---------------------------------------------------------------------------
# Annotation helpers
# ---------------------------------------------------------------------------

def _find(annotations: Iterable[Annotation], simple_name: str) -> Annotation | None:
    for annotation in annotations:
        if annotation.simple_name == simple_name:
            return annotation
    return None


def _has(owner: JavaType, simple_name: str) -> bool:
    return _find(owner.annotations, simple_name) is not None


def _has_annotation(annotations: Iterable[Annotation], simple_name: str) -> bool:
    return _find(annotations, simple_name) is not None


def _all_annotations(owner: JavaType, simple_name: str) -> list[Annotation]:
    return [a for a in owner.annotations if a.simple_name == simple_name]


def _string(value: Any) -> str | None:
    if isinstance(value, str):
        return value
    if isinstance(value, NameRef):
        return value.text
    return None


def _bool(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value.lower() == "true"
    if isinstance(value, (int, float)):
        return bool(value)
    return False


def _int(value: Any) -> int | None:
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value)
    if isinstance(value, str):
        try:
            return int(value)
        except ValueError:
            return None
    return None


def _enum_name(value: Any) -> str | None:
    if isinstance(value, NameRef):
        return value.text.rsplit(".", 1)[-1]
    if isinstance(value, str):
        return value.rsplit(".", 1)[-1]
    return None


def _simple_type_name(java_type: str) -> str:
    text = java_type.strip().rstrip("?")
    bracket = text.find("<")
    if bracket != -1:
        text = text[:bracket]
    text = text.strip().replace("[]", "")
    return text.rsplit(".", 1)[-1]


def _base_java_type(java_type: str) -> str:
    text = java_type.strip()
    if text.endswith("?"):
        text = text[:-1]
    bracket = text.find("<")
    if bracket != -1:
        text = text[:bracket]
    return text.strip()


def _kotlin_nullable(field: JavaField) -> bool | None:
    """Return Kotlin nullability, or None for Java fields."""

    type_text = field.type.strip()
    if type_text.endswith("?"):
        return True
    if field.kotlin:
        return False
    return None


def _combine_nullable(
    child: bool | None, inherited: bool | None
) -> bool | None:
    """A nested field's own nullability wins over its enclosing @Embedded."""

    if child is not None:
        return child
    return inherited


def _is_primitive(java_type: str) -> bool:
    base = _base_java_type(java_type)
    return base in {"byte", "short", "int", "long", "float", "double", "boolean", "char"}


def _relation_kind(annotations: Iterable[Annotation]) -> str | None:
    for name in ("ManyToOne", "OneToOne", "OneToMany", "ManyToMany", "ElementCollection"):
        if _has_annotation(annotations, name):
            return name
    return None


def _skip_field(field: JavaField, annotations: list[Annotation]) -> bool:
    if "static" in field.modifiers or "transient" in field.modifiers:
        return True
    if _has_annotation(annotations, "Transient"):
        return True
    if _has_annotation(annotations, "Formula") or _has_annotation(annotations, "JoinFormula"):
        return True
    return False


def _is_getter_for(method: JavaMethod, field_name: str) -> bool:
    if method.parameters:
        return False
    if method.name.startswith("get") and len(method.name) > 3:
        candidate = method.name[3].lower() + method.name[4:]
    elif method.name.startswith("is") and len(method.name) > 2:
        candidate = method.name[2].lower() + method.name[3:]
    else:
        return False
    return candidate == field_name


def _entity_name(entity: JavaType) -> str:
    annotation = _find(entity.annotations, "Entity")
    if annotation is not None:
        name = _string(annotation.get("name"))
        if name:
            return name
    return entity.name.rsplit(".", 1)[-1]


def _join_columns(annotations: list[Annotation]) -> list[Annotation]:
    join_columns = _find(annotations, "JoinColumns")
    if join_columns is not None:
        return [
            value
            for value in _annotation_list(join_columns.get("value"))
            if value.simple_name == "JoinColumn"
        ]
    join = _find(annotations, "JoinColumn")
    return [join] if join is not None else []


def _foreign_key_names(join: Annotation | None) -> list[str]:
    if join is None:
        return []
    foreign_key = join.get("foreignKey")
    if isinstance(foreign_key, Annotation):
        name = _string(foreign_key.get("name"))
        return [name] if name else []
    return []


def _jdbc_code(annotations: list[Annotation]) -> str | None:
    annotation = _find(annotations, "JdbcTypeCode")
    if annotation is None:
        return None
    value = annotation.get("value")
    return _enum_name(value)


def _attribute_overrides(annotations: list[Annotation]) -> dict[str, list[Annotation]]:
    result: dict[str, list[Annotation]] = {}

    def add(annotation: Annotation) -> None:
        name = _string(annotation.get("name"))
        column = annotation.get("column")
        if name and isinstance(column, Annotation):
            result[name] = [column]

    for annotation in annotations:
        if annotation.simple_name == "AttributeOverride":
            add(annotation)
        elif annotation.simple_name == "AttributeOverrides":
            for nested in _annotation_list(annotation.get("value")):
                if nested.simple_name == "AttributeOverride":
                    add(nested)
    return result


def _annotation_list(value: Any) -> list[Annotation]:
    if value is None:
        return []
    if isinstance(value, Annotation):
        return [value]
    if isinstance(value, list):
        return [item for item in value if isinstance(item, Annotation)]
    return []


def _string_list(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        return [value]
    if isinstance(value, list):
        return [item for item in value if isinstance(item, str)]
    return []


def _match_pattern(value: str, pattern: str) -> bool:
    import fnmatch

    return fnmatch.fnmatch(value, pattern)


def extract_schema(config: Config) -> ExtractionResult:
    paths = config.source_paths()
    if not paths:
        roots = ", ".join(config.source.roots)
        raise SourceError(
            f"none of the configured source roots exist: {roots}. "
            f"Run from the project root or fix source.roots in {config.config_path or 'the config'}."
        )
    files: list[Path] = []
    for root in paths:
        for path in sorted(root.rglob("*")):
            if path.is_file() and path.suffix.lower() in {".java", ".kt"}:
                if config.is_included(path, root):
                    files.append(path)
    if not files:
        raise SourceError(
            "no Java/Kotlin files matched source.roots/include. "
            f"Checked: {', '.join(str(path) for path in paths)}"
        )
    parsed: list[JavaType] = []
    for path in files:
        parsed.extend(collect_types([path]))
    extractor = JpaExtractor(config, parsed)
    return extractor.extract()
