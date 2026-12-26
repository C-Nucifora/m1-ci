#!/usr/bin/env python3
"""Compare a suite of virtual CAN expectations with m1-eval JSON traces."""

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
    print("Virtual CAN requires Python 3.11 or newer.", file=sys.stderr)
    sys.exit(2)


class Parser(argparse.ArgumentParser):
    def error(self, message):
        # argparse normally repeats unexpected arguments, including local paths.
        self.print_usage(sys.stderr)
        self.exit(2, "Invalid arguments. See --help.\n")


class Invalid(Exception):
    """A setup problem with a message safe to print in CI."""


class Mismatch(Exception):
    """An expectation failed. Only show the values when requested locally."""


def require(condition, message):
    if not condition:
        raise Invalid(message)


def compare(label, expected, actual, details):
    # Python considers True equal to 1. Keep booleans distinct from numbers.
    if expected != actual or isinstance(expected, bool) != isinstance(actual, bool):
        if details:
            label += f" (expected {expected!r}, got {actual!r})"
        raise Mismatch(label)


def number(value):
    return type(value) is int or (type(value) is float and math.isfinite(value))


def expected_event(event, ticks):
    required = {"direction", "tick", "bus", "id", "bytes"}
    require(
        isinstance(event, dict) and required <= event.keys() <= required | {"format", "phase"},
        "check event keys",
    )
    fmt = event.get("format", "standard")
    phase = event.get("phase", "periodic")
    require(event["direction"] in ("rx", "tx"), "invalid direction")
    require(phase in ("startup", "periodic"), "invalid phase")
    require(fmt in ("standard", "extended"), "invalid frame format")
    require(type(event["tick"]) is int and 0 <= event["tick"] < ticks, "invalid tick")
    require(type(event["bus"]) is int and event["bus"] in range(3), "invalid bus")
    bits = 11 if fmt == "standard" else 29
    require(type(event["id"]) is int and 0 <= event["id"] < 2**bits, "invalid identifier")
    payload = event["bytes"]
    require(
        isinstance(payload, list)
        and len(payload) <= 8
        and all(type(b) is int and 0 <= b <= 255 for b in payload),
        "invalid CAN bytes",
    )
    return {
        "direction": event["direction"],
        "phase": phase,
        "base_tick": event["tick"],
        "bus": event["bus"],
        "format": fmt,
        "id": event["id"],
        "bytes": payload,
    }


def evaluate(binary, root, case, details):
    command = [binary]
    for key in ("project", "scenario", "config"):
        if key == "config" and key not in case:
            continue
        name = case.get(key)
        require(isinstance(name, str) and name, f"missing {key} path")
        path = (root / name).resolve()
        require(path.is_file(), f"cannot find {key} file")
        command.extend([f"--{key}", str(path)])

    # Neither the trace nor the evaluator's raw diagnostics belong in CI logs.
    with tempfile.TemporaryDirectory() as directory:
        trace = Path(directory) / "trace.json"
        try:
            result = subprocess.run(
                [*command, "--out", str(trace)],
                check=False,
                stdout=subprocess.DEVNULL,
                stderr=None if details else subprocess.DEVNULL,
            )
        except OSError as error:
            raise Invalid(
                f"cannot start m1-eval: {error}" if details else "cannot start m1-eval"
            ) from error
        require(result.returncode == 0, "m1-eval failed")
        with trace.open(encoding="utf-8") as stream:
            return json.load(stream)


def check_clock(trace, ticks, rate, scenario, details):
    compare("tick count", ticks, len(trace["time"]), details)
    for i, time in enumerate(trace["time"]):
        if not number(time) or not math.isclose(time, i / rate, rel_tol=0, abs_tol=1e-12):
            raise Mismatch(f"time grid at tick {i}")
    if ticks != 1:
        return

    # One sample at t=0 gives no period. Whole-project runs record the
    # scheduler's period. Function and cone runs pin their rate in the input.
    if trace.get("schedule_executions"):
        period = trace["schedule_executions"][0]["base_period_s"]
        if not math.isclose(period, 1 / rate, rel_tol=0, abs_tol=1e-12):
            raise Mismatch("base rate")
    else:
        path = scenario.resolve()
        with path.open("rb") as stream:
            data = json.load(stream) if path.suffix.lower() == ".json" else tomllib.load(stream)
        compare("base rate", rate, data["base_rate_hz"], details)


