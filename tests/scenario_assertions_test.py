"""Exercise timed assertions without running firmware."""

import math
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from eval_common import Invalid, Mismatch
from scenario_assertions import check_assertion

AGE = "Root.Probe A.Age"
VALID = "Root.Probe A.Valid"
RULE = {"when": f"{AGE} > 0.5", "expect": f"{VALID} == false"}


def trace(ages, valid, rate=100):
    return {
        "time": [tick / rate for tick in range(len(ages))],
        "channels": {AGE: ages, VALID: valid},
        "external": [],
    }


class TimingTests(unittest.TestCase):
    def test_invariant_checks_every_sample(self):
        data = trace([0, 1, 0], [True, False, True])
        self.assertEqual(check_assertion({"expect": f"{AGE} <= 1"}, data), 3)
        with self.assertRaisesRegex(Mismatch, "invariant failed at tick 1"):
            check_assertion({"expect": f"{VALID} == true"}, data)

    def test_first_tick_and_repeated_rising_edges(self):
        data = trace([1, 1, 0, 1], [False, True, True, False])
        self.assertEqual(check_assertion(RULE, data), 2)
        data["channels"][VALID][-1] = True
        with self.assertRaisesRegex(Mismatch, "trigger at tick 3"):
            check_assertion(RULE, data)

    def test_level_requires_response_at_each_active_tick(self):
        data = trace([0, 1, 1, 0], [True, False, True, True])
        self.assertEqual(check_assertion(RULE | {"trigger": "rising"}, data), 1)
        with self.assertRaisesRegex(Mismatch, "trigger at tick 2"):
            check_assertion(RULE | {"trigger": "level"}, data)
        data["channels"][VALID][2] = False
        self.assertEqual(check_assertion(RULE | {"trigger": "level"}, data), 2)

    def test_no_trigger_fails_both_modes(self):
        for trigger in ("rising", "level"):
            with self.subTest(trigger=trigger), self.assertRaisesRegex(Mismatch, "no trigger"):
                check_assertion(RULE | {"trigger": trigger}, trace([0.5], [False]))

    def test_prior_response_does_not_count(self):
        data = trace([0, 1], [False, True])
        with self.assertRaisesRegex(Mismatch, "trigger at tick 1"):
            check_assertion(RULE | {"within_ms": 10}, data)

    def test_overlapping_windows_can_share_a_response(self):
        data = trace([1, 0, 1, 0], [True, True, False, False])
        self.assertEqual(check_assertion(RULE | {"within_ms": 20, "hold_ms": 10}, data), 2)
        with self.assertRaisesRegex(Mismatch, "trigger at tick 0"):
            check_assertion(RULE | {"within_ms": 19.99}, data)

    def test_inclusive_deadline_and_hold_away_from_time_zero(self):
        # 0.07 - 0.06 rounds above 10 ms. 0.08 - 0.07 rounds below it.
        data = trace([0] * 6 + [1, 1, 1], [True] * 7 + [False, False])
        rule = RULE | {"within_ms": 10, "hold_ms": 10}
        self.assertEqual(check_assertion(rule, data), 1)
        boundaries = ({"within_ms": math.nextafter(10, 0)}, {"hold_ms": math.nextafter(10, 11)})
        for change in boundaries:
            with self.subTest(change=change), self.assertRaisesRegex(Mismatch, "trigger at tick 6"):
                check_assertion(rule | change, data)

    def test_fractional_milliseconds_and_between_sample_limits(self):
        data = trace([1, 0, 0], [True, False, False], rate=400)
        rule = RULE | {"within_ms": 2.5, "hold_ms": 0.1}
        self.assertEqual(check_assertion(rule, data), 1)
        with self.assertRaises(Mismatch):
            check_assertion(rule | {"within_ms": 2.49}, data)
        data["channels"][VALID][-1] = True
        with self.assertRaises(Mismatch):
            check_assertion(rule, data)

    def test_interrupted_hold_can_restart_before_deadline(self):
        data = trace([1, 0, 0, 0], [False, True, False, False])
        self.assertEqual(check_assertion(RULE | {"within_ms": 20, "hold_ms": 10}, data), 1)
        with self.assertRaises(Mismatch):
            check_assertion(RULE | {"within_ms": 10, "hold_ms": 10}, data)

    def test_hold_needs_evidence_through_the_last_required_sample(self):
        data = trace([1], [False])
        self.assertEqual(check_assertion(RULE, data), 1)
        with self.assertRaisesRegex(Mismatch, "trigger at tick 0"):
            check_assertion(RULE | {"hold_ms": 0.001}, data)
        with self.assertRaises(Mismatch):
            check_assertion(RULE | {"hold_ms": 20}, trace([1, 0], [False, False]))


