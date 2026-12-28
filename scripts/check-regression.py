#!/usr/bin/env python3
"""Compare selected m1-eval results with approved JSON references."""

import hashlib
import json
import os
import sys
from fractions import Fraction
from pathlib import Path

# Isolated Python (-I) omits the script directory. Import only bundled helpers.
sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
from eval_common import (
    Invalid,
    Mismatch,
    Parser,
    can_events,
    case_path,
    clock,
    compare_events,
    evaluate,
    input_paths,
    load_scenario,
    load_suite,
    number,
    read_json,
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


def digest(data):
    # Git may check the same text out with CRLF or LF.
    return hashlib.sha256(data.replace(b"\r\n", b"\n")).hexdigest()


def case_paths(root, case, record):
    allowed = {
        "project",
        "scenario",
        "config",
        "reference",
        "channels",
        "can",
        "abs_tol",
        "rel_tol",
    }
    require(isinstance(case, dict) and case.keys() <= allowed, "unknown case field")
    channels = case.get("channels", [])
    require(
        isinstance(channels, list)
        and all(isinstance(name, str) and name.strip() for name in channels)
        and len(set(channels)) == len(channels),
        "expected distinct channel names",
    )
    can = case.get("can", False)
    require(isinstance(can, bool) and (channels or can), "select channels or set can = true")
    for key in ("abs_tol", "rel_tol"):
        value = case.get(key, 0)
        require(number(value) and value >= 0, f"invalid {key}")

    paths = input_paths(root, case)
    path = case_path(root, case, "reference", create=record)
    if record:
        require(
            path.is_relative_to(root) and path.suffix.lower() == ".json",
            "record a JSON file under the suite directory",
        )
        require(not path.is_symlink() and not path.exists(), "reference already exists")
    return {**paths, "reference": path}


def samples(data, case, args, reference=False):
    times = data.get("time")
    require(
        isinstance(times, list) and times and all(number(t) for t in times), "invalid time grid"
    )
    channels = data.get("channels")
    require(isinstance(channels, dict), "invalid channels")
    names = case.get("channels", [])
    if reference:
        require(list(channels) == names, "channel selection changed")
    selected = {}
    provenance = data.get("channel_sources")
    if reference and data["version"] == 2:
        require(isinstance(provenance, dict) and list(provenance) == names, "invalid provenance")
    for index, name in enumerate(names, 1):
        label = f"channel {name!r}" if args.details else f"channel {index}"
        if name not in channels:
            if args.record:
                raise Invalid(f"{label} missing")
            raise Mismatch(f"{label} missing", channel=name)
        values = channels[name]
        require(isinstance(values, list) and len(values) == len(times), f"incomplete {label}")
        require(any(value is not None for value in values), f"no samples for {label}")
        if provenance is not None:
            require(
                isinstance(provenance[name], list) and len(provenance[name]) == len(times),
                f"incomplete provenance for {label}",
            )
        for tick, value in enumerate(values):
            if provenance is not None:
                source = provenance[name][tick]
                if source is None and value is None:
                    continue
                require(
                    source in ("computed", "held", "external", "held_external"),
                    f"invalid provenance for {label}",
                )
            require(
                number(value) or isinstance(value, (bool, str)), f"invalid {label} at tick {tick}"
            )
        selected[name] = values
    result = {"time": times, "channels": selected}
    if provenance is not None:
        result["channel_sources"] = {name: provenance[name] for name in names}
    if reference:
        indices = data.get("external_channels", [])
        require(
            isinstance(indices, list)
            and all(type(i) is int and 1 <= i <= len(names) for i in indices)
            and indices == sorted(set(indices)),
            "invalid external channel indices",
        )
    elif names:
        # An unchanged input can otherwise hide a removed channel assignment.
        external = data.get("external")
        require(
            isinstance(external, list) and all(isinstance(v, str) for v in external),
            "missing channel provenance",
        )
        sources = set(external)
        indices = [i for i, name in enumerate(names, 1) if name in sources]
        if indices:
            result["external_channels"] = indices
    if case.get("can"):
        result["can"] = can_events(data.get("can"), times, True) if reference else virtual_can(data)
    return result


def compare(label, expected, actual, details, abs_tol=0, rel_tol=0, **context):
    # Keep booleans distinct from 0/1 and avoid rounding large exact integers.
    if type(expected) is type(actual) and expected == actual:
        return
    if number(expected) and number(actual):
        if expected == actual:
            return
        if abs_tol or rel_tol:
            # m1-eval can print integer literals wider than a binary64 mantissa.
            a, b = Fraction(expected), Fraction(actual)
            if abs(a - b) <= max(abs_tol, Fraction(rel_tol) * max(abs(a), abs(b))):
                return
    if details:
        label += f" (expected {expected!r}, got {actual!r})"
    raise Mismatch(label, expected=expected, actual=actual, **context)


def compare_results(expected, actual, args):
    compare("base period", expected["base_period_s"], actual["base_period_s"], args.details)
    compare("tick count", len(expected["time"]), len(actual["time"]), args.details)
    for tick, (want, got) in enumerate(zip(expected["time"], actual["time"])):
        compare(f"time at tick {tick}", want, got, args.details)
    compare(
        "external channels",
        expected.get("external_channels", []),
        actual.get("external_channels", []),
        args.details,
    )
    for index, (name, values) in enumerate(expected["channels"].items(), 1):
        label = f"channel {name!r}" if args.details else f"channel {index}"
        for tick, (want, got) in enumerate(zip(values, actual["channels"][name])):
            if "channel_sources" in expected:
                compare(
                    f"{label} source at tick {tick}",
                    expected["channel_sources"][name][tick],
                    actual["channel_sources"][name][tick],
                    args.details,
                    tick=tick,
                    channel=name,
                )
            compare(
                f"{label} at tick {tick}",
                want,
                got,
                args.details,
                actual["abs_tol"],
                actual["rel_tol"],
                tick=tick,
                channel=name,
            )
    if "can" in expected:
        compare_events(expected["can"], actual["can"], args.details)


def check_case(case, paths, args):
    source, scenario = load_scenario(paths["scenario"])
    settings = {
        "version": 1,
        "scenario_sha256": digest(source),
        "abs_tol": case.get("abs_tol", 0),
        "rel_tol": case.get("rel_tol", 0),
    }
    if "config" in paths:
        settings["config_sha256"] = digest(paths["config"].read_bytes())
    if not args.record:
        expected = read_json(paths["reference"].read_bytes())
        fields = settings.keys() | {"time", "channels", "base_period_s"}
        if isinstance(expected, dict) and expected.get("version") == 2:
            fields.add("channel_sources")
            settings["version"] = 2
        if case.get("can"):
            fields.add("can")
        require(
            isinstance(expected, dict) and expected.keys() - {"external_channels"} == fields,
            "check reference fields and case selection",
        )
        for key, value in settings.items():
            require(
                type(expected[key]) is type(value) and expected[key] == value,
                f"reference {key} changed",
            )
        require(
            number(expected["base_period_s"]) and expected["base_period_s"] > 0,
            "invalid reference period",
        )
        samples(expected, case, args, reference=True)

    trace = evaluate(args, paths, scenario)
    actual = {**settings, "base_period_s": clock(trace, scenario), **samples(trace, case, args)}
    if args.record and "channel_sources" in actual:
        actual["version"] = 2
    if settings["version"] == 2:
        require("channel_sources" in actual, "reference requires an aligned evaluator")
    if args.record:
        return json.dumps(actual, allow_nan=False, indent=2) + "\n"
    compare_results(expected, actual, args)


def case_order(args, cases):
    order = list(enumerate(cases, 1))
    if args.impact is None:
        return order
    require(not args.record, "cannot prioritize while recording references")
    report = read_json(args.impact.read_bytes())
    require(
        report.get("version") == 1 and report.get("kind") == "impact",
        "expected a firmware impact report",
    )
    plan = report["regression"]
    require(
        plan["suite_sha256"] == hashlib.sha256(args.suite.read_bytes()).hexdigest()
        and plan["total"] == len(cases),
        "impact report belongs to a different suite",
    )
    priority = plan["priority"]
    require(
        isinstance(priority, list)
        and all(type(index) is int and 1 <= index <= len(cases) for index in priority)
        and len(priority) == len(set(priority)),
        "invalid regression priorities",
    )
    first = set(priority)
    # Preserve original numbers for references and replays. No priority file,
    # including a stale or incomplete one, may suppress a test.
    return sorted(order, key=lambda entry: entry[0] not in first)


def main():
    parser = Parser(prog="check-regression.py", description=__doc__, allow_abbrev=False)
    parser.add_argument("suite", type=Path, help="TOML file with one or more [[case]] tables")
    parser.add_argument("--eval-bin", default="m1-eval", help="path to m1-eval")
    parser.add_argument(
        "--details", action="store_true", help="show diagnostics and values locally"
    )
    parser.add_argument(
        "--record", action="store_true", help="create new references locally for review"
    )
    parser.add_argument(
        "--impact", type=Path, help="run priority cases first from a local impact report"
    )
    add_replay_options(parser)
    args = parser.parse_args()
    if args.record and any(os.environ.get(key) for key in ("CI", "GITHUB_ACTIONS", "PRE_COMMIT")):
        print("Cannot record regression references in CI or pre-commit.", file=sys.stderr)
        return 2
    try:
        prepare_replay(args)
        root, cases = load_suite(args.suite)
        ordered = case_order(args, cases)
    except (
        OSError,
        ValueError,
        RuntimeError,
        TypeError,
        KeyError,
        AttributeError,
        Invalid,
    ) as error:
        print(f"Invalid regression suite ({error})" if args.details else "Invalid regression suite")
        return 2

    status = 0
    candidates = {}
    for index, case in ordered:
        label = f"- Regression case {index}"
        try:
            paths = case_paths(root, case, args.record)
            output = paths["reference"]
            require(output not in candidates, "duplicate reference path")
            start_case(args, "regression", index, case, paths)
            result = check_case(case, paths, args)
            if args.record:
                candidates[output] = result
            else:
                print(f"{label} passed")
        except Mismatch as error:
            remember_failure(args, error)
            print(f"{label} failed on {error}")
            status = max(status, 1)
        except Invalid as error:
            print(f"{label} could not run ({error})")
            status = 2
        except (OSError, ValueError, TypeError, KeyError, OverflowError, RuntimeError) as error:
            reason = str(error) if args.details else "check paths, reference and evaluator output"
            print(f"{label} could not run ({reason})")
            status = 2

    # Validate every input before creating any outputs. Exclusive creation also
    # protects existing files if another process writes to the same path.
    if not status:
        for index, (path, data) in enumerate(candidates.items(), 1):
            try:
                fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as stream:
                    stream.write(data)
                print(f"- Regression case {index} recorded for review")
            except OSError as error:
                reason = f" ({error})" if args.details else ""
                print(f"- Regression case {index} could not create reference{reason}")
                return 2
    return finish_replay(args, status)


if __name__ == "__main__":
    sys.exit(main())
