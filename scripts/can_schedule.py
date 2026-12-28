"""Use m1-can load when available. Older releases expose their inventory via inspect."""

import math
import os
import subprocess
import tomllib
from pathlib import Path
from xml.etree import ElementTree

from eval_common import Invalid, number, read_json, require
from scenario_inputs import capabilities

# Classic CAN wire costs exported by m1-can load for DLCs 0..8, including
# intermission. tests/can-load.py checks every entry against the native estimator.
WIRE_BITS = {
    "standard": (55, 65, 75, 85, 95, 105, 115, 125, 135),
    "extended": (80, 90, 100, 110, 120, 130, 140, 150, 160),
}


def positive(value):
    return number(value) and value > 0 and math.isfinite(value)


def stream(bus, fmt, identifier):
    require(type(bus) is int and 0 <= bus < 2**32, "invalid bus")
    require(fmt in WIRE_BITS, "invalid CAN format")
    bits = 11 if fmt == "standard" else 29
    require(type(identifier) is int and 0 <= identifier < 2**bits, "invalid CAN identifier")
    return bus, fmt, identifier


def wire_bits(fmt, length):
    require(type(length) is int and 0 <= length <= 8, "expected classic CAN DLC")
    return WIRE_BITS[fmt][length]


def invoke(args, command):
    result = subprocess.run(
        [args.can_bin, *command],
        check=False,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=None if args.details else subprocess.DEVNULL,
    )
    require(result.returncode == 0, "m1-can could not resolve the complete schedule")
    report = read_json(result.stdout)
    require(
        isinstance(report, dict) and report.get("skipped_scripts") == [],
        "incomplete CAN project inspection",
    )
    return report


def walk_error(error):
    raise error


def declared_messages(directory):
    # The pinned inspector can skip a broken database. Check that it discovered
    # every owned message. It cannot exclude nested projects, so do not let one
    # influence bus resolution on that version.
    names = set()
    for folder, dirs, files in os.walk(directory, onerror=walk_error):
        here = Path(folder)
        require(
            not any((here / name).is_symlink() for name in dirs + files if name != ".git"),
            "linked project files require a scoped inspector",
        )
        dirs[:] = [name for name in dirs if name != ".git"]
        require(
            here == directory or "project.m1prj" not in {name.lower() for name in files},
            "nested project requires a scoped m1-can load",
        )
        for name in files:
            if not name.lower().endswith(".m1dbc"):
                continue
            data = (here / name).read_bytes()
            try:
                text = data.decode("utf-8-sig")
            except UnicodeDecodeError:
                text = data.decode("cp1252", errors="replace")
            try:
                db = ElementTree.fromstring(text)
            except ElementTree.ParseError:
                raise Invalid("invalid CAN database") from None
            entries = list(db.iter("Component"))
            require(
                any(c.get("Classname") == "BuiltIn.CAN.DBC" for c in entries),
                "incomplete CAN database",
            )
            for entry in entries:
                if entry.get("Classname") != "BuiltIn.CAN.Message":
                    continue
                path = entry.get("Name")
                require(path and path not in names, "missing or duplicate CAN message")
                require(len(entry.findall("Props")) == 1, "ambiguous CAN message properties")
                if entry.find("Props").get("CANId") is not None:
                    names.add(path)
    return names


def inspect(args, project):
    if project is None:
        return {}
    names = declared_messages(project.parent)
    report = invoke(args, ["inspect", "--project", project, "--limit", "0"])
    items = report["messages"]
    rows = {item["path"]: item for item in items}
    require(
        len(rows) == len(items) == report["total_messages"] and rows.keys() == names,
        "m1-can inventory does not cover the project databases",
    )
    return rows


def timing(row):
    fields = row.keys() & {"rate_hz", "period_ms"}
    require(len(fields) == 1, "supply one rate_hz or period_ms")
    value = row[next(iter(fields))]
    require(positive(value), "invalid CAN timing")
    rate = value if "rate_hz" in row else 1000 / value
    require(positive(rate), "invalid CAN rate")
    return rate


