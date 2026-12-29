"""Exercise private firmware impact reports against released or candidate tools."""

import argparse
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "scripts"))
from eval_common import Invalid
from impact_changes import calibration_fields, prepare_legacy_snapshot, source_hashes
from impact_trace import affected, observations


def execute(directory, command, code):
    result = subprocess.run(
        [sys.executable, "-I", "-B", *command],
        cwd=directory,
        text=True,
        capture_output=True,
        check=False,
    )
    output = result.stdout + result.stderr
    assert result.returncode == code, (result.returncode, output)
    for text in ("Controller", "Request", "50.0", "PRIVATE", str(directory), "Traceback"):
        assert text not in output, output
    return output


def check(args, root):
    for directory in ("impact", "regression", "virtual-can"):
        shutil.copytree(REPO / "examples" / directory, root / directory)
    spec = root / "impact/review.toml"
    original = spec.read_text()
    cmd = [
        REPO / "scripts/check-impact.py",
        spec,
        "--eval-bin",
        args.eval_bin,
        "--project-bin",
        args.project_bin,
        "--visualiser-bin",
        args.visualiser_bin,
    ]

    def review(code, *options):
        return execute(root, [*cmd, *options], code)

    private = root / "PRIVATE report.json"
    document = root / "PRIVATE report.md"
    review(0, "--report", private, "--markdown", document)
    report = json.loads(private.read_bytes())
    assert report["changes"] == [
        {
            "change": "changed",
            "section": "calibration",
            "path": "Root.Controller.Request",
            "field": "Parameter.Value",
            "site": None,
            "before": "40.0",
            "after": "50.0",
        }
    ]
    assert report["affected"]["functions"] == ["Root.Controller.Update"]
    assert report["affected"]["channels"] == ["Root.Controller.Output"]
    (result,) = report["observed"]["channels"]
    assert result["first_tick"] == 0 and result["changed_ticks"] == 5
    assert (result["before"], result["after"], result["max_abs_delta"]) == (20, 25, 5)
    assert "Root.Controller.Output" in document.read_text()
    assert report["regression"]["priority"] == [1, 2]
    if os.name == "posix":
        for output in (private, document):
            assert not output.stat().st_mode & 0o077
    before = private.read_bytes()
    review(2, "--report", private)
    assert private.read_bytes() == before
    stimulus = root / "impact/scenario.toml"
    nominal = stimulus.read_text()
    stimulus.write_text(nominal + "\n[[simulation.unknown]]\nvalue = 123\n")
    review(2)
    stimulus.write_text(nominal + "\n[[overides]]\nchannel = 'PRIVATE'\n")
    review(2)
    stimulus.write_text(nominal)
    spec.write_text(original.replace("delta = 5", "delta = 4"))
    review(1, "--report", "limit.json")
    failed = json.loads((root / "limit.json").read_bytes())
    assert failed["failures"] == ["limits"] and failed["observed"]["violations"][0]["tick"] == 0
    spec.write_text('fail_on = ["outputs"]\n' + original)
    review(1)
    spec.write_text('fail_on = ["uncovered"]\n' + original)
    review(1 if report["observed"]["coverage"] else 2)
    spec.write_text(
        'fail_on = ["default_inputs"]\nproject = "../regression/Project.m1prj"\n'
        'scenario = "../regression/scenario.toml"\n'
    )
    review(0 if report["observed"]["defaulted"] is not None else 2)
    spec.write_text(original.replace("Root.Controller.Output", "PRIVATE.Missing"))
    review(2)
    spec.write_text(original.replace("min = 0", "min = 41"))
    review(2)
    spec.write_text(original.replace("max_abs_delta", "max_delta"))
    review(2)
    spec.write_text(original.split("scenario =")[0])
    assert "Static review only" in review(0)
    new = root / "impact/candidate.m1cfg"
    raw = new.read_text()
    new.write_text(
        raw.replace(
            "</Group>",
            '<Parameter Name="Root.Controller.Request"><Cell>0</Cell></Parameter></Group>',
        )
    )
    review(2)
    new.write_text(raw)
    # A nested project with the same filename and invalid XML cannot alter the results.
    nested = root / "regression/child"
    nested.mkdir()
    (nested / "PROJECT.M1PRJ").write_text("PRIVATE")
    (nested / "Controller Update.m1scr").write_text("PRIVATE")
    spec.write_text(original)
    review(0)
    shutil.copytree(root / "regression", root / "before")
    script = root / "regression/Controller Update.m1scr"
    version = script.read_text()
    script.write_text(version.replace("0.5", "0.75"))
    descriptor = root / "regression/Project.m1prj"
    xml = descriptor.read_text()
    descriptor.write_text(xml.replace('Security="Tune"', 'Security="PRIVATE"'))
    spec.write_text('base = "../before/Project.m1prj"\nfail_on = ["permissions"]\n' + original)
    review(1, "--report", "structural.json")
    structure = json.loads((root / "structural.json").read_bytes())
    assert "permissions" in structure["failures"] and "scripts" in structure["risks"]
    assert structure["regression"]["conservative"]
    descriptor.write_text(xml)
    script.write_text(version)

    # The released visualiser silently drops reads and writes for mixed-case
    # scripts. Both tool generations must reach the output and preserve the source.
    mixed = script.with_name("CONTROLLER UPDATE.M1SCR")
    script.rename(mixed)
    spec.write_text(original)
    review(0, "--report", "mixed.json")
    assert json.loads((root / "mixed.json").read_bytes())["affected"] == report["affected"]
    assert mixed.name in {p.name for p in script.parent.iterdir()}
    assert descriptor.read_text() == xml and mixed.read_text() == version
    subdir = mixed.parent / "Code"
    subdir.mkdir()
    moved = subdir / mixed.name
    mixed.rename(moved)
    relative = xml.replace("Controller Update.m1scr", r"code\Controller Update.M1SCR")
    descriptor.write_text(relative)
    spec.write_text(original.split("scenario =")[0])
    review(0, "--report", "relative.json")
    assert json.loads((root / "relative.json").read_bytes())["affected"] == report["affected"]
    assert descriptor.read_text() == relative and moved.read_text() == version
    moved.rename(mixed)
    descriptor.write_text(xml)
    mixed.rename(script)

    # Only property keys classify permissions and schedules.
    for folder in ("regression", "before"):
        parent = root / folder
        (parent / "Controller Update.m1scr").rename(parent / "Access Rate.m1scr")
        (parent / "Project.m1prj").write_text(
            xml.replace("Controller Update.m1scr", "Access Rate.m1scr")
        )
    (root / "before/Access Rate.m1scr").write_text(version.replace("0.5", "0.25"))
    spec.write_text(
        'base = "../before/Project.m1prj"\nproject = "../regression/Project.m1prj"\n'
        'fail_on = ["permissions", "triggers"]\n'
    )
    review(0)
    (root / "regression/Access Rate.m1scr").rename(script)
    descriptor.write_text(xml)

    # Reordering must preserve case identities and run even non-priority cases.
    regression = [
        REPO / "scripts/check-regression.py",
        "regression/suite.toml",
        "--eval-bin",
        args.eval_bin,
        "--impact",
        "priorities.json",
    ]
    report["regression"]["priority"] = [2]
    priorities = root / "priorities.json"
    priorities.write_text(json.dumps(report))
    output = execute(root, regression, 0)
    assert output.index("case 2 passed") < output.index("case 1 passed")
    script.write_text(version.replace("0.5", "0.75"))
    assert "case 1 failed" in execute(root, regression, 1)
    report["regression"]["suite_sha256"] = "0" * 64
    priorities.write_text(json.dumps(report))
    execute(root, regression, 2)


