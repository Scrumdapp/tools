# Verification

This file records how the generator was verified. Commands are run from the
repository root.

## Unit and CLI suite

```bash
python -m unittest discover -s tests -t . -v
```

Expected: **116 tests, 1 skipped** (the skip is the opt-in pgroll integration
test unless `PGROLL_BIN`/`PGROLL_TEST_URL` are set).

The same suite was also run on Linux with Python 3.12:

```bash
docker run --rm -v "$PWD:/work" -w /work python:3.12-slim sh -c \
  'pip install --quiet pyyaml && python -m unittest discover -s tests -t .'
```

Result: `OK (skipped=1)`.

The packaged CLI was checked with:

```bash
docker run --rm -v "$PWD:/work" -w /work python:3.12-slim sh -c \
  'pip install --quiet . && pgrollgen --version && pgrollgen generate -c examples/checkpoint-service/pgrollgen.toml --check'
```

Result: `0.1.0`, `up to date: no changes`, exit 0.

## Nix flake

```bash
nix build .#default .#checks.x86_64-linux.default
```

Result (paths shortened):

```text
/nix/store/...-pgroll-generator-0.1.0
/nix/store/...-pgroll-generator-tests
```

The packaged CLI was run from the flake:

```bash
nix run .# -- --version
# 0.1.0
```

The devenv shell is entered with `nix develop --no-pure-eval` (the flag is
required for devenv's project-root detection in flake mode):

```bash
nix develop --no-pure-eval --command sh -c \
  'python --version && python -c "import yaml; print(yaml.__version__)" && pgrollgen --version'
```

Observed:

```text
pgroll-generator dev shell
  pgrollgen --help       run the CLI
  generate               generate migrations
  check                  CI check (exit 1 when pending)
  test                   run the unit suite
  build                  build a wheel into ./dist
0.1.0
Python 3.12.16
6.0.3
0.1.0
```

`devenv.nix` provides the same Python 3.12 + PyYAML environment for
`devenv shell`, plus the `generate`, `check`, `test`, `build` and `lint`
scripts and an `enterTest` hook for `devenv test`.

## pgroll integration

The generated files were applied with the real pgroll binary (v0.16.3) against
PostgreSQL 16. Each fixture uses a fresh database:

```bash
PGROLL_BIN=/path/to/pgroll \
PGROLL_TEST_URL=postgres://postgres:secret@localhost:5432/fresh_db?sslmode=disable \
PGROLL_FIXTURE=java-app \
python -m unittest tests.test_pgroll_integration -v
```

Fixtures verified:

| Fixture | What it covers | Result |
| --- | --- | --- |
| `java-app` | Java entities, mapped superclass, shared sequence, embedded columns, enums, `@Lob`, JSON default, indexes, unique constraints, FK cascade | OK |
| `cycle-app` | self-referencing FK and mutually-referencing tables (deferred `create_constraint`) | OK |
| `identity-app` | `IDENTITY`, `AUTO` sequence, `UUID` id | OK |
| `checkpoint-service` | Kotlin entities, inferred property types, `@SequenceGenerator(allocationSize=1)`, arrays, `text[]`, checkpoint-style output | OK |

The committed `examples/checkpoint-service/migrations` were also applied
directly:

```bash
pgroll init --postgres-url "$URL"
pgroll migrate examples/checkpoint-service/migrations --postgres-url "$URL" --complete
```

Result: both `V001__init` and `V002__create_sequences` succeeded; the database
contains the three tables and the expected sequences (`INCREMENT BY 1` for
`check_point_names_seq`, `INCREMENT BY 50` for the others).

## Incremental scenarios verified against PostgreSQL

| Scenario | Generated operation | Result |
| --- | --- | --- |
| add `NOT NULL` column with existing rows | `add_column` + `up: "''"` | backfilled empty string |
| add column with volatile default | `add_column` + `default: now()` + `up: now()` | existing row backfilled, default installed |
| change `Int` → `Long` | `alter_column` + casts | type changed |
| make a nullable column non-null | `alter_column` + `COALESCE` | null backfilled |
| rename table + column + implicit sequence | `rename_table`, `rename_column`, `ALTER SEQUENCE ... RENAME` | all renamed |
| add unique constraint to existing table | `create_constraint` | constraint created |
| add check constraint to existing table | isolated `sql` with `NOT VALID` | constraint created without table duplication |
| add FK column to existing table | `add_column` with `references` | FK created |
| add a default to an existing column | `alter_column` with `default` | default installed |
| drop column/table/sequence | `drop_column`, `drop_table`, `DROP SEQUENCE` (opt-in) | dropped |
