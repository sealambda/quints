# Contributing to quints

Thanks for helping out. This is a [uv](https://docs.astral.sh/uv/) workspace:
the distributions live under `packages/*`, and `quints` itself is composed
from the standalone `beangulp-*` / `beanprice-*` building blocks.

## Setup

```bash
uv sync          # installs every workspace package, editable, into .venv
uv run quints --help
```

With [Nix](https://nixos.org) and direnv, `direnv allow` enters the dev shell
on `cd`: uv, make, actionlint, zizmor, markdownlint-cli2 and lychee. Nix is
optional: uv alone runs `make check`. Nix adds the checks for everything that
isn't Python (actionlint, zizmor, shellcheck, shfmt, nixfmt, typos) and the
formatters:

```bash
nix fmt          # apply the formatters (typos rewrites in place: see _typos.toml)
```

`AGENTS.md` is the short form of this guide for coding agents. Claude Code
reads it through `CLAUDE.md`.

## The quality gate

`make check` is the gate for the Python code. The local pre-finish hook runs
it. Keep it green:

```bash
make check       # ruff, basedpyright, import-linter, deptry, vulture, complexipy, pytest
```

Useful subsets:

```bash
make static      # the gate minus tests
make format      # apply ruff autofixes (format + safe lint fixes)
make test        # pytest, in parallel and in a random order
make cover       # the same, then coverage of the lines your branch changes
```

CI runs on GitHub-hosted runners and does more than `make check`. Each job
calls one command that you can run on a fresh clone:

| CI job                      | Command                                                    |
| --------------------------- | ---------------------------------------------------------- |
| Static checks               | `uv sync --locked --all-packages && make static`           |
| Tests (Python 3.11 to 3.14) | `uv sync --locked --all-packages && make test`             |
| Coverage of changed lines   | `make cover` (pull requests only)                          |
| Dependency audit            | `make audit` (needs the network)                           |
| Public API of the building blocks | `make api-check` (needs the tags: a full clone)      |
| PDF/A and PDF/UA validation | `make pdfcheck` (needs Docker)                             |
| Build distributions and test the wheels | `make wheel-test`                              |
| Check action on scaffolded books | `uv build --all-packages`, then `quints init` from the built wheel and `quints check --output-format github` (the `action` job) |
| nix flake check             | `nix flake check`                                          |
| markdownlint and lychee     | `nix develop -c make docs-lint`                            |
| Docs: build the site        | `uv run --locked --only-group docs zensical build --clean --strict` |

`--locked` fails the job when `uv.lock` no longer matches the `pyproject.toml`
files: run `uv lock` and commit the result. `make audit` asks OSV for known
vulnerabilities in what `uv.lock` pins.

`make cover` fails when a test runs less than 90% of the lines your branch
changes, compared with `origin/main` (`BASE=<branch> make cover` for another
base). It has no floor for the whole code base.

`make api-check` runs griffe on the six building blocks, against the last
release tag. A removed name or a changed signature is allowed, but the
package's version must say so in the same pull request: a new minor version
below 1.0, a new major one from 1.0 on. `quints` itself is a CLI: its contract
is its commands and their `--json` output, which the tests pin.

`make wheel-test` builds every distribution, installs the wheels into
`.venv-wheels` and runs the suite on them: a template, a font or a `py.typed`
that the wheel leaves out fails there, not at a user's desk.

The flake check needs Nix. The markdownlint row needs it only for
markdownlint-cli2 and lychee: with both on your `PATH`, drop `nix develop -c`.

A weekly run adds two more commands. The first runs the deep property tests:

```bash
QUINTS_WEEKLY=1 uv run pytest packages/quints/tests/test_properties.py -q
```

The second, `make legal-links`, checks the legal sources that the rate tables
cite.

Touching a PDF template or its export? Run `make pdfcheck`: veraPDF validates
the sample invoices as PDF/A-3a, the statements and a replacement voucher as
PDF/A-2a, and all of them as PDF/UA-1.

What each tool guards:

- **ruff** — formatting and lint.
- **basedpyright** (strict) — types. A committed baseline
  (`.basedpyright/baseline.json`) pins pre-existing errors; **new and edited
  code must type-check clean**. Annotate every new function signature. Don't run
  `make typebaseline` to bury new errors — only to re-pin after *fixing*
  baselined ones.
- **import-linter** — the architecture (see below).
- **deptry** — each package declares its own dependencies in its own
  `pyproject.toml`; undeclared or unused ones fail.
- **vulture** — dead code.
- **complexipy** — cognitive complexity. A function above 15 fails, unless
  `complexipy-snapshot.json` lists it: the functions that were over the limit
  when the check arrived. A listed function may get simpler, never more
  complex. Split a new function that is over the limit; don't add it to the
  snapshot.
- **pytest** — the suite stays fast: no network, no sleeps. Fixtures and the
  example project stand in for live services. It runs in parallel and in a
  random order, so a test can't lean on the one before it: no state left in a
  module, the working directory or the environment. A failing run prints its
  seed: `uv run pytest packages -p no:xdist -p randomly --randomly-seed=<seed>`
  repeats the order. A test that takes over 60 seconds is stopped as hung.

GitHub secret scanning and push protection guard this repository against
leaked secrets. CI has no secret scan of its own.

## Reliability rules

quints computes tax returns and statements, so a wrong number filed is the
failure that matters. Adapted from NASA/JPL's "Power of Ten":

- **Never turn a problem into a number.** No `return Decimal(0)`, `or 0`,
  `continue` or `except: pass` on data you can't read. Raise a `ValueError`
  for unreadable input, or add a `Violation` to the report so it still renders
  and says what's wrong.
- **Bad books are reported; quints bugs crash.** A state the code assumes can
  never happen is checked with `ledger.invariant(cond, message)`, which raises
  `InvariantError` and stays on under `python -O`. Use plain `assert` only in
  tests. Never assert on user input.
- **Every loop over outside data has a bound**, and hitting it raises.
- **Every suppression says why**: `# type: ignore[code] -- reason`,
  `# noqa: CODE — reason`. A deliberate exception to these rules is marked
  `# p10: allow R<n> -- reason`.

## Architecture

`quints` is layered, declared in the root `pyproject.toml` and enforced by
import-linter. A module may only import from layers below its own:

1. entrypoints: `cli`, `fava`, `lsp`, `plugins`
2. orchestration: what a command does, e.g. `settlement`, `importing`, `closing`
3. domain: the rules, e.g. `mwst`, `kmu`, `invoice`
4. foundation: `config`, `ledger`, `ui`, `diagnostics`, `pdf`

`[tool.importlinter]` in the root `pyproject.toml` lists every module's layer.
It is the only full list, so it can't go stale.

The contract is exhaustive: a new module must be placed in a layer or the gate
fails. Command logic stays presentation-free — a `compute` returns dataclasses,
a `render` turns them into output — which is what keeps the JSON output and any
future UI cheap. The `beangulp-*` / `beanprice-*` packages are standalone: they
never import each other or `quints`.

## Adding things

- **A reusable, entity-agnostic piece** → a new `packages/<name>/` workspace
  member with its own `pyproject.toml`, tests, and README (`beanprice-bazg` is
  the template).
- **A new `quints` module** → place it in a layer (above) and add its
  dependencies to `packages/quints/pyproject.toml`.
- **A CLI command** → keep compute and render separate, and add `--json`
  (`dataclasses.asdict`) — machine-readable output is the contract agents and
  tests rely on.

## Writing docs

The docs site (`docs/`) is read by whoever keeps a company's books: a
founder, a freelancer, a Treuhänder, or an AI agent working for one of them.
They come with a job to do ("file the H2 return", "we registered for VAT in
March", "close 2026"), not with questions about how quints works inside. Write
for that job.

### Page shape

1. **The title names the job.** "File your VAT return", not "The MWST module".
2. **"Applies if" comes first.** Say which situations the page covers and
   which it doesn't. These are the axes that change Swiss bookkeeping:
   - legal form: Einzelfirma / GmbH / AG
   - VAT status: not liable / registering / registered / deregistering
   - VAT method: effective / Saldosteuersatz
   - filing period: quarter / half-year / year

   For each axis, say what changes, or say that nothing does. Never assume a
   GmbH, the effective method, quarterly filing, or a company that was
   VAT-registered from day one.
3. **Then numbered steps, in the order the user does them.** Each step gives
   the command, what to check in its output, and what to paste or decide
   next. A decision is a step too ("register or not", "which method"): give
   the criteria, and cite them.
4. **Show variants as content tabs, with the same labels on every page**:
   `Not VAT-registered` / `Effective method` / `Saldosteuersatz`, and
   `Einzelfirma` / `GmbH` / `AG`. `content.tabs.link` is on, so a reader
   picks once and every page follows. Open each tab with a sentence that
   names its case ("Under the effective method, …"): the Markdown copies
   behind `/llms.txt` drop the tab labels, and an agent reading them must
   still tell the variants apart. `test_docs.py` checks it.
5. **Add a "What quints doesn't do here" section.** List each gap with its
   manual workaround. For example, quints doesn't value the goods on hand at
   registration, so the page says to book the Einlageentsteuerung by hand,
   tagged `mwst: "einlageentsteuerung"`.
   Link the issue if one exists. A gap the docs admit to is a gap an agent
   can work around. A hidden one becomes a wrong return.
6. **Put the internals last.** Classification rules, algorithms and edge
   cases go in a "How it works" section at the bottom, a collapsed
   `??? info` block, or a Reference page. Keep them: an agent needs the rules
   to predict a result. They just aren't the first thing a reader needs.
7. **End with references**, as footnotes (see below).

### References

Every legal or regulatory claim gets a source the reader can check. A human
or an agent should be able to decide whether a rule applies to *their* case
without taking quints' word for it.

- Law: act, article and fedlex link, e.g. Art. 37 MWSTG (SR 641.20).
  Ordinances the same way (MWSTV, SR 641.201).
- ESTV publications: the MWST-Info or MWST-Branchen-Info number, title and
  section, with its *Stand* date (e.g. MWST-Info 12 *Saldosteuersätze*,
  Ziff. 2.2.3). Link the section, not only the table of contents.
- Standards: the document and its version (e.g. SIX Swiss Implementation
  Guidelines QR-bill 2.3).
- Cite the current text, not memory. When a rule changed (the 2024 rates,
  the 2025 MWSTG revision), give both validity dates.
- When quints encodes a rule, such as a rate table or a threshold, say where
  it lives in the code as well as where it comes from.

Use Markdown footnotes (`[^mwstg-37]`, defined at the end of the page). Keep
the body readable and the sources complete. `guides/payment-references.md`
is the model.

### Lifecycle, not snapshot

A company's situation changes over its life. It often starts below the
registration threshold and registers later, when it crosses the threshold or
chooses to. It may switch between the effective method and the
Saldosteuersatz, move to annual filing, or deregister. For every feature you
document, ask what happens before registration, in the period the change
takes effect, and after it. If quints handles it, document the steps. If it
doesn't, say so under "What quints doesn't do here" and open an issue. Don't
write a page that only works for a company that never changed.

### Mechanics

- Voice: lead with the command or the fact, in short declarative sentences.
  No marketing, and no "simply", "just" or "powerful".
- Every documented command runs in CI (`packages/quints/tests/test_docs.py`).
  Each page runs as one session in page order, tabs included, so a tab that
  scaffolds its own project must `cd` back out afterwards. Mark a block
  `<!-- no-test -->` only when it needs network access or credentials.
- This guidance lives here, not in `docs/`: everything under `docs/` is
  published, and every `quints` line in its `bash` fences is executed.

## Pull requests

- Branch off `main`; keep `make check` green.
- `packages/quints/examples/` depends on the *released* `quints`, like any
  scaffolded project: `uv run quints …` inside it, or a `quints` installed with
  `uv tool`/`pipx`, does not exercise your checkout. From inside `examples/`
  use `uv run --project ../.. quints …`; from the repo root, `uv run quints …`.
- If you document a command, run it against `packages/quints/examples/` first.
  The docs test (`test_docs.py`) executes the commands in the README and every
  page of `docs/`, fenced blocks inside tabs and admonitions included, so they
  can't silently rot.
- VAT rates are law: they live date-ranged in `quints.ledger.VAT_RATES`, never
  in config.

## Releases

All seven distributions go to PyPI: `quints` and the six `beangulp-*` /
`beanprice-*` building blocks. A tag that does not bump a building block
skips its version, which PyPI already has. To cut a release, bump `version` in
`packages/quints/pyproject.toml` and in every package that changed, then push
a matching tag:

```bash
make release-check   # changed packages are bumped, API breaks have a new minor
git tag v0.1.0 && git push origin v0.1.0
```

`.github/workflows/publish.yaml` runs the same guard and the quality gate,
builds the distributions, tests the wheels, and publishes each one via PyPI
trusted publishing (OIDC, no token). Then it signs them with Sigstore and
attaches them to the GitHub release. The job creates the release if it is missing.

Each package publishes from its own `pypi-<package>` environment. An
environment deploys from `v*` tags only and waits for a maintainer's approval:
the run pauses at "Review deployments", where one approval covers all seven. A
ruleset keeps a pushed `v*` tag from being moved or deleted.

If the release job fails, re-run the failed job. It keeps an existing release
and replaces assets of the same name.

By contributing you agree your work is licensed under GPL-2.0-only (see
[LICENSE](LICENSE)).
