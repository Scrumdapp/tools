# Architecture

`pgroll-generator` is a pipeline of small, testable stages.

```text
Java/Kotlin files
      │  javasrc.py (tokens, annotations, classes, Kotlin properties)
      ▼
   JavaType[]
      │  extract.py (JPA semantics, naming, types, sequences)
      ▼
   Schema {tables, sequences}
      │  diff.py (old ledger schema vs new schema)
      ▼
   DiffResult {schema operations, isolated SQL, warnings}
      │  generate.py (versioning, filenames, ledger)
      ▼
   migrations/V006__name.yaml + .pgroll-generator.json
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

The result is serialisable and is stored in the ledger. That snapshot, not the
database, is the source of truth for the next diff.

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
- altered columns (`alter_column` with casts/COALESCE backfills)
- new indexes/unique constraints
- drops, only when the corresponding `allow_drop_*` option is enabled

Foreign keys to tables created later in the same migration are deferred into a
`create_constraint` operation after all `create_table` operations. This handles
self-references and cycles; pgroll validates a `create_table` foreign key
against tables that already exist.

CHECK constraints on existing tables cannot use pgroll's `create_constraint`
safely (it duplicates/backfills every covered column, which fails for primary
keys), so they are emitted as isolated raw SQL with `NOT VALID`.

## YAML writer

`yamlgen.py` is a small deterministic writer, not a generic YAML library. It
uses the checkpoint-service style:

- two-space indentation
- block lists
- `V{version:03d}__{slug}.yaml` names
- block scalars for multi-line SQL
- safe quoting for SQL literals such as `''` and `'{}'::jsonb`

## Ledger and versioning

The ledger holds:

- the last generated schema snapshot
- the last version and generated file list with content fingerprints
- hashes of the source files

It lives at the project root, outside `migrations/`, because pgroll reads every
JSON/YAML file in that directory. On each run:

1. scan existing migration files and reject duplicate version numbers
2. load the ledger (if any)
3. extract the current schema
4. diff and allocate the next version(s)
5. write files, then update the ledger atomically (temp file + `os.replace`)

`adopt` snapshots the current entities without writing a migration, which is
how an existing project with hand-written migrations is onboarded.
