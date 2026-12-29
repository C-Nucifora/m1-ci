"""A recorded result must reflect every requested simulation model."""

import sys
import unittest
from pathlib import Path
from subprocess import CompletedProcess
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from eval_common import Invalid, evaluate
from scenario_inputs import capabilities, check_scenario, features


class ModelTests(unittest.TestCase):
    def setUp(self):
        capabilities.cache_clear()
        features.cache_clear()

    @patch("scenario_inputs.subprocess.run")
    def test_no_replay_when_the_binary_ignores_a_model(self, run):
        run.return_value = CompletedProcess([], 0, b"--scenario --out")
        args = SimpleNamespace(eval_bin="legacy")
        model = {"simulation": {"buses": [{"bus": 0, "bitrate_bps": 500000}]}}
        with self.assertRaisesRegex(Invalid, "cannot verify"):
            evaluate(args, {"project": Path("Project.m1prj")}, model)
        self.assertEqual([call.args[0] for call in run.call_args_list], [["legacy", "--help"]])

    @patch("scenario_inputs.subprocess.run")
    def test_every_requested_model_must_be_advertised(self, run):
        run.side_effect = [
            CompletedProcess([], 0, b"--capabilities"),
            CompletedProcess([], 0, b'{"version":1,"features":["simulation.buses"]}'),
        ]
        check_scenario("candidate", {"simulation": {"buses": []}})
        with self.assertRaisesRegex(Invalid, "cannot verify"):
            check_scenario("candidate", {"simulation": {"buses": [], "sensors": []}})
        self.assertEqual(run.call_count, 2)

    def test_unknown_fields_and_malformed_settings_fail_closed(self):
        for scenario in ({"simulaton": {}}, {"simulation": None}, {"simulation": {}}):
            with self.subTest(scenario=scenario), self.assertRaises(Invalid):
                check_scenario("unused", scenario)