def legacy_load(args, schedule, project):
    """Translate the pinned inspector's untruncated inventory to load report rows."""
    with schedule.open("rb") as file:
        spec = tomllib.load(file)
    require(spec.keys() <= {"buses", "messages", "virtual_messages"}, "unknown schedule field")
    buses = {}
    for bus in spec["buses"]:
        require(
            bus.keys() == {"bus", "bitrate_bps"} and bus["bus"] not in buses,
            "invalid or duplicate bus",
        )
        buses[bus["bus"]] = {**bus, "messages": []}
    inventory = inspect(args, project)

    def add(row, name):
        require(isinstance(name, str) and name.strip(), "empty message name")
        stream(row["bus"], row["format"], row["can_id"])
        require(row["bus"] in buses, "missing bus bitrate")
        buses[row["bus"]]["messages"].append(
            {
                "name": name,
                "can_id": row["can_id"],
                "format": row["format"],
                "dlc": row["dlc"],
                "rate_hz": timing(row),
                "conservative_bits": wire_bits(row["format"], row["dlc"]),
                "bus_calibrated": row.get("bus_calibrated", False),
            }
        )

    for name, spec_row in spec.get("messages", {}).items():
        require(
            spec_row.keys() <= {"rate_hz", "period_ms"} and name in inventory,
            "invalid schedule or unknown project message",
        )
        message = inventory.pop(name)
        require(type(message["extended"]) is bool, "unknown CAN format")
        add(
            {
                **spec_row,
                **message,
                "bus": message["bus_value"],
                "format": "extended" if message["extended"] else "standard",
            },
            name,
        )
    for row in spec.get("virtual_messages", []):
        require(
            row.keys()
            <= {"device", "name", "bus", "can_id", "format", "dlc", "rate_hz", "period_ms"}
            and all(isinstance(row[key], str) and row[key].strip() for key in ("device", "name")),
            "invalid virtual CAN message",
        )
        add(row, f"{row['device']}.{row['name']}")
    return {
        "schedule_complete": True,
        "unresolved": [],
        "buses": list(buses.values()),
        "unscheduled_project_messages": sorted(inventory),
    }


def load(args, schedule, project, excluded):
    native = b"load" in capabilities(args.can_bin)
    if native:
        command = ["load", "--schedule", schedule, "--json"]
        if project:
            command += ["--project", project]
        report = invoke(args, command)
    else:
        report = legacy_load(args, schedule, project)
    require(
        report.get("schedule_complete") is True and report.get("unresolved") == [],
        "incomplete CAN schedule",
    )
    require(
        isinstance(excluded, list)
        and all(isinstance(x, str) and x.strip() for x in excluded)
        and len(set(excluded)) == len(excluded)
        and sorted(excluded) == sorted(report["unscheduled_project_messages"]),
        "review all unscheduled project messages and remove stale exceptions",
    )
    streams, buses = {}, {}
    for entry in report["buses"]:
        bus, bitrate = entry["bus"], entry["bitrate_bps"]
        require(
            type(bus) is int
            and 0 <= bus < 2**32
            and bus not in buses
            and type(bitrate) is int
            and 0 < bitrate < 2**32,
            "invalid bus declaration",
        )
        total = 0
        for message in entry["messages"]:
            key = stream(bus, message["format"], message["can_id"])
            require(key not in streams, "duplicate wire stream")
            require(positive(message["rate_hz"]), "invalid message rate")
            bits = wire_bits(key[1], message["dlc"])
            require(bits == message["conservative_bits"], "unrecognised wire cost")
            total += bits * message["rate_hz"]
            streams[key] = message
        percent = total / (bitrate / 100.0)
        require(math.isfinite(percent), "load is not finite")
        if native:
            require(math.isclose(percent, entry["conservative_percent"]), "invalid native total")
        buses[bus] = {
            "bus": bus,
            "bitrate_bps": bitrate,
            "scheduled_percent": percent,
            "messages": entry["messages"],
        }
    require(streams, "no scheduled CAN traffic")
    return buses, streams
