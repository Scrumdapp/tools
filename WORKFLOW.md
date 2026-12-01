# Workflow

This repository is a **collection of many tools**. Each tool is self-contained and lives in its own directory:

```
tools/
└── <tool>/
    ├── flake.nix
    ├── flake.lock
    └── ...
```

Every tool follows the rules below. They are mandatory for humans and for AI agents working in this repository.

---

## 1. One tool = one pull request

A new tool is added by exactly **one pull request**, and that pull request contains **only that tool**.

- Do not add two tools in one PR.
- Do not mix a new tool with changes to other tools, shared infrastructure, or documentation of unrelated tools.
- Each pull request that adds a tool includes the complete, working tool: sources, tests, `flake.nix`, `flake.lock`, and the tool's documentation (for example a `README.md`).

---

## 2. Every tool must have a Nix flake

Each tool directory **must** contain a `flake.nix` exposing at least these three capabilities:

| Capability    | Requirement                                                              | Verification                     |
| ------------- | ------------------------------------------------------------------------ | -------------------------------- |
| **Dev shell** | `devShells.<system>.default` with all build and runtime dependencies      | `nix develop ./tools/<tool>`     |
| **Building**  | `packages.<system>.<tool>` builds from source                             | `nix build ./tools/<tool>`       |
| **Packaged app** | The app is packaged as an installable/runnable application               | `nix run ./tools/<tool>`         |
| **Root registration** | The packaged build and runnable app are exposed by the repository's root `flake.nix` | `nix build .#<tool>` / `nix run .#<tool>` |

Additional packages (e.g. `packages.<system>.<tool>-image`) are allowed. `flake-utils` or `flakes.parts` may be used, but the three outputs above must exist and must work from a clean checkout without network access beyond what the flake declares.

### Root registration

The repository root has a `flake.nix` that aggregates every tool. A tool is not finished until it is registered there, because the root flake is how tools are built and run from the repository root:

1. Add an input for the tool in the root `flake.nix`:
   ```nix
   jsonfmt.url = "path:./tools/jsonfmt";
   ```
2. Add the input to `toolInputs` in the same file:
   ```nix
   jsonfmt = inputs.jsonfmt;
   ```

The root flake then exposes `packages.<system>.<tool>` and `apps.<system>.<tool>`. Provide `apps.<system>.default` in the tool flake (the packaged runnable app); if it is absent the root flake falls back to the default package's main program, so set `meta.mainProgram` correctly when the binary name differs from the tool name.

Only registered tools are part of the root `nix flake check`, and unregistered tools are considered incomplete.

The flake must build for the systems the tool actually supports; at minimum the development system (`x86_64-linux` or `aarch64-linux` unless documented otherwise).

Reference shape (example tool named `jsonfmt`):

```nix
{
  description = "jsonfmt — format JSON from the command line";

  inputs = {
    nixpkgs.url = "github:NixOS/nixpkgs/nixos-unstable";
    flake-utils.url = "github:numtide/flake-utils";
  };

  outputs = { self, nixpkgs, flake-utils }:
    flake-utils.lib.eachDefaultSystem (system:
      let
        pkgs = nixpkgs.legacyPackages.${system};
        tool = pkgs.callPackage ./package.nix { };
      in {
        packages.default = tool;      # `nix build` / `nix run`
        packages.jsonfmt = tool;      # explicit, tool-named package

        # Packaged, runnable app. Also used by the root flake.
        apps.default = {
          type = "app";
          program = "${tool}/bin/jsonfmt";
        };

        devShells.default = pkgs.mkShell {
          inputsFrom = [ tool ];
          packages = with pkgs; [ ];
        };
      });
}
```

The packaged app must be runnable with `nix run` both from its directory and from the repository root, and the package must pass `nix flake check`.

---

## 3. Commits

