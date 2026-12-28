"""Exercise scenario bindings on both sides of the evaluator feature boundary."""

import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from eval_common import Invalid
from scenario_inputs import (
    check_bindings,
    evaluator_options,
    legacy_targets,
    scenario_bindings,
)


class InputTests(unittest.TestCase):
    def test_legacy_targets_support_both_descriptor_layouts(self):
        channel = '<Component Classname="BuiltIn.Channel" Name="Root.Motor.Speed"/>'
        nested = f"<ComponentStream><List>{channel}</List></ComponentStream>"
        with TemporaryDirectory() as folder:
            descriptor = Path(folder) / "Project.m1prj"
            targets = [("input", "Root.Motor.Speed")]
            for xml in (
                f"<Project>{channel}</Project>",
                f"<Session><Project>{nested}</Project></Session>",
            ):
                descriptor.write_text(xml)
                legacy_targets(descriptor, targets, False)
                with self.assertRaises(Invalid):
                    legacy_targets(descriptor, [("input", "Speed")], False)
            for xml in (channel + channel, channel + nested):
                descriptor.write_text(f"<Project>{xml}</Project>")
                with self.assertRaises(Invalid):
                    legacy_targets(descriptor, targets, False)

    def test_shared_command_still_requires_each_feedback_binding(self):
        scenario = {
            "simulation": {
                "sensors": [{"channel": "Left"}],
                "actuators": [
                    {"command": "Demand", "feedback": "Left"},
                    {"command": "Demand", "feedback": "Right"},
                ],
            }
        }
        args = SimpleNamespace(eval_bin="eval", details=False)
        with (
            patch("scenario_inputs.features", return_value=set()),
            self.assertRaisesRegex(Invalid, "simulation settings"),
        ):
            evaluator_options(args, None, scenario)
        with (
            patch(
                "scenario_inputs.features",
                return_value={"simulation.actuators", "simulation.sensors"},
            ),
            patch(
                "scenario_inputs.capabilities",
                return_value={b"--strict-inputs", b"--trace-format", b"aligned"},
            ),
        ):
            options, bindings = evaluator_options(args, None, scenario)
        self.assertCountEqual(
            bindings,
            [
                ("actuator_feedback", "Left"),
                ("actuator_feedback", "Right"),
                ("actuator_command", "Demand"),
                ("actuator_command", "Demand"),
                ("sensor", "Left"),
            ],
        )
        resolved = [{"name": name, "kind": kind, "path": "Root." + name} for kind, name in bindings]
        trace = {
            "trace_version": 2,
            "time": [],
            "channel_sources": {},
            "channels": {},
            "input_diagnostics": {"unknown": [], "bindings": resolved},
        }
        check_bindings(trace, options, bindings)
        resolved.pop()
        with self.assertRaisesRegex(Invalid, "differ"):
            check_bindings(trace, options, bindings)

    def test_reject_malformed_simulation_and_duplicate_destinations(self):
        actuator = {"command": "Demand", "feedback": "Left"}
        sensor = {"channel": "Left"}
        for bad in (None, [], {"actuators": [actuator, actuator]}, {"sensors": [sensor, sensor]}):
            with self.subTest(settings=bad), self.assertRaises(Invalid):
                list(scenario_bindings({"simulation": bad}))
