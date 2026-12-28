#!/usr/bin/env python3
"""Build or verify a local JSON manifest for an explicit firmware release."""

import argparse
import hashlib
import json
import os
import re
import stat
import sys
from contextlib import contextmanager
from pathlib import Path

try:
    import tomllib
except ImportError:
    print("Firmware releases require Python 3.11 or newer.", file=sys.stderr)
    sys.exit(2)


class Parser(argparse.ArgumentParser):
    def error(self, message):
        # argparse normally includes the offending argument in its diagnostic.
        self.print_usage(sys.stderr)
        self.exit(2, "Invalid arguments. See --help.\n")


class Invalid(Exception):
    """A release error safe to report without exposing private data."""


def require(condition, message):
    if not condition:
        raise Invalid(message)


def path_parts(name):
    # Validate the spelling before Path can discard empty or dot components.
    require(
        isinstance(name, str) and name.isprintable() and not any(c in name for c in '\\:*?"<>|'),
        "Use a relative file path with forward slashes and no wildcards.",
    )
    parts = name.split("/")
    for part in parts:
        # A trailing dot also covers both "." and "..".
        require(part and not part.endswith((".", " ")), "Invalid or unsafe path component.")
        if os.name == "nt":
            if sys.version_info >= (3, 13):
                reserved = os.path.isreserved(part)
            else:
                reserved = Path(part).is_reserved()
            require(not reserved, "Reserved Windows filename.")
    return parts


@contextmanager
def directory(path):
    if os.name == "nt":
        require(
            not path.lstat().st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT,
            "Use a directory without links.",
        )
        yield path
        return
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        yield fd
    finally:
        os.close(fd)


@contextmanager
def local_file(root, name, *, create=False):
    parts = path_parts(name)
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL if create else os.O_RDONLY
    if os.name == "nt":
        path = root
        # Windows lacks openat. Reject symlinks and junctions along the path.
        existing = parts[:-1] if create else parts
        for part in existing:
            path /= part
            require(
                not path.lstat().st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT,
                "Use files and directories without links.",
            )
        fd = os.open(root / name, flags | os.O_BINARY, 0o600)
    else:
        # Walk one component at a time. Never follow a link, even if a directory
        # entry changes between opening its parent and opening the file.
        parent = os.dup(root)
        try:
            for part in parts[:-1]:
                child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
                os.close(parent)
                parent = child
            fd = os.open(parts[-1], flags | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600, dir_fd=parent)
        finally:
            os.close(parent)
    with os.fdopen(fd, "wb" if create else "rb") as stream:
        require(stat.S_ISREG(os.fstat(fd).st_mode), "Expected a regular file.")
        if os.name != "nt":
            # Opening a FIFO must not block, but file_digest expects blocking I/O.
            os.set_blocking(fd, True)
        yield stream


def tool_pins():
    with (
        directory(Path(__file__).resolve().parents[1]) as root,
        local_file(root, "tools.env") as stream,
    ):
        lines = stream.read().decode("utf-8").splitlines()
    pins = {}
    for line in lines:
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        match = re.fullmatch(r"M1_([A-Z][A-Z0-9_]*)_VERSION=(v[0-9]+\.[0-9]+\.[0-9]+)", line)
        require(match, "Invalid tool pin in tools.env.")
        tool = "m1-" + match[1].lower().replace("_", "-")
        require(tool not in pins, "Duplicate tool pin in tools.env.")
        pins[tool] = match[2]
    required = {
        "m1-fmt",
        "m1-lint",
        "m1-typecheck",
        "m1-project",
        "m1-can",
        "m1-eval",
        "m1-visualiser",
    }
    require(required <= pins.keys(), "Missing tool pin in tools.env.")
    return pins


def artifact(root, entry, seen):
    require(isinstance(entry, dict) and entry.keys() == {"kind", "path"}, "Check artifact fields.")
    require(
        entry["kind"] in ("firmware", "calibration", "dbc", "test-evidence"),
        "Unknown artifact kind.",
    )
    with local_file(root, entry["path"]) as stream:
        before = os.fstat(stream.fileno())
        identity = before.st_dev, before.st_ino
        require(identity not in seen, "Duplicate artifact file.")
        seen.add(identity)
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
        after = os.fstat(stream.fileno())
        require(
            before.st_size == after.st_size and before.st_mtime_ns == after.st_mtime_ns,
            "Artifact changed during hashing.",
        )
    return {**entry, "bytes": before.st_size, "sha256": digest}


def expected_manifest(root, description):
    with local_file(root, description) as stream:
        release = tomllib.load(stream)
    require(
        release.keys() == {"version", "source_revision", "artifact"},
        "Supply version, source_revision and at least one [[artifact]].",
    )
    version = release["version"]
    revision = release["source_revision"]
    require(
        isinstance(version, str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._+-]*", version),
        "Invalid release version.",
    )
    require(
        isinstance(revision, str) and re.fullmatch(r"[0-9a-f]{40}(?:[0-9a-f]{24})?", revision),
        "Supply a full lowercase Git commit ID.",
    )
    entries = release["artifact"]
    require(isinstance(entries, list) and entries, "Supply at least one [[artifact]].")
    seen = set()
    files = []
    for index, entry in enumerate(entries, 1):
        try:
            files.append(artifact(root, entry, seen))
        except Invalid as error:
            raise Invalid(f"Artifact {index}. {error}") from error
        except OSError as error:
            raise Invalid(f"Cannot read artifact {index}. Check the file and any links.") from error
    manifest = {
        "schema_version": 1,
        "version": version,
        "source_revision": revision,
        "tools": tool_pins(),
        "artifacts": sorted(files, key=lambda item: item["path"]),
    }
    return (json.dumps(manifest, sort_keys=True, indent=2, ensure_ascii=False) + "\n").encode()


def main():
    parser = Parser(prog="firmware-release.py", description=__doc__, allow_abbrev=False)
    parser.add_argument(
        "command", choices=("build", "verify"), help="create a new manifest or check a reviewed one"
    )
    parser.add_argument("release", type=Path, help="TOML file listing the release artifacts")
    parser.add_argument(
        "--manifest",
        default="manifest.json",
        metavar="NAME.json",
        help="JSON filename beside the TOML file, defaults to manifest.json",
    )
    args = parser.parse_args()
    try:
        require(".." not in args.release.parts, "Use a release path without traversal.")
        require(
            len(path_parts(args.manifest)) == 1 and args.manifest.endswith(".json"),
            "Choose a JSON filename beside the release file.",
        )
        with directory(args.release.parent) as root:
            expected = expected_manifest(root, args.release.name)
            if args.command == "build":
                with local_file(root, args.manifest, create=True) as stream:
                    stream.write(expected)
                print("Created release manifest for review.")
            else:
                # Never open paths from the manifest. Exact comparison also rejects
                # duplicate keys, extra fields and noncanonical JSON encodings.
                with local_file(root, args.manifest) as stream:
                    actual = stream.read(len(expected) + 1)
                if actual != expected:
                    print("Release manifest differs. Review a fresh build.", file=sys.stderr)
                    return 1
                print("Release manifest matches.")
    except Invalid as error:
        print(error, file=sys.stderr)
        return 2
    except FileExistsError:
        print("Manifest already exists. Choose a new filename.", file=sys.stderr)
        return 2
    except (OSError, ValueError, RecursionError, OverflowError):
        print("Check the release TOML, tool pins and file access.", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
