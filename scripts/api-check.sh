#!/usr/bin/env bash
# API guard for the building blocks: `make api-check`.
#
# The beangulp-* and beanprice-* packages are libraries other people import. A
# change that breaks their public API (griffe finds a removed name, a changed
# signature) is allowed, but the version must say so: a new minor below 1.0,
# a new major from 1.0 on. Compared with the last release tag, or with the
# ref given as the first argument.
#
# Needs griffe on the PATH: run it through `uv run`, as the Makefile does.
set -euo pipefail

base="${1:-}"
if [ -z "$base" ]; then
  base="$(git for-each-ref --sort=-v:refname --count=1 --no-contains HEAD \
    --format='%(refname:short)' 'refs/tags/v*')"
fi
if [ -z "$base" ]; then
  echo "api-check: no earlier release tag (a shallow clone?)" >&2
  exit 1
fi

version() {
  sed -n 's/^version = "\(.*\)"$/\1/p' | head -n 1
}

# The part of X.Y.Z that a breaking change must move: 0.Y below 1.0, else X.
breaking_part() {
  case "$1" in
  0.*) echo "${1%.*}" ;;
  *) echo "${1%%.*}" ;;
  esac
}

failed=0
for dir in packages/beangulp-* packages/beanprice-*; do
  [ -f "$dir/pyproject.toml" ] || continue
  # A package that is new since the base has no API to break.
  git cat-file -e "$base:$dir/pyproject.toml" 2>/dev/null || continue
  module="$(basename "$dir" | tr - _)"
  if griffe check "$module" --search "$dir/src" --against "$base"; then
    continue
  fi
  old="$(git show "$base:$dir/pyproject.toml" | version)"
  new="$(version <"$dir/pyproject.toml")"
  if [ "$(breaking_part "$old")" = "$(breaking_part "$new")" ]; then
    echo "api-check: $dir breaks its public API since $base (above) but is" \
      "$new, after $old: bump its $(case "$old" in 0.*) echo minor ;; *) echo major ;; esac) version" >&2
    failed=1
  else
    echo "api-check: $dir breaks its public API since $base, and $old -> $new says so"
  fi
done

exit "$failed"