def vectors(root):
    project = root / "case" / "Project.m1prj"
    folder = project.parent / "Scripts"
    folder.mkdir(parents=True)
    (folder / "DEVICE.M1SCR").write_text("Output = 0;")
    filename = "Scripts/DEVICE.M1SCR"

    def owner(*names, kind="BuiltIn.FuncUser"):
        components = "".join(
            f'<Component Name="Root.F{i}" Classname="{kind}" Filename="{name}"/>'
            for i, name in enumerate(names)
        )
        project.write_text(f"<Project>{components}</Project>")
        ((kind, name, rel),) = source_hashes({"project": project})
        assert kind == "script" and rel == filename
        return name

    assert owner("Device.m1scr") == "Root.F0"
    assert owner(r"scripts\Device.m1scr") == "Root.F0"
    assert owner("Device.m1scr", "DEVICE.M1SCR") == "Root.F1"
    assert owner("Device.m1scr", "device.m1scr") == filename
    assert owner("unrelated.m1scr") == filename
    for kind in ("CalFuncUser", "FuncGenerated", "MethodUser", "EventKernel"):
        assert owner(r"scripts\Device.m1scr", kind="BuiltIn." + kind) == "Root.F0"
    assert owner("Device.m1scr", kind="BuiltIn.Channel") == filename
    for names in (("Device.m1scr", "scripts/Device.m1scr"), ("Elsewhere/Device.m1scr",)):
        owner(*names)
        try:
            prepare_legacy_snapshot(project)
        except Invalid:
            continue
        raise AssertionError("accepted a conflicting source declaration")
    project.write_text(
        '<Project><Component Classname="BuiltIn.FuncUser" Filename="Device.m1scr" Name="Root.F1"/>'
        '<Component Classname="BuiltIn.FuncUser" Name="Root.Device"/></Project>'
    )
    try:
        prepare_legacy_snapshot(project)
    except Invalid:
        pass
    else:
        raise AssertionError("claimed a script with both implicit and explicit ownership")

    file = root / "table.m1cfg"
    source = """<Configuration><Table Name="Tune">
        <X><Cells><Cell>0</Cell><Cell>1</Cell></Cells></X>
        <Body><Cells Type="f32"><Cell Site="1">30</Cell><Cell Site="0">20</Cell></Cells></Body>
        </Table></Configuration>"""
    file.write_text(source)
    cells = dict(calibration_fields(file, set()))
    assert cells["calibration", "Root.Tune", "Body.Value", (1, 0, 0)] == "30"
    for bad in ('Site="1"', "", 'Site="2"'):
        file.write_text(source.replace('Site="0"', bad))
        try:
            dict(calibration_fields(file, set()))
        except Invalid:
            continue
        raise AssertionError("accepted malformed table coordinates")
    graph = (
        {"Tune": "table", "Signal": "channel", "Read": "function"},
        [
            ("Signal", "Tune", "table_axis"),
            ("Signal", "Read", "data_flow"),
            ("Read", "Signal", "data_flow"),
        ],
    )
    result = affected([{"path": "Tune"}], [graph, ({}, [])])
    assert result["functions"] == ["Read"] and result["channels"] == ["Signal"]
    a = {
        "time": [0, 1],
        "channels": {"a": [None, 2]},
        "can": [{"id": 4}],
        "channel_sources": {"a": [None, "held"]},
    }
    b = {
        "time": [0, 1],
        "channels": {"a": [None, 2]},
        "can": [],
        "channel_sources": {"a": [None, "computed"]},
    }
    diff = observations(a, b, {})
    assert diff["can_events"][0]["after"] is None
    assert diff["channels"][0]["first_tick"] == 1
    assert not observations(a, {**b, "time": [0, 2]}, {})["same_time_grid"]


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--project-bin", default="m1-project")
    parser.add_argument("--eval-bin", default="m1-eval")
    parser.add_argument("--visualiser-bin", default="m1-visualiser")
    with TemporaryDirectory(prefix="PRIVATE review ") as folder:
        vectors(Path(folder))
        check(parser.parse_args(), Path(folder))
    print("Firmware impact, coverage, private reports and regression priority passed")
