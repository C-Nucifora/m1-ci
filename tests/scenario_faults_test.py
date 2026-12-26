"""Exercise offline fault windows on synthetic m1-eval scenarios."""

import json
import math
import sys
import unittest
from copy import deepcopy
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from eval_common import Invalid
from scenario_faults import apply_faults

CLOCK = {"mode": "whole-project", "duration_s": 0.1, "base_rate_hz": 100}
NAME = "Root.Probe A.Signal"
FORCE = {"kind": "input_force", "channel": NAME, "start_ms": 10, "end_ms": 30, "value": 7}
FREEZE = {"kind": "input_freeze", "channel": NAME, "start_ms": 10, "end_ms": 30}
DROP = {"kind": "can_drop", "bus": 0, "id": 0x241, "start_ms": 10, "end_ms": 30}
DELAY = DROP | {"kind": "can_delay", "delay_ms": 10}
REPLACE = DROP | {"kind": "can_replace", "bytes": [0xFF]}


def channel(**source):
    return CLOCK | {"inputs": [{"channel": NAME, **source}]}


def frame(time, **changes):
    return {"time_s": time, "bus": 0, "id": 0x241, "bytes": [1, 2]} | changes


def can(*frames):
    return CLOCK | {"can": {"rx": list(frames)}}


class InputTests(unittest.TestCase):
    def test_force_recovers_from_constant_and_series(self):
        result = apply_faults(channel(const=2), [FORCE])
        points = [[0, 2], [0.01, 7], [0.03, 2]]
        self.assertEqual(result, channel(series=points))
        source = channel(series=[[0.01, 2], [0.015, 3], [0.04, 4]])
        result = apply_faults(source, [FORCE])
        self.assertEqual(result, channel(series=[[0, 2], [0.01, 7], [0.03, 3], [0.04, 4]]))

    def test_freeze_holds_previous_sample_and_recovers_at_exact_end(self):
        source = channel(series=[[0, 1], [0.009, 2], [0.02, 3], [0.03, 4], [0.04, 5]])
        result = apply_faults(source, [FREEZE])
        expected = [[0, 1], [0.009, 2], [0.01, 1], [0.03, 4], [0.04, 5]]
        self.assertEqual(result, channel(series=expected))

    def test_adjacent_faults_run_in_time_order(self):
        first = FORCE | {"start_ms": 0, "end_ms": 10}
        result = apply_faults(channel(const=1), [FREEZE, first])
        self.assertEqual(result, channel(series=[[0, 7], [0.01, 7], [0.03, 1]]))

    def test_fractional_windows_and_half_tick_duration(self):
        source = channel(const=False) | {"base_rate_hz": 400, "duration_s": 0.00625}
        fault = FORCE | {"start_ms": 5, "end_ms": 6.25, "value": True}
        points = apply_faults(source, [fault])["inputs"][0]["series"]
        self.assertEqual(points, [[0, False], [0.005, True], [0.00625, False]])
        with self.assertRaises(Invalid):
            apply_faults(source, [fault | {"start_ms": math.nextafter(5, 6)}])

    def test_typed_values_survive_the_json_copy(self):
        for value, forced in (
            ({"unsigned": 2**32 - 1}, {"unsigned": 0}),
            ({"fixed_raw": -(2**31)}, {"fixed_raw": 1}),
            ({"integer": 1}, {"integer": 2}),
            ({"floating_point": 0.25}, 0.5),
            ("ready", "stale"),
        ):
            with self.subTest(value=value):
                result = apply_faults(channel(const=value), [FORCE | {"value": forced}])
                points = [[0, value], [0.01, forced], [0.03, value]]
                self.assertEqual(json.loads(json.dumps(result)), channel(series=points))

    def test_no_sample_change_is_an_error(self):
        for source, fault in (
            (channel(const=7), FORCE),
            (channel(const=7.0), FORCE),
            (channel(const=1.0), FORCE | {"value": 1.000000001}),
            (channel(const=1), FREEZE),
            (channel(series=[[0, 1], [0.011, 8], [0.012, 1]]), FREEZE),
            (channel(series=[[0, 1], [0.01, 2]]), FREEZE | {"start_ms": 0}),
            (channel(const=1), FORCE | {"start_ms": 1, "end_ms": 10}),
        ):
            with self.subTest(source=source, fault=fault), self.assertRaises(Invalid):
                apply_faults(source, [fault])

    def test_reject_missing_ambiguous_and_overridden_inputs(self):
        source = channel(const=1)
        for scenario in (
            CLOCK,
            source | {"inputs": source["inputs"] * 2},
            source | {"overrides": [{"channel": NAME, "const": 3}]},
            channel(const=1, series=[[0, 1]]),
            channel(series=[]),
            channel(series=[[0, 1], [0, 2]]),
            channel(series=[[math.nan, 1]]),
            channel(series=[[0.02, 1], [0.01, 2]]),
            channel(series=[[0, 1], [0.02, []]]),
        ):
            with self.subTest(scenario=scenario), self.assertRaises(Invalid):
                apply_faults(scenario, [FORCE])

    def test_invalid_wire_values_and_types(self):
        for value in (
            None,
            False,
            "7",
            [],
            {},
            math.inf,
            1e100,
            2**31,
            {"unknown": 1},
            {"integer": True},
            {"unsigned": -1},
            {"fixed_raw": 2**31},
            {"floating_point": math.nan},
            {"integer": 1, "unsigned": 1},
        ):
            with self.subTest(value=value), self.assertRaises(Invalid):
                apply_faults(channel(const=1), [FORCE | {"value": value}])


