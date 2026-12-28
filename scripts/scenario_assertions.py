"""Check sampled channel invariants and timed responses on an m1-eval trace."""

import json
import operator
import re
from bisect import bisect_left, bisect_right
from fractions import Fraction

from eval_common import Invalid, Mismatch, number, require

COMPARISONS = {
    "==": operator.eq,
    "!=": operator.ne,
    "<": operator.lt,
    "<=": operator.le,
    ">": operator.gt,
    ">=": operator.ge,
}


def comparison(expression, field):
    require(isinstance(expression, str), f"expected a {field} comparison")
    parts = re.split(r"(==|!=|<=|>=|<|>)", expression, maxsplit=1)
    require(len(parts) == 3, f"invalid {field} comparison")
    path, op, literal = parts
    path = path.strip()
    require(path and not re.search(r'[!=<>"\r\n]', path), f"invalid {field} channel")
    try:
        value = json.loads(literal)
    except (ValueError, RecursionError):
        raise Invalid(f"invalid {field} literal") from None
    require(
        number(value) or isinstance(value, (bool, str)),
        f"expected a finite number, boolean or string in {field}",
    )
    require(op in ("==", "!=") or number(value), f"ordering in {field} requires a number")
    return path, COMPARISONS[op], value


def matches(test, channels, count, field, details):
    path, compare, expected = test
    label = f"{field} channel {path!r}" if details else f"{field} channel"
    if path not in channels:
        raise Mismatch(f"missing {label}", channel=path)
    samples = channels[path]
    require(isinstance(samples, list), f"invalid {label}")
    if len(samples) != count:
        raise Mismatch(f"wrong sample count for {label}")

    # Check even samples outside a response window. A mistyped channel must
    # never satisfy != just because Python considers the types unequal.
    numeric = number(expected)
    states = bytearray()
    for tick, sample in enumerate(samples):
        valid = number(sample) if numeric else type(sample) is type(expected)
        if not valid:
            reason = f"invalid value or type for {label} at tick {tick}"
            if details:
                reason += f" (comparing {sample!r} with {expected!r})"
            raise Invalid(reason)
        states.append(compare(sample, expected))
    return states


def response_starts(states, hold):
    """Yield all start ticks with at least hold further consecutive true ticks."""
    run = 0
    for tick, ready in enumerate(states):
        run = run + 1 if ready else 0
        if run > hold:
            yield tick - hold


def milliseconds(seconds):
    return Fraction(str(seconds)) * 1000


def check_assertion(rule, trace, *, details=False, supplied=()) -> int:
    """Check one [[case.assertion]] on a validated clock and return its trigger count."""
    fields = {"name", "expect", "when", "trigger", "within_ms", "hold_ms"}
    require(isinstance(rule, dict) and rule.keys() <= fields, "unknown assertion field")
    if "name" in rule:
        require(isinstance(rule["name"], str) and rule["name"].strip(), "invalid assertion name")
    expect = comparison(rule.get("expect"), "expect")
    if "when" not in rule:
        require(rule.keys() <= {"name", "expect"}, "trigger and timing fields need when")
    else:
        when = comparison(rule["when"], "when")
        trigger = rule.get("trigger", "rising")
        require(trigger in ("rising", "level"), "expected a rising or level trigger")
        for field in ("within_ms", "hold_ms"):
            value = rule.get(field, 0)
            require(number(value) and value >= 0, f"invalid {field}")

    times = trace["time"]
    channels = trace.get("channels")
    require(isinstance(channels, dict), "invalid channels")
    external = trace.get("external")
    require(
        isinstance(external, list) and all(isinstance(p, str) and p.strip() for p in external),
        "invalid channel provenance",
    )
    # A script that writes a supplied value back to the same channel can
    # remove it from external. Check the input paths independently.
    path = expect[0]
    label = f"expect channel {path!r}" if details else "expect channel"
    require(path not in supplied, f"{label} is a scenario input")
    require(path not in external, f"{label} is externally driven")
    count = len(times)
    require(count > 0, "empty time grid")
    ready = matches(expect, channels, count, "expect", details)
    if "when" not in rule:
        if 0 in ready:
            tick = ready.index(0)
            reason = f"invariant failed at tick {tick}"
            if details:
                reason += f" (expected {rule['expect']!r}, got {channels[path][tick]!r})"
            raise Mismatch(
                reason,
                tick=tick,
                channel=path,
                expected=rule["expect"],
                actual=channels[path][tick],
            )
        return count

    active = matches(when, channels, count, "when", details)
    # On the validated uniform grid, time[k] is the elapsed time for k ticks.
    # Subtracting two rounded timestamps could miss an exact deadline.
    within = bisect_right(times, Fraction(str(rule.get("within_ms", 0))), key=milliseconds) - 1
    hold = bisect_left(times, Fraction(str(rule.get("hold_ms", 0))), key=milliseconds)
    starts = response_starts(ready, hold)
    response = -1
    triggers = 0
    for tick, on in enumerate(active):
        if not on or (trigger == "rising" and tick and active[tick - 1]):
            continue
        triggers += 1
        # Overlapping windows can share a response. Both cursors move forward.
        while response < tick:
            response = next(starts, count)
        if response == count or response > tick + within:
            reason = f"no complete response for trigger at tick {tick}"
            if details:
                reason += (
                    f" (when {rule['when']!r}, expect {rule['expect']!r} within "
                    f"{rule.get('within_ms', 0)} ms for {rule.get('hold_ms', 0)} ms)"
                )
            raise Mismatch(
                reason,
                tick=tick,
                channel=path,
                expected=rule["expect"],
                actual=channels[path][tick],
            )
    if not triggers:
        reason = "no trigger"
        if details:
            reason += f" for {rule['when']!r}"
        raise Mismatch(reason, tick=count - 1, channel=when[0], expected=rule["when"])
    return triggers
