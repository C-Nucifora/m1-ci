#!/usr/bin/env bash
# A script subtree can hide the nearest project from a downward search.
set -euo pipefail
repo="$(cd "$(dirname "$0")/.." && pwd)"
tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT
mkdir -p "$tmp/A" "$tmp/B/Scripts/Folder with spaces"
cp "$repo/tests/fixture/Project.m1prj" "$tmp/A/"
cp "$repo/tests/fixture/Project.m1prj" "$tmp/B/PROJECT.M1PRJ"
cp "$repo/tests/fixture/Demo Update.m1scr" "$tmp/B/Scripts/Folder with spaces/"
cd "$tmp"

# Even a version probe would touch the empty cache. The ownership error
# must come first, before the formatter can print a diff of private code.
status=0
output="$(M1_CI_CACHE="$tmp/unused" "$repo/bin/m1" check B/Scripts \
  --project A/Project.m1prj 2>&1)" || status=$?
test "$status" = 2
grep -Fq 'belongs to another project' <<<"$output"
test ! -e "$tmp/unused"
"$repo/bin/m1" check B/Scripts --project B/PROJECT.M1PRJ