class CanTests(unittest.TestCase):
    def test_drop_matches_exact_selector_and_half_open_window(self):
        keep = [
            frame(0.009),
            frame(0.01, extended=True),
            frame(0.02, bus=1),
            frame(0.02, id=0x242),
            frame(0.03),
        ]
        source = can(frame(0.01), *keep, frame(0.02, extended=False))
        self.assertEqual(apply_faults(source, [DROP]), can(*keep))

    def test_replace_can_send_empty_and_short_payloads(self):
        for payload in ([], [255], list(range(8))):
            fault = REPLACE | {"bytes": payload, "extended": True}
            source = can(frame(0.01), frame(0.02, extended=True))
            expected = can(frame(0.01), frame(0.02, extended=True, bytes=payload))
            self.assertEqual(apply_faults(source, [fault]), expected)

    def test_delay_uses_original_windows_and_stable_ties(self):
        source = can(frame(0.1), frame(0.3, bytes=[3]), frame(0.31)) | {"duration_s": 0.5}
        delay = DELAY | {"start_ms": 100, "end_ms": 300, "delay_ms": 200}
        replace = REPLACE | {"start_ms": 300, "end_ms": 310}
        result = apply_faults(source, [replace, delay])
        expected = [frame(0.3), frame(0.3, bytes=[255]), frame(0.31)]
        self.assertEqual(result["can"]["rx"], expected)

    def test_window_just_after_arrival_does_not_capture_frame(self):
        # Converting the next float above 66 ms to seconds rounds back to 0.066.
        start = math.nextafter(66, 67)
        fault = DROP | {"start_ms": start, "end_ms": 70}
        result = apply_faults(can(frame(0.066), frame(0.067)), [fault])
        self.assertEqual(result, can(frame(0.066)))

    def test_reject_no_effect_and_out_of_run_frames(self):
        for time, fault in (
            (0, DROP),
            (0.01, REPLACE | {"bytes": [1, 2]}),
            (0.011, DELAY | {"delay_ms": 1}),
            (0.02, DELAY | {"delay_ms": 71}),
            (0.095, DROP | {"end_ms": 100}),
        ):
            with self.subTest(time=time, fault=fault), self.assertRaises(Invalid):
                apply_faults(can(frame(time)), [fault])
        result = apply_faults(can(frame(0.02)), [DELAY | {"delay_ms": 70}])
        self.assertEqual(result, can(frame(0.09)))

    def test_frame_and_fault_have_same_wire_bounds(self):
        for changes in (
            {"id": -1},
            {"id": True},
            {"id": 2048},
            {"id": 2**29, "extended": True},
            {"extended": 1},
            {"bus": False},
            {"bus": 3},
            {"bytes": [0] * 9},
            {"bytes": [True]},
            {"bytes": [-1]},
            {"bytes": [256]},
            {"bytes": "ff"},
        ):
            with self.subTest(changes=changes):
                with self.assertRaises(Invalid):
                    apply_faults(can(frame(0.01, **changes)), [DROP])
                with self.assertRaises(Invalid):
                    apply_faults(can(frame(0.01)), [REPLACE | changes])


class FaultTests(unittest.TestCase):
    def test_scenarios_and_fault_data_are_independent(self):
        source = channel(const=1) | can(frame(0.01)) | {"io": [{"call": "Probe", "const": 2}]}
        faults = [REPLACE, FORCE]
        before = deepcopy((source, faults))
        for selected in ([], faults):
            result = apply_faults(source, selected)
            self.assertEqual(result["io"], source["io"])
            result["io"].clear()
            result["can"]["rx"][0]["bytes"].append(3)
            result["inputs"].clear()
            self.assertEqual((source, faults), before)

    def test_invalid_fields_clocks_and_conflicts(self):
        source = channel(const=1) | can(frame(0.01))
        for faults in (
            None,
            {},
            [None],
            [{}],
            [FORCE | {"kind": []}],
            [FORCE | {"extra": 1}],
            [FORCE | {"channel": " "}],
            [DROP | {"bytes": []}],
            [DELAY | {"delay_ms": 0}],
            [FORCE | {"start_ms": -1}],
            [FORCE | {"start_ms": 30}],
            [FORCE | {"end_ms": 101}],
            [FORCE, FREEZE],
            [REPLACE, DROP],
        ):
            with self.subTest(faults=faults), self.assertRaises(Invalid):
                apply_faults(source, faults)
        for value in (None, False, "1", -1, 0, math.inf, math.nan, 10**450):
            for key in ("duration_s", "base_rate_hz"):
                with self.subTest(value=value, key=key), self.assertRaises(Invalid):
                    apply_faults(source | {key: value}, [FORCE])

    def test_errors_hide_user_data(self):
        with self.assertRaises(Invalid) as caught:
            apply_faults(channel(const=1), [FORCE | {"channel": "Private.Signal"}])
        self.assertEqual(str(caught.exception), "expected one matching scenario input")


if __name__ == "__main__":
    unittest.main()
