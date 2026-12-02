# Architecture

`pgroll-generator` is a pipeline of small, testable stages.

```text
Java/Kotlin files                      migrations/V001..V005.yaml
      │  javasrc.py                          │  replay.py (YAML/JSON + SQL)
      ▼                                      ▼
   JavaType[]                        old Schema {tables, sequences}
      │  extract.py                          │
      ▼                                      │
new Schema {tables, sequences}               │
      └──────────────┬───────────────────────┘
                     ▼
              diff.py (old vs new)
                     │
                     ▼
      DiffResult {schema operations, isolated SQL, warnings}
                     │  generate.py (versioning, filenames)
                     ▼
         migrations/V006__name.yaml
```

## Source reader

`javasrc.py` is not a compiler. It tokenises Java and Kotlin, then extracts:

- type declarations (`class`, `interface`, `enum`, `record`, Kotlin `object`)
- annotations, including named arguments, nested annotations and arrays
- fields and Kotlin properties
- primary-constructor properties and non-property parameters (used for type
  inference in `var groupId = group_id`)
- getters (so Java property-access annotations are picked up)

Kotlin statements are newline terminated; Java declarations are terminated by
`;` or a body. Method bodies and initialisers are skipped.

## JPA extraction

`extract.py` turns each `@Entity` into a `Table`:

- table/column names go through `NamingStrategy` (Spring's underscore strategy
  by default)
- `@MappedSuperclass` fields are inherited in declaration order
- `@Embedded` fields are flattened with the embedded attribute prefix
- owning `@ManyToOne` / `@OneToOne` relations become FK columns; `mappedBy`
  collections are ignored
- primary keys become a named `primary_key` table constraint (matching the
  checkpoint-service style)
- `@Table(indexes=...)`, `@Table(uniqueConstraints=...)`, `@Check` and
  `@Column(unique=true)` are mapped to indexes/constraints
- `@GeneratedValue` is resolved using field-level, class-level and global
  `@SequenceGenerator` definitions

## Migration replay and versioning

`pgroll-generator` does not keep a separate ledger file. Instead, `replay.py`
reconstructs the current database schema directly from the existing files in
`migrations/`:

1. scan existing migration files in version order and reject duplicate version
   numbers
2. parse each YAML or JSON migration file using the built-in pure-Python YAML
   loader (`yamlgen.load_yaml`) or `json.loads`
3. replay structured pgroll operations (`create_table`, `drop_table`,
   `rename_table`, `add_column`, `drop_column`, `rename_column`,
   `alter_column`, `create_index`, `drop_index`, `create_constraint`,
   `drop_constraint`) and raw `sql` statements (`CREATE/ALTER/DROP SEQUENCE`,
   `ALTER TABLE ... ADD/DROP/VALIDATE CONSTRAINT / RENAME`,
   `CREATE/DROP TABLE`, `CREATE/DROP INDEX`, `COMMENT ON COLUMN`) onto an
   initially empty `Schema`
4. infer implicit Hibernate sequence ownership (`<table>_seq` and `nextval()`
   defaults) so table renames can also rename implicit sequences
5. diff the replayed schema against the extracted JPA schema, allocate the next
   version number(s) after the highest existing `V*` file, and write the new
   migration file(s)

## Sequences

Hibernate's sequence style is modelled explicitly:

- implicit sequence name: `<physical table>_seq` (Hibernate 6)
- default allocation size: 50
- `@SequenceGenerator` overrides name/`allocationSize`/`initialValue`
- explicit shared generators are marked `explicit` and are not renamed when a
  table is renamed
- shared sequences have no owning table/column
- `IDENTITY` is represented as pgroll's `generated.identity` column option
- `AUTO` maps to sequence or identity based on `sequences.auto_strategy`
- Hibernate 5 / Boot 2 projects can use `sequences.mode = "single"`

pgroll does not allow a raw `sql` operation in a migration that also contains
structured operations. Sequence SQL is therefore written as its own migration,
after the schema migration. Table renames and sequence renames are emitted in
that order.

## Diff

`diff.py` applies renames first, updates the old snapshot metadata, and then
computes:

- new tables (topologically sorted by foreign-key dependencies)
- new columns (`add_column`, with a type-appropriate `up` expression when the
  column is `NOT NULL` and has no default)
- altered columns (`alter_column` with casts/COALESCE backfills, comparing
  canonicalised PostgreSQL types so hand-written synonyms like `int4` /
  `integer` or `character varying` / `varchar` do not cause spurious diffs)
- new indexes/unique constraints
- drops, only when the corresponding `allow_drop_*` option is enabled

Table renames are detected from column overlap and redirected foreign keys;
column renames are paired by column shape and position.

Foreign keys to tables created later in the same migration are deferred into a
`create_constraint` operation after all `create_table` operations. This handles
self-references and cycles; pgroll validates a `create_table` foreign key
against tables that already exist.

CHECK constraints on existing tables cannot use pgroll's `create_constraint`
safely (it duplicates/backfills every covered column, which fails for primary
keys), so they are emitted as isolated raw SQL with `NOT VALID`.

## YAML reader and writer

`yamlgen.py` provides both a deterministic writer (matching the
checkpoint-service style) and a dependency-free YAML 1.2 loader (`load_yaml`):

- two-space indentation, block lists, block scalars for multi-line SQL, safe
  quoting for SQL literals such as `''` and `'{}'::jsonb`
- pure-Python parsing for block/flow collections, block scalars (`|`, `>`,
  chomping indicators), quoted strings, comments and document markers
