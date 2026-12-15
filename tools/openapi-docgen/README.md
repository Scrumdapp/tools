# openapi-docgen

Generate the Scrumdapp API documentation from OpenAPI specs.

`openapi-docgen` reads an OpenAPI 3.x spec (for example the one springdoc
serves at `/v3/api-docs`) and writes the Obsidian markdown files of the
[documentation vault](https://github.com/Scrumdapp/documentatie) in the format
described in `Api/README.md` and the `API endpoint` template:

```
Api/
└── Checkpoint service/          # one folder per service
    ├── Checkpoints.md           # one file per controller (OpenAPI tag)
    ├── Checkpoint names.md
    └── Checkpoint sessions.md
```

Every endpoint gets the template sections: `## <naam>`,
`### %% fold %% #METHOD /path`, **Beschrijving**, **Toegang**, **Path
parameters**, **Query parameters**, **Voorbeeld request**, **Request body**,
**Voorbeeld request body**, **Voorbeeld response** and **Response status
codes**, and each file gets the usual properties block (template version,
dates, authors, reviewers, pull request log).

Running it again **updates** the files instead of overwriting them, so the
docs can be edited by hand and regenerated safely (see
[Regenerating](#regenerating-existing-files)).

See [`examples/checkpoint-service`](examples/checkpoint-service) for a
springdoc spec of the checkpoint service and the docs generated from it.

## Usage

```sh
# One service, straight from a running Spring Boot app
nix run ./tools/openapi-docgen -- generate http://localhost:3000/v3/api-docs \
  --service "Checkpoint service" \
  --output ../documentatie/Api

# A spec file (JSON or YAML) works too, as does '-' for stdin
openapi-docgen generate openapi.yaml -s "Trends service" -o ../documentatie/Api

# Show what would change, without writing
openapi-docgen generate openapi.json -s "Trends service" -o docs/Api --dry-run

# CI: exit 1 when the docs are out of date
openapi-docgen generate openapi.json -s "Trends service" -o docs/Api --check
```

Every service in one go, with a config file:

```sh
openapi-docgen init                 # writes openapi-docgen.toml
openapi-docgen generate             # uses ./openapi-docgen.toml
openapi-docgen generate -c path/to/openapi-docgen.toml
```

```toml
output = "../documentatie/Api"      # relative to this file
base_url = "https://scrumd.app/api" # prefix of the example requests
author = ""                         # Auteur(s) of new files
default_status_codes = true         # add 401/403/500/503 to every endpoint
prune = false                       # remove endpoints that left the spec
sort = false                        # reorder all endpoints in CRUD order

[[service]]
name = "Checkpoint service"
spec = "http://localhost:3000/v3/api-docs"
strip_prefix = ""                   # e.g. "/api" when the spec includes it

[service.files]                     # tag → file name overrides
"checkpoint-names-controller" = "Checkpoint namen"
```

### Options

| Option | Description |
| ------ | ----------- |
| `SPEC` | File, `http(s)://` URL or `-`. Omit to run every `[[service]]` of the config. |
| `-c, --config` | Config file. Defaults to `./openapi-docgen.toml` when it exists. |
| `-o, --output` | The `Api` folder of the vault. Every service gets a sub folder. |
| `-s, --service` | Service folder name. Defaults to the spec's `info.title` (springdoc's default `OpenAPI definition` is rejected). |
| `--base-url` | Prefix of the example requests (default `https://scrumd.app/api`). |
| `--strip-prefix` | Remove a prefix (e.g. `/api`) from every path. |
| `--file TAG=NAME` | Write the operations of `TAG` to `NAME.md`. Repeatable. |
| `--author` | `Auteur(s)` of newly created files. |
| `--prune` | Remove documented endpoints that are not in the spec. |
| `--sort` | Reorder every endpoint in CRUD order. |
| `--no-default-status-codes` | Do not add the standard 401/403/500/503 rows. |
| `--exclude-deprecated` | Skip deprecated operations. |
| `--check` | Write nothing; exit 1 when a file would change. |
| `--dry-run` | Print the files instead of writing them. |
| `--json` | Machine readable summary. |
| `--date YYYY-MM-DD` | Date used in the properties (default today). |

Exit codes: `0` success, `1` `--check` found changes, `2` invalid input.

## How the spec is mapped

| Docs | Comes from |
| ---- | ---------- |
| Folder | `--service` / `name`, otherwise `info.title` |
| File | `x-doc-file` on the operation, then `[service.files]` / `--file`, then `x-doc-file` on the tag, then the first tag. springdoc's default tags (`checkpoint-session-controller`) become a plural, sentence-cased name (`Checkpoint sessions`); other tags are kept. Untagged operations use the first path segment. |
| `## naam` | `summary`, otherwise the humanised `operationId` (`getSessionsBetweenDates` → `Get sessions between dates`) |
| Route | The path (minus `strip_prefix`); paths are written without `/api` like the docs require |
| Beschrijving | `description`; deprecated operations get a warning callout |
| Toegang | `x-access` (a list of rules, or a markdown list as a string). `security: []` becomes *Geen authenticatie nodig*. |
| Path / query parameters | `parameters` (path-level ones included). Types: `int64` → `Long`, `int32` → `Int`, `date` → `Date`, `date-time` → `DateTime`, `uuid` → `UUID`, arrays → `List<…>`, refs → their schema name. *Toelichting* is the description plus format, enum, default and bounds. |
| Request body | The JSON (or first) request body schema, flattened: `address.city`, `tags[].label`. Nullable types get a `?`. *Validatie* comes from `minLength`/`maxLength`/`minimum`/`maximum`/`pattern`/`enum`/`format`. `readOnly` fields are skipped. |
| Voorbeelden | Explicit `example`/`examples`; otherwise built from the schema (`1` for numbers, `2026-01-01` for dates, the first enum value, …). Path parameters without an example stay as `{name}` unless they are numeric. |
| Response status codes | `responses`. Error codes come from `x-error-code` (a string or list), an `UPPER_SNAKE` description (`USER_NOT_FOUND`), or a default per status (`404` → `NOT_FOUND`). HTTP reason phrases such as `Not Found` are not repeated as explanation. |

Operations with `x-docgen-ignore: true` or `x-internal: true` are skipped.

### Adding the extensions with springdoc

```kotlin
@Operation(
    summary = "Een sessie ophalen",
    description = "Haal een checkpoint sessie van een groep op.",
    extensions = [Extension(properties = [
        ExtensionProperty(name = "x-access", value = "[\"Gebruiker moet toegang hebben tot de groep\"]", parseValue = true),
    ])],
)
@ApiResponse(responseCode = "404", description = "SESSION_NOT_FOUND")
@GetMapping("/{sessionId}")
fun getSession(...)
```

`@Tag(name = "Checkpoint sessions")` on the controller sets the file name.

## Regenerating existing files

When a file already exists it is merged, endpoint by endpoint (matched on
method and path, ignoring path parameter names):

- **Properties** are kept; `Laatste update` is set to today only when the
  file actually changes. Files without properties do not get them.
- **Title, Beschrijving, Toegang**: the spec wins when it has a value
  (`summary`, `description`, `x-access`), otherwise the hand-written text stays.
- **Parameter and request body tables** follow the spec (rows are added and
  removed), but empty cells are filled from the old row, so hand-written
  explanations survive. Text below a table (such as allowed combinations) stays.
- **Examples**: hand-written examples stay unless the spec has explicit ones.
- **Status codes**: a hand-curated error code (`404 USER_NOT_FOUND`) wins over a
  generic default (`404 NOT_FOUND`); rows that are not in the spec stay.
- **Extra blocks** (`**Combinaties:**`), text between the headings, and
  sections without an endpoint heading keep their place.
- **Endpoints that are not in the spec** stay, because the docs are written
  before the endpoint is built. They are reported; `--prune` removes them.
- **Order**: existing endpoints keep their order, new ones are placed at their
  CRUD position (path, then `GET`, `POST`, `PUT`, `PATCH`, `DELETE`).
  `--sort` reorders everything.

Tables are re-aligned on the first run; after that a run without spec changes
leaves every file untouched (`--check` exits `0`).

## Development

```sh
nix develop ./tools/openapi-docgen
cd tools/openapi-docgen
python -m unittest discover -s tests -t . -v
python -m openapidocgen generate -c examples/checkpoint-service/openapi-docgen.toml --check
```

The tool only needs the Python standard library; PyYAML is used for YAML specs
when it is installed (it is included in the Nix package and dev shell).

```sh
nix build ./tools/openapi-docgen          # package
nix run ./tools/openapi-docgen -- --help  # app
nix flake check ./tools/openapi-docgen    # unit tests
```