def check_case(args, case):
    keys = {"project", "scenario", "config", "ticks", "base_rate_hz", "events", "channels"}
    require(isinstance(case, dict) and case.keys() <= keys, "unknown case field")
    ticks = case.get("ticks")
    rate = case.get("base_rate_hz")
    require(type(ticks) is int and ticks > 0, "expected a positive tick count")
    require(number(rate) and rate > 0, "expected a positive base rate")
    require(isinstance(case.get("events"), list), "declare events, including [] for silence")
    events = []
    for index, event in enumerate(case["events"], 1):
        try:
            events.append(expected_event(event, ticks))
        except Invalid as error:
            raise Invalid(f"event {index}: {error}") from error
    channels = case.get("channels", {})
    require(isinstance(channels, dict), "invalid channels table")
    for samples in channels.values():
        require(
            isinstance(samples, list)
            and len(samples) == ticks
            and all(number(v) or isinstance(v, bool) for v in samples),
            "each channel needs one numeric or boolean sample per tick",
        )

    root = args.suite.resolve().parent
    trace = evaluate(args.eval_bin, root, case, args.details)
    require(
        isinstance(trace, dict)
        and isinstance(trace.get("can"), list)
        and isinstance(trace.get("time"), list)
        and isinstance(trace.get("hardware"), list),
        "incomplete m1-eval trace",
    )
    # Silence should not pass if the scenario never exercised the adapter.
    require(
        any(
            call.get("source") in ("virtual-can", "virtual-can-rx")
            for call in trace["hardware"]
        ),
        "no virtual CAN calls ran",
    )
    check_clock(trace, ticks, rate, root / case["scenario"], args.details)

    actual = trace["can"]
    for i, (want, got) in enumerate(zip(events, actual), 1):
        for field, value in want.items():
            compare(f"event {i} {field}", value, got[field], args.details)
    compare("event count", len(events), len(actual), args.details)

    for i, (name, expected) in enumerate(channels.items(), 1):
        label = f"channel {name!r}" if args.details else f"channel {i}"
        samples = trace["channels"].get(name)
        if samples is None:
            raise Mismatch(f"{label} missing")
        compare(f"{label} sample count", ticks, len(samples), args.details)
        for tick, (want, got) in enumerate(zip(expected, samples)):
            compare(f"{label} at tick {tick}", want, got, args.details)
    rx = sum(e["direction"] == "rx" for e in events)
    tick_label = "tick" if ticks == 1 else "ticks"
    channel_label = "channel" if len(channels) == 1 else "channels"
    return (
        f"{ticks} {tick_label}, {rx} RX, {len(events) - rx} TX, {len(channels)} {channel_label}"
    )


def main():
    parser = Parser(prog="check-can.py", description=__doc__, allow_abbrev=False)
    parser.add_argument("suite", type=Path, help="TOML file with one or more [[case]] tables")
    parser.add_argument("--eval-bin", default="m1-eval", help="path to m1-eval")
    parser.add_argument(
        "--details",
        action="store_true",
        help="show private evaluator diagnostics and mismatched values locally",
    )
    args = parser.parse_args()
    try:
        with args.suite.open("rb") as stream:
            suite = tomllib.load(stream)
    except (OSError, ValueError, RecursionError) as error:
        print(
            f"Cannot read CAN suite: {error}"
            if args.details
            else "Cannot read CAN suite as TOML"
        )
        return 2
    require(
        suite.keys() == {"case"} and isinstance(suite["case"], list) and suite["case"],
        "expected one or more [[case]] tables",
    )
    status = 0
    for index, case in enumerate(suite["case"], 1):
        try:
            summary = check_case(args, case)
            print(f"- CAN case {index} passed ({summary})")
        except Mismatch as error:
            print(f"- CAN case {index} failed on {error}")
            status = max(status, 1)
        except Invalid as error:
            print(f"- CAN case {index} could not run ({error})")
            status = 2
        except (
            OSError,
            ValueError,
            TypeError,
            KeyError,
            AttributeError,
            OverflowError,
            RuntimeError,
        ) as error:
            reason = str(error) if args.details else "check case paths and m1-eval trace format"
            print(f"- CAN case {index} could not run ({reason})")
            status = 2
    return status


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Invalid as error:
        print(f"Invalid CAN suite ({error})")
        sys.exit(2)
