"""Reject scenario models that the selected evaluator would silently ignore."""

import subprocess
from functools import cache

from eval_common import read_json, require


@cache
def capabilities(binary):
    result = subprocess.run(
        [binary, "--help"],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        check=False,
    )
    require(result.returncode == 0, "could not identify tool capabilities")
    return set(result.stdout.split())


@cache
def features(binary):
    if b"--capabilities" not in capabilities(binary):
        return set()
    result = subprocess.run(
        [binary, "--capabilities"], stdin=subprocess.DEVNULL, capture_output=True, check=False
    )
    require(result.returncode == 0, "could not query evaluator features")
    report = read_json(result.stdout)
    require(
        isinstance(report, dict)
        and type(report.get("version")) is int
        and report["version"] == 1
        and isinstance(report.get("features"), list)
        and all(isinstance(key, str) for key in report["features"]),
        "unknown evaluator feature list",
    )
    return set(report["features"])


def check_scenario(binary, scenario):
    require(
        scenario.keys()
        <= {
            "mode",
            "target",
            "duration_s",
            "base_rate_hz",
            "initial_state",
            "inputs",
            "overrides",
            "io",
            "serial",
            "can",
            "allow_default_inputs",
            "simulation",
        },
        "unknown scenario field",
    )
    check_simulation(binary, scenario)


def check_simulation(binary, scenario):
    if "simulation" in scenario:
        settings = scenario["simulation"]
        require(
            isinstance(settings, dict)
            and settings
            and all(f"simulation.{key}" in features(binary) for key in settings),
            "the selected evaluator cannot verify these simulation settings",
        )
