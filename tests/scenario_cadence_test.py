"""Check periodic virtual transmissions on synthetic time grids."""

import math
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from eval_common import Invalid, Mismatch
from scenario_cadence import check_cadence

RULE = {"bus": 0, "id": 0x331, "period_ms": 10}
TIMES = [tick / 1000 for tick in range(31)]


def tx(tick, **changes):
    return {
        "base_tick": tick,
        "direction": "tx",
        "phase": "periodic",
        "bus": 0,
        "id": 0x331,
        "format": "standard",
    } | changes


def frames(*ticks):
    return [tx(tick) for tick in ticks]


class CadenceTests(unittest.TestCase):
    def test_only_the_selected_periodic_transmissions_count(self):
        events = [
            tx(0, phase="startup"),
            tx(0),
            tx(1, direction="rx"),
            tx(2, bus=1),
            tx(3, format="extended"),
            tx(4, id=0x332),
            *frames(10, 20, 30),
        ]
        self.assertEqual(check_cadence(RULE, events, TIMES), 4)
        with self.assertRaisesRegex(Mismatch, "missing transmission 2"):
            check_cadence(RULE | {"extended": True, "first_ms": 3}, events, TIMES)

    def test_extended_id_and_fractional_phase(self):
        rule = RULE | {"extended": True, "id": 2**29 - 1, "period_ms": 7.5, "first_ms": 2.5}
        times = [tick / 400 for tick in range(11)]
        events = [tx(tick, format="extended", id=rule["id"]) for tick in (1, 4, 7, 10)]
        self.assertEqual(check_cadence(rule, events, times), 4)

    def test_tolerance_includes_both_endpoints_without_accumulating_drift(self):
        rule = RULE | {"tolerance_ms": 1}
        self.assertEqual(check_cadence(rule, frames(1, 9, 21, 29), TIMES), 4)
        with self.assertRaisesRegex(Mismatch, "transmission 3 off schedule at tick 22"):
            check_cadence(rule, frames(0, 11, 22, 30), TIMES)

    def test_slot_counts_cover_the_first_and_last_samples(self):
        for ticks in (
            (),
            (0,),
            (10, 20, 30),
            (0, 10, 20),
            (0, 20, 30),
            (0, 0, 20, 30),
            (0, 10, 20, 30, 30),
            (0, 10, 19, 30),
        ):
            with self.subTest(ticks=ticks), self.assertRaises(Mismatch):
                check_cadence(RULE, frames(*ticks), TIMES)
        # No loop or allocation proportional to the requested frame count.
        with self.assertRaisesRegex(Mismatch, "missing transmission 2"):
            check_cadence(RULE | {"period_ms": 1e-300}, frames(0), TIMES)

    def test_invalid_rules_and_insufficient_evidence(self):
        for changes in (
            {"bus": True},
            {"bus": 3},
            {"id": 0x800},
            {"id": -1},
            {"extended": 1},
            {"extended": True, "id": 2**29},
            {"period_ms": 0},
            {"period_ms": math.nan},
            {"period_ms": True},
            {"tolerance_ms": -1},
            {"tolerance_ms": 5},
            {"first_ms": -1},
            {"first_ms": 21},
            {"period_ms": 31},
            {"start": 0},
        ):
            with self.subTest(changes=changes), self.assertRaises(Invalid):
                check_cadence(RULE | changes, frames(0), TIMES)


if __name__ == "__main__":
    unittest.main()
