"""Compare project settings, calibration cells and the files that run on the ECU."""

import hashlib
import math
import re
import subprocess
from collections import defaultdict
from decimal import Decimal, InvalidOperation
from string import ascii_lowercase, ascii_uppercase
from xml.etree import ElementTree as ET

from eval_common import Invalid, read_json, require
from project_inputs import inputs


def xml(path):
    data = path.read_bytes()
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = data.decode("cp1252")
    try:
        return ET.fromstring(text)
    except ET.ParseError:
        raise Invalid("invalid project or calibration XML") from None


def component_list(document):
    project = document if document.tag == "Project" else document.find("Project")
    require(project is not None, "missing project root")
    components = project.findall("./ComponentStream/List/Component")
    flat = project.findall("./Component")
    require(bool(components) != bool(flat), "missing or mixed component lists")
    nodes = components or flat
    names = {c.get("Name") for c in nodes}
    require(
        None not in names and "" not in names and len(names) == len(nodes), "ambiguous components"
    )
    return project, nodes


def one(parent, name):
    values = parent.findall(name)
    require(len(values) == 1, "missing or duplicate XML element")
    return values[0]


def table_cells(table):
    shape = [1, 1, 1]
    axes = 0
    for axis, label in enumerate(("X", "Y", "Z", "Body")):
        if label == "Body":
            require(axes, "table without an X axis")
        elif table.find(label) is None:
            continue
        cells = one(one(table, label), "Cells")
        entries = cells.findall("Cell")
        extent = shape.copy()
        if axis < 3:
            require(axes == axis, "discontinuous table axes")
            axes += 1
            extent = [1, 1, 1]
            shape[axis] = extent[axis] = len(entries)
        require(entries and len(entries) == math.prod(extent), "wrong table dimensions")
        yield label, None, cells
        addressed = any("Site" in entry.attrib for entry in entries)
        seen = set()
        for index, entry in enumerate(entries):
            if addressed:
                raw = entry.get("Site", "").split(",")
                require(
                    len(raw) <= 3 and all(re.fullmatch(r"[0-9]+", v.strip()) for v in raw),
                    "invalid table coordinates",
                )
                site = tuple(map(int, raw)) + (0,) * (3 - len(raw))
            else:
                x, y, _ = extent
                site = (index % x, index // x % y, index // x // y)
            require(
                all(a < b for a, b in zip(site, extent)) and site not in seen,
                "duplicate or out-of-range table coordinates",
            )
            seen.add(site)
            yield label, site, entry


def calibration_fields(path, names):
    document = xml(path)
    require(document.tag == "Configuration", "invalid calibration root")
    seen = set()
    count = 0
    for parent in document.iter():
        for entry in parent:
            if entry.tag not in ("Parameter", "Table"):
                continue
            name = entry.get("Name", "")
            require(
                parent.tag in ("Configuration", "Group")
                and all(s.strip() for s in name.split(".")),
                "invalid calibration entry",
            )
            rooted = name if name.startswith("Root.") or name == "Root" else "Root." + name
            require(
                rooted == name or name not in names or rooted not in names,
                "ambiguous calibration path",
            )
            key = name if name in names else rooted
            require(key not in seen, "duplicate calibration entry")
            seen.add(key)
            cells = (
                [("Parameter", None, one(entry, "Cell"))]
                if entry.tag == "Parameter"
                else table_cells(entry)
            )
            for part, site, cell in cells:
                for field in ("Type", "Unit"):
                    if field in cell.attrib:
                        yield ("calibration", key, f"{part}.{field}", site), cell.get(field)
                if cell.tag == "Cell":
                    count += 1
                    value = (cell.text or "").strip()
                    require(not len(cell) and (site is None or value), "invalid calibration cell")
                    yield ("calibration", key, f"{part}.Value", site), value
    require(count == len(document.findall(".//Cell")), "unrecognised calibration cells")


def snapshot(paths):
    document = xml(paths["project"])
    project, nodes = component_list(document)
    fields = {}
    for name, value in project.attrib.items():
        fields["project", "Project", name, None] = value
    for node in nodes:
        name = node.get("Name")
        require(node.get("Classname"), "missing component class")
        for attr, value in node.attrib.items():
            if attr != "Name":
                fields["component", name, attr, None] = value
        for tag, prefix in (("Props", "Props"), ("Props/Locale/Default", "Display")):
            for child in node.findall(tag):
                for attr, value in child.attrib.items():
                    key = ("component", name, f"{prefix}.{attr}", None)
                    require(key not in fields, "ambiguous component attribute")
                    fields[key] = value
    if "config" in paths:
        fields.update(calibration_fields(paths["config"], {n.get("Name") for n in nodes}))
    return fields


def change(section, path, field, site, before, after):
    kind = "added" if before is None else "removed" if after is None else "changed"
    return {
        "change": kind,
        "section": section,
        "path": path,
        "field": field,
        "site": site,
        "before": before,
        "after": after,
    }


def float_value(snapshot, key):
    section, path, field, site = key
    type_field = field.removesuffix("Value") + "Type"
    kind = snapshot.get(
        (section, path, type_field, site), snapshot.get((section, path, type_field, None))
    )
    return field.endswith(".Value") and kind in ("f32", "f64", "FixedPoint7dps", "fixed7dps")


def legacy_changes(base, project):
    """Support released m1-project versions without the diff subcommand."""
    old, new = snapshot(base), snapshot(project)
    rows = []
    for key in sorted(old.keys() | new.keys(), key=lambda k: (*k[:3], k[3] or ())):
        before, after = old.get(key), new.get(key)
        if before == after:
            continue
        if before and after and float_value(old, key) and float_value(new, key):
            try:
                a, b = Decimal(before), Decimal(after)
                if a.is_finite() and a == b and a.is_signed() == b.is_signed():
                    continue
            except InvalidOperation:
                pass
        rows.append(change(*key, before, after))
    return rows


ASCII_LOWER = str.maketrans(ascii_uppercase, ascii_lowercase)


def source_owners(directory, document, *, legacy=False):
    _, nodes = component_list(document)
    owners, folded = defaultdict(list), defaultdict(list)
    basenames = defaultdict(list)
    for node in nodes:
        kind = node.get("Classname", "")
        if kind not in {"BuiltIn.MethodUser", "BuiltIn.EventKernel"} and not kind.startswith(
            ("BuiltIn.FuncUser", "BuiltIn.CalFuncUser", "BuiltIn.FuncGenerated")
        ):
            continue
        name = node.get("Name")
        filename = node.get("Filename") or (name.removeprefix("Root.") + ".m1scr")
        filename = filename.replace("\\", "/")
        owners[filename].append(node)
        folded[filename.translate(ASCII_LOWER)].append(node)
        basenames[filename.rsplit("/", 1)[-1].translate(ASCII_LOWER)].append(node)
    for path in inputs(directory):
        rel = path.relative_to(directory).as_posix()
        # Prefer exact paths. A case-insensitive match must have one owner.
        # Keep the original filename in the report, even for unmatched files.
        owners_for_path = (
            owners.get(rel)
            or owners.get(path.name)
            or folded.get(rel.translate(ASCII_LOWER))
            or folded.get(path.name.translate(ASCII_LOWER), [])
        )
        if legacy and path.suffix.lower() == ".m1scr":
            matches = basenames[path.name.translate(ASCII_LOWER)]
            require(len(matches) <= 1, "ambiguous project script declarations")
            require(not matches or owners_for_path, "script path differs from its declaration")
        yield path, rel, owners_for_path[0] if len(owners_for_path) == 1 else None


def prepare_legacy_snapshot(project):
    """Adapt unique script names for basename-only tools after comparing the originals."""
    document = xml(project)
    changed = False
    seen = set()
    for path, _, owner in list(source_owners(project.parent, document, legacy=True)):
        if path.suffix.lower() != ".m1scr":
            continue
        key = path.name.translate(ASCII_LOWER)
        require(key not in seen, "legacy tools require unique script basenames")
        seen.add(key)
        if owner is None:
            continue
        declared = owner.get("Filename") or (owner.get("Name").removeprefix("Root.") + ".m1scr")
        basename = declared.replace("\\", "/").rsplit("/", 1)[-1]
        basename = basename[: -len(".m1scr")] + ".m1scr"
        # Only correct case on an already discovered private copy. A directory
        # from the descriptor is never used as an output location.
        require(basename.translate(ASCII_LOWER) == key, "invalid script declaration")
        if path.name != basename:
            target = path.with_name(basename)
            require(not target.exists() or target.samefile(path), "ambiguous script spelling")
            path.rename(target)
        if declared != basename:
            owner.set("Filename", basename)
            changed = True
    if changed:
        ET.ElementTree(document).write(project, encoding="utf-8", xml_declaration=True)


def source_hashes(paths):
    project = paths["project"]
    result = {}
    for path, rel, owner in source_owners(project.parent, xml(project)):
        key = owner.get("Name") if owner is not None else rel
        section = "script" if path.suffix.lower() == ".m1scr" else "dbc"
        digest = hashlib.sha256(path.read_bytes().replace(b"\r\n", b"\n")).hexdigest()
        result[section, key, rel] = digest
    return result


def compare(binary, base, project):
    probe = subprocess.run([binary, "diff", "--help"], capture_output=True, check=False)
    require(probe.returncode in (0, 2), "could not identify project tool capabilities")
    if probe.returncode == 0:
        require(b"--base-calibration" in probe.stdout.split(), "unsupported project comparison")
        command = [
            binary,
            "diff",
            "--base",
            base["project"],
            "--project",
            project["project"],
            "--json",
        ]
        if "config" in base:
            command.extend(
                ["--base-calibration", base["config"], "--calibration", project["config"]]
            )
        result = subprocess.run(command, capture_output=True, check=False)
        require(result.returncode in (0, 1), "project comparison failed")
        rows = read_json(result.stdout)
        require(
            isinstance(rows, list)
            and bool(rows) == bool(result.returncode)
            and all(
                isinstance(row, dict)
                and row.keys() == {"change", "section", "path", "field", "site", "before", "after"}
                for row in rows
            ),
            "invalid project comparison",
        )
        engine = "m1-project"
    else:
        rows = legacy_changes(base, project)
        engine = "xml"
        # Unknown XML sections must never silently narrow the regression set.
        if base["project"].read_bytes() != project["project"].read_bytes():
            rows.append(change("project", "Project", "Document", None, "base", "proposed"))
    old, new = source_hashes(base), source_hashes(project)
    for key in sorted(old.keys() | new.keys()):
        if old.get(key) != new.get(key):
            rows.append(change(*key, None, old.get(key), new.get(key)))
    return rows, engine
