"""Exercise project-wide analysis with the actual checker used by the hooks."""

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

repo = Path(__file__).resolve().parents[1]
checker = Path(sys.argv[1]).resolve(strict=True)
helper = repo / "scripts/project_scope.py"


def run(*command, expected=0, cwd=None, **env):
    result = subprocess.run(
        command, cwd=cwd or workspace, env={**os.environ, **env}, capture_output=True, check=False
    )
    assert result.returncode == expected, (result.returncode, result.stdout, result.stderr)
    assert b"m1-typecheck-scope-" not in result.stdout + result.stderr
    return result.stdout


with TemporaryDirectory() as tmp:
    workspace = Path(tmp).resolve()
    parent = Path("Parent project")
    scripts = parent / "Scripts"
    child = parent / "Archive"
    source = scripts / "Demo Update.m1scr"
    descriptor = parent / "Project.m1prj"
    (workspace / scripts).mkdir(parents=True)
    shutil.copyfile(repo / "tests/fixture/Project.m1prj", workspace / descriptor)
    (workspace / source).write_text("Speed = Limit;\n")
    route = [sys.executable, "-I", "-B", helper, "--workspace", workspace, "--binary", checker]
    hook = [*route, "typecheck", "--", "--select", "T094"]
    baseline = run(*hook, "--project", descriptor, source, expected=1)
    assert b"error[T094]" in baseline and b"Gain.Value" in baseline

    # The old recursive walk lets this foreign read hide the parent's T094.
    (workspace / child).mkdir()
    shutil.copyfile(workspace / descriptor, workspace / child / "PROJECT.M1PRJ")
    foreign = child / source.name
    (workspace / foreign).write_text("Speed = Gain.Value;\n")
    assert run(*hook, source, expected=1) == baseline
    assert run(*hook, "--project", descriptor, expected=1) == baseline
    modules = child / "modules.m1scr"
    (workspace / modules).mkdir()
    assert run(*hook, "--modules-dir", modules, source, expected=1) == baseline
    report = json.loads(run(*hook, "--format=json", source, expected=1))
    assert (workspace / report["project_path"]).resolve() == workspace / descriptor
    assert Path(report["files"][0]["path"]) == source

    selection = workspace / "scripts.nul"
    selection.write_bytes(os.fsencode(source) + b"\0" + os.fsencode(foreign) + b"\0")
    batch = [*route, "--list", selection]
    human = run(*batch, "typecheck", expected=1)
    assert human.count(b"error[T094]") == 1
    runs = json.loads(run(*batch, "--sarif", "typecheck"))["runs"]
    assert len({entry["automationDetails"]["id"] for entry in runs}) == 2
    findings = [item for entry in runs for item in entry["results"] if item["ruleId"] == "T094"]
    assert len(findings) == 1
    uri = findings[0]["locations"][0]["physicalLocation"]["artifactLocation"]["uri"]
    assert (workspace / uri).resolve() == workspace / descriptor

    # A checkout in a subdirectory can name a project above cwd. Neither
    # policy nor calibration discovery should escape into the temporary root.
    outside = workspace / "temp"
    outside.mkdir()
    (outside / "parameters.m1cfg").write_text("invalid")
    (outside / "m1-tools.toml").write_text('[diagnostics]\nignore = ["T094"]\n')
    result = run(*hook, source.name, expected=1, cwd=workspace / scripts, TMPDIR=str(outside))
    assert b"error[T094]" in result
    (workspace / parent / "parameters.m1cfg").write_text("unrelated enclosing project")
    run(*hook, foreign)
    (workspace / parent / "parameters.m1cfg").unlink()

    # The legacy checker must still load its policies and all other *owned*
    # sources, even when the caller only asks for diagnostics in one file.
    policy = workspace / "m1-tools.toml"
    policy.write_text('[diagnostics]\nignore = ["T094"]\n')
    assert b"T094" not in run(*route, "typecheck", "--", source)
    policy.unlink()
    project = workspace / descriptor
    project.write_text(
        project.read_text().replace(
            "</List>",
            '<Component Classname="BuiltIn.FuncUser" Filename="Demo Read.m1scr" '
            'Name="Root.Demo.Read"/></List>',
        )
    )
    (workspace / scripts / "Demo Read.m1scr").write_text("Speed = Gain.Value;\n")
    run(*hook, source)
    assert (workspace / foreign).read_text() == "Speed = Gain.Value;\n"

print("PASS: a nested script cannot hide parent diagnostics in the CLI or SARIF")
