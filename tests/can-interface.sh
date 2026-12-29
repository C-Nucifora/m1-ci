#!/usr/bin/env bash
# Exercise the locked checker and hook using only the synthetic thermometer.
set -euo pipefail

repo="$(cd "$(dirname "$0")/.." && pwd)"
tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT
hook="$repo/hooks/m1-can-interface"
source_dir="$repo/examples/virtual-can-dbc"
reviewed="$repo/examples/can-interface/interface.toml"
work="$tmp/thermometer project"
cp -R "$source_dir" "$work"
project="$work/Project.m1prj"
script="$work/Probe Update.m1scr"
dbc="$work/Bench.m1dbc"
manifest="$tmp/reviewed interface.toml"
cp "$reviewed" "$manifest"

check_interface() {
  local expected="$1" message="$2" code=0
  shift 2
  result=$("$hook" --project "$project" --interface "$manifest" "$@" 2>&1) || code=$?
  if grep -Eq 'Bench|Temperature|Deviation|Reading|Report|Alias|thermometer|Project\.m1prj|[0-9]{2,}|0x|u8|s8|little|extended|standard' <<<"$result"; then
    echo "Default output contains project details" >&2
    exit 1
  fi
  printf '%s\n' "$result"
  test "$code" = "$expected"
  grep -Fq "$message" <<<"$result"
}

# A missing reference argument must never select the standalone inventory.
status=0
"$hook" --project "$project" >/dev/null 2>&1 || status=$?
test "$status" = 2
check_interface 0 'PASS CAN interface'
check_interface 2 'Invalid arguments' --budget "$repo/examples/can-inventory/budget.toml"
check_interface 2 'Invalid arguments' --fail-on-warning

# Moving the file and reordering the XML must leave the manifest unchanged.
mkdir "$work/DBC files"
mv "$dbc" "$work/DBC files/Moved.m1dbc"
dbc="$work/DBC files/Moved.m1dbc"
python3 - "$dbc" <<'PY'
from pathlib import Path
import sys
import xml.etree.ElementTree as ET

path = Path(sys.argv[1])
doc = ET.parse(path)
components = doc.find('ComponentStream/List')
components[:] = list(reversed(components))
doc.write(path)
PY
check_interface 0 'PASS CAN interface'
rm "$manifest"
check_interface 2 'cannot read or validate CAN interface TOML'
CI=false check_interface 2 'recording is local only' --record
GITHUB_ACTIONS=true check_interface 2 'recording is local only' --record
PRE_COMMIT=1 check_interface 2 'recording is local only' --record
test ! -e "$manifest"
if [ -z "${CI+x}${GITHUB_ACTIONS+x}${PRE_COMMIT+x}" ]; then
  check_interface 0 'RECORDED CAN interface' --record
  cmp "$reviewed" "$manifest"
  python3 -I - "$manifest" <<'PY'
import os
import sys

if os.name == "posix" and os.stat(sys.argv[1]).st_mode & 0o077:
    raise SystemExit("New manifest is accessible to other users")
PY
  echo '# preserve this review' >> "$manifest"
  check_interface 2 'use a new path' --record
  grep -Fq '# preserve this review' "$manifest"
fi

sed 's/version = 1/version = 2/' "$reviewed" > "$manifest"
check_interface 2 'cannot read or validate CAN interface TOML'
sed 's/raw_type/UnsupportedAlias/' "$reviewed" > "$manifest"
check_interface 2 'cannot read or validate CAN interface TOML'
cat > "$manifest" <<'TOML'
version = 1
[frames]
"Bench.Reading" = [0, "standard", 1105, 1, "RX", {}]
TOML
check_interface 2 'cannot read or validate CAN interface TOML'
cp "$reviewed" "$manifest"

# Change every tracked field without changing the component identities.
sed 's/Init(0)/Init(5)/' "$source_dir/Probe Update.m1scr" > "$script"
sed -e 's/CANId="451" IdType="Standard" DLC="1" Transmit="RX"/CANId="735" IdType="Extended" DLC="3" Transmit="TX"/' \
    -e 's/Type="u8" StartBit="0" Length="8" Endian="Little" Multiplier="0.5" Offset="-40"/Type="s8" StartBit="4" Length="4" Endian="Big" Multiplier="0.25" Offset="21.5"/' \
    "$source_dir/Bench.m1dbc" > "$dbc"
check_interface 1 'FAIL frame #1 bus changed'
for field in bus format frame_id dlc direction; do
  grep -Fxq "FAIL frame #1 $field changed" <<<"$result"
done
for field in start_bit width endian raw_type signed scale offset; do
  grep -Fxq "FAIL frame #1 signal #1 $field changed" <<<"$result"
done
status=0
details=$("$hook" --project "$project" --interface "$manifest" --details) || status=$?
test "$status" = 1
grep -Fq '"Bench.Reading" signal #1 "Temperature" scale changed 0.5 -> 0.25' <<<"$details"

# A rename removes the reviewed name and adds the current name.
cp "$source_dir/Probe Update.m1scr" "$script"
sed -e 's/Temperature/Alias/g' -e 's/Bench.Report/Bench.Secondary/g' "$source_dir/Bench.m1dbc" > "$dbc"
check_interface 1 'FAIL frame #1 signal #1 added'
grep -Fxq 'FAIL frame #1 signal #2 removed' <<<"$result"
grep -Fxq 'FAIL frame #2 removed' <<<"$result"
grep -Fxq 'FAIL frame #3 added' <<<"$result"

# A parser omission, malformed layout or uncertain bus must never pass.
sed 's/ Transmit="RX"//' "$source_dir/Bench.m1dbc" > "$dbc"
check_interface 2 'each frame needs an RX or TX direction'
sed 's/Multiplier="0.5"/Multiplier="NaN"/' "$source_dir/Bench.m1dbc" > "$dbc"
check_interface 2 'invalid CAN frame or signal layout'
sed 's|</List>|<Component Classname="BuiltIn.CAN.Message" Name="Bench.Alias"><Props Transmit="TX"/></Component></List>|' \
  "$source_dir/Bench.m1dbc" > "$dbc"
check_interface 2 'cannot verify the project'
cp "$source_dir/Bench.m1dbc" "$dbc"
for call in '' 'DBC.Bench.Init(Bus);' 'DBC.Bench.Init(0); Bench.Init(1);'; do
  printf '%s\n' "$call" > "$script"
  check_interface 2 'agreed literal Init bus'
done
# The model resolves this name to the project constant despite the local.
sed 's|</List>|<Component Classname="BuiltIn.Constant" Name="Root.Probe.Bus"><Props Type="u32" Value="0"/></Component></List>|' \
  "$source_dir/Project.m1prj" > "$project"
printf '%s\n' 'local <Unsigned Integer> Bus = 1;' 'DBC.Bench.Init(Bus);' > "$script"
check_interface 2 'agreed literal Init bus'
cp "$source_dir/Project.m1prj" "$project"
for call in 'DBC.Bench.Init(0, 1);' 'DBC.Bench.Init(0); DBC.Bench .Init(1);' 'DBC.Bench.Init('; do
  printf '%s\n' "$call" > "$script"
  check_interface 2 'cannot verify the project'
done
cp "$source_dir/Probe Update.m1scr" "$script"
mv "$dbc" "$tmp/missing.m1dbc"
check_interface 2 'cannot verify the project'
ln -s "$tmp/missing.m1dbc" "$dbc"
check_interface 2 'cannot verify the project'
rm "$dbc"
mv "$tmp/missing.m1dbc" "$dbc"
rm "$script"
check_interface 2 'cannot verify the project'
cmp "$reviewed" "$manifest"
