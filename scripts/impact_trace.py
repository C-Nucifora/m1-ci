"""Separate static dependencies from differences observed during a paired run."""

import math
import subprocess
from collections import defaultdict, deque
from itertools import zip_longest

from eval_common import can_events, clock, evaluate, number, read_json, require
from scenario_inputs import capabilities


def graph(binary, paths, output):
    command = [binary, "--project", paths["project"], "--format", "json", "--out", output]
    if "config" in paths:
        command.extend(["--config", paths["config"]])
    result = subprocess.run(command, capture_output=True, check=False)
    require(result.returncode == 0, "could not build project graph")
    data = read_json(output.read_bytes())
    nodes = {n["id"]: n["path"] for n in data["nodes"]}
    require(
        nodes and len(nodes) == len(data["nodes"]) and len(set(nodes.values())) == len(nodes),
        "missing or ambiguous graph nodes",
    )
    kinds = {n["path"]: n["kind"] for n in data["nodes"]}
    edges = []
    for edge in data["edges"]:
        edges.append((nodes[edge["from"]], nodes[edge["to"]], edge["kind"]))
    return kinds, edges


def affected(changes, graphs):
    # Walk both revisions. Removing a writer must still reach its old readers.
    kinds = defaultdict(set)
    outgoing, parents, clocks = defaultdict(set), defaultdict(set), defaultdict(set)
    for nodes, edges in graphs:
        for name, kind in nodes.items():
            kinds[name].add(kind)
        for source, target, kind in edges:
            if kind == "data_flow":
                outgoing[source].add(target)
            elif kind == "table_axis":
                outgoing[source].add(target)
                outgoing[target].add(source)
            elif kind == "hierarchy":
                parents[target].add(source)
            elif kind == "schedule":
                clocks[target].add(source)
    pending = deque()
    unknown = set()
    for change in changes:
        name = change["path"]
        if name in kinds:
            pending.append(name)
        else:
            unknown.add(name)
    reached = set()
    while pending:
        name = pending.popleft()
        if name not in reached:
            reached.add(name)
            pending.extend(outgoing[name] - reached)
    groups, seen = set(), set()
    pending.extend(reached)
    while pending:
        name = pending.popleft()
        if name not in seen:
            seen.add(name)
            groups.update(parents[name])
            pending.extend(parents[name] - seen)
    return {
        "channels": sorted(name for name in reached if "channel" in kinds[name]),
        "functions": sorted(name for name in reached if "function" in kinds[name]),
        "groups": sorted(groups | {name for name in reached if "group" in kinds[name]}),
        "clocks": sorted({clock for name in reached for clock in clocks[name]}),
        "unmapped": sorted(unknown),
    }


def run(args, paths, scenario, folder):
    coverage = (
        folder / "coverage.json" if b"--execution-coverage" in capabilities(args.eval_bin) else None
    )
    trace = evaluate(args, paths, scenario, coverage=coverage, isolated=True)
    clock(trace, scenario)
    require(isinstance(trace["channels"], dict), "invalid channel map")
    for samples in trace["channels"].values():
        require(
            isinstance(samples, list) and len(samples) == len(trace["time"]),
            "sparse trace needs an aligned evaluator",
        )
    trace["can"] = can_events(trace.get("can", []), trace["time"], False)
    if coverage:
        report = read_json(coverage.read_bytes())
        require(report["schema_version"] == 1, "unsupported execution coverage")
        uncovered = []
        total, covered = 0, 0
        for script, data in report["scripts"].items():
            for decision in data["decisions"]:
                for outcome in ("true", "false"):
                    count = decision[outcome + "_count"]
                    require(type(count) is int and count >= 0, "invalid decision count")
                    total += 1
                    if count:
                        covered += 1
                    else:
                        uncovered.append(
                            {
                                "script": script,
                                "line": decision["line"],
                                "column": decision["column"],
                                "outcome": outcome,
                            }
                        )
        require(
            (total, covered) == (report["total_outcomes"], report["covered_outcomes"]),
            "inconsistent coverage totals",
        )
        trace["coverage"] = {
            "covered_outcomes": covered,
            "total_outcomes": total,
            "uncovered": uncovered,
        }
    return trace


def different(before, after):
    if number(before) and number(after):
        return before != after
    return type(before) is not type(after) or before != after


def measure(path, before, after, limit):
    count = len(after["time"])
    old, new = before["channels"].get(path), after["channels"].get(path)
    old_sources = before.get("channel_sources", {}).get(path)
    new_sources = after.get("channel_sources", {}).get(path)
    first, changed, delta = None, 0, None
    violation = None
    for tick in range(count):
        a, b = old[tick] if old else None, new[tick] if new else None
        origin_a = old_sources[tick] if old_sources else None
        origin_b = new_sources[tick] if new_sources else None
        if old is None or new is None or different(a, b) or origin_a != origin_b:
            if first is None:
                first = {
                    "path": path,
                    "first_tick": tick,
                    "before": a,
                    "after": b,
                    "before_source": origin_a,
                    "after_source": origin_b,
                }
            changed += 1
        if number(a) and number(b):
            diff = abs(a - b)
            require(math.isfinite(diff), "unrepresentable sample delta")
            delta = diff if delta is None else max(delta, diff)
        else:
            diff = None
        if limit and violation is None:
            if not number(b) or ("max_abs_delta" in limit and diff is None):
                violation = "missing numeric sample"
            elif "min" in limit and b < limit["min"]:
                violation = "min"
            elif "max" in limit and b > limit["max"]:
                violation = "max"
            elif "max_abs_delta" in limit and diff > limit["max_abs_delta"]:
                violation = "max_abs_delta"
            if violation:
                violation = {"path": path, "tick": tick, "rule": violation, "before": a, "after": b}
    if first is not None:
        first.update(changed_ticks=changed, max_abs_delta=delta)
    return first, violation


def observations(before, after, limits):
    names = before["channels"].keys() | after["channels"].keys()
    require(limits.keys() <= names, "a channel limit did not match either trace")
    channels, violations = [], []
    comparable = before["time"] == after["time"]
    if comparable:
        for name in sorted(names):
            change, violation = measure(name, before, after, limits.get(name))
            if change:
                channels.append(change)
            if violation:
                violations.append(violation)
    elif limits:
        violations.append({"rule": "time grid changed"})
    frames = []
    for index, (old, new) in enumerate(zip_longest(before["can"], after["can"])):
        if old != new:
            frames.append({"index": index, "before": old, "after": new})
    # Legacy external contains explicit seeds as well as substituted values.
    defaulted = after.get("input_diagnostics", {}).get("defaulted")
    require(defaulted is None or isinstance(defaulted, list), "invalid input diagnostics")
    return {
        "same_time_grid": comparable,
        "ticks": len(after["time"]),
        "channels": channels,
        "can_events": frames,
        "violations": violations,
        "defaulted": defaulted,
        "schedule_changed": (
            not comparable or before.get("schedule_plan") != after.get("schedule_plan")
        ),
        "coverage": after.get("coverage"),
        "base_coverage": before.get("coverage"),
    }
