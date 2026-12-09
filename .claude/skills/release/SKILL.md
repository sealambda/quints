---
name: release
description: Cut and publish a quints monorepo release — decide per-package version bumps, tag, PyPI trusted publishing, release notes, post-release smoke test. Use when asked to release, publish, or tag a new version.
# For maintainers of this repo: keeps `npx skills add sealambda/quints` from
# offering it to users of quints.
metadata:
  internal: "true"
---

# Releasing quints

Seven independently-versioned distributions in one uv workspace
(`packages/*`). One git tag — `vX.Y.Z`, following the **quints** version —
publishes everything; unchanged packages are no-ops.

## 1. Decide the bumps

- See what changed since the last release: `git tag --list | tail -3`, then
  `git diff v<last>..HEAD --stat -- packages/`.
- Bump only packages whose *shipped code* changed (not tests). New CLI
  surface, scaffold output, or API → minor; fixes only → patch.
- For every bumped building block (`beangulp-*`/`beanprice-*`), raise its
  constraint in `packages/quints/pyproject.toml` to the new version (e.g.
  `beanprice-bazg>=0.2.3`) — otherwise PyPI can pair new quints with an old
  block that nothing tested. A test fails until the two agree.
- A block whose public API broke since the last tag needs a new **minor**
  version: `make release-check` runs griffe and says which.

## 2. Apply

- Edit `version = "X.Y.Z"` in each bumped package's `pyproject.toml`. That is
  the only place: `__version__` attributes are derived from installed
  metadata, never edited by hand. One exception: a quints bump also edits
  `"version"` in `packages/quints/src/quints/agent_plugin/.claude-plugin/plugin.json`
  (Claude Code only updates an installed plugin when it changes; a test
  pins the two together).
- Regenerate the example project, so the CI workflow it carries pins the
  new tag: `uv run quints init packages/quints/examples --answers
  packages/quints/examples/answers.toml --force --no-git`. The examples
  test ignores that pin, so nothing fails if you forget; the example is just
  stale. The CI guide (`docs/guides/ci.md`) shows a version in its
  examples too: keep it the release's.
- `uv lock` (records the new workspace versions), then `make check` and
  `make release-check`: the second fails on a package that changed since the
  last tag without a bump, or broke its API without a minor one.
  publish.yaml runs it again on the tag, and a pushed `v*` tag can no longer
  be moved or deleted, so a failure there costs a version number.
- If CLI output, the scaffold, or the PDFs changed since the last release,
  refresh the visuals: `make media` locally (needs vhs + poppler) or the
  "Media" workflow (`gh workflow run media.yml`), and commit `docs/assets/`.
  Do this *before* tagging so the tag carries the current visuals. If the
  workflow ran, `git pull` its commit and then dispatch the docs deploy
  (`gh workflow run docs.yml`): it pushes as `github-actions[bot]` with
  `GITHUB_TOKEN`, which by design triggers no further workflow, so the site
  otherwise keeps serving the previous images.

## 3. Commit, tag, push

- One commit: `release: quints X.Y.Z[, <pkg> A.B.C …]`, including `uv.lock`.
- `git tag vX.Y.Z` (the quints version) and `git push origin main vX.Y.Z`.

## 4. The tag does the rest

`.github/workflows/publish.yaml` on a `v*.*.*` tag: builds every package behind
the release guard and `make check`, then waits. Each `pypi-<package>`
environment needs a maintainer's approval: the user approves all seven at
once under "Review deployments" on the run's page (say so, and wait). It then
publishes each to PyPI via trusted publishing (`skip-existing: true` so
unbumped versions no-op), Sigstore-signs the artifacts, and creates a GitHub
release with **empty** notes.

## 5. Verify, write notes, smoke-test

- `gh run list --repo sealambda/quints` → `gh run watch <id> --exit-status`.
- Fill the notes: `gh release edit vX.Y.Z --repo sealambda/quints --notes …`
  — one `##` section per bumped package stating what changed, plus a line
  noting which packages are unchanged. A change to a `--json` shape gets its
  own list: what an agent or a script reading it must adapt to.
- Smoke the published artifact (uvx caches aggressively — force a refresh):
  `uvx --refresh-package quints quints@X.Y.Z --version`, then scaffold a
  scratch project and run one or two commands against it.
