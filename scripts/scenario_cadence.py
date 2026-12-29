"""Check periodic transmissions on a validated m1-eval time grid."""

from bisect import bisect_left
from fractions import Fraction

from eval_common import Mismatch, can_selector, number, require


def check_cadence(rule, events, times, *, details=False):
    fields = {"bus", "id", "extended", "period_ms", "first_ms", "tolerance_ms"}
    require(isinstance(rule, dict) and rule.keys() <= fields, "unknown cadence field")
    bus, identifier, extended = can_selector(rule)
    fmt = "extended" if extended else "standard"
    period = rule.get("period_ms")
    first = rule.get("first_ms", 0)
    tolerance = rule.get("tolerance_ms", 0)
    require(number(period) and period > 0, "invalid period_ms")
    require(number(first) and first >= 0, "invalid first_ms")
    require(number(tolerance) and tolerance >= 0, "invalid tolerance_ms")
    period, first, tolerance = (Fraction(str(v)) for v in (period, first, tolerance))
    require(2 * tolerance < period, "overlapping cadence windows")

    # Compare against the original phase, so small slips cannot accumulate.
    # Count slots arithmetically, even for sub-tick or tiny input periods.
    last = Fraction(str(times[-1])) * 1000
    expected = (last - first) // period + 1
    require(expected >= 2, "need at least two scheduled transmissions")
    seen = 0
    for event in events:
        if (
            event["direction"] != "tx"
            or event["phase"] != "periodic"
            or event["bus"] != bus
            or event["id"] != identifier
            or event["format"] != fmt
        ):
            continue
        tick = event["base_tick"]
        time = Fraction(str(times[tick])) * 1000
        target = first + seen * period
        if seen >= expected:
            raise Mismatch(f"extra transmission at tick {tick}", tick=tick)
        if abs(time - target) > tolerance:
            reason = f"transmission {seen + 1} off schedule at tick {tick}"
            if details:
                reason += f" (expected {target} ms, got {time} ms)"
            raise Mismatch(reason, tick=tick, expected=float(target), actual=float(time))
        seen += 1
    if seen < expected:
        reason = f"missing transmission {seen + 1}"
        if details:
            reason += f" (expected {first + seen * period} ms)"
        target = first + seen * period
        tick = bisect_left(times, target, key=lambda t: Fraction(str(t)) * 1000)
        raise Mismatch(reason, tick=tick, expected=float(target))
    return seen
