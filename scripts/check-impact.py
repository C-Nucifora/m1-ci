#!/usr/bin/env python3
"""Review project changes, trace downstream channels and replay a shared scenario."""

import hashlib
import html
import json
import sys
import tempfile
from pathlib import Path

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
from eval_common import (
    Invalid,
    Parser,
    case_path,
    load_scenario,
    load_suite,
    number,
    require,
    tomllib,
)
from failure_replay import write_new, write_text
from impact_changes import compare, prepare_legacy_snapshot
from impact_trace import affected, graph, observations, run
from project_inputs import isolate
from scenario_inputs import capabilities

CATEGORIES = {
    "calibration",
    "permissions",
    "triggers",
    "project",
    "scripts",
    "can",
    "unmapped",
    "outputs",
    "default_inputs",
    "uncovered",
    "timing",
}


def settings(file):
    with file.open("rb") as stream:
        spec = tomllib.load(stream)
    root = file.resolve().parent
    require(
        spec.keys()
        <= {
            "project",
            "base",
            "config",
            "base_config",
            "scenario",
            "regression_suite",
            "limit",
            "fail_on",
        },
        "unknown impact option",
    )
    require(("config" in spec) == ("base_config" in spec), "supply both calibrations")
    current = {"project": case_path(root, spec, "project")}
    previous = {"project": case_path(root, spec, "base") if "base" in spec else current["project"]}
    for paths, key in ((previous, "base_config"), (current, "config")):
        require(paths["project"].suffix.lower() == ".m1prj", "invalid project file")
        if key in spec:
            paths["config"] = case_path(root, spec, key)
            require(paths["config"].suffix.lower() == ".m1cfg", "invalid calibration file")
        else:
            require(
                not (paths["project"].parent / "parameters.m1cfg").exists(),
                "name the base and proposed calibrations explicitly",
            )
        if "scenario" in spec:
            paths["scenario"] = case_path(root, spec, "scenario")
    limits = {}
    require(isinstance(spec.get("limit", []), list), "expected [[limit]]")
    for item in spec.get("limit", []):
        name = item.get("channel") if isinstance(item, dict) else None
        require(
            isinstance(name, str) and name.strip() and name not in limits, "invalid limit channel"
        )
        values = {k: v for k, v in item.items() if k != "channel"}
        require(
            values
            and values.keys() <= {"min", "max", "max_abs_delta"}
            and all(number(value) for value in values.values())
            and values.get("max_abs_delta", 0) >= 0
            and ("min" not in values or "max" not in values or values["min"] <= values["max"]),
            "invalid channel limits",
        )
        limits[name] = values
    policies = spec.get("fail_on", [])
    require(
        isinstance(policies, list)
        and all(p in CATEGORIES for p in policies)
        and len(set(policies)) == len(policies),
        "invalid impact policy",
    )
    if "scenario" not in spec:
        require(
            not limits and not set(policies) & {"outputs", "timing", "uncovered", "default_inputs"},
            "a replay policy needs a scenario",
        )
    suite = case_path(root, spec, "regression_suite") if "regression_suite" in spec else None
    return previous, current, limits, set(policies), suite


def categories(changes, impact, observed):
    flags = set()
    for row in changes:
        section, field = row["section"], row["field"].lower()
        if section == "calibration":
            flags.add("calibration")
        elif section == "script":
            flags.add("scripts")
        elif section == "dbc":
            flags.add("can")
        else:
            flags.add("project")
        # Script and DBC fields hold filenames. Tag names are also user text.
        if section in {"project", "component"} and not field.startswith("usertag."):
            key = field.rsplit(".", 1)[-1]
            if key in {
                "security",
                "access",
                "accesslevel",
                "permission",
                "permissions",
                "readsecurity",
                "writesecurity",
                "securitylevel",
                "readaccess",
                "writeaccess",
            }:
                flags.add("permissions")
            if key in {
                "selectedtrigger",
                "trigger",
                "rate",
                "ratehz",
                "frequency",
                "calculationrate",
            }:
                flags.add("triggers")
    if impact["unmapped"]:
        flags.add("unmapped")
    if observed:
        if observed["channels"]:
            flags.add("outputs")
        if observed["can_events"]:
            flags.add("can")
        if observed["schedule_changed"]:
            flags.add("timing")
        if observed["defaulted"]:
            flags.add("default_inputs")
        if observed["coverage"] and observed["coverage"]["uncovered"]:
            flags.add("uncovered")
    return flags


def priority(suite, current, changes, impact, observed, flags):
    root, cases = load_suite(suite)
    channels = set(impact["channels"])
    if observed:
        channels.update(row["path"] for row in observed["channels"])
    conservative = bool(
        flags & {"project", "unmapped", "scripts", "timing", "can"}
        or any(c["change"] != "changed" or c["field"] != "Parameter.Value" for c in changes)
        or not channels
    )
    first = []
    for index, case in enumerate(cases, 1):
        require(isinstance(case, dict), "invalid regression case")
        if (
            conservative
            or case.get("can")
            or not case.get("channels")
            or case_path(root, case, "project") != current["project"]
            or channels.intersection(case["channels"])
        ):
            first.append(index)
    return {
        "suite_sha256": hashlib.sha256(suite.read_bytes()).hexdigest(),
        "priority": first,
        "total": len(cases),
        "conservative": conservative,
    }


