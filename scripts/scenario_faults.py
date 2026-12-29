"""Apply timed faults to a private copy of an m1-eval scenario."""

import itertools
import math
import struct
import sys
from bisect import bisect_left, bisect_right
from copy import deepcopy
from fractions import Fraction
from operator import itemgetter

from eval_common import Invalid, can_selector, number, require, tick_count

_FIELDS = {
    "can_drop": {"bus", "id"},
    "can_delay": {"bus", "id", "delay_ms"},
    "can_replace": {"bus", "id", "bytes"},
    "input_force": {"channel", "value"},
    "input_freeze": {"channel"},
}
_TIME = itemgetter(0)


def _finite(value):
    return number(value) and abs(value) <= sys.float_info.max


def _seconds(ms, offset=0):
    # Add decimal delays before converting to evaluator seconds (0.1 + 0.2).
    # Rounding an instant back onto the preceding tick would expose it early.
    require(_finite(ms) and ms >= 0, "invalid fault time")
    exact = Fraction(str(offset)) + Fraction(str(ms)) / 1000
    require(exact <= sys.float_info.max, "invalid fault time")
    seconds = float(exact)
    return math.nextafter(seconds, math.inf) if Fraction(str(seconds)) < exact else seconds


def _payload(data):
    require(
        isinstance(data, list)
        and len(data) <= 8
        and all(type(byte) is int and 0 <= byte <= 255 for byte in data),
        "invalid classic CAN bytes",
    )


def _scalar(value):
    """Validate m1-eval wire values and compare them at their M1 precision."""
    if isinstance(value, (bool, str)):
        return type(value), value
    if isinstance(value, dict):
        require(len(value) == 1, "invalid typed input value")
        kind, value = next(iter(value.items()))
    else:
        kind = "integer" if type(value) is int else "floating_point"
    if kind == "floating_point":
        require(_finite(value), "invalid floating point input")
        try:
            return "number", struct.unpack("!f", struct.pack("!f", float(value)))[0]
        except OverflowError:
            raise Invalid("input outside binary32 range") from None
    require(kind in ("integer", "unsigned", "fixed_raw"), "invalid input value type")
    minimum = 0 if kind == "unsigned" else -(2**31)
    require(type(value) is int and minimum <= value < minimum + 2**32, "invalid integer input")
    return "number", Fraction(value, 10_000_000) if kind == "fixed_raw" else value


def _windows(faults, duration):
    channels, frames = {}, {}
    for index, fault in enumerate(faults, 1):
        require(isinstance(fault, dict), "expected a fault table")
        kind = fault.get("kind")
        require(isinstance(kind, str) and kind in _FIELDS, "invalid fault kind")
        fields = _FIELDS[kind] | {"kind", "start_ms", "end_ms"}
        optional = {"extended"} if "bus" in fields else set()
        require(fields <= fault.keys() <= fields | optional, "invalid fault fields")
        start = _seconds(fault["start_ms"])
        end = _seconds(fault["end_ms"])
        require(0 <= start < end <= duration, "invalid fault window")
        if "bus" in fields:
            windows = frames.setdefault(can_selector(fault), [])
            if kind == "can_delay":
                require(_seconds(fault["delay_ms"]) > 0, "expected a positive CAN delay")
            elif kind == "can_replace":
                _payload(fault["bytes"])
        else:
            channel = fault["channel"]
            require(isinstance(channel, str) and channel.strip(), "invalid fault channel")
            windows = channels.setdefault(channel, [])
            if kind == "input_force":
                _scalar(fault["value"])
        windows.append((start, end, index, fault))
    for targets in (channels, frames):
        for windows in targets.values():
            windows.sort(key=_TIME)
            for left, right in itertools.pairwise(windows):
                require(left[1] <= right[0], "overlapping faults on one target")
    return channels, frames


