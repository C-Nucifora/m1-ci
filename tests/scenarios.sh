#!/usr/bin/env bash
# Run the real hook on public, synthetic projects and copies with deliberate faults.
set -euo pipefail

repo="$(cd "$(dirname "$0")/.." && pwd)"
tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT
work="$tmp/scenario project"
mkdir "$work"
cp -R "$repo/examples/scenarios" "$repo/examples/regression" "$repo/examples/virtual-can" "$work/"
cd "$work/scenarios"
suite="response suite.toml"
hook="$repo/hooks/m1-scenario"
check_suite() {
  local expected="$1" status=0 result message
  shift
  result=$("$hook" "$suite" 2>&1) || status=$?
  if grep -Eq 'Root\.|Sensor|Controller|Frozen|Rejected|0x[0-9A-Fa-f]|scenario project|Traceback|::' <<<"$result"; then
    echo "Default output contains project details or an exception" >&2
    exit 1
  fi
  printf '%s\n' "$result"
  test "$status" = "$expected"
  for message in "$@"; do
    grep -Fq "$message" <<<"$result"
  done
}

cp suite.toml "$suite"
check_suite 0 'case 1 passed' 'case 2 passed' 'case 3 passed'
cmp sensor.toml "$repo/examples/scenarios/sensor.toml"
cmp ../regression/scenario.toml "$repo/examples/regression/scenario.toml"

# The pinned evaluator ignores virtual bus models. Both the original and
# fault-injected cases must refuse them before running an unmodelled replay.
cat >> sensor.toml <<'TOML'

[[simulation.buses]]
bus = 0
bitrate_bps = 500000
TOML
check_suite 2 'case 1 could not run' 'case 2 could not run' \
  'cannot verify these simulation settings' 'case 3 passed'
cp "$repo/examples/scenarios/sensor.toml" .

# One tick late and a second failed rule in the same case. Keep running.
sed -e 's/within_ms = 20/within_ms = 19/g' -e 's/period_ms = 10/period_ms = 20/g' suite.toml > "$suite"
check_suite 1 'case 1 failed on cadence 1' 'case 2 failed on assertion 2' \
  'trigger at tick 3' 'case 2 failed on assertion 4' 'case 3 passed'
code=0
details=$("$hook" --details "$suite") || code=$?
test "$code" = 1
grep -Fq 'Root.Sensor.Valid' <<<"$details"

# Delete a status transmit. Dropouts alone should never disable the status frame.
cp suite.toml "$suite"
sed '/CanComms.TxStandard/d' "$repo/examples/scenarios/Sensor Update.m1scr" > 'Sensor Update.m1scr'
check_suite 1 'case 2 failed on cadence 1 (missing transmission 1)' 'case 3 passed'
cp "$repo/examples/scenarios/Sensor Update.m1scr" .

# A misspelled input or an impossible window is a setup error. This takes
# precedence over any failed responses in other cases.
sed -e 's/id = 0x231/id = 0x232/' -e 's/Request == 25/Request == 12345/' suite.toml > "$suite"
check_suite 2 'case 2 could not run (fault 1 changes no CAN input)' 'case 3 failed on assertion 1 (no trigger)'
sed 's/start_ms = 30/start_ms = 60/' suite.toml > "$suite"
check_suite 2 'case 2 could not run (invalid fault window)' 'case 3 passed'
sed 's/expect = "Root.Controller.Output == 4"/expect = "Root.Controller.Request == 8"/' suite.toml > "$suite"
check_suite 2 'expect channel is a scenario input'

# The evaluator expands relative names. A self-assignment must not let
# a supplied value masquerade as a computed output.
cat > supplied.toml <<'TOML'
mode = "whole-project"
base_rate_hz = 100.0
duration_s = 0.05
[[inputs]]
channel = "Output"
const = 40.0
TOML
cat > "$suite" <<'TOML'
[[case]]
project = "../regression/Project.m1prj"
scenario = "supplied.toml"
[[case.assertion]]
expect = "Root.Controller.Output == 40"
TOML
echo 'Output = Output;' > '../regression/Controller Update.m1scr'
check_suite 2 'use exact trace paths for inputs and overrides'
cp "$repo/examples/regression/Controller Update.m1scr" ../regression/

# Check delayed and malformed frames on the repeater. Its 30 ms sample
# should be held one extra tick or discarded, respectively.
cat > "$suite" <<'TOML'
[[case]]
scenario = "../virtual-can/scenario.toml"
project = "../virtual-can/Project.m1prj"
[[case.fault]]
kind = "can_delay"
bus = 0
id = 0x241
start_ms = 30
end_ms = 40
delay_ms = 10
[[case.assertion]]
when = "Root.Repeater.Sample == 291"
expect = "Root.Repeater.Sample == 291"
hold_ms = 30
[[case.assertion]]
when = "Root.Repeater.Sample == 43981"
expect = "Root.Repeater.Sample == 43981"

[[case]]
scenario = "../virtual-can/scenario.toml"
project = "../virtual-can/Project.m1prj"
[[case.fault]]
kind = "can_replace"
bus = 0
id = 0x241
start_ms = 30
end_ms = 40
bytes = [0xff]
[[case.assertion]]
expect = "Root.Repeater.Sample == 291"
TOML
check_suite 0 'case 1 passed' 'case 2 passed'
cmp ../virtual-can/scenario.toml "$repo/examples/virtual-can/scenario.toml"

# A JSON scenario follows the same path as TOML. Force zero, then let
# the input resume at the value it reached during the fault.
python3 -I - <<'PY'
import json
import tomllib
from pathlib import Path

source = tomllib.loads(Path("../regression/scenario.toml").read_text())
Path("request.json").write_text(json.dumps(source))
PY
cat > "$suite" <<'TOML'
[[case]]
scenario = "request.json"
project = "../regression/Project.m1prj"
[[case.fault]]
kind = "input_force"
channel = "Root.Controller.Request"
start_ms = 10
end_ms = 30
value = 0.0
[[case.assertion]]
when = "Root.Controller.Request == 0"
trigger = "level"
expect = "Root.Controller.Output == 0"
[[case.assertion]]
when = "Root.Controller.Request == 8"
expect = "Root.Controller.Output == 4"
TOML
check_suite 0 'case 1 passed'
printf '\n[[case]]\nname = "Rejected ::warning::Sensor"\n' >> "$suite"
check_suite 2 'case 1 passed' 'case 2 could not run (expected at least one assertion or cadence)'
printf '[[case]]\nSensor = true\n' > "$suite"
check_suite 2 'unknown case field'
printf '[[Rejected ::error::Sensor\n' > "$suite"
check_suite 2 'Invalid scenario suite'
