"""Exercise the CAN traffic gate with the release pins and optional candidate tools."""

import argparse
import json
import math
import shutil
import subprocess
import sys
from fractions import Fraction
from pathlib import Path
from tempfile import TemporaryDirectory

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "scripts"))
from can_schedule import WIRE_BITS, load
from can_traffic import hardware, peak, wire_requests
from eval_common import Invalid
from scenario_inputs import features


def run(args, work, expected, *options):
    result = subprocess.run(
        [
            sys.executable,
            "-I",
            "-B",
            REPO / "scripts/check-can-load.py",
            "can-load/suite.toml",
            "--can-bin",
            args.can_bin,
            "--eval-bin",
            args.eval_bin,
            *options,
        ],
        cwd=work,
        check=False,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    assert result.returncode == expected, result.stdout
    for word in ("Bench", "Probe", "0x45", "Traceback", "Encoder", str(work)):
        assert word not in result.stdout, result.stdout
    return result.stdout


def layouts(args, work):
    # All classic layouts. The native CLI supplies its own row costs and total.
    path = work / "layouts.toml"
    schedule = "[[buses]]\nbus=0\nbitrate_bps=500000\n"
    for fmt in WIRE_BITS:
        for dlc in range(9):
            schedule += (
                f'[[virtual_messages]]\ndevice="Probe"\nname="{fmt}{dlc}"\nformat="{fmt}"\n'
                f"can_id={dlc}\nbus=0\nrate_hz=100\ndlc={dlc}\n"
            )
    path.write_text(schedule)
    buses, rows = load(args, path, None, [])
    assert len(rows) == 18 and math.isclose(buses[0]["scheduled_percent"], 38.7)


def check_metrics():
    assert peak([(0, 55), (0.01, 55)], Fraction(10), 500000) == 1.1
    assert peak([(0.01, 55), (0.009, 55)], Fraction(10), 500000) == 2.2
    event = {
        "direction": "rx",
        "phase": "periodic",
        "base_tick": 0,
        "time_s": 0,
        "bus": 0,
        "id": 17,
        "format": "standard",
        "bytes": [0],
    }
    trace = {"hardware": [{"source": "virtual-can-rx"}], "time": [0], "can": [event, event]}
    scenario = {"can": {"rx": [{"time_s": 0, "bus": 0, "id": 17, "bytes": [0]}]}, "duration_s": 1}
    _, requests = wire_requests(scenario, trace)
    assert len(requests[(0, "standard", 17)]) == 1
    counters = {
        "bus": 0,
        "capacity": 32,
        "received": 36,
        "consumed": 1,
        "depth": 31,
        "peak_depth": 32,
        "dropped": 4,
        "first_overflow_s": 0.001,
    }
    summary = {}
    hardware(
        0,
        summary,
        {
            "can_buffers": [counters],
            "can_wire": [{"bus": 0, "completed": False, "queued_s": 0.002}],
        },
        {},
    )
    assert summary == {
        "first_overflow_s": 0.001,
        "buffer_depth": 32,
        "buffer_drops": 4,
        "outstanding": 1,
        "queue_ms": 2,
    }
    for missing in ("max_buffer_depth", "max_buffer_drops", "max_queue_ms", "max_outstanding"):
        try:
            hardware(0, {}, trace, {missing: 0})
        except Invalid:
            continue
        raise AssertionError("Missing observations passed")


def check_suite(args, work):
    for sub in ("can-load", "virtual-can-dbc"):
        shutil.copytree(REPO / "examples" / sub, work / sub)
    suite = work / "can-load/suite.toml"
    schedule = work / "can-load/schedule.toml"
    scenario = work / "can-load/scenario.toml"
    rules, plan, inputs = suite.read_text(), schedule.read_text(), scenario.read_text()
    run(args, work, 0, "--report", "reviewed.json")
    report = work / "reviewed.json"
    before = report.read_bytes()
    bus = json.loads(before)["cases"][0]["buses"][0]
    assert bus["scheduled_percent"] == bus["observed_percent"] == bus["peak_percent"] == 2.8
    assert bus["frames"] == 4
    run(args, work, 2, "--report", "reviewed.json")
    assert report.read_bytes() == before
    extra = """
[[virtual_messages]]
device = "Encoder"
name = "Speed"
bus = 0
can_id = 0x120
format = "standard"
dlc = 8
rate_hz = 500
"""
    schedule.write_text(plan + extra)
    run(args, work, 1, "--report", "failed.json")
    bus = json.loads((work / "failed.json").read_bytes())["cases"][0]["buses"][0]
    assert bus["scheduled_percent"] == 16.3 and bus["observed_percent"] == 2.8
    suite.write_text(rules.replace("max_percent", "warn_percent"))
    assert "warnings=1" in run(args, work, 0)
    run(args, work, 1, "--fail-on-warning")
    suite.write_text(
        rules.replace("[[case]]", '[[case]]\nbaseline="../reviewed.json"').replace(
            "max_percent = 10", "max_delta_points = 10"
        )
    )
    run(args, work, 1)
    schedule.write_text(plan)
    run(args, work, 0)
    suite.write_text(rules)
    schedule.write_text(plan.replace('"Bench.Report"', '# "Bench.Report"'))
    run(args, work, 2)
    schedule.write_text(plan + extra.replace("0x120", "0x451"))
    run(args, work, 2)
    schedule.write_text(plan)
    scenario.write_text(
        inputs.split("[[can.rx]]")[0] + "[[can.rx]]" + inputs.split("[[can.rx]]")[1]
    )
    run(args, work, 1)
    scenario.write_text(inputs.replace("0x451", "0x450"))
    run(args, work, 2)
    scenario.write_text(inputs)
    suite.write_text(rules.replace("max_percent = 10", "max_buffer_drops = 0"))
    run(args, work, 2)
    suite.write_text(rules.replace("max_percent = 10", "max_percent = 2.8"))
    run(args, work, 0)
    suite.write_text(rules.replace("max_percent = 10", "max_percent = nan"))
    run(args, work, 2)
    suite.write_text(rules)
    nested = work / "virtual-can-dbc/Archive"
    nested.mkdir()
    (nested / "PROJECT.M1PRJ").write_text("<invalid")
    (nested / "Bench.m1dbc").write_text("<invalid")
    (nested / "Old.m1scr").write_text("if (")
    run(args, work, 0)
    dbc = work / "virtual-can-dbc/Bench.m1dbc"
    dbc.write_text("<invalid")
    run(args, work, 2)


def bus_pressure(args, work):
    # Thirty-six requests at time zero occupy the bus for 4.68 ms. A 100 Hz
    # reader cannot drain the queue before the 33rd delivery.
    folder = work / "can-load"
    shutil.copyfile(REPO / "examples/virtual-can/Project.m1prj", folder / "Project.m1prj")
    (folder / "Repeater Update.m1scr").write_text(
        "CanComms.Init(0, 500);\n"
        "local <Unsigned Integer> rx = CanComms.RxOpenStandardBuffered(0, true);\n"
        "if (CanComms.RxMessage(rx)) { Sample = CanComms.GetID(rx); }\n"
    )
    (folder / "schedule.toml").write_text("""
[[buses]]
bus = 0
bitrate_bps = 500000
[[virtual_messages]]
name = "Burst"
device = "Probe"
bus = 0
can_id = 577
format = "standard"
dlc = 1
rate_hz = 100
""")
    suite = folder / "suite.toml"
    suite.write_text("""
[[case]]
project = "Project.m1prj"
scenario = "burst.json"
schedule = "schedule.toml"
[[case.bus]]
bus = 0
max_buffer_drops = 0
max_queue_ms = 4
max_outstanding = 0
""")
    scenario = {
        "mode": "whole-project",
        "duration_s": 0.02,
        "base_rate_hz": 100,
        "can": {"rx": [{"time_s": 0, "bus": 0, "id": 577, "bytes": [i]} for i in range(36)]},
        "simulation": {"buses": [{"bus": 0, "bitrate_bps": 500000}]},
    }
    stimulus = folder / "burst.json"
    stimulus.write_text(json.dumps(scenario))
    if "simulation.buses" not in features(args.eval_bin):
        # An older evaluator must not pass by ignoring simulation settings.
        run(args, work, 2)
        return
    run(args, work, 1, "--report", "pressure.json")
    result = json.loads((work / "pressure.json").read_bytes())["cases"][0]
    assert {row["rule"] for row in result["errors"]} == {"max_queue_ms", "max_buffer_drops"}
    bus = result["buses"][0]
    assert bus["frames"] == 36 and bus["buffer_depth"] == 32 and bus["buffer_drops"] == 4
    assert math.isclose(bus["first_overflow_s"], 0.00429) and math.isclose(bus["queue_ms"], 4.55)
    assert bus["outstanding"] == 0
    scenario["simulation"]["buses"][0]["bitrate_bps"] = 250000
    stimulus.write_text(json.dumps(scenario))
    run(args, work, 2)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--can-bin", default="m1-can")
    parser.add_argument("--eval-bin", default="m1-eval")
    parser.add_argument("--details", action="store_true")
    args = parser.parse_args()
    check_metrics()
    with TemporaryDirectory(prefix="traffic checks ") as directory:
        layouts(args, Path(directory))
        check_suite(args, Path(directory))
        bus_pressure(args, Path(directory))
    print("CAN load checks passed")