def _change_can(scenario, frames, tick, count):
    can = scenario.get("can")
    require(isinstance(can, dict) and isinstance(can.get("rx"), list), "missing CAN input")
    changed = set()
    output = []
    for frame in can["rx"]:
        require(
            isinstance(frame, dict)
            and frame.keys() <= {"time_s", "bus", "id", "extended", "bytes"},
            "invalid CAN input fields",
        )
        time = frame.get("time_s")
        require(_finite(time) and time >= 0, "invalid CAN input time")
        _payload(frame.get("bytes"))
        windows = frames.get(can_selector(frame), [])
        # Match the original arrival once. A delay can cross another window.
        position = bisect_right(windows, time, key=_TIME) - 1
        if position >= 0 and time < windows[position][1]:
            _, _, index, fault = windows[position]
            arrival = tick(time)
            require(arrival < count, "CAN fault targets an arrival after the last tick")
            if fault["kind"] == "can_drop":
                changed.add(index)
                continue
            if fault["kind"] == "can_replace":
                if frame["bytes"] != fault["bytes"]:
                    changed.add(index)
                    frame = frame | {"bytes": fault["bytes"].copy()}
            else:
                shifted = _seconds(fault["delay_ms"], time)
                later = tick(shifted)
                require(later < count, "CAN delay exceeds the last tick")
                if later > arrival:
                    changed.add(index)
                frame = frame | {"time_s": shifted}
        output.append(frame)
    for windows in frames.values():
        for _, _, index, _ in windows:
            require(index in changed, f"fault {index} changes no CAN input")
    # m1-eval sorts by arrival time and breaks ties by declaration order.
    can["rx"] = output


def _sample(points, time):
    # m1-eval holds the first value even before the first keyframe.
    return points[max(0, bisect_right(points, time, key=_TIME) - 1)][1]


def _change_input(source, windows, tick, rate):
    require(source.keys() in ({"channel", "const"}, {"channel", "series"}), "invalid input fields")
    points = source.get("series", [[0.0, source.get("const")]])
    require(isinstance(points, list) and points, "invalid input series")
    previous = -float("inf")
    for point in points:
        require(
            isinstance(point, list)
            and len(point) == 2
            and _finite(point[0])
            and float(point[0]) > previous,
            "invalid input keyframe",
        )
        previous = float(point[0])
        _scalar(point[1])

    for start, end, index, fault in windows:
        first, stop = tick(start), tick(end)
        require(first < stop, f"fault {index} covers no input tick")
        if fault["kind"] == "input_freeze":
            require(first > 0, "input freeze needs a previous tick")
            value = _sample(points, (first - 1) / rate)
        else:
            value = deepcopy(fault["value"])

        left = bisect_left(points, start, key=_TIME)
        right = bisect_right(points, end, key=_TIME)
        # Only a keyframe can change the held sample. Check those ticks without
        # expanding a sparse series into one value per base tick.
        kind, held = _scalar(value)
        changed = False
        for i in [first, *(tick(t) for t, _ in points[left:right])]:
            if i < stop:
                original_kind, sample = _scalar(_sample(points, i / rate))
                require(kind == original_kind, "incompatible fault value type")
                changed |= sample != held
        require(changed, f"fault {index} changes no input samples")
        before = points[:left]
        if not before and start > 0:
            before.append([0.0, points[0][1]])
        points = before + [[start, value], [end, _sample(points, end)]] + points[right:]
    source.pop("const", None)
    source["series"] = points


def apply_faults(scenario, faults):
    """Return independent scenario data. Never edit the case or its source."""
    require(isinstance(scenario, dict) and isinstance(faults, list), "invalid scenario or faults")
    result = deepcopy(scenario)
    if not faults:
        return result
    duration, rate = result.get("duration_s"), result.get("base_rate_hz")
    count = tick_count(duration, rate)

    def tick(time):
        # Match the evaluator's i / rate comparison, including off-grid times.
        low, high = 0, count
        while low < high:
            mid = (low + high) // 2
            if mid / rate < time:
                low = mid + 1
            else:
                high = mid
        return low

    channels, frames = _windows(faults, duration)
    if frames:
        _change_can(result, frames, tick, count)
    if channels:
        inputs, overrides = result.get("inputs"), result.get("overrides", [])
        for entries in (inputs, overrides):
            require(
                isinstance(entries, list) and all(isinstance(entry, dict) for entry in entries),
                "invalid scenario inputs or overrides",
            )
        for name, windows in channels.items():
            matches = [entry for entry in inputs if entry.get("channel") == name]
            require(len(matches) == 1, "expected one matching scenario input")
            require(
                all(entry.get("channel") != name for entry in overrides),
                "fault target has a scenario override",
            )
            _change_input(matches[0], windows, tick, rate)
    return result
