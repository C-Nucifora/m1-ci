#!/usr/bin/env bash
# Run the real discovery helper against nested, sibling and script-only layouts.
set -euo pipefail
repo="$(cd "$(dirname "$0")/.." && pwd)"
help="$(unset HOME M1_CI_CACHE XDG_CACHE_HOME; "$repo/bin/m1" projects --help)"
for flag in --report --markdown --impact --fail-on-warning --details; do
  grep -q -- "$flag" <<<"$help"
done
python3 -I -B - "$repo" <<'PY'
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

repo = Path(sys.argv[1])
helper = repo / "scripts/project_scope.py"
workflow = (repo / ".github/workflows/check.yml").read_text()
locate = workflow.split("- name: Locate Project.m1prj", 1)[1].split("- name: Install m1-project", 1)[0]
assert "project_scope.py" in locate and "--workspace" in locate and "discover" in locate
assert 'group-projects: "true"' in workflow
typecheck = workflow.split("\n  typecheck:\n", 1)[1].split("- &install-typecheck", 1)[0]
checkout = typecheck.split("- &checkout-typecheck", 1)[1]
assert "path: .m1-ci" in checkout
assert checkout.split("sparse-checkout: |", 1)[1].split() == [".github/actions", "hooks", "scripts"]
sarif_job = workflow.split("\n  typecheck-sarif:\n", 1)[1].split("- *install-typecheck", 1)[0]
assert "- *checkout-typecheck" in sarif_job and "- *checkout-ci" not in sarif_job

with tempfile.TemporaryDirectory() as tmp:
    parent = Path(tmp)
    ws = parent / "checkout"
    ws.mkdir()
    outside = parent / "Project.m1prj"
    outside.touch()
    output = parent / "files.nul"

    def invoke(*args, expected=0):
        result = subprocess.run([sys.executable, "-I", "-B", helper, "--workspace", ws, *args],
                                cwd=ws, capture_output=True, check=False)
        assert result.returncode == expected, result
        return result.stdout

    def discover(root):
        count = invoke("--root", root, "--exclude", ".m1-ci", "--list", output, "discover")
        files = [os.fsdecode(p) for p in output.read_bytes().split(b"\0") if p]
        assert count.strip() == f"count={len(files)}".encode()
        return files

    assert discover(".") == []
    invoke("--project", outside, "--list", output, "discover", expected=2)
    (ws / ".m1-ci").mkdir()
    (ws / ".m1-ci/Project.m1prj").touch()
    (ws / ".git").mkdir()
    (ws / ".git/Project.m1prj").touch()
    assert discover(".") == []
    (ws / "Project.m1prj").touch()
    scripts = ws / "firmware/versions/01/Scripts"
    scripts.mkdir(parents=True)
    assert discover(scripts) == ["Project.m1prj"]
    (scripts / "Project.m1prj").touch()
    local_project = "firmware/versions/01/Scripts/Project.m1prj"
    assert discover(scripts) == [local_project]
    (scripts / "First space.m1scr").touch()
    other = ws / "Second\nrevision"
    other.mkdir()
    (other / "PROJECT.M1PRJ").touch()
    (other / "First space.M1SCR").touch()
    found = discover(".")
    assert found == sorted(["Project.m1prj", local_project, "Second\nrevision/PROJECT.M1PRJ"])
    matrix = json.loads(invoke("--exclude", ".m1-ci", "matrix"))
    assert [row["project-file"] for row in matrix["include"]] == found
    linked = ws / "link"
    linked.symlink_to(parent, target_is_directory=True)
    assert discover(".") == found
    invoke("--root", linked, "--list", output, "discover", expected=2)
    checker = parent / "checker"
    checker.write_text("""#!/usr/bin/env python3
import json, sys
from pathlib import Path
args = sys.argv[1:]
if args == ["--help"]:
    print("--whole-project")
    sys.exit(0)
assert args[0] == "--project"
owner = Path(args[1]).parent
is_sarif = "--format" in args
paths = args[4:] if is_sarif else args[2:]
assert paths and all(Path(f).parent == owner for f in paths)
if is_sarif:
    print(json.dumps({"version":"2.1.0","runs":[{"tool":{"driver":{"name":"typecheck"}},
          "results":[{"message":{"text":str(owner)}}]}]}))
with open("checked","a") as log:
    log.write(json.dumps(paths) + "\\n")
sys.exit(int("Second" in str(owner)))
""")
    checker.chmod(0o755)
    first = "firmware/versions/01/Scripts/First space.m1scr"
    second = "Second\nrevision/First space.M1SCR"
    for order in ([first, second], [second, first]):
        output.write_bytes(b"".join(os.fsencode(path) + b"\0" for path in order))
        opts = ["--binary", checker, "--list", output]
        invoke(*opts, "typecheck", expected=1)
        calls = [json.loads(line) for line in (ws / "checked").read_text().splitlines()]
        assert calls[-2:] == [[p] for p in order], calls
        sarif = json.loads(invoke(*opts, "--sarif", "typecheck"))
        assert len({run["automationDetails"]["id"] for run in sarif["runs"]}) == 2
        invoke(*opts, "--project", local_project, "typecheck", expected=2)
        invoke(*opts, "--project", "Project.m1prj", "filter")
        assert output.read_bytes() == b""
        invoke("--binary", checker, "typecheck", "--", *order, expected=1)
    output.write_bytes(b"partial")
    invoke("--binary", checker, "--list", output, "typecheck", expected=2)
print("PASS: project routing, workspace boundaries and independent SARIF runs")
PY
