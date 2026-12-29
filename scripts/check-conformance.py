#!/usr/bin/env python3
"""Replay each fixture against its own M1 Sim capture with m1-eval."""

import hashlib
import os
import subprocess
import sys
from pathlib import Path

# Isolated Python (-I) omits the script directory. Import only bundled helpers.
sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
from eval_common import Invalid, Parser, load_scenario, load_suite, require
from scenario_inputs import check_simulation


def relative_path(name):
    require(
        isinstance(name, str)
        and name.strip()
        and not name.startswith("/")
        and "\\" not in name
        and ":" not in name,
        "expected a relative local path",
    )
    return Path(name)


def local_path(root, base, name):
    """Keep suite inputs under root, including a fixture's project.root."""
    path = base
    for part in relative_path(name).parts:
        if part == "..":
            require(path != root and path.is_dir(), "invalid parent path")
            path = path.parent
        else:
            path /= part
            require(not path.is_symlink(), "linked paths are not allowed")
    path = path.resolve(strict=True)
    require(path.is_relative_to(root), "path leaves the suite directory")
    return path


def databases(directory):
    with os.scandir(directory) as entries:
        for entry in entries:
            require(not entry.is_symlink(), "linked project files are not allowed")
            if entry.is_dir():
                yield from databases(entry.path)
            elif Path(entry.name).suffix.lower() == ".m1dbc":
                require(entry.is_file(), "expected a regular DBC file")
                yield Path(entry.path)


def check_sources(bundle, directory, project, case):
    # The pinned evaluator loads DBCs but rejects them in project.files. Newer
    # evaluators can carry these same hashes directly in the fixture manifest.
    native = {}
    for entry in project["files"]:
        name = entry["path"]
        path = relative_path(name)
        require(".." not in path.parts, "invalid manifest path")
        if path.suffix.lower() == ".m1dbc":
            require(name not in native, "duplicate DBC in manifest")
            native[name] = entry["sha256"]
    require(not native or "dbc" not in case, "declare DBCs in one place only")
    expected = case.get("dbc", native)
    files = {path.relative_to(bundle).as_posix(): path for path in databases(directory)}
    require(
        isinstance(expected, dict) and expected.keys() == files.keys(),
        "declare exactly one hash per project DBC",
    )
    for name, path in files.items():
        with path.open("rb") as stream:
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
        require(digest == expected[name], "DBC hash mismatch")


def load_fixture(root, case, seen):
    require(
        isinstance(case, dict) and "fixture" in case and case.keys() <= {"fixture", "dbc"},
        "expected fixture and optional dbc hashes",
    )
    path = local_path(root, root, case["fixture"])
    require(path.is_file() and path.suffix.lower() in (".toml", ".json"), "invalid fixture file")
    info = path.stat()
    identity = (info.st_dev, info.st_ino)
    require(identity not in seen, "duplicate fixture")
    seen.add(identity)

    try:
        _, fixture = load_scenario(path)
    except Invalid as error:
        raise Invalid("invalid fixture document") from error

    project = fixture["project"]
    bundle = local_path(root, path.parent, project["root"])
    if project.get("config") is not None:
        require(".." not in relative_path(project["config"]).parts, "invalid calibration path")
    descriptor = local_path(bundle, bundle, project["project"])
    require(bundle.is_dir() and descriptor.is_file(), "invalid project path")
    check_sources(bundle, descriptor.parent, project, case)
    return path, fixture


def run_case(args, root, case, seen, label):
    path, fixture = load_fixture(root, case, seen)
    check_simulation(args.eval_bin, fixture)
    kind = fixture["provenance"]["kind"]
    command = [args.eval_bin, "--conformance", path]
    if args.synthetic:
        require(kind == "synthetic", "the demonstration requires synthetic fixtures")
    else:
        # The evaluator checks for *any* capture in one process. Pass just one
        # fixture so a genuine capture cannot cover another case in the suite.
        command.append("--require-m1-sim-capture")

    # Both the success line and errors can contain restricted data.
    result = subprocess.run(
        command,
        check=False,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
    )
    require(result.returncode in (0, 1), "m1-eval could not run the check")
    if not args.synthetic and kind != "m1-sim":
        print(f"{label} failed (M1 Sim capture required)")
        return 1
    if result.returncode:
        print(f"{label} failed (m1-eval rejected the fixture or its results)")
        return 1

    # Require an explicit result for this fixture. An empty or unrelated
    # successful command must never count as a numerical comparison.
    steps = fixture["steps"]
    assertions = sum(len(step["expected"]) for step in steps)
    report = (
        f"PASS {fixture['name']} ({len(steps)} steps, {assertions} assertions, {kind})\n"
        "conformance: 1 fixture(s) passed\n"
    ).encode()
    require(
        steps and assertions and result.stdout.splitlines() == report.splitlines(),
        "unexpected m1-eval report",
    )
    print(f"{label} passed")
    return 0


def main():
    parser = Parser(prog="check-conformance.py", description=__doc__, allow_abbrev=False)
    parser.add_argument("suite", help="local TOML suite with one fixture per [[case]]")
    parser.add_argument("--eval-bin", default="m1-eval", help="path to m1-eval")
    parser.add_argument(
        "--synthetic", action="store_true", help="test the runner with synthetic fixtures only"
    )
    args = parser.parse_args()
    try:
        for name in (args.suite, args.eval_bin):
            local = name.replace("\\", "/")
            require(not local.startswith("//") and "://" not in local, "non-local path")
        suite = Path(args.suite)
        require(
            suite.suffix.lower() == ".toml" and not suite.is_symlink() and suite.is_file(),
            "invalid suite file",
        )
        root, cases = load_suite(suite)
    except (Invalid, OSError, ValueError, RuntimeError, OverflowError):
        print("Invalid conformance suite")
        return 2

    status = 0
    seen = set()
    if args.synthetic:
        print("Synthetic runner check only. No M1 Sim evidence.")
    for index, case in enumerate(cases, 1):
        label = f"- {'Synthetic runner' if args.synthetic else 'Conformance'} case {index}"
        try:
            status = max(status, run_case(args, root, case, seen, label))
        except Invalid as error:
            print(f"{label} could not run ({error})")
            status = 2
        except (OSError, ValueError, RuntimeError, OverflowError, TypeError, KeyError):
            print(f"{label} could not run (check fixture, paths and evaluator)")
            status = 2
    return status


if __name__ == "__main__":
    sys.exit(main())
