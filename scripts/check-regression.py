#!/usr/bin/env python3
"""Compare selected m1-eval results with approved JSON references."""

import argparse
import hashlib
import json
import math
import os
import subprocess
import sys
import tempfile
from fractions import Fraction
from pathlib import Path

try:
    import tomllib
except ImportError:
    print("Simulation regression requires Python 3.11 or newer.", file=sys.stderr)
    sys.exit(2)


class Parser(argparse.ArgumentParser):
    def error(self, message):
        # argparse normally echoes unknown arguments, including local paths.
        self.print_usage(sys.stderr)
        self.exit(2, "Invalid arguments. See --help.\n")


class Invalid(Exception):
    """A suite, reference or evaluator error safe to print in CI."""


class Mismatch(Exception):
    """A difference between two valid results."""


def require(condition, message):
    if not condition:
        raise Invalid(message)


def number(value):
    return type(value) is int or (type(value) is float and math.isfinite(value))


def unique_fields(pairs):
    fields = dict(pairs)
    require(len(fields) == len(pairs), "duplicate JSON field")
    return fields


def invalid_number(value):
    raise Invalid("non-finite JSON number")


def read_json(data):
    return json.loads(data, object_pairs_hook=unique_fields, parse_constant=invalid_number)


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

    paths = {}
    for key in ("project", "scenario", "config", "reference"):
        if key == "config" and key not in case:
            continue
        name = case.get(key)
        require(
            isinstance(name, str) and name.strip() and not Path(name).is_absolute(),
            f"expected a relative {key} path",
        )
        path = root / name
        if key == "reference" and record:
            # Resolve parent symlinks but never follow a dangling output symlink.
            path = path.parent.resolve(strict=True) / path.name
            require(
                path.is_relative_to(root) and path.suffix.lower() == ".json",
                "record a JSON file under the suite directory",
            )
            require(not path.is_symlink() and not path.exists(), "reference already exists")
        else:
            path = path.resolve()
            require(path.is_file(), f"cannot find {key} file")
        paths[key] = path
    return paths


def evaluate(args, paths):
    command = [args.eval_bin]
    for key in ("project", "scenario", "config"):
        if key in paths:
            command.extend([f"--{key}", paths[key]])
    with tempfile.TemporaryDirectory() as directory:
        trace = Path(directory) / "trace.json"
        result = subprocess.run(
            [*command, "--out", trace],
            check=False,
            stdout=subprocess.DEVNULL,
            stderr=None if args.details else subprocess.DEVNULL,
        )
        require(result.returncode == 0, "m1-eval failed")
        return read_json(trace.read_bytes())


def clock(trace, scenario):
    duration = scenario.get("duration_s")
    rate = scenario.get("base_rate_hz", 0)
    require(scenario.get("mode") in ("whole-project", "function", "cone"), "invalid scenario mode")
    require(
        number(duration) and duration > 0 and number(rate) and rate >= 0, "invalid scenario clock"
    )
    if scenario.get("mode") == "whole-project":
        # A single sample at t=0 cannot distinguish different scheduler rates.
        runs = trace.get("schedule_executions")
        require(isinstance(runs, list), "missing scheduler clock")
        if not rate:
            # m1-eval derives the common base in integer millihertz.
            require(runs, "missing scheduler clock")
            period = runs[0]["base_period_s"]
            require(number(period) and period > 0, "invalid scheduler period")
            rate = round(1000 / period) / 1000
        if not runs:
            # Startup-only plans have no periodic executions. Their scenarios
            # must supply a rate even when the first tick is the only tick.
            entries = trace["schedule_plan"]["entries"]
            require(
                isinstance(entries, list)
                and entries
                and all(e["trigger"]["kind"] == "startup" for e in entries),
                "missing scheduler executions",
            )
        for run in runs:
            period = run["base_period_s"]
            require(
                number(period) and rate > 0 and period == 1 / rate, "inconsistent scheduler clock"
            )
    require(rate > 0, "missing base rate")
    # m1-eval rounds positive half ticks up, unlike Python's round().
    ticks = duration * rate
    count = math.floor(ticks) + (ticks % 1 >= 0.5)
    times = trace["time"]
    require(isinstance(times, list) and len(times) == count > 0, "incomplete time grid")
    for tick, time in enumerate(times):
        require(number(time) and time == tick / rate, f"invalid time at tick {tick}")
    return 1 / rate


