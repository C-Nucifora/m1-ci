#!/usr/bin/env bash
# Exercise the pinned evaluator against synthetic firmware revisions.
set -euo pipefail

repo="$(cd "$(dirname "$0")/.." && pwd)"
tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT
work="$tmp/firmware revisions"
mkdir -p "$work"
cp -R "$repo/examples/regression" "$repo/examples/virtual-can" "$work/"
suite="$work/regression/suite.toml"
check_suite() {
  local expected="$1" status=0 result
  shift
  result=$("$repo/hooks/m1-regression" "$suite") || status=$?
  printf '%s\n' "$result"
  test "$status" = "$expected"
  for message in "$@"; do
    grep -Fq "$message" <<<"$result"
  done
  if grep -Eq 'Root\.|Controller|Repeater|expected [0-9]|firmware revisions' <<<"$result"; then
    echo "Default output contains project details" >&2
    exit 1
  fi
}

check_suite 0 'case 1 passed' 'case 2 passed'
controller="$work/regression/Controller Update.m1scr"
sed 's/Request \* 0\.5/Request * 0.25/' "$repo/examples/regression/Controller Update.m1scr" > "$controller"
check_suite 1 'case 1 failed on channel 1 at tick 0' 'case 2 passed'

# Same sampled channel, different frame on the wire.
cp "$repo/examples/regression/Controller Update.m1scr" "$controller"
sed 's/0x341/0x342/' "$repo/examples/virtual-can/Repeater Update.m1scr" > "$work/virtual-can/Repeater Update.m1scr"
check_suite 1 'case 1 passed' 'case 2 failed on event 2 id'

# A changed input requires review even when the selected values still match.
# A setup error takes precedence over the independent wire regression.
echo '# amended input' >> "$work/regression/scenario.toml"
check_suite 2 'reference scenario_sha256 changed' 'case 2 failed on event 2 id'
for reference in approved.json repeater.json; do
  cmp "$repo/examples/regression/$reference" "$work/regression/$reference"
done