def review(args):
    base, project, limits, policies, suite = settings(args.spec)
    with tempfile.TemporaryDirectory() as temporary:
        root = Path(temporary)
        previous, current = isolate(base, root / "base"), isolate(project, root / "project")
        changes, engine = compare(args.project_bin, previous, current)
        if b"--impact" not in capabilities(args.visualiser_bin) or (
            "scenario" in project and b"--strict-inputs" not in capabilities(args.eval_bin)
        ):
            for paths in (previous, current):
                prepare_legacy_snapshot(paths["project"])
        graphs = [
            graph(args.visualiser_bin, paths, root / f"graph-{index}.json")
            for index, paths in enumerate((previous, current))
        ]
        impact = affected(changes, graphs)
        observed = None
        if "scenario" in project:
            _, scenario = load_scenario(project["scenario"])
            old = run(args, previous, scenario, previous["project"].parent)
            new = run(args, current, scenario, current["project"].parent)
            observed = observations(old, new, limits)
            require(
                "default_inputs" not in policies or observed["defaulted"] is not None,
                "default input policy requires input diagnostics",
            )
            require(
                "uncovered" not in policies or observed["coverage"] is not None,
                "coverage policy requires execution coverage",
            )
    flags = categories(changes, impact, observed)
    failures = flags & policies
    if observed and observed["violations"]:
        failures.add("limits")
    if observed and not observed["same_time_grid"] and policies & {"outputs", "can"}:
        failures.add("timing")
    report = {
        "version": 1,
        "kind": "impact",
        "comparison": engine,
        "changes": changes,
        "affected": impact,
        "risks": sorted(flags),
        "failures": sorted(failures),
    }
    if observed is not None:
        report["observed"] = observed
    if suite:
        report["regression"] = priority(suite, project, changes, impact, observed, flags)
    return report


def summary(report):
    impact, observed = report["affected"], report.get("observed")
    yield f"- Changed fields and sources: {len(report['changes'])}"
    yield (
        f"- Reachable functions: {len(impact['functions'])}. Channels: {len(impact['channels'])}. "
        f"Unmapped paths: {len(impact['unmapped'])}."
    )
    if observed:
        if observed["same_time_grid"]:
            yield (
                f"- Changed channels: {len(observed['channels'])}. "
                f"CAN event differences: {len(observed['can_events'])}."
            )
        else:
            yield "- Different sample clocks. Channel deltas are unavailable."
        if observed["defaulted"] is None:
            yield "- The evaluator did not distinguish supplied and defaulted inputs."
        else:
            yield f"- Defaulted inputs: {len(observed['defaulted'])}."
        coverage = observed["coverage"]
        if coverage:
            yield f"- Decision outcomes: {coverage['covered_outcomes']} of {coverage['total_outcomes']}."
        else:
            yield "- The evaluator did not report decision coverage."
        yield f"- Channel limit violations: {len(observed['violations'])}."
    else:
        yield "- Static review only. No scenario was supplied."
    if "regression" in report:
        plan = report["regression"]
        yield f"- Priority regression cases: {len(plan['priority'])} of {plan['total']}."
    yield "- Review areas: " + (", ".join(report["risks"]) or "none")
    yield "- Failed policies: " + (", ".join(report["failures"]) or "none")


def markdown(report):
    def cell(value):
        escaped = html.escape(json.dumps(value, ensure_ascii=False)).replace("|", "&#124;")
        return "<code>" + escaped.replace("`", "&#96;") + "</code>"

    rows = [
        "# Firmware change review",
        "",
        *summary(report),
        "",
        "## Changes",
        "",
        "| Path | Field | Cell | Before | After |",
        "| --- | --- | --- | --- | --- |",
    ]
    for row in report["changes"]:
        rows.append(
            "| "
            + " | ".join(cell(row[k]) for k in ("path", "field", "site", "before", "after"))
            + " |"
        )
    rows += ["", "## Downstream dependencies", ""]
    for key, names in report["affected"].items():
        if names:
            rows.append(f"- {key.capitalize()} " + ", ".join(cell(n) for n in names))
    observed = report.get("observed")
    if observed and observed["same_time_grid"]:
        rows += [
            "",
            "## Observed changes",
            "",
            "| Channel | First tick | Before | After | Ticks | Largest absolute delta |",
            "| --- | --- | --- | --- | --- | --- |",
        ]
        for row in observed["channels"]:
            rows.append(
                "| "
                + " | ".join(
                    cell(row[k])
                    for k in (
                        "path",
                        "first_tick",
                        "before",
                        "after",
                        "changed_ticks",
                        "max_abs_delta",
                    )
                )
                + " |"
            )
        for issue in observed["violations"]:
            rows.append("- Limit violation " + cell(issue))
    return "\n".join(rows) + "\n"


def main():
    parser = Parser(prog="check-impact.py", description=__doc__, allow_abbrev=False)
    parser.add_argument("spec", type=Path, help="local impact review TOML")
    parser.add_argument("--project-bin", default="m1-project")
    parser.add_argument("--visualiser-bin", default="m1-visualiser")
    parser.add_argument("--eval-bin", default="m1-eval")
    parser.add_argument("--report", type=Path, help="new private .json report")
    parser.add_argument("--markdown", type=Path, help="new private .md report")
    args = parser.parse_args()
    args.details = False
    try:
        for file, suffix in ((args.report, ".json"), (args.markdown, ".md")):
            require(
                file is None
                or (file.suffix.lower() == suffix and not file.exists() and not file.is_symlink()),
                "choose a new private report file",
            )
        report = review(args)
        if args.report:
            write_new(args.report, report)
        if args.markdown:
            write_text(args.markdown, markdown(report))
        print("## Firmware impact\n")
        print("\n".join(summary(report)))
        return int(bool(report["failures"]))
    except Invalid as error:
        print(f"Invalid impact review ({error})")
    except (ValueError, TypeError, OSError, KeyError, IndexError, OverflowError, RuntimeError):
        print("Invalid impact review (check inputs, tools and output paths)")
    return 2


if __name__ == "__main__":
    sys.exit(main())
