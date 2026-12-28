#!/usr/bin/env python3
"""Replay each fixture against its own M1 Sim capture with m1-eval."""

import hashlib
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

# Isolated Python (-I) omits the script directory. Import only bundled helpers.
sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
from eval_common import Invalid, Parser, load_scenario, load_suite, require
from project_inputs import inputs
from scenario_inputs import features


def relative_path(name):
    require(
        isinstance(name, str)
        and name.strip()
        and not name.startswith("/")
        and "\\" not in name
        and ":" not in name,
        "expected a relative local path",
    )
    path = Path(name)
    require(not any(part.lower() == ".git" for part in path.parts), "invalid input path")
    return path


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


def manifest_path(name):
    path = relative_path(name)
    require(
        path.parts and ".." not in path.parts and path.as_posix() == name,
        "expected a normalized manifest path",
    )
    return path


def manifest(project, case):
    """The released evaluator needs DBC hashes in the suite instead of the fixture."""
    hashes = {}
    names = set()

    def add(name, digest):
        path = manifest_path(name)
        key = name.lower()
        require(key not in names, "duplicate manifest path")
        names.add(key)
        require(
            isinstance(digest, str)
            and len(digest) == 64
            and all(c in "0123456789abcdef" for c in digest),
            "invalid project SHA-256",
        )
        hashes[path] = digest

    require(isinstance(project["files"], list), "invalid fixture manifest")
    for entry in project["files"]:
        require(
            isinstance(entry, dict) and entry.keys() == {"path", "sha256"}, "invalid manifest entry"
        )
        add(entry["path"], entry["sha256"])
    if "dbc" in case:
        require(
            isinstance(case["dbc"], dict)
            and not any(path.suffix.lower() == ".m1dbc" for path in hashes),
            "declare DBCs in one place only",
        )
        for name, digest in case["dbc"].items():
            require(manifest_path(name).suffix.lower() == ".m1dbc", "expected a DBC path")
            add(name, digest)
    return hashes


def stage_fixture(root, path, source, project, case, destination):
    """Recreate the fixture's relative paths without exposing adjacent revisions."""
    bundle = local_path(root, path.parent, project["root"])
    require(bundle.is_dir(), "invalid project root")
    descriptor = manifest_path(project["project"])
    require(descriptor.suffix.lower() == ".m1prj", "invalid project path")
    selected = {descriptor: local_path(bundle, bundle, project["project"])}
    require(selected[descriptor].is_file(), "invalid project descriptor")
    if project.get("config") is not None:
        config = manifest_path(project["config"])
        require(config.suffix.lower() == ".m1cfg", "invalid calibration path")
        selected[config] = local_path(bundle, bundle, project["config"])

    scripts = set()
    for file in inputs(selected[descriptor].parent, excluded=destination):
        if file.suffix.lower() == ".m1scr":
            key = file.name.lower()
            require(key not in scripts, "duplicate script basename")
            scripts.add(key)
        selected[file.relative_to(bundle)] = file

    hashes = manifest(project, case)
    require(selected.keys() == hashes.keys(), "manifest must cover exactly the project inputs")
    identities = set()
    for name, file in selected.items():
        require(file.is_file(), "invalid project input")
        info = file.stat()
        identity = (info.st_dev, info.st_ino)
        require(identity not in identities, "duplicate project input")
        identities.add(identity)
        target = destination / file.relative_to(root)
        target.parent.mkdir(parents=True, exist_ok=True)
        # Verify the private copy. A later edit to the checkout cannot alter a run.
        with file.open("rb") as original, target.open("xb+") as copy:
            shutil.copyfileobj(original, copy)
            copy.seek(0)
            digest = hashlib.file_digest(copy, "sha256").hexdigest()
        require(digest == hashes[name], "project input hash mismatch")

    fixture = destination / path.relative_to(root)
    fixture.parent.mkdir(parents=True, exist_ok=True)
    # Preserve any intermediate directories traversed by a relative root.
    (fixture.parent / project["root"]).mkdir(parents=True, exist_ok=True)
    with fixture.open("xb") as copy:
        copy.write(source)
    return fixture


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
        source, fixture = load_scenario(path)
    except Invalid as error:
        raise Invalid("invalid fixture document") from error

    return path, source, fixture


def run_case(args, root, case, seen, label):
    path, source, fixture = load_fixture(root, case, seen)
    kind = fixture["provenance"]["kind"]
    if args.synthetic:
        require(kind == "synthetic", "the demonstration requires synthetic fixtures")
    if "simulation" in fixture:
        settings = fixture["simulation"]
        require(
            isinstance(settings, dict)
            and settings
            and all(f"simulation.{key}" in features(args.eval_bin) for key in settings),
            "the selected evaluator cannot verify these simulation settings",
        )

    with tempfile.TemporaryDirectory(prefix="m1-conformance-") as directory:
        staged = stage_fixture(
            root, path, source, fixture["project"], case, Path(directory).resolve()
        )
        command = [args.eval_bin, "--conformance", staged]
        if not args.synthetic:
            # One process per fixture prevents a capture from covering another case.
            command.append("--require-m1-sim-capture")
        # Both success lines and errors can contain restricted data.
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
