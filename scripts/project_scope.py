#!/usr/bin/env python3
"""Route project validation, type checking and SARIF through the same project owners."""

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
from functools import cache
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from project_inputs import calibration, isolate
from validation import Invalid


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


@cache
def marker(directory):
    matches = [
        file
        for file in directory.iterdir()
        if file.name.lower() == "project.m1prj" and file.is_file() and not file.is_symlink()
    ]
    require(len(matches) <= 1, "Multiple project markers in one directory.")
    return matches[0] if matches else None


def owner(directory, workspace):
    while True:
        candidate = marker(directory)
        if candidate:
            return candidate
        if directory == workspace or directory == directory.parent:
            return None
        directory = directory.parent


def checked(path, workspace):
    resolved = Path(path).resolve(strict=True)
    require(
        workspace is None or resolved.is_relative_to(workspace),
        "Choose files inside the workspace.",
    )
    return resolved


def project_file(path, workspace):
    if not path:
        return None
    project = checked(path, workspace)
    require(project.is_file(), "Expected a project file.")
    return project


def walk_error(error):
    raise error


def projects(root, workspace, exclude):
    """Find every selected marker and any ancestor that owns loose scripts."""
    directory = checked(root, workspace)
    require(directory.is_dir(), "Expected a script directory.")
    found = set()
    for current, dirs, files in os.walk(directory, onerror=walk_error):
        here = Path(current)
        dirs[:] = [
            d
            for d in dirs
            if d.lower() != ".git" and here / d != exclude and not (here / d).is_symlink()
        ]
        project = marker(here)
        if project:
            found.add(project)
        elif any(f.lower().endswith(".m1scr") and not (here / f).is_symlink() for f in files):
            parent = owner(here, workspace)
            if parent:
                found.add(parent)
    if not found:
        parent = owner(directory, workspace)
        if parent:
            found.add(parent)
    return sorted(found)


def read_list(path):
    data = path.read_bytes()
    require(not data or data.endswith(b"\0"), "Incomplete file list.")
    return [os.fsdecode(raw) for raw in data.split(b"\0") if raw]


def write_list(path, files):
    path.write_bytes(b"".join(os.fsencode(name) + b"\0" for name in files))


def groups(scripts, workspace, explicit=None, *, prune=False):
    grouped = {}
    for name in scripts:
        path = checked(name, workspace)
        require(path.is_file(), "Expected a script file.")
        parent = owner(path.parent, workspace)
        if explicit and parent and parent.parent != explicit.parent:
            if prune and parent.parent.is_relative_to(explicit.parent):
                continue
            raise ValueError(
                "A script belongs to another project. Narrow the selection or omit --project."
            )
        grouped.setdefault(explicit or parent, []).append(name)
    if None in grouped and workspace and workspace.parent != workspace:
        # Older releases would search above the checkout for a descriptor.
        require(
            owner(workspace.parent, None) is None,
            "A project outside the workspace would capture unowned scripts.",
        )
    return grouped


def hook_args(argv):
    # Pre-commit appends paths to the configured flags. Keep flags such as
    # --select and --ignore-symbol intact when splitting the file arguments.
    prefix, scripts = [], []
    explicit = os.environ.get("M1_PROJECT")
    it = iter(argv)
    for arg in it:
        if arg == "--project":
            explicit = next(it, "")
            require(explicit, "Missing project file.")
        elif arg.startswith("--project="):
            explicit = arg.partition("=")[2]
            require(explicit, "Missing project file.")
        elif arg in ("--config", "--modules-dir"):
            path = next(it, "")
            require(path, f"Missing path for {arg}.")
            prefix.extend([arg, path])
        elif arg == "--":
            scripts.extend(it)
        elif arg.lower().endswith(".m1scr") and not arg.startswith("-"):
            scripts.append(arg)
        else:
            prefix.append(arg)
    return explicit, prefix, scripts


def sarif_runs(data):
    report = json.loads(data)
    require(
        isinstance(report, dict)
        and report.get("version") == "2.1.0"
        and isinstance(report.get("runs"), list)
        and report["runs"]
        and all(isinstance(run["tool"]["driver"]["name"], str) for run in report["runs"]),
        "Invalid or incomplete typecheck SARIF.",
    )
    return report["runs"]


@cache
def scoped_checker(binary):
    # Development builds can have the same version as the last release.
    result = subprocess.run(
        [binary, "--help"], stdin=subprocess.DEVNULL, capture_output=True, check=False
    )
    return result.returncode == 0 and b"--whole-project" in result.stdout.split()


def checker_options(extra, project):
    """Keep config and module search paths relative to the caller."""
    options = []
    flags = ("--config", "--modules-dir")
    explicit = "M1_CONFIG" in os.environ
    it = iter(extra)
    for arg in it:
        flag, equals, value = arg.partition("=")
        if flag in flags:
            explicit |= flag == "--config"
            path = value if equals else next(it, "")
            require(path, f"Missing path for {flag}.")
            options.extend([flag, os.path.abspath(path)])
        else:
            options.append(arg)
    if not explicit:
        config = calibration(project.parent)
        if config:
            options.extend(["--config", config])
    return options


