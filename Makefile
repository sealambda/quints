# Quality gates. `make check` is the Python gate: the Claude Code Stop hook runs
# it, and the CI jobs `quality` and `test` run its two halves. Every other CI
# job has a command here or in flake.nix: see CONTRIBUTING.md.

PKG_DIRS := packages/quints packages/beangulp-camt packages/beangulp-mt940 packages/beangulp-stripe packages/beangulp-wise packages/beangulp-yapeal packages/beanprice-bazg

.PHONY: check static test cover format typebaseline audit release-check api-check wheel-test docs docs-serve docs-lint legal-links media pdfcheck

check: static test

static:
	uv run ruff format --check .
	uv run ruff check --output-format concise .
	uv run basedpyright
	uv run lint-imports
	@for p in $(PKG_DIRS); do \
		echo "deptry: $$p"; \
		(cd $$p && uv run deptry src) || exit 1; \
	done
	uv run vulture
	uv run complexipy packages --failed

# In parallel, and in a random order (pytest-randomly): a test that passes only
# after another one fails here. The run prints its seed: repeat an order with
# `-p randomly -p no:xdist --randomly-seed=<seed>`, or switch it off with
# `-p no:randomly`. Short tracebacks and three failures at most keep a broken
# run readable, for a person and for an agent.
PYTEST := pytest packages -q --tb=short --maxfail=3 -n auto

test:
	uv run $(PYTEST)

# The share of the lines this branch changes that a test runs: 90% or more.
# BASE is the branch to compare with (CI sets the pull request's base).
cover:
	uv run $(PYTEST) --cov --cov-report=xml --cov-report=term:skip-covered
	uv run diff-cover coverage.xml --compare-branch "$${BASE:-origin/main}" --fail-under 90

# Apply all auto-fixes (what the PostToolUse hook does per-file).
format:
	uv run ruff check --fix .
	uv run ruff format .

# complexipy fails a function whose cognitive complexity is above 15, unless
# complexipy-snapshot.json lists it at that complexity or higher: the functions
# that were over the limit when the check arrived. A listed function may get
# simpler (the snapshot follows: commit it), never more complex. Never run
# `uv run complexipy packages --snapshot-create` to let a new one in.

# Re-pin the type-error baseline. Only run this to ratchet DOWN (after fixing
# baselined errors) — never to bury new ones.
typebaseline:
	uv run basedpyright --writebaseline

# Known vulnerabilities in the locked dependencies (OSV). Not part of `check`:
# it needs the network. `uv audit` is a preview command, hence the flag.
# PYSEC-2026-2447: diskcache, which only beanprice pulls in, has no fixed
# release. The flag stops ignoring it once one exists.
audit:
	uv audit --locked --preview-features audit-command --ignore-until-fixed PYSEC-2026-2447

# Before tagging a release: every package that changed since the last tag has
# a new version, and the quints version is not tagged yet. publish.yaml runs
# the same script on the tag.
release-check: api-check
	./scripts/release-check.sh

# A building block whose public API broke since the last release tag (griffe)
# has a new minor version, or a new major one from 1.0 on. Needs the tags: a
# full clone.
api-check:
	uv run ./scripts/api-check.sh

# The suite against the built wheels instead of the source tree: what a user
# installs. Catches a file the wheel leaves out (a template, a font, py.typed).
# Its own environment, so `.venv` keeps the editable installs.
wheel-test: export UV_PROJECT_ENVIRONMENT = .venv-wheels
wheel-test:
	rm -rf dist
	uv build --all-packages
	uv sync --locked --all-packages --no-install-workspace
	uv pip install --python .venv-wheels --no-deps dist/*.whl
	uv run --no-sync quints --version
	uv run --no-sync $(PYTEST)

# Docs site (Zensical → site/). Every quints command in docs/ and README.md
# is executed by tests/test_docs.py — `make check` guards the content,
# `make docs` the build. The invoicing JSON Schemas are regenerated into
# docs/schema/ (committed; sync-tested) and published with the site, so
# scaffolded YAMLs can point their $schema modelines at stable URLs.
docs:
	uv run quints schema --out docs/schema
	uv run --only-group docs zensical build --clean

docs-serve:
	uv run --only-group docs zensical serve

# Lint the Markdown and its links. Needs markdownlint-cli2 and lychee: the Nix
# dev shell has both (`nix develop -c make docs-lint`). lychee reads the tracked
# files only, because a glob would also reach the Markdown in `.venv`.
docs-lint:
	markdownlint-cli2 "**/*.md"
	git ls-files -z '*.md' | xargs -0 lychee --no-progress

# Check the legal sources that the rate tables cite (ledger.RATE_SOURCES). This
# run needs the network, so it skips the offline `lychee.toml`.
legal-links:
	lychee --no-progress --config /dev/null packages/quints/src/quints/ledger.py

# Regenerate the terminal GIFs and PDF previews in docs/assets/ from the
# committed VHS tapes (media/*.tape) and the sample project. Needs vhs and
# poppler — see media/generate.sh. Run before a release so visuals track the CLI.
media:
	./media/generate.sh

# Validate the sample invoices (PDF/A-3a) and statements (PDF/A-2a) plus
# PDF/UA-1 with veraPDF (docker).
# Not part of `check`: it needs docker and takes longer than the test suite.
pdfcheck:
	./media/pdfcheck.sh
