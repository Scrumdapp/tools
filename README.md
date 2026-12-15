# Scrumdapp tools

A collection of small, self-contained tools used across Scrumdapp.

Every tool lives in its own directory and ships its own Nix flake, so it can be
developed, built and run without touching the rest of the repository.

## Structure

```
tools/
├── README.md          # this file
├── WORKFLOW.md        # mandatory contribution and PR rules
├── flake.nix          # root flake: builds and runs every registered tool
├── flake.lock
└── <tool>/
    ├── flake.nix      # dev shell, package, runnable app
    ├── flake.lock
    ├── README.md      # what the tool does and how to use it
    └── ...
```

## Using a tool

Each tool exposes the same flake outputs, so the commands are identical for
every tool:

```sh
# Open a development shell with all dependencies
nix develop ./tools/<tool>

# Build the tool
nix build ./tools/<tool>

# Run the packaged application
nix run ./tools/<tool>
```

The root flake aggregates every registered tool, so the same build and run also
work from the repository root:

```sh
# Build a tool from the root
nix build .#<tool>

# Run a tool from the root
nix run .#<tool>

# List everything the repository provides
nix flake show
```

Some tools add extra packages or apps; check the tool's own `README.md` and
`nix flake show ./tools/<tool>`.

## Tools

| Tool | Description |
| ---- | ----------- |
| [`pgroll-generator`](tools/pgroll-generator/README.md) | Generate pgroll migrations from Spring Data JPA / Hibernate entities |
| [`spring-client-generator`](tools/spring-client-generator/README.md) | Generate Spring (Kotlin) request services from OpenAPI specifications |

## Contributing

Read [`WORKFLOW.md`](WORKFLOW.md) before opening a pull request. In short:

- One tool per pull request, one feature or fix per pull request.
- Branch names: `feature/<tool>/<feature>` and `fix/<tool>/<issue>`.
- Commits follow [Conventional Commits](https://gist.github.com/qoomon/5dfcdf8eec66a051ecd85625518cfd13)
  with the tool name as scope.
- Every tool has a flake with a dev shell, a build, and a packaged app.
- Every tool is registered in the root `flake.nix` so it can be built and run
  from the repository root.
- Large features go into a draft `stack/<tool>/<feature>` pull request that
  collects smaller reviewed pull requests.
- Never commit to `main`, and never merge a pull request without a review from
  someone other than the author.

## License

See [`LICENSE`](LICENSE).
