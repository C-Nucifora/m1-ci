#!/usr/bin/env bash
# Prove the CLI catches fabricated inputs and saves only opt-in replay data.
set -euo pipefail
repo="$(cd "$(dirname "$0")/.." && pwd)"
temp="$(mktemp -d)"
trap 'rm -rf "$temp"' EXIT
work="$temp/bench revisions"
mkdir "$work"
cp -R "$repo/examples/regression" "$repo/examples/scenarios" "$repo/examples/virtual-can" "$work/"
cd "$work"

run_case() {
  local expected="$1" status=0 summary
  shift
  summary=$("$repo/bin/m1" test "$@" 2>&1) || status=$?
  printf '%s\n' "$summary"
  test "$status" = "$expected"
  if grep -Eq 'Root\.|Output|Sensor|Controller|Request|Traceback|bench revisions|0x241' <<<"$summary"; then
    echo "Default output contains private data or a traceback." >&2
    exit 1
  fi
}

run_case 0 regression regression/suite.toml --failure-file m1-failure.json
test ! -e m1-failure.json
sed 's/40\.0/45.0/g' "$repo/examples/regression/Controller Update.m1scr" > 'regression/Controller Update.m1scr'
run_case 1 regression regression/suite.toml --failure-file m1-failure.json --workspace "$work"
run_case 2 regression regression/suite.toml --failure-file m1-failure.json
run_case 2 regression regression/suite.toml --failure-file ../outside.json
test ! -e ../outside.json
python3 -I - <<'PY'
import json
from pathlib import Path

file = Path("m1-failure.json")
data = json.loads(file.read_bytes())
assert file.stat().st_mode & 0o077 == 0
assert data["project"] == "regression/Project.m1prj" and data["case_index"] == 1
assert data["scenario"] == "regression/scenario.toml" and data["tick"] == 1
assert data["channel"] == "Root.Controller.Output" and data["actual"] == 45
assert data["version"] == 1 and data["expected"] == 40
PY
cp "$repo/examples/regression/Controller Update.m1scr" regression/

sed 's/within_ms = 20/within_ms = 19/g' scenarios/suite.toml > scenarios/failed.toml
run_case 1 scenario scenarios/failed.toml --failure-file fault.json
python3 -I - <<'PY'
import json
from pathlib import Path

data = json.loads(Path("fault.json").read_bytes())
assert data["tick"] == 3 and data["case_index"] == 2
assert data["scenario"] == "fault.scenario.json"
scenario = Path(data["scenario"])
assert scenario.stat().st_mode & 0o077 == 0
assert len(json.loads(scenario.read_bytes())["can"]["rx"]) == 7
PY
cmp scenarios/sensor.toml "$repo/examples/scenarios/sensor.toml"
sed 's/0xAB, 0xCD/0xAB, 0xCE/g' virtual-can/suite.toml > virtual-can/failed.toml
run_case 1 can virtual-can/failed.toml --failure-file can.json
python3 -I - <<'PY'
import json
from pathlib import Path

assert json.loads(Path("can.json").read_bytes())["tick"] == 3
PY

# The old evaluator would echo this typo into the trace. A rule using that
# same typo would pass with the real input defaulted to zero.
cat > regression/typo-suite.toml <<'TOML'
[[case]]
project = "Project.m1prj"
scenario = "typo.toml"
[[case.assertion]]
when = "Root.Controller.Requset == 90"
expect = "Root.Controller.Output == 0"
TOML
for layer in inputs overrides initial_state; do
  cat > regression/typo.toml <<TOML
mode = "whole-project"
duration_s = 0.05
base_rate_hz = 100.0
[[$layer]]
channel = "Root.Controller.Requset"
TOML
  if [ "$layer" = initial_state ]; then
    echo 'value = 90.0' >> regression/typo.toml
  else
    echo 'const = 90.0' >> regression/typo.toml
  fi
  run_case 2 scenario regression/typo-suite.toml
done