class ComparisonTests(unittest.TestCase):
    def test_exact_paths_and_scalar_literals(self):
        data = trace([2**53 + 1], ["No >= data"])
        for expression in (
            f"{AGE} == 9007199254740993",
            f"{AGE} != 9007199254740992",
            f"{AGE} > -5.0e+2",
            f"{AGE} >= 9007199254740993",
            f"{AGE} < 1e16",
            f"{AGE} <= 9007199254740993",
            f'{VALID} == "No >= data"',
        ):
            with self.subTest(expression=expression):
                self.assertEqual(check_assertion({"expect": expression}, data), 1)
        with self.assertRaisesRegex(Mismatch, "missing expect channel"):
            check_assertion({"expect": "Root.Probe  A.Age > 0"}, data)

    def test_numeric_comparisons_do_not_coerce_booleans_or_strings(self):
        for sample in (False, True, "0", None, math.inf, math.nan, [], {}):
            with self.subTest(sample=sample), self.assertRaisesRegex(Invalid, "at tick 1"):
                check_assertion({"expect": f"{AGE} != 0"}, trace([1, sample], [False, True]))
        with self.assertRaisesRegex(Invalid, "at tick 1"):
            check_assertion(RULE, trace([1, 0], [False, 0]))

    def test_invalid_comparisons(self):
        for expression in (
            None,
            1,
            True,
            "",
            "> 1",
            "Value = 1",
            "Value === 1",
            "Value < 1 < 2",
            "Value > true",
            'Value <= "high"',
            "Value == 'high'",
            "Value == other",
            "Value == 1 + 2",
            "Value == float(1)",
            "Value == null",
            "Value == []",
            "Value == {}",
            "Value == NaN",
            "Value == Infinity",
            "Value == 1e999",
        ):
            for key in ("when", "expect"):
                with self.subTest(key=key, expression=expression), self.assertRaises(Invalid):
                    check_assertion(RULE | {key: expression}, trace([1], [False]))

    def test_invalid_rule_fields(self):
        for rule in (
            None,
            [],
            {},
            {"when": RULE["when"]},
            RULE | {"other": True},
            RULE | {"name": " "},
            RULE | {"name": 1},
            RULE | {"trigger": "falling"},
            {"expect": RULE["expect"], "trigger": "level"},
            {"expect": RULE["expect"], "within_ms": 0},
            {"expect": RULE["expect"], "hold_ms": 1},
        ):
            with self.subTest(rule=rule), self.assertRaises(Invalid):
                check_assertion(rule, trace([1], [False]))
        for key in ("hold_ms", "within_ms"):
            for value in (False, -0.1, "1", None, math.inf, math.nan):
                with self.subTest(key=key, value=value), self.assertRaises(Invalid):
                    check_assertion(RULE | {key: value}, trace([1], [False]))

    def test_incomplete_channels_cannot_pass(self):
        for path in (AGE, VALID):
            for samples in (None, [], [0, 0]):
                data = trace([1], [False])
                if samples is None:
                    del data["channels"][path]
                else:
                    data["channels"][path] = samples
                with self.subTest(path=path, samples=samples), self.assertRaises(Mismatch):
                    check_assertion(RULE, data)
        with self.assertRaises(Invalid):
            check_assertion(RULE, trace([], []))

    def test_only_when_may_use_scenario_inputs(self):
        data = trace([1], [False])
        data["external"] = [AGE]
        self.assertEqual(check_assertion(RULE, data, supplied={AGE}), 1)
        with self.assertRaisesRegex(Invalid, "expect channel is a scenario input"):
            check_assertion(RULE, data, supplied={VALID})
        data["external"].append(VALID)
        for rule in (RULE, {"expect": RULE["expect"]}):
            with self.subTest(rule=rule), self.assertRaisesRegex(Invalid, "externally driven"):
                check_assertion(rule, data)

    def test_channel_provenance_is_required(self):
        data = trace([1], [False])
        del data["external"]
        with self.assertRaisesRegex(Invalid, "channel provenance"):
            check_assertion(RULE, data)
        for external in (None, AGE, [True], ["  "], {}):
            with self.subTest(external=external), self.assertRaisesRegex(Invalid, "provenance"):
                check_assertion(RULE, data | {"external": external})

    def test_default_errors_keep_project_data_private(self):
        named = RULE | {"name": "Probe guard"}
        data = trace([0.875], [True])
        with self.assertRaises(Mismatch) as caught:
            check_assertion(named, data)
        self.assertEqual(str(caught.exception), "no complete response for trigger at tick 0")
        with self.assertRaisesRegex(Mismatch, "Probe A"):
            check_assertion(named, data, details=True)
        with self.assertRaises(Invalid) as caught:
            check_assertion(named | {"expect": f"{VALID} == ProbeLiteral"}, data)
        self.assertEqual(str(caught.exception), "invalid expect literal")


if __name__ == "__main__":
    unittest.main()
