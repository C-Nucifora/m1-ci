#!/usr/bin/env bash
# Exercise the bundled inventory through the same hook that CI uses.
set -euo pipefail

repo="$(cd "$(dirname "$0")/.." && pwd)"
tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT
budget="$repo/examples/can-inventory/budget.toml"
project="$repo/examples/virtual-can/Project.m1prj"
check_budget() {
  local expected="$1" message="$2" status=0 result
  shift 2
  result=$("$repo/hooks/m1-can-budget" --project "$project" --budget "$budget" "$@") || status=$?
  printf '%s\n' "$result"
  test "$status" = "$expected"
  grep -Fq "$message" <<<"$result"
  if grep -Eq 'Bench|ecu120|Repeater|Project\.m1prj' <<<"$result"; then
    echo "Default output contains project details" >&2
    exit 1
  fi
}

check_budget 0 'PASS target raw_rx_opens count=1 max=1'
project="$repo/examples/virtual-can-dbc/Project.m1prj"
check_budget 1 'FAIL target dbc_rx_definitions count=1 max=0'

work="$tmp/budget project"
cp -R "$repo/examples/virtual-can" "$work"
project="$work/Project.m1prj"
budget="$work/receive budget.toml"
cat > "$budget" <<'TOML'
[targets.ecu120.buses."0"]
raw_rx_opens = { max = 1, warn_at = 1 }
TOML
check_budget 0 'WARN bus #1 raw_rx_opens count=1 max=1 warn_at=1'
check_budget 1 'WARN bus #1 raw_rx_opens' --fail-on-warning

# A history entry is not the active target. Inherited methods can omit a file.
sed -e 's|</List>|<Component Classname="BuiltIn.MethodUser" Name="Root.Repeater.Inherited"/></List>|' \
    -e 's|</Project>|<Project Name="History" TargetHardware="previous"/></Project>|' \
    "$repo/examples/virtual-can/Project.m1prj" > "$project"
check_budget 0 'WARN bus #1 raw_rx_opens'

script="$work/Repeater Update.m1scr"
sed 's/RxOpenStandard(0/RxOpenStandard(Bus/' "$repo/examples/virtual-can/Repeater Update.m1scr" > "$script"
check_budget 2 'ERROR bus #1 raw_rx_opens unresolved bus'
rm "$script"
check_budget 2 'ERROR cannot verify all project scripts and DBC files'
sed 's/ecu120/another-target/' "$repo/examples/can-inventory/budget.toml" > "$budget"
check_budget 2 'ERROR no budget matches TargetHardware'