def run_checker(args, extra, project, members):
    def run(binary, options, files, **kwargs):
        command = [binary, *options]
        if project:
            command.extend(["--project", os.path.relpath(project)])
        if args.sarif:
            command.extend(["--format", "sarif"])
        command.extend("./" + name if name.startswith("-") else name for name in files)
        return subprocess.run(
            command, check=False, stdout=subprocess.PIPE if args.sarif else None, **kwargs
        )

    if not project or scoped_checker(args.binary):
        return run(args.binary, extra, members)

    # v0.52.0 independently gathers scripts and DBCs below --project for
    # global analysis. Give it the full owned tree, not just the files selected
    # for local diagnostics. Mirror the caller's relative paths for SARIF.
    binary = shutil.which(args.binary)
    require(binary, "Type checker not found.")
    with tempfile.TemporaryDirectory(prefix="m1-typecheck-scope-") as tmp:
        common = Path(os.path.commonpath([project.parent, Path.cwd()]))
        mirror = Path(tmp).resolve() / "tree"
        folder = mirror / project.parent.relative_to(common)
        cwd = mirror / Path.cwd().relative_to(common)
        isolate({"project": project}, folder, skip_links=True)
        cwd.mkdir(parents=True, exist_ok=True)
        for directory in project.parents:
            policy = directory / "m1-tools.toml"
            if not policy.is_symlink() and policy.is_file():
                shutil.copyfile(policy, folder / policy.name)
                break

        # Resolve paths in the caller's tree before changing cwd. A relative
        # standalone path can otherwise point outside the temporary mirror.
        files = []
        for name in members:
            source = Path(name).resolve(strict=True)
            if not os.path.isabs(name) and source.is_relative_to(project.parent):
                files.append(os.path.relpath(source))
            else:
                files.append(str(source))
        env = os.environ.copy()
        if env.get("M1_CONFIG"):
            env["M1_CONFIG"] = os.path.abspath(env["M1_CONFIG"])
        if env.get("M1_MODULES_PATH"):
            env["M1_MODULES_PATH"] = os.pathsep.join(
                os.path.abspath(item) for item in env["M1_MODULES_PATH"].split(os.pathsep)
            )
        return run(
            os.path.abspath(binary), checker_options(extra, project), files, cwd=cwd, env=env
        )


def typecheck(args):
    extra = []
    if args.list:
        scripts = read_list(args.list)
        selected = args.project
    else:
        argv = args.args[1:] if args.args[:1] == ["--"] else args.args
        selected, extra, scripts = hook_args(argv)
        if not scripts and not selected:
            return subprocess.run([args.binary, *argv], check=False).returncode
    project = project_file(selected, args.workspace)
    batches = groups(scripts, args.workspace, project)
    if project and not scripts and not args.list:
        batches[project] = []
    require(batches, "No scripts selected.")
    status = 0
    runs = []
    for owner_path, members in batches.items():
        # One call per project preserves cross-script passes. A platform argv
        # overflow must fail the check instead of silently splitting a project.
        result = run_checker(args, extra, owner_path, members)
        if args.sarif:
            require(result.returncode in (0, 1), "Type checker failed to render a project.")
            rendered = sarif_runs(result.stdout)
            if len(batches) > 1:
                # Code scanning needs distinct, stable automation IDs for
                # several analyses by the same driver in a single upload.
                key = os.path.relpath(owner_path, args.workspace) if owner_path else ""
                identity = hashlib.sha256(os.fsencode(key)).hexdigest()
                for index, run in enumerate(rendered):
                    run.setdefault("automationDetails", {})["id"] = (
                        f"m1-typecheck/{identity}/{index}/"
                    )
            runs.extend(rendered)
        elif result.returncode:
            status = max(status, result.returncode if result.returncode > 0 else 2)
    if args.sarif:
        print(json.dumps({"version": "2.1.0", "runs": runs}))
    return status


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--workspace", type=Path)
    parser.add_argument("--project")
    parser.add_argument("--list", type=Path, help="NUL-delimited file list")
    parser.add_argument("--root", type=Path, default=Path("."))
    parser.add_argument("--exclude", type=Path)
    parser.add_argument("--binary", default="m1-typecheck")
    parser.add_argument("--sarif", action="store_true")
    parser.add_argument("operation", choices=("discover", "matrix", "typecheck", "filter"))
    parser.add_argument("args", nargs=argparse.REMAINDER)
    args = parser.parse_args()
    if args.workspace:
        args.workspace = args.workspace.resolve(strict=True)
    if args.operation == "typecheck":
        return typecheck(args)
    explicit = project_file(args.project, args.workspace)
    if args.operation == "filter":
        require(args.list and explicit, "Expected a project and script list.")
        selection = groups(read_list(args.list), args.workspace, explicit, prune=True)
        write_list(args.list, selection.get(explicit, []))
        return 0
    found = (
        [explicit]
        if explicit
        else projects(args.root, args.workspace, args.exclude.resolve() if args.exclude else None)
    )
    if args.operation == "matrix":
        print(
            json.dumps(
                {
                    "include": [
                        {
                            "project-file": os.path.relpath(file),
                            "scripts-path": os.path.relpath(file.parent),
                        }
                        for file in found
                    ]
                }
            )
        )
    else:
        require(args.list, "Expected an output file.")
        write_list(args.list, [os.path.relpath(file) for file in found])
        print(f"count={len(found)}")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (
        Invalid,
        ValueError,
        KeyError,
        TypeError,
        OSError,
        OverflowError,
        RuntimeError,
    ) as error:
        reason = (
            str(error) if type(error) is ValueError else "check paths, arguments and tool output"
        )
        print(f"Could not determine project scope ({reason})", file=sys.stderr)
        sys.exit(2)