All commits follow **[Conventional Commits](https://gist.github.com/qoomon/5dfcdf8eec66a051ecd85625518cfd13)**:

```
<type>(<scope>): <description>

[optional body]

[optional footer]
```

Rules:

- `type` is one of `feat`, `fix`, `refactor`, `perf`, `style`, `test`, `docs`, `build`, `ops`, `chore`.
- `scope` is the **tool name** (e.g. `feat(scrumctl): add export command`). For repository-wide changes use a meaningful scope such as `repo` or `ci`, never an issue id.
- Description is imperative, present tense, lowercase, no trailing period.
- Reference issues in the footer (`Closes #123`), not in the scope.
- Breaking changes use `!` before the colon **and** a `BREAKING CHANGE:` footer.

Examples:

```
feat(jsonfmt): add --indent flag
fix(scrumctl): handle empty board on export
build(jsonfmt): pin nixpkgs to 24.11
docs(repo): document stack pull request workflow
test(jsonfmt): cover invalid JSON input
```

---

## 4. Branch names

| Purpose                | Pattern                 | Example                     |
| ---------------------- | ----------------------- | --------------------------- |
| Feature                | `feature/<tool>/<feature>` | `feature/jsonfmt/sort-keys` |
| Fix                    | `fix/<tool>/<issue>`    | `fix/jsonfmt/42`            |
| Stack (see section 6)  | `stack/<tool>/<feature>` | `stack/jsonfmt/import-csv`  |

- `<tool>` is the directory name of the tool.
- `<feature>` is a short kebab-case name describing the feature.
- `<issue>` is the issue number the fix addresses.
- Branch names are lowercase, no spaces, no dots.

Direct commits to `main` are forbidden. `main` only advances through reviewed and merged pull requests.

---

## 5. Pull requests must be small

A pull request contains **exactly one feature or one fix** for **exactly one tool**.

A PR is too large when any of these is true:

- It changes more than one tool.
- It contains more than one unrelated feature or fix.
- It mixes refactoring, formatting, or dependency updates with the feature or fix (those belong in their own PRs).
- It cannot be reviewed in one sitting.

Split it before opening the PR. Delete dead code, reformat, and bump dependencies in separate `refactor`, `style`, and `build` pull requests.

PR title format:

```
<type>(<tool>): <description>
```

PR description must state:

- What the PR does.
- Which tool it affects.
- How it was verified (`nix build`, `nix run`, `nix develop`, tests).
- The issue it closes, if any.

---

## 6. Stack pull requests for large features

If a feature or fix is too large to fit in one PR, it **must not** be forced into one PR. Instead:

1. Create a **draft pull request** from `stack/<tool>/<feature>` into `main`. Title it `stack(<tool>): <feature>`. This draft PR is the integration branch and is **never merged as-is**.
2. Split the work into small feature and fix pull requests that target `stack/<tool>/<feature>` instead of `main`.
3. Each of those PRs follows sections 3–5: conventional commit title, one feature or fix, small, reviewed.
4. Merge the child PRs into the stack branch as normal reviewed PRs.
5. When the stack is complete and reviewed, the stack PR becomes ready for review and is merged to `main`, or its commits are landed through a final reviewed PR.

Rules for stacks:

- Only the stack PR may target `main` for that feature.
- Child PRs must not target `main`.
- Do not commit directly to the stack branch; every change enters it through a reviewed PR.
- Keep the stack branch up to date with `main` via merge commits from `main`, never by rewriting published history.

---

## 7. Review and merge rules

- **Committing directly to `main` is not allowed.** No exceptions.
- **A pull request may not be merged without a review from someone other than its author.** Self-approval does not count.
- The author must not merge their own PR before it has an approving review.
- All CI checks must pass before merge.
- The PR must be up to date with `main` and free of conflicts.
- Squash merge is preferred so that `main` history stays one commit per feature or fix; the squashed message must follow section 3.
- Draft PRs are not merged. Only stack PRs are draft by design, and only until their content is complete.

---

## 8. Checklist before opening a PR

- [ ] Branch name follows `feature/<tool>/<feature>` or `fix/<tool>/<issue>` (or `stack/<tool>/<feature>` for a stack).
- [ ] PR contains exactly one feature or fix for one tool.
- [ ] Tool has a working `flake.nix` with dev shell, package, and runnable app.
- [ ] `nix build ./tools/<tool>` passes.
- [ ] `nix run ./tools/<tool>` works.
- [ ] `nix develop ./tools/<tool>` opens a shell with all dependencies.
- [ ] `nix flake check ./tools/<tool>` passes.
- [ ] Tool is registered in the root `flake.nix` (`path:` input and `toolInputs` entry).
- [ ] `nix build .#<tool>` and `nix run .#<tool>` work from the repository root.
- [ ] Commit messages follow Conventional Commits with the tool as scope.
- [ ] PR title follows `<type>(<tool>): <description>`.
- [ ] PR description explains the change and how it was verified.
- [ ] A reviewer other than the author is requested.
