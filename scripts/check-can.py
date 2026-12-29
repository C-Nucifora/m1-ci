#!/usr/bin/env python3
"""Compare a suite of virtual CAN expectations with m1-eval JSON traces."""

import sys
from pathlib import Path

# Isolated Python (-I) omits the script directory. Import only bundled helpers.
sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
from eval_common import (
    Invalid,
    Mismatch,
    Parser,
    can_events,
    clock,
    compare_events,
    evaluate,
    input_paths,
    load_scenario,
    load_suite,
    number,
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


def compare(label, expected, actual, details, **context):
    # Python considers True equal to 1. Keep booleans distinct from numbers.
    if expected != actual or isinstance(expected, bool) != isinstance(actual, bool):
        if details:
            label += f" (expected {expected!r}, got {actual!r})"
        raise Mismatch(label, expected=expected, actual=actual, **context)


def expected_event(event):
    required = {"direction", "tick", "bus", "id", "bytes"}
    require(
        isinstance(event, dict) and required <= event.keys() <= required | {"format", "phase"},
        "check event keys",
    )
    return {
        "direction": event["direction"],
        "phase": event.get("phase", "periodic"),
        "base_tick": event["tick"],
        "bus": event["bus"],
        "format": event.get("format", "standard"),
        "id": event["id"],
        "bytes": event["bytes"],
    }


def check_case(args, root, case, case_index):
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
            events.append(expected_event(event))
        except Invalid as error:
            raise Invalid(f"event {index}: {error}") from error
    can_events(events, range(ticks), reference=True)
    channels = case.get("channels", {})
    require(isinstance(channels, dict), "invalid channels table")
    for samples in channels.values():
        require(
            isinstance(samples, list)
            and len(samples) == ticks
            and all(number(v) or isinstance(v, bool) for v in samples),
            "each channel needs one numeric or boolean sample per tick",
        )

    paths = input_paths(root, case)
    _, scenario = load_scenario(paths["scenario"])
    start_case(args, "can", case_index, case, paths)
    trace = evaluate(args, paths, scenario)
    period = clock(trace, scenario)
    compare("tick count", ticks, len(trace["time"]), args.details)
    compare("base period", 1 / rate, period, args.details)
    actual = virtual_can(trace)
    compare_events(events, actual, args.details)

    for i, (name, expected) in enumerate(channels.items(), 1):
        label = f"channel {name!r}" if args.details else f"channel {i}"
        samples = trace["channels"].get(name)
        if samples is None:
            raise Mismatch(f"{label} missing", channel=name)
        compare(f"{label} sample count", ticks, len(samples), args.details)
        for tick, (want, got) in enumerate(zip(expected, samples)):
            compare(f"{label} at tick {tick}", want, got, args.details, tick=tick, channel=name)
    rx = sum(e["direction"] == "rx" for e in events)
    tick_label = "tick" if ticks == 1 else "ticks"
    channel_label = "channel" if len(channels) == 1 else "channels"
    return f"{ticks} {tick_label}, {rx} RX, {len(events) - rx} TX, {len(channels)} {channel_label}"


def main():
    parser = Parser(prog="check-can.py", description=__doc__, allow_abbrev=False)
    parser.add_argument("suite", type=Path, help="TOML file with one or more [[case]] tables")
    parser.add_argument("--eval-bin", default="m1-eval", help="path to m1-eval")
    parser.add_argument(
        "--details",
        action="store_true",
        help="show private evaluator diagnostics and mismatched values locally",
    )
    add_replay_options(parser)
    args = parser.parse_args()
    try:
        prepare_replay(args)
        root, cases = load_suite(args.suite)
    except (OSError, ValueError, RuntimeError, Invalid) as error:
        print(f"Invalid CAN suite ({error})" if args.details else "Invalid CAN suite")
        return 2
    status = 0
    for index, case in enumerate(cases, 1):
        try:
            summary = check_case(args, root, case, index)
            print(f"- CAN case {index} passed ({summary})")
        except Mismatch as error:
            remember_failure(args, error)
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
    return finish_replay(args, status)


if __name__ == "__main__":
    sys.exit(main())
