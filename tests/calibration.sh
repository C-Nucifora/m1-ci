#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
# shellcheck source=hooks/lib.sh
. ./hooks/lib.sh
exporter="$(ensure_tool m1-cfg-export m1-typecheck)"
python3 -I -B - "$exporter" <<'PY'
from pathlib import Path
from subprocess import run
import sys
import tempfile

project = Path("tests/fixture/Project.m1prj")
with tempfile.TemporaryDirectory() as directory:
    target = Path(directory) / "private calibration.m1cfg"
    def check(entries, status, count=None, *, partial=False, encoding="utf-8"):
        data = f'<Configuration><Group Name="">{entries}</Group></Configuration>'.encode(encoding)
        target.write_bytes(data)
        command = [sys.executable, "-I", "scripts/check-calibration.py", "--exporter", sys.argv[1]]
        if not partial:
            command.append("--require-all")
        result = run([*command, project, target], capture_output=True)
        assert result.returncode == status, (result.stdout,result.stderr)
        assert target.read_bytes() == data
        for private in (b"private", b"Gain", b"Demo", b"125.5"):
            assert private not in result.stdout + result.stderr
        if count is not None:
            assert result.stdout == f"Missing project parameters: {count}\n".encode()
    entry = '<Parameter Name="Demo.Gain.Value"><Cell Unit="°C">125.5</Cell></Parameter>'
    rooted = entry.replace('Demo.', 'Root.Demo.')
    check(entry, 0, 0)
    check(rooted, 0, 0, encoding="cp1252")
    check("", 1, 1)
    check("", 0, 1, partial=True)
    check(entry + rooted, 1, partial=True)
    check(entry.replace("</Cell>", "</Cell><Cell/>"), 1)
    check(entry.replace("Demo.Gain", "Demo..Gain"), 1)
    check(entry.replace("Parameter", "Table"), 1, 1)
    project = Path(directory) / "Project.m1prj"
    vendor = '<Component Classname="BuiltIn.Parameter" Name="Vendor.C"><Props Type="f32"/></Component>'
    for body in (vendor, f"<ComponentStream><List>{vendor}</List></ComponentStream>"):
        project.write_text(f"<Project>{body}</Project>")
        check(entry.replace("Demo.Gain.Value", "Vendor.C"), 0, 0)
        check(entry.replace("Demo.Gain.Value", "Root.Vendor.C"), 1, 1)
    both = vendor + vendor.replace('Vendor.C', 'Root.Vendor.C')
    project.write_text(f"<Project>{both}</Project>")
    check(entry.replace("Demo.Gain.Value", "Vendor.C"), 1)
print("Calibration coverage and private diagnostics passed")
PY
