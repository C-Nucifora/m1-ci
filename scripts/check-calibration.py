#!/usr/bin/env python3
"""Check a calibration against an M1 project without printing project data."""

import argparse
import codecs
import json
import re
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path


class Parser(argparse.ArgumentParser):
    def error(self, message):
        # argparse can echo private paths in usage errors.
        self.print_usage(sys.stderr)
        self.exit(2, "Invalid arguments. See --help.\n")


def fail(message, status=2):
    print(message, file=sys.stderr)
    sys.exit(status)


def xml_bytes(data):
    # Let the XML parsers handle byte order marks and declared encodings.
    if data.startswith((codecs.BOM_UTF8, codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        return data
    if re.match(rb"<\?xml\s+[^?]*\bencoding\s*=", data):
        return data
    try:
        data.decode("utf-8")
        return data
    except UnicodeDecodeError:
        # The exporter also reads undeclared legacy XML as Windows-1252.
        return data.decode("cp1252").encode("utf-8")


def read_xml(path, label):
    try:
        if not path.is_file():
            fail(f"Supply a local {label} file.")
        data = xml_bytes(path.read_bytes())
        return ET.fromstring(data), data
    except OSError:
        fail(f"Cannot read the {label} file.")
    except (ET.ParseError, LookupError, ValueError):
        fail(f"Invalid {label} XML.", 1)


def check_schema(schema, data):
    try:
        if not schema.is_file():
            fail("Supply a local XSD file.")
        result = subprocess.run(
            ["xmllint", "--nonet", "--noout", "--schema", schema, "-"],
            check=False,
            input=data,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    except OSError:
        fail("Cannot read the schema or run xmllint.")
    if result.returncode in (3, 4):
        fail("The calibration does not match the schema.", 1)
    if result.returncode:
        fail("xmllint could not check the schema and calibration.")


def key(name, symbols):
    if not name or any(not part.strip() for part in name.split(".")):
        fail("Missing or invalid parameter name.", 1)
    rooted = name if name == "Root" or name.startswith("Root.") else f"Root.{name}"
    if name != rooted and name in symbols and rooted in symbols:
        fail("Ambiguous calibration path.", 1)
    return name if name in symbols else rooted


def calibration_keys(symbols, calibration):
    # Older exporters compare the literal spelling of a baseline name. Resolve
    # the two accepted spellings before measuring coverage on every release.
    seen, parameters = set(), set()
    for parent in calibration.iter():
        for entry in parent:
            if entry.tag not in ("Parameter", "Table"):
                continue
            if parent.tag not in ("Configuration", "Group"):
                fail("Unexpected calibration entry.", 1)
            name = entry.get("Name")
            path = key(name, symbols)
            if path in seen:
                fail("Duplicate calibration path.", 1)
            seen.add(path)
            if entry.tag == "Parameter":
                cells = entry.findall("Cell")
                if len(cells) != 1 or len(cells[0]):
                    fail("A parameter must have one scalar cell.", 1)
                parameters.add(path)
    return parameters


def missing_count(exporter, project, calibration, present, symbols):
    command = [exporter, "--format", "json", "--baseline", calibration, project]
    try:
        output = subprocess.check_output(command, stderr=subprocess.DEVNULL)
    except (OSError, subprocess.CalledProcessError):
        fail("m1-cfg-export could not compare the project and calibration.")
    try:
        rows = json.loads(output)
        if isinstance(rows, list) and all(
            isinstance(row, dict) and isinstance(row.get("name"), str) and row["name"]
            for row in rows
        ):
            names = {key(row["name"], symbols) for row in rows}
            if len(names) != len(rows):
                fail("Ambiguous project parameter names.", 1)
            return len(names - present)
    except (ValueError, RecursionError):
        pass
    fail("Unexpected JSON from m1-cfg-export.")


def main():
    parser = Parser(prog="check-calibration.py", description=__doc__, allow_abbrev=False)
    parser.add_argument("project", type=Path, help="Project.m1prj")
    parser.add_argument("calibration", type=Path, help="calibration .m1cfg")
    parser.add_argument("--exporter", default="m1-cfg-export", help="path to m1-cfg-export")
    parser.add_argument("--schema", type=Path, help="check against a trusted local XSD")
    parser.add_argument("--require-all", action="store_true", help="fail on missing parameters")
    args = parser.parse_args()

    root = read_xml(args.project, "project")[0]
    if root.tag != "Project" and root.find("Project") is None:
        fail("Expected a Project element.", 1)
    calibration, data = read_xml(args.calibration, "calibration")
    if calibration.tag != "Configuration":
        fail("Expected a Configuration element.", 1)

    if args.schema:
        check_schema(args.schema.absolute(), data)
    project = root if root.tag == "Project" else root.find("Project")
    symbols = {
        node.get("Name")
        for node in project.findall("./ComponentStream/List/Component")
        + project.findall("./Component")
    }
    present = calibration_keys(symbols, calibration)
    count = missing_count(
        args.exporter, args.project.absolute(), args.calibration.absolute(), present, symbols
    )
    print(f"Missing project parameters: {count}")
    if count and args.require_all:
        sys.exit(1)


if __name__ == "__main__":
    main()
