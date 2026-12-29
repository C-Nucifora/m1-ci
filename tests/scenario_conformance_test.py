"""Conformance preflight, private snapshots and per-fixture evidence checks."""

import hashlib
import importlib.util
import io
import json
import subprocess
import sys
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "check-conformance.py"
spec = importlib.util.spec_from_file_location("check_conformance", SCRIPT)
runner = importlib.util.module_from_spec(spec)
spec.loader.exec_module(runner)


def sha(data):
    return hashlib.sha256(data).hexdigest()


class ConformanceTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()
        self.bundle = self.root / "Private Bench"
        self.fixture = self.root / "captures" / "step response.json"
        self.fixture.parent.mkdir()
        self.files = {
            "Revision/Project.m1prj": b"<Project/>\r\n",
            "Revision/Scripts/Fan Update.m1scr": b"// 40\xb0C\r\nOut = 1;\r\n",
            "parameters.m1cfg": b"<Configuration/>",
            "Revision/CAN/Sensor.M1DBC": b"<DBC/>",
        }
        for name, data in self.files.items():
            path = self.bundle / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
        self.dbc = "Revision/CAN/Sensor.M1DBC"
        self.document = {
            "name": "private result",
            "project": {
                "root": "../Private Bench",
                "project": "Revision/Project.m1prj",
                "config": "parameters.m1cfg",
                "files": [
                    {"path": name, "sha256": sha(data)}
                    for name, data in self.files.items()
                    if name != self.dbc
                ],
            },
            "provenance": {"kind": "synthetic"},
            "steps": [{"expected": [{"channel": "Root.Private", "value": 9876}]}],
        }
        self.suite = self.root / "suite.toml"
        self.suite.write_text(
            '[[case]]\nfixture = "captures/step response.json"\n'
            f'[case.dbc]\n"{self.dbc}" = "{sha(self.files[self.dbc])}"\n'
        )
        self.write_fixture()

    def write_fixture(self):
        data = json.dumps(self.document, indent=2).replace("\n", "\r\n").encode()
        self.fixture.write_bytes(data)

    def run_suite(self, *, synthetic=True):
        args = [str(SCRIPT), str(self.suite), "--eval-bin", "private-evaluator"]
        if synthetic:
            args.append("--synthetic")
        out = io.StringIO()
        with patch.object(sys, "argv", args), redirect_stdout(out):
            status = runner.main()
        report = out.getvalue()
        for value in ("private", "9876", "step response", "Sensor", str(self.root)):
            self.assertNotIn(value, report.lower() if value == "private" else report)
        return status, report

    def test_snapshot_preserves_fixture_and_owned_input_bytes(self):
        revision = self.bundle / "Revision"
        (self.fixture.parent / "empty").mkdir()
        self.document["project"]["root"] = "empty/../../Private Bench"
        self.write_fixture()
        (revision / "Notes.txt").write_bytes(b"unused")
        for name in (".git", "Archive", "ci helpers"):
            other = revision / name
            other.mkdir()
            (other / "Fan Update.m1scr").write_bytes(b"unverified")
            (other / "Sensor.m1dbc").write_bytes(b"unverified")
        (revision / "Archive/PROJECT.M1PRJ").write_bytes(b"<Project/>")
        original = self.fixture.read_bytes()
        copies = []

        def evaluate(command, **options):
            self.assertEqual(command[:2], ["private-evaluator", "--conformance"])
            self.assertEqual(len(command), 3)
            self.assertEqual(options["stderr"], subprocess.DEVNULL)
            fixture = command[2]
            copies.append(fixture)
            self.assertNotEqual(fixture, self.fixture)
            self.assertEqual(fixture.read_bytes(), original)
            bundle = fixture.parent / self.document["project"]["root"]
            self.assertEqual(
                {
                    p.relative_to(bundle).as_posix(): p.read_bytes()
                    for p in bundle.rglob("*")
                    if p.is_file()
                },
                self.files,
            )
            return subprocess.CompletedProcess(
                command,
                0,
                b"PASS private result (1 steps, 1 assertions, synthetic)\n"
                b"conformance: 1 fixture(s) passed\n",
            )

        with (
            patch("project_inputs.CHECKOUT", revision / "ci helpers"),
            patch.object(runner.subprocess, "run", side_effect=evaluate),
        ):
            self.assertEqual(self.run_suite()[0], 0)
        self.assertFalse(copies[0].exists())
        self.assertEqual(self.fixture.read_bytes(), original)

    def test_native_dbc_hashes_and_each_requested_model_are_required(self):
        self.document["project"]["files"].append(
            {"path": self.dbc, "sha256": sha(self.files[self.dbc])}
        )
        self.document["simulation"] = {"sensors": [], "buses": []}
        self.write_fixture()
        with (
            patch("scenario_inputs.features", return_value={"simulation.buses"}) as features,
            patch.object(runner.subprocess, "run") as evaluate,
        ):
            self.assertIn("simulation settings", self.run_suite()[1])
            features.return_value.add("simulation.sensors")
            self.assertIn("one place", self.run_suite()[1])
            evaluate.assert_not_called()
            self.suite.write_text('[[case]]\nfixture = "captures/step response.json"\n')
            evaluate.return_value = subprocess.CompletedProcess([], 0, b"private unrelated output")
            self.assertIn("unexpected m1-eval report", self.run_suite()[1])
            evaluate.assert_called_once()

    def test_extra_missing_duplicate_and_modified_sources_never_run(self):
        def rejected():
            with patch.object(runner.subprocess, "run") as evaluate:
                self.assertEqual(self.run_suite()[0], 2)
                evaluate.assert_not_called()

        for name in ("Extra.m1scr", "Extra.m1dbc", "Fan Update.M1SCR"):
            path = self.bundle / "Revision" / name
            path.write_bytes(b"unexpected")
            rejected()
            path.unlink()
        for name, data in self.files.items():
            path = self.bundle / name
            path.write_bytes(data + b"edited")
            rejected()
            path.unlink()
            rejected()
            path.write_bytes(data)
        entries = self.document["project"]["files"]
        for path in (entries[0]["path"], "./Revision/Project.m1prj", "../other.m1scr"):
            entries.append({"path": path, "sha256": "0" * 64})
            self.write_fixture()
            rejected()
            entries.pop()

    def test_linked_sources_and_repeated_files_are_rejected(self):
        source = self.bundle / "Revision/Scripts/Fan Update.m1scr"
        link = self.bundle / "Revision/Other.m1scr"
        with patch.object(runner.subprocess, "run") as evaluate:
            link.symlink_to(source)
            self.assertIn("linked", self.run_suite()[1])
            link.unlink()
            link.hardlink_to(source)
            self.document["project"]["files"].append(
                {"path": "Revision/Other.m1scr", "sha256": sha(source.read_bytes())}
            )
            self.write_fixture()
            self.assertIn("duplicate project input", self.run_suite()[1])
            evaluate.assert_not_called()

    def test_the_capture_gate_checks_every_case_and_redacts_failures(self):
        other = self.fixture.with_name("other.json")
        other.write_bytes(self.fixture.read_bytes())
        first = self.suite.read_text()
        self.suite.write_text(first + first.replace("step response", "other"))
        with patch.object(
            runner.subprocess,
            "run",
            return_value=subprocess.CompletedProcess([], 1, b"private result: 9876"),
        ) as evaluate:
            code, report = self.run_suite(synthetic=False)
            self.assertEqual(code, 1)
            self.assertEqual(report.count("M1 Sim capture required"), 2)
            self.assertEqual(evaluate.call_count, 2)
            for call in evaluate.call_args_list:
                self.assertEqual(call.args[0][-1], "--require-m1-sim-capture")
                self.assertEqual(call.args[0].count("--conformance"), 1)
            self.suite.write_text(first + first)
            self.assertIn("duplicate fixture", self.run_suite(synthetic=False)[1])
