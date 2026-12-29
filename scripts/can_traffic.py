"""Measure simulated wire requests separately from the nominal CAN schedule."""

import math
from collections import Counter, defaultdict, deque
from fractions import Fraction
from itertools import pairwise

from can_schedule import positive, stream, wire_bits
from eval_common import Invalid, Mismatch, can_selector, number, require, virtual_can
from scenario_cadence import check_cadence


def wire_requests(scenario, trace):
    # An RX frame may be read through multiple handles, overwritten before
    # any read, or consumed later. Count the arrival, never the number of reads.
    traffic = defaultdict(list)
    events = virtual_can(trace)
    for frame in scenario.get("can", {}).get("rx", []):
        bus, identifier, extended = can_selector(frame)
        fmt = "extended" if extended else "standard"
        time = frame["time_s"]
        require(number(time) and 0 <= time < scenario["duration_s"], "invalid RX arrival time")
        traffic[(bus, fmt, identifier)].append((time, len(frame["bytes"]), "rx"))
    for frame in events:
        if frame["direction"] == "tx":
            key = frame["bus"], frame["format"], frame["id"]
            traffic[key].append((trace["time"][frame["base_tick"]], len(frame["bytes"]), "tx"))
    return events, traffic


def peak(requests, window, bitrate):
    """Maximum conservative bits in any half-open window, including bursts."""
    pending = deque()
    total = highest = 0
    for timestamp, bits in sorted(requests):
        instant = Fraction(str(timestamp)) * 1000
        while pending and pending[0][0] <= instant - window:
            total -= pending.popleft()[1]
        pending.append((instant, bits))
        total += bits
        highest = max(highest, total)
    return float(highest * 100_000 / (window * bitrate))


def hardware(bus, row, trace, policy):
    buffers = [item for item in trace.get("can_buffers", []) if item["bus"] == bus]
    if buffers:
        for item in buffers:
            require(
                all(
                    type(item[field]) is int and item[field] >= 0
                    for field in (
                        "capacity",
                        "peak_depth",
                        "depth",
                        "received",
                        "dropped",
                        "consumed",
                    )
                )
                and 0 < item["capacity"]
                and item["depth"] <= item["peak_depth"] <= item["capacity"]
                and item["dropped"] + item["consumed"] + item["depth"] == item["received"],
                "invalid CAN buffer counters",
            )
        overflows = [item.get("first_overflow_s") for item in buffers if item["dropped"]]
        if overflows:
            require(all(number(t) and t >= 0 for t in overflows), "invalid CAN overflow time")
            row["first_overflow_s"] = min(overflows)
        row["buffer_depth"] = max(item["peak_depth"] for item in buffers)
        row["buffer_drops"] = sum(item["dropped"] for item in buffers)
    elif policy.keys() & {"max_buffer_depth", "max_buffer_drops"}:
        raise Invalid("buffer budget needs traced buffered receivers")
    wire = [item for item in trace.get("can_wire", []) if item["bus"] == bus]
    if wire:
        require(
            all(
                number(frame["queued_s"])
                and frame["queued_s"] >= 0
                and type(frame["completed"]) is bool
                for frame in wire
            ),
            "invalid wire timing",
        )
        row["queue_ms"] = max(frame["queued_s"] for frame in wire) * 1000
        row["outstanding"] = sum(not frame["completed"] for frame in wire)
    elif policy.keys() & {"max_queue_ms", "max_outstanding"}:
        raise Invalid("queue budget needs traced bus contention")


