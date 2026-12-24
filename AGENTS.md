# quints monorepo

uv workspace; the distributions live in `packages/*` (see README for what each
does). CONTRIBUTING.md has the long form of everything here.

## Setup and checks

```bash
uv sync --all-packages   # every package, editable, into .venv
make check               # the whole gate
```

- `make check` — ruff, basedpyright, import-linter, deptry, vulture,
  complexipy, pytest.
  CI and the Claude Code Stop hook run exactly this. Keep it green.
- `make static` — the gate minus tests. `make format` — apply ruff autofixes.
- `make test` — pytest, in parallel and in a random order. One test:
  `uv run pytest packages/quints/tests/test_mwst.py::test_name -q`.
- `make cover` — fails when a test runs less than 90% of the lines your branch
  changes. CI runs it on every pull request.
- `make wheel-test` — the suite on the built wheels. Run it when you change
  what a package ships: its `pyproject.toml`, a template, a font.
- `make audit` — known vulnerabilities in `uv.lock` (needs the network).
- `nix flake check` — the Sealambda hub's checks for everything that isn't
  Python: actionlint, zizmor, shellcheck, shfmt, nixfmt, typos, and the synced
  tool configuration. `nix fmt` applies the fixes. typos rewrites in place: add
  foreign or deliberately misspelled words to `_typos.toml`, never let it
  "correct" a German quotation.

Run `quints` from the repository root (`uv run quints …`).
`packages/quints/examples/` depends on the released quints, so `uv run` inside
it does not exercise your checkout.

## Types and suppressions

basedpyright runs strict. Its baseline (`.basedpyright/baseline.json`) is
empty: keep it empty. Never run `make typebaseline` to bury an error.

- Annotate every new function signature.
- Never widen a type to `Any`, `object` or a bare `dict` to make an error go
  away. Fix the type, or narrow it where it is used.
- No blanket `# type: ignore` or `# noqa`: ruff fails them. A suppression
  names its code and its reason, e.g. `# noqa: S603 — fixed argv`.
- Don't add a rule to an `ignore` list, a file to an `exclude` list or a
  function to `complexipy-snapshot.json` to get the gate green. A function
  over the complexity limit is split.

## Architecture (enforced by import-linter)

`quints` has four layers, top to bottom: entrypoints (`cli`, `fava`, `lsp`,
`plugins`), orchestration, domain, foundation (`config`, `ledger`, `ui`,
`diagnostics`, `pdf`). `[tool.importlinter]` in the root `pyproject.toml` is
the one list of which module is in which layer: read it there.

A module may only import from layers below its own, and every new module must
be added to a layer (the contract is exhaustive — `lint-imports` fails until
you place it). Modules sharing a layer may import each other, but never in a
cycle.

## Building blocks (`beangulp-*`, `beanprice-*`)

- Standalone: they never import each other or `quints`.
- They are published for every beancount user, not only for quints. The base
  class follows the standard or the provider's documented format. What one
  bank does its own way goes in a named subclass. The README says what is
  tested with real files.
- Each has its own version. A release bumps every package whose `src/` or
  `pyproject.toml` changed (`make release-check` fails otherwise).
- A change that breaks a block's public API bumps its minor version in the
  same pull request (`make api-check`, griffe against the last release tag).
- `quints` requires each block at exactly the workspace's version or later:
  when you bump a block, raise its bound in `packages/quints/pyproject.toml`
  and run `uv lock`. A test fails until you do.

## Conventions

- Reliability rules (CONTRIBUTING.md § Reliability rules): never turn a
  problem into a number, bad books are reported and quints bugs crash, every
  loop over outside data has a bound.
- Each package declares its own dependencies in its own `pyproject.toml`;
  deptry fails on undeclared or unused ones.
- The test suite runs in ~5s. Keep it that way — no network, no sleeps, no
  state shared between tests.
- A CLI command keeps compute and render apart and takes `--json`.
- Docs (`docs/`): follow CONTRIBUTING.md § Writing docs. Pages are job-first
  steps from the company's point of view, open with an "applies if" block
  (legal form, VAT status, method, period), and cite sources as footnotes.
- The shared tool configuration (`.editorconfig`, `.markdownlint-cli2.yaml`,
  `.vale.ini`, `lychee.toml`) is synced from the hub and must stay identical:
  override per directory (`docs/.markdownlint-cli2.yaml`,
  `packages/.editorconfig`), or change it in sealambda/.github.
