"""Shared validation and isolated execution for m1-eval suites."""

import argparse
import json
import math
import subprocess
import sys
import tempfile
from pathlib import Path

try:
    import tomllib
except ImportError:
    print("Simulation suites require Python 3.11 or newer.", file=sys.stderr)
    sys.exit(2)


class Parser(argparse.ArgumentParser):
    def error(self, message):
        # argparse normally echoes unknown arguments, including local paths.
        self.print_usage(sys.stderr)
        self.exit(2, "Invalid arguments. See --help.\n")


class Invalid(Exception):
    """A suite, reference or evaluator error safe to print in CI."""


class Mismatch(Exception):
    """A difference between two valid results. Context stays in private reports."""

    def __init__(self, message, *, tick=0, **context):
        super().__init__(message)
        self.context = {"tick": tick, **context}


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


def load_suite(path):
    with path.open("rb") as stream:
        suite = tomllib.load(stream)
    require(
        suite.keys() == {"case"} and isinstance(suite["case"], list) and suite["case"],
        "expected one or more [[case]] tables",
    )
    return path.resolve().parent, suite["case"]


def case_path(root, case, key, *, create=False):
    name = case.get(key)
    require(
        isinstance(name, str) and name.strip() and not Path(name).is_absolute(),
        f"expected a relative {key} path",
    )
    path = root / name
    if create:
        # Resolve parent symlinks but never follow a dangling output symlink.
        return path.parent.resolve(strict=True) / path.name
    path = path.resolve()
    require(path.is_file(), f"cannot find {key} file")
    return path


def input_paths(root, case):
    return {
        key: case_path(root, case, key)
        for key in ("project", "scenario", "config")
        if key != "config" or key in case
    }


def load_scenario(path):
    source = path.read_bytes()
    scenario = (
        read_json(source)
        if path.suffix.lower() == ".json"
        else tomllib.loads(source.decode("utf-8"))
    )
    require(isinstance(scenario, dict), "invalid scenario")
    return source, scenario


def tick_count(duration, rate):
    """Match the evaluator's positive half-up rounding and native usize bound."""
    require(
        number(duration)
        and 0 < duration <= sys.float_info.max
        and number(rate)
        and 0 < rate <= sys.float_info.max,
        "invalid scenario clock",
    )
    ticks = float(duration) * float(rate)
    require(math.isfinite(ticks), "invalid tick count")
    count = math.floor(ticks) + (ticks % 1 >= 0.5)
    require(0 < count < 2 * sys.maxsize + 1, "invalid tick count")
    return count


def evaluate(args, paths, scenario, *, modified=None, coverage=None, isolated=False):
    from project_inputs import isolate
    from scenario_inputs import check_bindings, evaluator_options

    options, bindings = evaluator_options(
        args, paths["project"], scenario if modified is None else modified
    )
    with tempfile.TemporaryDirectory() as directory:
        trace = Path(directory) / "trace.json"
        if not isolated and "--strict-inputs" not in options:
            paths = isolate(paths, Path(directory) / "project")
        if modified is not None:
            # Keep the source scenario intact. Only the evaluator reads this copy.
            scenario = Path(directory) / "scenario.json"
            scenario.write_text(json.dumps(modified, allow_nan=False), encoding="utf-8")
            paths = {**paths, "scenario": scenario}
        command = [args.eval_bin, *options]
        if coverage is not None:
            command.extend(["--execution-coverage", coverage])
        for key in ("project", "scenario", "config"):
            if key in paths:
                command.extend([f"--{key}", paths[key]])
        result = subprocess.run(
            [*command, "--out", trace],
            check=False,
            stdout=subprocess.DEVNULL,
            stderr=None if args.details else subprocess.DEVNULL,
        )
        require(result.returncode == 0, "m1-eval failed")
        data = read_json(trace.read_bytes())
        require(isinstance(data, dict), "invalid m1-eval trace")
        check_bindings(data, options, bindings)
        return data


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
    count = tick_count(duration, rate)
    times = trace["time"]
    require(isinstance(times, list) and len(times) == count > 0, "incomplete time grid")
    for tick, time in enumerate(times):
        require(number(time) and time == tick / rate, f"invalid time at tick {tick}")
    return 1 / rate


def can_selector(entry):
    bus, identifier, extended = entry.get("bus"), entry.get("id"), entry.get("extended", False)
    require(type(bus) is int and bus in range(3), "invalid CAN bus")
    require(type(extended) is bool, "invalid CAN format")
    bits = 29 if extended else 11
    require(type(identifier) is int and 0 <= identifier < 2**bits, "invalid CAN id")
    return bus, identifier, extended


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


def compare_events(expected, actual, details):
    """Point a replay at the first lost, extra or different frame."""
    for index, (want, got) in enumerate(zip(expected, actual), 1):
        for field, value in want.items():
            if value != got[field]:
                label = f"event {index} {field}"
                if details:
                    label += f" (expected {value!r}, got {got[field]!r})"
                raise Mismatch(
                    label,
                    tick=min(want["base_tick"], got["base_tick"]),
                    expected=value,
                    actual=got[field],
                )
    if len(expected) != len(actual):
        longer = expected if len(expected) > len(actual) else actual
        tick = longer[min(len(expected), len(actual))]["base_tick"]
        label = "event count"
        if details:
            label += f" (expected {len(expected)}, got {len(actual)})"
        raise Mismatch(label, tick=tick, expected=len(expected), actual=len(actual))


def virtual_can(trace):
    # A quiet bus is meaningful only when the script used the adapter.
    calls = trace.get("hardware")
    require(
        isinstance(calls, list)
        and any(
            isinstance(call, dict) and call.get("source") in ("virtual-can", "virtual-can-rx")
            for call in calls
        ),
        "no virtual CAN calls ran",
    )
    return can_events(trace.get("can"), trace["time"], False)
