#!/usr/bin/env python3
"""Check classic CAN schedules, simulated traffic, timing and buffer pressure."""

import sys
import tempfile
from pathlib import Path

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))

from can_schedule import load, positive
from can_traffic import measure
from eval_common import (
    Invalid,
    Parser,
    case_path,
    clock,
    evaluate,
    load_scenario,
    load_suite,
    number,
    read_json,
    require,
)
from failure_replay import write_new
from project_inputs import calibration, isolate

METRICS = {
    "warn_percent": "scheduled_percent",
    "max_percent": "scheduled_percent",
    "max_delta_points": "delta_points",
    "max_observed_percent": "observed_percent",
    "max_peak_percent": "peak_percent",
    "max_buffer_depth": "buffer_depth",
    "max_buffer_drops": "buffer_drops",
    "max_queue_ms": "queue_ms",
    "max_outstanding": "outstanding",
}


def policies(case, buses):
    rules = {}
    require(isinstance(case["bus"], list), "expected bus budgets")
    for rule in case["bus"]:
        require(
            isinstance(rule, dict) and rule.keys() <= METRICS.keys() | {"bus", "window_ms"},
            "unknown bus budget field",
        )
        bus = rule.get("bus")
        require(type(bus) is int and bus in buses and bus not in rules, "unknown or duplicate bus")
        require(rule.keys() & METRICS.keys(), "specify a budget for every scheduled bus")
        for key in rule.keys() & METRICS.keys():
            require(number(rule[key]) and rule[key] >= 0, f"invalid {key}")
            if key in ("max_buffer_depth", "max_buffer_drops", "max_outstanding"):
                require(type(rule[key]) is int, f"expected an integer for {key}")
            if key == "max_delta_points":
                require("baseline" in case, "delta budget needs a baseline report")
            elif key not in ("warn_percent", "max_percent"):
                require("scenario" in case, "measured budget needs a scenario")
        if "warn_percent" in rule and "max_percent" in rule:
            require(rule["warn_percent"] <= rule["max_percent"], "warning exceeds maximum")
        if "window_ms" in rule or "max_peak_percent" in rule:
            require(
                "max_peak_percent" in rule and positive(rule.get("window_ms")),
                "provide both window_ms and max_peak_percent",
            )
        rules[bus] = rule
    require(rules.keys() == buses.keys(), "missing bus budget")
    return rules


def compare_baseline(path, index, buses):
    data = read_json(path.read_bytes())
    require(
        type(data["version"]) is int and data["version"] == 1 and data["kind"] == "can-load",
        "invalid load baseline",
    )
    before = data["cases"][index - 1]
    require(
        type(before["case_index"]) is int
        and before["case_index"] == index
        and before["status"] == "passed",
        "baseline case must be a passing run",
    )
    old = {row["bus"]: row for row in before["buses"]}
    require(
        all(type(bus) is int for bus in old)
        and len(old) == len(before["buses"])
        and old.keys() == buses.keys(),
        "baseline buses changed",
    )
    for bus, row in buses.items():
        previous = old[bus]["scheduled_percent"]
        require(number(previous) and previous >= 0, "invalid baseline percentage")
        row["delta_points"] = row["scheduled_percent"] - previous


def run_case(args, root, index, case):
    with tempfile.TemporaryDirectory() as temporary:
        return check_project(args, root, index, case, Path(temporary) / "project")


def check_project(args, root, index, case, directory):
    require(
        isinstance(case, dict)
        and case.keys()
        <= {
            "project",
            "config",
            "schedule",
            "scenario",
            "bus",
            "allow_unscheduled",
            "baseline",
            "tx",
        },
        "unknown CAN load case field",
    )
    simulation = "scenario" in case
    require(simulation or "tx" not in case, "transmission expectations need a scenario")
    require(isinstance(case.get("tx", []), list), "invalid transmission expectations")
    require("project" in case or not (simulation or "config" in case), "missing CAN project")
    paths = {}
    if "project" in case:
        project = case_path(root, case, "project")
        paths["project"] = project
        config = (
            case_path(root, case, "config") if "config" in case else calibration(project.parent)
        )
        if config:
            require(config.suffix.lower() == ".m1cfg", "expected a calibration file")
            paths["config"] = config
        paths = isolate(paths, directory)
    project = paths.get("project")
    schedule = case_path(root, case, "schedule")
    buses, streams = load(args, schedule, project, case.get("allow_unscheduled", []))
    rules = policies(case, buses)
    if "baseline" in case:
        compare_baseline(case_path(root, case, "baseline"), index, buses)
    errors = []
    if simulation:
        paths["scenario"] = case_path(root, case, "scenario")
        _, scenario = load_scenario(paths["scenario"])
        trace = evaluate(args, paths, scenario, isolated=True)
        clock(trace, scenario)
        errors = measure(buses, streams, rules, scenario, trace, case.get("tx", []))
    warnings = []
    for bus, row in sorted(buses.items()):
        policy = rules[bus]
        for key, metric in METRICS.items():
            if key not in policy or row[metric] <= policy[key]:
                continue
            finding = {"bus": bus, "rule": key, "actual": row[metric], "limit": policy[key]}
            if key == "warn_percent":
                warnings.append(finding)
            else:
                errors.append(finding)
        if args.details:
            print(f"  Bus {bus} scheduled {row['scheduled_percent']:.5g}%")
    if args.details:
        for item in warnings + errors:
            print(f"  {item}")
    failed = bool(errors or (warnings and args.fail_on_warning))
    return {
        "case_index": index,
        "status": "failed" if failed else "passed",
        "buses": [buses[b] for b in sorted(buses)],
        "warnings": warnings,
        "errors": errors,
    }


def main():
    parser = Parser(description=__doc__, allow_abbrev=False)
    parser.add_argument("suite", type=Path)
    parser.add_argument("--can-bin", default="m1-can")
    parser.add_argument("--eval-bin", default="m1-eval")
    parser.add_argument("--details", action="store_true")
    parser.add_argument("--report", type=Path, help="new private load report (.json)")
    parser.add_argument("--fail-on-warning", action="store_true")
    args = parser.parse_args()
    try:
        root, cases = load_suite(args.suite)
        require(
            args.report is None or args.report.suffix.lower() == ".json", "expected a JSON report"
        )
    except (Invalid, ValueError, RuntimeError, OSError):
        print("Invalid CAN load suite")
        return 2
    status = 0
    results = []
    for index, case in enumerate(cases, 1):
        label = f"- CAN load case {index}"
        try:
            result = run_case(args, root, index, case)
            results.append(result)
            print(
                f"{label} {result['status']} (buses={len(result['buses'])}, "
                f"warnings={len(result['warnings'])}, errors={len(result['errors'])})"
            )
            if result["status"] == "failed":
                status = max(1, status)
        except (
            Invalid,
            TypeError,
            ValueError,
            KeyError,
            IndexError,
            OSError,
            OverflowError,
            AttributeError,
            RuntimeError,
        ) as error:
            reason = (
                str(error)
                if args.details or isinstance(error, Invalid)
                else "check inputs and tools"
            )
            print(f"{label} could not run ({reason})")
            status = 2
    if args.report is not None and status < 2:
        try:
            write_new(args.report, {"version": 1, "kind": "can-load", "cases": results})
        except (OSError, ValueError, TypeError):
            print("Cannot create private CAN load report")
            return 2
    return status


if __name__ == "__main__":
    sys.exit(main())
