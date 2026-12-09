#!/usr/bin/env bash
# Release guard: `make release-check` before tagging, and publish.yaml on the tag.
#
# publish.yaml uploads with `skip-existing`, so a package that changed without
# a version bump is silently not published, and the new quints then runs on the
# old building block. This fails instead.
#
#   release-check.sh         before tagging: every changed package is bumped,
#                            and the quints version is not tagged yet
#   release-check.sh v1.2.3  on the tag: the same, and the tag is the quints version
set -euo pipefail

tag="${1:-}"
failed=0

fail() {
  echo "release-check: $1" >&2
  failed=1
}

version() {
  sed -n 's/^version = "\(.*\)"$/\1/p' | head -n 1
}

# The last release before HEAD. A tag on HEAD itself is the one being released.
prev="$(git for-each-ref --sort=-v:refname --count=1 --no-contains HEAD \
  --format='%(refname:short)' 'refs/tags/v*')"
if [ -z "$prev" ]; then
  echo "release-check: no earlier release tag (a shallow clone?)" >&2
  exit 1
fi

for dir in packages/*/; do
  dir="${dir%/}"
  [ -f "$dir/pyproject.toml" ] || continue
  # What a release ships: the code and the metadata.
  git diff --quiet "$prev" HEAD -- "$dir/src" "$dir/pyproject.toml" && continue
  # A package that is new since the last release has no version to compare.
  old="$(git show "$prev:$dir/pyproject.toml" 2>/dev/null | version)" || continue
  new="$(version <"$dir/pyproject.toml")"
  if [ "$old" = "$new" ]; then
    fail "$dir changed since $prev but is still $new: bump its version"
  fi
done

want="v$(version <packages/quints/pyproject.toml)"
if [ -n "$tag" ]; then
  [ "$tag" = "$want" ] || fail "the tag is $tag, but packages/quints is $want"
elif git rev-parse -q --verify "refs/tags/$want" >/dev/null; then
  fail "$want is tagged already: bump packages/quints"
fi

exit "$failed"
