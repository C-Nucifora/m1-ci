"""Write a private, workspace-relative replay for the first failing check."""

import json
import os
from pathlib import Path

from eval_common import Invalid, require


def add_replay_options(parser):
    parser.add_argument(
        "--failure-file", type=Path, help="save the first failure to a new local JSON file"
    )
    parser.add_argument(
        "--workspace", type=Path, help="root for replay paths (default: current directory)"
    )


def prepare_replay(args):
    args.replay = None
    args.failure = None
    if args.failure_file is None:
        require(args.workspace is None, "--workspace requires --failure-file")
        return
    require(not getattr(args, "record", False), "cannot replay when recording references")
    args.workspace = (args.workspace or Path.cwd()).resolve(strict=True)
    file = args.workspace / args.failure_file
    file = file.parent.resolve(strict=True) / file.name
    require(
        args.workspace.is_dir()
        and file.is_relative_to(args.workspace)
        and file.suffix.lower() == ".json",
        "choose a JSON failure file inside the workspace",
    )
    require(not file.is_symlink() and not file.exists(), "failure file already exists")
    args.failure_file = file


def relative(args, path):
    resolved = path.resolve(strict=True)
    require(resolved.is_relative_to(args.workspace), "replay inputs must be inside the workspace")
    name = resolved.relative_to(args.workspace).as_posix()
    require("\\" not in name and ":" not in name, "invalid replay path")
    return name


def start_case(args, kind, index, case, paths, modified=None):
    if args.failure_file is None or args.failure is not None:
        return
    record = {
        "version": 1,
        "kind": kind,
        "case_index": index,
        "case": case.get("name", f"{kind} case {index}"),
        "suite": relative(args, args.suite),
        **{
            key: relative(args, paths[key])
            for key in ("project", "scenario", "config")
            if key in paths
        },
    }
    args.replay = record, modified


def remember_failure(args, error):
    if args.replay is not None and args.failure is None:
        record, modified = args.replay
        args.failure = {**record, **error.context, "details": str(error)}, modified


def write_new(path, data):
    write_text(path, json.dumps(data, allow_nan=False, indent=2) + "\n")


def write_text(path, text):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as stream:
            stream.write(text)
    except OSError:
        path.unlink(missing_ok=True)
        raise


def finish_replay(args, status):
    if args.failure is None:
        return status
    record, modified = args.failure
    file = args.failure_file
    created = None
    try:
        if modified is not None:
            scenario = file.with_suffix(".scenario.json")
            write_new(scenario, modified)
            created = scenario
            record["scenario"] = relative(args, scenario)
        write_new(file, record)
    except (Invalid, OSError, ValueError, TypeError, RuntimeError) as error:
        if created is not None:
            try:
                created.unlink(missing_ok=True)
            except OSError:
                print("Could not remove the private scenario copy.")
        print("Could not save failure replay." + (f" {error}" if args.details else ""))
        return 2
    print("Saved the first failure for local replay.")
    return status
