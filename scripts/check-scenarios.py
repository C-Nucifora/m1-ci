#!/usr/bin/env python3
"""Test firmware responses and periodic CAN transmissions with m1-eval."""

import sys
from pathlib import Path

# Isolated Python (-I) omits the script directory. Import only bundled helpers.
sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
from eval_common import (
    Invalid,
    Mismatch,
    Parser,
    clock,
    evaluate,
    input_paths,
    load_scenario,
    load_suite,
    require,
    virtual_can,
)
from failure_replay import (
    add_replay_options,
    finish_replay,
    prepare_replay,
    remember_failure,
    start_case,
)
from scenario_assertions import check_assertion
from scenario_cadence import check_cadence
from scenario_faults import apply_faults


def supplied_channels(scenario):
    supplied = set()
    for key in ("inputs", "overrides"):
        entries = scenario.get(key, [])
        require(isinstance(entries, list), "invalid scenario inputs or overrides")
        for entry in entries:
            require(
                isinstance(entry, dict)
                and isinstance(entry.get("channel"), str)
                and entry["channel"].strip(),
                "invalid scenario input channel",
            )
            supplied.add(entry["channel"])
    return supplied


def run_case(args, root, case, label, case_index):
    fields = {"name", "project", "scenario", "config", "assertion", "cadence", "fault"}
    require(isinstance(case, dict) and case.keys() <= fields, "unknown case field")
    if "name" in case:
        require(isinstance(case["name"], str) and case["name"].strip(), "invalid case name")
        if args.details:
            label += f" {case['name']!r}"
    for field in ("assertion", "cadence", "fault"):
        require(isinstance(case.get(field, []), list), f"expected an array of {field} tables")
    assertions = case.get("assertion", [])
    cadences = case.get("cadence", [])
    faults = case.get("fault", [])
    require(assertions or cadences, "expected at least one assertion or cadence")

    paths = input_paths(root, case)
    _, scenario = load_scenario(paths["scenario"])
    supplied = supplied_channels(scenario)
    modified = apply_faults(scenario, faults) if faults else None
    start_case(args, "scenario", case_index, case, paths, modified)
    trace = evaluate(args, paths, scenario, modified=modified)
    clock(trace, scenario)
    # Keep externally supplied channels out of output assertions even after a
    # self-assignment. Aligned traces resolve aliases in the evaluator's scope.
    if "input_diagnostics" in trace:
        supplied = {
            entry["path"]
            for entry in trace["input_diagnostics"]["bindings"]
            if entry["kind"] in ("input", "override")
        }
    if supplied:
        channels = trace.get("channels")
        require(isinstance(channels, dict), "invalid channels")
        require(supplied <= channels.keys(), "use exact trace paths for inputs and overrides")
    can_fault = any(f["kind"].startswith("can_") for f in faults)
    events = virtual_can(trace) if cadences or can_fault else []
    if can_fault:
        require(
            any(
                isinstance(call, dict) and call.get("source") == "virtual-can-rx"
                for call in trace["hardware"]
            )
            or any(e["direction"] == "rx" for e in events),
            "no virtual CAN receive calls ran",
        )

    status = 0
    for kind, rules in (("assertion", assertions), ("cadence", cadences)):
        for index, rule in enumerate(rules, 1):
            check = f"{kind} {index}"
            if args.details and isinstance(rule, dict) and "name" in rule:
                check += f" {rule['name']!r}"
            try:
                if kind == "assertion":
                    check_assertion(rule, trace, details=args.details, supplied=supplied)
                else:
                    check_cadence(rule, events, trace["time"], details=args.details)
            except Mismatch as error:
                remember_failure(args, error)
                print(f"{label} failed on {check} ({error})")
                status = max(status, 1)
            except Invalid as error:
                print(f"{label} could not check {check} ({error})")
                status = 2
    if not status:
        print(
            f"{label} passed (ticks={len(trace['time'])}, faults={len(faults)}, "
            f"assertions={len(assertions)}, cadences={len(cadences)})"
        )
    return status


def main():
    parser = Parser(prog="check-scenarios.py", description=__doc__, allow_abbrev=False)
    parser.add_argument("suite", type=Path, help="TOML file with one or more [[case]] tables")
    parser.add_argument("--eval-bin", default="m1-eval", help="path to m1-eval")
    parser.add_argument(
        "--details", action="store_true", help="show diagnostics and values locally"
    )
    add_replay_options(parser)
    args = parser.parse_args()
    try:
        prepare_replay(args)
        root, cases = load_suite(args.suite)
    except (OSError, ValueError, RuntimeError, Invalid) as error:
        print(f"Invalid scenario suite ({error})" if args.details else "Invalid scenario suite")
        return 2

    status = 0
    for index, case in enumerate(cases, 1):
        label = f"- Scenario case {index}"
        try:
            status = max(status, run_case(args, root, case, label, index))
        except Invalid as error:
            print(f"{label} could not run ({error})")
            status = 2
        except (OSError, ValueError, TypeError, KeyError, OverflowError, RuntimeError) as error:
            reason = str(error) if args.details else "check paths, scenario and evaluator output"
            print(f"{label} could not run ({reason})")
            status = 2
    return finish_replay(args, status)


if __name__ == "__main__":
    sys.exit(main())
