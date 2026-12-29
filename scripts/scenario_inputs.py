"""Validate evaluator bindings before a suite accepts a trace or records a reference."""

import subprocess
from collections import Counter
from functools import cache
from xml.etree import ElementTree

from eval_common import Invalid, read_json, require


@cache
def capabilities(binary):
    result = subprocess.run(
        [binary, "--help"],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        check=False,
    )
    require(result.returncode == 0, "could not identify tool capabilities")
    return set(result.stdout.split())


@cache
def features(binary):
    if b"--capabilities" not in capabilities(binary):
        return set()
    result = subprocess.run(
        [binary, "--capabilities"], stdin=subprocess.DEVNULL, capture_output=True, check=False
    )
    require(result.returncode == 0, "could not query evaluator features")
    report = read_json(result.stdout)
    require(
        isinstance(report, dict)
        and type(report.get("version")) is int
        and report["version"] == 1
        and isinstance(report.get("features"), list)
        and all(isinstance(key, str) for key in report["features"]),
        "unknown evaluator feature list",
    )
    return set(report["features"])


def check_scenario(binary, scenario):
    require(
        scenario.keys()
        <= {
            "mode",
            "target",
            "duration_s",
            "base_rate_hz",
            "initial_state",
            "inputs",
            "overrides",
            "io",
            "serial",
            "can",
            "allow_default_inputs",
            "simulation",
        },
        "unknown scenario field",
    )
    check_simulation(binary, scenario)


def check_simulation(binary, scenario):
    if "simulation" in scenario:
        settings = scenario["simulation"]
        require(
            isinstance(settings, dict)
            and settings
            and all(f"simulation.{key}" in features(binary) for key in settings),
            "the selected evaluator cannot verify these simulation settings",
        )


def scenario_bindings(scenario):
    simulation = scenario.get("simulation", {})
    require(isinstance(simulation, dict), "invalid simulation settings")
    for source, field, key, kind in (
        (scenario, "inputs", "channel", "input"),
        (scenario, "overrides", "channel", "override"),
        (scenario, "initial_state", "channel", "initial_state"),
        (simulation, "actuators", "feedback", "actuator_feedback"),
        (simulation, "actuators", "command", "actuator_command"),
        (simulation, "sensors", "channel", "sensor"),
    ):
        entries = source.get(field, [])
        require(isinstance(entries, list), f"invalid {field}")
        seen = set()
        for entry in entries:
            name = entry.get(key) if isinstance(entry, dict) else None
            require(isinstance(name, str) and name.strip(), f"invalid {kind} channel")
            require(kind == "actuator_command" or name not in seen, f"duplicate {kind} target")
            seen.add(name)
            yield kind, name


def legacy_targets(project, bindings, details):
    # v0.6.2 echoes even unknown input names into its output. Only accept
    # unambiguous scalar declarations we can verify in the project itself.
    if not bindings:
        return
    data = project.read_bytes()
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = data.decode("cp1252", errors="replace")
    try:
        document = ElementTree.fromstring(text)
    except ElementTree.ParseError:
        raise Invalid("cannot read project input declarations") from None
    root = document if document.tag == "Project" else document.find("Project")
    require(root is not None, "missing project root")
    nested = root.findall("./ComponentStream/List/Component")
    flat = root.findall("./Component")
    require(not (nested and flat), "ambiguous component lists")
    components = nested or flat
    counts = Counter(c.get("Name") for c in components)
    scalars = {
        c.get("Name")
        for c in components
        if c.get("Classname") in {"BuiltIn.Channel", "BuiltIn.Parameter", "BuiltIn.Constant"}
    }
    for kind, name in bindings:
        if counts[name] != 1 or name not in scalars:
            label = f"{kind} target {name!r}" if details else f"{kind} target"
            raise Invalid(
                f"unknown or ambiguous {label}, use exact trace paths for inputs and overrides "
                "or an evaluator with --strict-inputs for scoped names"
            )


def evaluator_options(args, project, scenario):
    check_scenario(args.eval_bin, scenario)
    bindings = list(scenario_bindings(scenario))
    flags = capabilities(args.eval_bin)
    options = []
    if b"--strict-inputs" in flags:
        options.append("--strict-inputs")
    else:
        legacy_targets(project, bindings, args.details)
    if b"--trace-format" in flags and b"aligned" in flags:
        options.extend(["--trace-format", "aligned"])
    return options, bindings


def check_bindings(trace, options, bindings):
    if "aligned" not in options:
        return
    require(trace.get("trace_version") == 2, "expected an aligned trace")
    diagnostics = trace.get("input_diagnostics")
    require(
        isinstance(diagnostics, dict)
        and diagnostics.get("unknown") == []
        and isinstance(diagnostics.get("bindings"), list),
        "missing or unresolved input bindings",
    )
    resolved = []
    for binding in diagnostics["bindings"]:
        require(
            isinstance(binding, dict)
            and isinstance(binding.get("path"), str)
            and binding["path"].strip(),
            "unresolved input binding",
        )
        resolved.append((binding.get("kind"), binding.get("name")))
    require(Counter(resolved) == Counter(bindings), "scenario bindings differ from the trace")
    channels = trace.get("channels")
    sources = trace.get("channel_sources")
    require(
        isinstance(channels, dict)
        and isinstance(sources, dict)
        and channels.keys() == sources.keys(),
        "missing channel sources",
    )
    for path, samples in channels.items():
        provenance = sources[path]
        require(
            isinstance(samples, list)
            and isinstance(provenance, list)
            and len(samples) == len(provenance) == len(trace["time"]),
            "incomplete aligned channel",
        )
        for sample, source in zip(samples, provenance):
            require(
                (sample is None and source is None)
                or (
                    sample is not None
                    and source in ("computed", "external", "held", "held_external")
                ),
                "invalid aligned sample provenance",
            )
