"""Give tools with recursive discovery a private snapshot of one project's inputs."""

import shutil
from pathlib import Path

from validation import require

CHECKOUT = Path(__file__).resolve().parents[1]


def inputs(directory, *, excluded=None, skip_links=False):
    pending = [directory]
    while pending:
        folder = pending.pop()
        entries = sorted(folder.iterdir())
        if folder != directory and any(
            item.name.lower() == "project.m1prj" and not item.is_symlink() and item.is_file()
            for item in entries
        ):
            continue
        for entry in entries:
            # The workflow can install this checkout inside a root project.
            # Its examples and test databases are never caller inputs.
            if entry in (excluded, CHECKOUT) or entry.name.lower() == ".git":
                continue
            if skip_links and entry.is_symlink():
                continue
            require(not entry.is_symlink(), "linked project inputs are not supported")
            if entry.is_dir():
                pending.append(entry)
            elif entry.suffix.lower() in {".m1scr", ".m1dbc"}:
                require(entry.is_file(), "invalid project source")
                yield entry


def isolate(paths, destination, *, skip_links=False):
    destination.mkdir(parents=True)
    scoped = paths.copy()
    folder = paths["project"].parent
    for key in ("project", "config"):
        if key in paths:
            source = paths[key]
            target = destination / source.name
            require(not target.exists(), "conflicting project input filenames")
            shutil.copyfile(source, target)
            scoped[key] = target
    for source in inputs(folder, excluded=destination, skip_links=skip_links):
        target = destination / source.relative_to(folder)
        target.parent.mkdir(parents=True, exist_ok=True)
        require(not target.exists(), "conflicting project source paths")
        shutil.copyfile(source, target)
    return scoped


def calibration(directory):
    """Resolve one preferred calibration without crossing another project."""
    for folder in (directory, *directory.parents):
        entries = sorted(folder.iterdir())
        if folder != directory and any(
            file.name.lower() == "project.m1prj" and file.is_file() and not file.is_symlink()
            for file in entries
        ):
            break
        candidates = [
            path
            for path in entries
            if path.suffix.lower() == ".m1cfg" and not path.is_symlink() and path.is_file()
        ]
        if candidates:
            return min(
                candidates,
                key=lambda p: (
                    p.name != "parameters.m1cfg",
                    p.name.lower() != "parameters.m1cfg",
                    p,
                ),
            )
    return None