def check_wire(scenario, trace, traffic, buses):
    # Account for requests still in flight. Distinct frames with identical
    # identifiers, times and lengths still require separate trace entries.
    configured = {}
    for entry in scenario.get("simulation", {}).get("buses", []):
        bus = entry["bus"]
        require(
            type(bus) is int
            and bus in buses
            and bus not in configured
            and type(entry["bitrate_bps"]) is int
            and entry["bitrate_bps"] == buses[bus]["bitrate_bps"],
            "simulation and schedule bus bitrates must agree",
        )
        configured[bus] = entry["bitrate_bps"]
    expected = Counter(
        (bus, fmt, identifier, time, size, direction)
        for (bus, fmt, identifier), arrivals in traffic.items()
        if bus in configured
        for time, size, direction in arrivals
    )
    actual = Counter()
    for frame in trace.get("can_wire", []):
        bus, fmt, identifier = stream(frame["bus"], frame["format"], frame["id"])
        size = len(frame["bytes"])
        start, end, arrival = frame["start_s"], frame["end_s"], frame["requested_s"]
        require(
            bus in configured
            and all(number(v) for v in (start, end, arrival, frame["queued_s"]))
            and 0 <= arrival <= start < end
            and frame["bits"] == wire_bits(fmt, size)
            and math.isclose(start - arrival, frame["queued_s"], abs_tol=1e-12)
            and math.isclose(end - start, frame["bits"] / configured[bus], abs_tol=1e-12)
            and frame["completed"] is (end <= scenario["duration_s"]),
            "inconsistent simulated CAN wire timing",
        )
        actual[bus, fmt, identifier, arrival, size, frame["direction"]] += 1
    require(actual == expected, "simulated CAN requests differ from wire trace")


def measure(buses, streams, policies, scenario, trace, tx_rules):
    events, traffic = wire_requests(scenario, trace)
    check_wire(scenario, trace, traffic, buses)
    requests = defaultdict(list)
    failures = []
    for key, arrivals in traffic.items():
        bus, fmt, _ = key
        require(key in streams, "observed CAN traffic outside the schedule")
        message = streams[key]
        message["observed_frames"] = len(arrivals)
        for instant, length, _direction in arrivals:
            requests[bus].append((instant, wire_bits(fmt, length)))
            if length != message["dlc"]:
                failures.append({"bus": bus, "rule": "payload length", "stream": message["name"]})
        if len({item[2] for item in arrivals}) > 1:
            failures.append(
                {"bus": bus, "rule": "multiple transmitters", "stream": message["name"]}
            )
    for bus, row in buses.items():
        policy = policies[bus]
        offered = requests[bus]
        row["frames"] = len(offered)
        row["observed_percent"] = (
            sum(bits for _, bits in offered) * 100 / (scenario["duration_s"] * row["bitrate_bps"])
        )
        if "window_ms" in policy:
            window = Fraction(str(policy["window_ms"]))
            require(
                window <= Fraction(str(scenario["duration_s"])) * 1000,
                "burst window exceeds scenario duration",
            )
            row["peak_percent"] = peak(offered, window, row["bitrate_bps"])
        hardware(bus, row, trace, policy)

    checked = set()
    for rule in tx_rules:
        require(
            isinstance(rule, dict)
            and rule.keys() <= {"bus", "id", "extended", "first_ms", "tolerance_ms"},
            "invalid transmission expectation",
        )
        bus, identifier, extended = can_selector(rule)
        key = stream(bus, "extended" if extended else "standard", identifier)
        require(key in streams and key not in checked, "unknown or duplicate expected transmission")
        checked.add(key)
        message = streams[key]
        period = 1000 / message["rate_hz"]
        require(positive(period), "invalid transmission period")
        times = [
            trace["time"][e["base_tick"]]
            for e in events
            if (e["bus"], e["format"], e["id"]) == key
            and e["direction"] == "tx"
            and e["phase"] == "periodic"
        ]
        message["transmissions"] = len(times)
        if len(times) >= 2:
            message["max_jitter_ms"] = float(
                max(
                    abs((Fraction(str(b)) - Fraction(str(a))) * 1000 - Fraction(str(period)))
                    for a, b in pairwise(times)
                )
            )
        try:
            check_cadence({**rule, "period_ms": period}, events, trace["time"])
        except Mismatch as error:
            failures.append(
                {
                    "bus": bus,
                    "rule": "transmission cadence",
                    "stream": message["name"],
                    "tick": error.context["tick"],
                    "reason": str(error),
                }
            )
    return failures