def can_events(events, times, reference):
    fields = ("direction", "phase", "base_tick", "bus", "format", "id", "bytes")
    require(isinstance(events, list), "missing CAN event list")
    selected = []
    for index, event in enumerate(events, 1):
        label = f"event {index}"
        require(isinstance(event, dict) and all(k in event for k in fields), f"incomplete {label}")
        require(not reference or len(event) == len(fields), f"unknown {label} field")
        tick = event["base_tick"]
        require(type(tick) is int and 0 <= tick < len(times), f"invalid {label} tick")
        if not reference:
            time = event.get("time_s")
            require(number(time) and time == times[tick], f"invalid {label} time")
        require(event["direction"] in ("rx", "tx"), f"invalid {label} direction")
        require(
            event["phase"] == "periodic" or (event["phase"] == "startup" and tick == 0),
            f"invalid {label} phase",
        )
        require(type(event["bus"]) is int and event["bus"] in range(3), f"invalid {label} bus")
        fmt = event["format"]
        require(fmt in ("standard", "extended"), f"invalid {label} format")
        bits = 11 if fmt == "standard" else 29
        require(type(event["id"]) is int and 0 <= event["id"] < 2**bits, f"invalid {label} id")
        payload = event["bytes"]
        require(
            isinstance(payload, list)
            and len(payload) <= 8
            and all(type(b) is int and 0 <= b <= 255 for b in payload),
            f"invalid {label} bytes",
        )
        selected.append({key: event[key] for key in fields})
    return selected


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
    for index, name in enumerate(names, 1):
        label = f"channel {name!r}" if args.details else f"channel {index}"
        if name not in channels:
            if args.record:
                raise Invalid(f"{label} missing")
            raise Mismatch(f"{label} missing")
        values = channels[name]
        require(isinstance(values, list) and len(values) == len(times), f"incomplete {label}")
        for tick, value in enumerate(values):
            require(
                number(value) or isinstance(value, (bool, str)), f"invalid {label} at tick {tick}"
            )
        selected[name] = values
    result = {"time": times, "channels": selected}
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
        if not reference:
            # A quiet bus is meaningful only when the script used the adapter.
            calls = data.get("hardware")
            require(
                isinstance(calls, list)
                and any(
                    isinstance(call, dict)
                    and call.get("source") in ("virtual-can", "virtual-can-rx")
                    for call in calls
                ),
                "no virtual CAN calls ran",
            )
        result["can"] = can_events(data.get("can"), times, reference)
    return result


def compare(label, expected, actual, details, abs_tol=0, rel_tol=0):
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
    raise Mismatch(label)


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
            compare(
                f"{label} at tick {tick}",
                want,
                got,
                args.details,
                actual["abs_tol"],
                actual["rel_tol"],
            )
    if "can" in expected:
        compare("event count", len(expected["can"]), len(actual["can"]), args.details)
        for index, (want, got) in enumerate(zip(expected["can"], actual["can"]), 1):
            for field, value in want.items():
                compare(f"event {index} {field}", value, got[field], args.details)


def check_case(case, paths, args):
    source = paths["scenario"].read_bytes()
    scenario = (
        read_json(source)
        if paths["scenario"].suffix.lower() == ".json"
        else tomllib.loads(source.decode("utf-8"))
    )
    require(isinstance(scenario, dict), "invalid scenario")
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

    trace = evaluate(args, paths)
    require(isinstance(trace, dict), "invalid m1-eval trace")
    actual = {**settings, "base_period_s": clock(trace, scenario), **samples(trace, case, args)}
    if args.record:
        return json.dumps(actual, allow_nan=False, indent=2) + "\n"
    compare_results(expected, actual, args)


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
    args = parser.parse_args()
    if args.record and any(os.environ.get(key) for key in ("CI", "GITHUB_ACTIONS", "PRE_COMMIT")):
        print("Cannot record regression references in CI or pre-commit.", file=sys.stderr)
        return 2
    try:
        root = args.suite.resolve().parent
        with args.suite.open("rb") as stream:
            suite = tomllib.load(stream)
        require(
            suite.keys() == {"case"} and isinstance(suite["case"], list) and suite["case"],
            "expected one or more [[case]] tables",
        )
    except (OSError, ValueError, RuntimeError, Invalid) as error:
        print(f"Invalid regression suite ({error})" if args.details else "Invalid regression suite")
        return 2

    status = 0
    candidates = {}
    for index, case in enumerate(suite["case"], 1):
        label = f"- Regression case {index}"
        try:
            paths = case_paths(root, case, args.record)
            output = paths["reference"]
            require(output not in candidates, "duplicate reference path")
            result = check_case(case, paths, args)
            if args.record:
                candidates[output] = result
            else:
                print(f"{label} passed")
        except Mismatch as error:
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
    return status


if __name__ == "__main__":
    sys.exit(main())
