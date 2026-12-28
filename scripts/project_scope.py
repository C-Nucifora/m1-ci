#!/usr/bin/env python3
"""Route project validation, type checking and SARIF through the same project owners."""

import argparse
import hashlib
import json
import os
import subprocess
import sys
from functools import cache
from pathlib import Path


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


def typecheck(args):
    extra = []
    if args.list:
        scripts = read_list(args.list)
        selected = args.project
    else:
        argv = args.args[1:] if args.args[:1] == ["--"] else args.args
        selected, extra, scripts = hook_args(argv)
        if not scripts:
            return subprocess.run([args.binary, *argv], check=False).returncode
    project = project_file(selected, args.workspace)
    batches = groups(scripts, args.workspace, project)
    require(batches, "No scripts selected.")
    status = 0
    runs = []
    for owner_path, members in batches.items():
        command = [args.binary, *extra]
        if owner_path:
            command.extend(["--project", os.path.relpath(owner_path)])
        if args.sarif:
            command.extend(["--format", "sarif"])
        command.extend("./" + name if name.startswith("-") else name for name in members)
        # One call per project preserves cross-script passes. A platform argv
        # overflow must fail the check instead of silently splitting a project.
        result = subprocess.run(
            command, check=False, stdout=subprocess.PIPE if args.sarif else None
        )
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
    except (ValueError, KeyError, TypeError, OSError, OverflowError, RuntimeError) as error:
        reason = (
            str(error) if type(error) is ValueError else "check paths, arguments and tool output"
        )
        print(f"Could not determine project scope ({reason})", file=sys.stderr)
        sys.exit(2)
