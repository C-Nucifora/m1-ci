# m1-ci

Reusable GitHub Actions workflows for [MoTeC M1](https://www.motec.com.au/)
script projects. Zero config — reference the workflow from your project and it
format-checks, lints, and type-checks every `.m1scr` with the
[M1 toolchain](https://github.com/C-Nucifora/m1-tools) on each push and pull
request.

## Usage

Add `.github/workflows/m1.yml` to your M1 project, pinning the
[latest release](https://github.com/C-Nucifora/m1-ci/releases):

```yaml
name: M1

on:
  push:
  pull_request:

jobs:
  check:
    uses: C-Nucifora/m1-ci/.github/workflows/check.yml@vX.Y.Z
    with:
      scripts-path: Scripts
      project-file: Project.m1prj
```

A ready-to-copy version lives in [`examples/check.yml`](examples/check.yml).

### Run the same checks locally

Add this checkout's `bin` directory to your `PATH`. From your firmware
project, run `m1 install` to cache the pinned tools and `m1 doctor` to
check their versions offline. Then run `m1 check --project Project.m1prj`.
The [command guide](docs/cli.md) covers setup, supported platforms and
individual checks. The command is available in this revision of m1-ci.

## What it runs

Each check is its **own job**, so they run in parallel and report
independently — one PR can show *Format ✗ / Lint ✓ / Type check ✗* at once
instead of revealing failures one at a time:

| Check (job) | Tool | Fails when… |
|-------------|------|-------------|
| Format check | `m1-fmt --check` | a script is not canonically formatted |
| Lint | `m1-lint` | an error-severity lint fires (or a syntax error) |
| Type check | `m1-typecheck` | an error-severity type diagnostic fires |
| Project validation | `m1-project validate` | an error-level structural finding in `Project.m1prj` (skips silently when no project file exists) |
| DBC export check (opt-in, `run-can-export-check`) | `m1-can export --check` | a committed `.dbc` export has gone stale against its `.m1dbc` source (no-op when `m1-tools.toml` has no `[dbc]` section) |
| [Virtual CAN](#virtual-can) (opt-in, `can-suite`) | `m1-eval` | a case cannot run, or the observed frames, timing or channel samples differ from the suite |
| [CAN traffic budgets](#can-traffic-budgets) (opt-in, `can-load-suite`) | `m1-can` and `m1-eval` | a schedule is incomplete, traffic exceeds a bus budget or transmissions miss their intervals |
| [Firmware impact](#firmware-impact) (opt-in, `impact-file`) | `m1-project`, `m1-visualiser` and `m1-eval` | a changed output exceeds a limit, a selected policy fails or a comparison cannot run |
| [Simulation regression](#simulation-regression) (opt-in, `regression-suite`) | `m1-eval` | a run differs from its reviewed reference or the check cannot reproduce the inputs |
| [M1 Sim conformance](#m1-sim-conformance) (opt-in, `conformance-suite`) | `m1-eval` | a fixture lacks M1 Sim provenance or a capture fails verification |
| [Firmware release manifest](#firmware-release-manifest) (opt-in, `release-file`) | `m1 release verify` | the listed files, metadata or tool pins differ from the reviewed manifest |
| [Timed responses and faults](#timed-responses-and-faults) (opt-in, `scenario-suite`) | `m1-eval` | an output misses a deadline, a trigger never occurs, a fault changes no input or a CAN transmission misses its schedule |
| [CAN interface compatibility](#can-interface-compatibility) (opt-in, `can-interface`) | Bundled CAN inventory | a DBC frame or signal differs from the reviewed interface, or the checker cannot establish the layout |
| [CAN receive budgets](#can-receive-budgets) (opt-in, `can-budget`) | Bundled CAN inventory | a source count exceeds its limit, the target has no budget or the checker cannot establish a required count |
| [Calibration coverage](#calibration-coverage) (opt-in, `calibration-file`) | `m1-cfg-export` | the XML or optional schema check fails, or a required parameter is missing |

The simulation, CAN inventory and calibration checks require a revision
newer than `v0.37.1`. To try a development revision on GitHub,
pin `uses` and `m1-ci-ref` to the same commit. For a fork, set `m1-ci-repo`
to its owner and repository. Pin pre-commit's `rev` to that commit too.

Script diagnostics appear on the affected pull request lines. The simulation
and CAN inventory jobs write results to the job summary. GitHub can display
workflow input paths, so keep sensitive names out of those paths.
If a `parameters.m1cfg` sits beside your `Project.m1prj`, the
type checker auto-discovers it, so the type check is parameter-type-aware
with no extra configuration.

For repositories with several projects, leave `project-file` empty. The
workflow validates every selected descriptor and runs one type check per
project, including separate SARIF runs. The nearest `Project.m1prj` owns
each script. An explicit `project-file` excludes nested projects and
rejects scripts owned by a different sibling. See the
[local and matrix examples](docs/cli.md#check-several-projects).

Notable inputs (see [`check.yml`](.github/workflows/check.yml) for the full
list and current defaults): `fail-on-warning` to also fail on
warning-severity diagnostics (honoured by every check, `m1-fmt` included),
`sarif-upload` to send lint and type findings to GitHub code scanning,
`changed-files-only` to run the fmt
and lint gates on just the PR's changed scripts, `lint-baseline` to gate on
only *new* lint findings (the incremental-adoption path, below), per-check
`run-*` switches, and per-tool version overrides.

### Workflow permissions

With this revision, the checks run with `contents: read`. Older revisions
including `v0.37.1` can reject an explicitly read-only caller even when
uploads are disabled.

To publish findings to GitHub code scanning, enable `sarif-upload` and
grant these permissions on the calling job. Only the upload jobs inherit
the caller's token permissions. Give the caller just the scopes it needs.

```yaml
jobs:
  check:
    permissions:
      contents: read
      security-events: write
    uses: C-Nucifora/m1-ci/.github/workflows/check.yml@vX.Y.Z
    with:
      sarif-upload: true
```

Each enabled tool gets its own upload job alongside the diagnostic check.
Findings can still reach code scanning when a check fails. Each upload
uses the full project, even with `changed-files-only`. A partial upload
could incorrectly close alerts on unchanged files.

### Turning the lint gate on for an existing project

A project with pre-existing lint findings can adopt the gate without first
reaching zero: snapshot the current findings into a baseline once, commit it,
and the Lint check then reports only **new** findings.

```sh
# from your project root, with the pinned m1-lint installed
m1-lint --write-baseline .m1lint-baseline.json Scripts/*.m1scr
git add .m1lint-baseline.json
```

Then point the workflow at it:

```yaml
with:
  scripts-path: Scripts
  lint-baseline: .m1lint-baseline.json
```

The baseline is applied to both the lint gate and the SARIF render, so
suppressed pre-existing findings don't resurface as code-scanning alerts.
Shrink the baseline as you fix the backlog.

## Virtual CAN

Use a scenario to inject frames into M1 scripts, then check which frames
the scripts consume and send. Run the two synthetic projects from this
checkout with Python 3.11 or newer and an authenticated GitHub CLI.

```sh
./hooks/m1-can-simulate examples/virtual-can/suite.toml
./hooks/m1-can-simulate examples/virtual-can-dbc/suite.toml
```

The [repeater](examples/virtual-can/README.md) checks filtering, silence
and recovery after a short frame. The [DBC thermometer](examples/virtual-can-dbc/suite.toml)
decodes a temperature and checks the signed, little-endian reply byte for
byte. The evaluator runs offline without a CAN interface. Keep bench tests
for electrical faults, arbitration and ECU timing.

To enable the separate GitHub Actions job, pass the path to your suite in
the caller's checkout. Omit it to skip the job and evaluator install.

```yaml
with:
  can-suite: checks/can/suite.toml
```

The job writes a short result per case to the log and job summary. It
doesn't upload trace files. Keep project data and scenarios in your own
repository. Use `--details` only for local debugging since it prints values
and evaluator diagnostics. See the [suite guide](examples/virtual-can/README.md)
for the file format and exit codes.

## Firmware impact

Set `impact-file` to a [review TOML](examples/impact/review.toml) in your
checkout. The job traces changed parameters, table cells and scripts to
the functions and channels they can affect. Add a scenario to measure
the first changed tick and the largest difference on each channel.
CI prints counts and review categories. Names, values and raw traces
stay on the runner.

```sh
m1 test impact examples/impact/review.toml
```

See the [impact guide](examples/impact/README.md) for private reports,
range checks, decision coverage and regression ordering.

## Simulation regression

Record a known good revision locally, review its results and run future
changes against the same inputs. The [example suite](examples/regression/suite.toml)
checks a controller output at 100 Hz and the CAN repeater's samples and
ordered frames. Run it from this checkout with Python 3.11 or newer and
an authenticated GitHub CLI.

```sh
./hooks/m1-regression examples/regression/suite.toml
```

Point the job at a suite in your project. Paths inside the suite are
relative to the suite file. Each case selects its own project.

```yaml
with:
  regression-suite: checks/regression/suite.toml
```

Use `--record` locally with fresh reference filenames. Review the sample
and frame changes before replacing an approved file. CI and pre-commit
only compare. They report the first difference per case by index and
continue through the suite. Numeric tolerances default to zero. Times and
CAN frames must match exactly.

References contain channel names, samples and any selected CAN traffic.
Keep them with the project you tested. The job uploads no traces. Use
`--details` in a private terminal for values and evaluator diagnostics.
The [regression guide](examples/regression/README.md) covers tolerances,
input changes and how to review an update.

## Timed responses and faults

Check how long firmware takes to react when a sensor stops sending frames.
The [example suite](examples/scenarios/suite.toml) drops three readings,
checks that the controller clears its valid flag within 20 ms of the first
miss and verifies recovery after two fresh readings. A separate rule
checks that the controller sends a status frame every 10 ms throughout.

```sh
./hooks/m1-scenario examples/scenarios/suite.toml
```

```yaml
with:
  scenario-suite: checks/scenarios/suite.toml
```

Use Python 3.11 or newer and an authenticated GitHub CLI for the hook.
The [scenario guide](examples/scenarios/README.md) covers response deadlines,
hold times, periodic CAN traffic and the five ways to change simulated inputs.
The job runs each case offline and reports failed rules by number.

## M1 Sim conformance

Use `conformance-suite` for an authorised set of reference captures.
The job runs each fixture separately. Every case must declare M1 Sim
provenance and pass the evaluator's input and numerical checks. A reviewer
must still confirm the origin of the values. Keep restricted captures on
authorised machines and use the local hook if CI cannot access them.

```yaml
with:
  scripts-path: firmware/Scripts
  project-file: firmware/Project.m1prj
  conformance-suite: checks/conformance/suite.toml
  sarif-upload: false
```

Keep the capture directory separate from the script directory. Format
diffs, diagnostic messages and code scanning can expose source and paths.
The workflow checks for overlap before running these jobs. For a capture
check alone, disable `run-fmt`, `run-lint`, `run-typecheck` and
`run-project-validate`.

The [capture guide](examples/conformance/README.md) includes a synthetic
example for testing the runner. The gate rejects that example. For projects
with CAN databases, include their SHA-256 hashes in the suite. The gate
checks every `.m1dbc` file before replay.

## Firmware release manifest

List the firmware, calibration, DBCs or test evidence in a release TOML.
Run `m1 release build releases/candidate/release.toml` locally, then review
the new `manifest.json` beside it. The job verifies the approved manifest
without creating, replacing or publishing any files.

```yaml
with:
  release-file: releases/candidate/release.toml
```

The manifest records the tool versions in this checkout's `tools.env`.
Workflow overrides do not change those pins. Use the same m1-ci revision
for both steps. Protect the approved manifest independently. Matching
digests establish file identity. They cannot identify the builder or prove
that a test passed. See the [release example](examples/firmware-release/README.md).

## CAN interface compatibility

Catch a changed CAN identifier, bit layout or conversion factor before
another device starts interpreting the same bytes differently. Use
`project-file` to select the project and `can-interface` to supply a
reviewed description of its DBC frames and signals.

```yaml
with:
  project-file: Project.m1prj
  can-interface: checks/can/interface.toml
```

Try the [thermometer interface](examples/can-interface/interface.toml)
with Rust 1.88 or newer, Cargo and a C compiler.

```sh
./hooks/m1-can-interface --project examples/virtual-can-dbc/Project.m1prj \
  --interface examples/can-interface/interface.toml
```

Use `--record` locally to create a new manifest. Review it before committing
it to the project. The [interface guide](examples/can-interface/README.md)
lists the fields and explains the literal bus requirement. Use a scenario
to check transmit timing or exercise raw `CanComms` calls.

## CAN receive budgets

Use `project-file` to select a project and `can-budget` to set limits for
its `TargetHardware`. The job checks the full project directory even when
`changed-files-only` is on. Omit `can-budget` to skip the job and its build.

```yaml
with:
  project-file: Project.m1prj
  can-budget: checks/can/budget.toml
```

The [example budget](examples/can-inventory/budget.toml) matches the
synthetic repeater. Try it with Rust 1.88 or newer, Cargo and a C compiler.

```sh
./hooks/m1-can-budget --project examples/virtual-can/Project.m1prj \
  --budget examples/can-inventory/budget.toml
```

Set a maximum and an optional warning threshold per target or bus for raw
receive opens, buffered sites, unresolved filters and DBC RX definitions.
Warnings annotate the run. To block on warnings, set `fail-on-warning: true`
in CI and add `--fail-on-warning` to the hook.

There are no built-in ECU limits. A site may run many times or never run.
Measure actual allocation on the target. The [inventory guide](examples/can-inventory/README.md)
explains how to count first, set a budget and handle unknown buses. The
default report shows counts and thresholds. Use `--details` locally for
target names, bus numbers and source locations.

## CAN traffic budgets

Use a traffic suite to check what fits on each bus. The
[synthetic thermometer](examples/can-load/README.md) schedules a request and
reply at 100 Hz and compares the plan with a simulation.

```sh
./bin/m1 test can-load examples/can-load/suite.toml
```

```yaml
with:
  can-load-suite: checks/can/suite.toml
```

Set your own thresholds for scheduled load, simulated averages, bursts,
transmit timing, queueing and buffered receive drops. CI prints counts.
Use `--report local.json` for a private breakdown by bus and message.

## Calibration coverage

Supply both paths to check a calibration against a specific project. This
job uses the exporter from the pinned `m1-typecheck` release. It reports
how many project parameters the calibration omits. Partial calibrations
pass unless you set `require-all-parameters: true`.

```yaml
with:
  project-file: Project.m1prj
  calibration-file: parameters.m1cfg
  # calibration-schema: checks/calibration.xsd
  # require-all-parameters: true
```

The optional XSD must be a trusted local file. The job reports counts and
keeps the schema and calibration on the runner. GitHub can display the input
paths. See the [calibration example](examples/calibration-check/README.md)
for the local command and known limits.

## One pin, one toolchain

Each m1-ci release pins the tool versions in [`tools.env`](tools.env).
Keep the workflow and [pre-commit](https://pre-commit.com) hooks on the
same tag to use the same versions locally and in CI.

Setting `tools-version: latest` in CI overrides the pins for downloaded
tools. The CAN budget and interface checks build the bundled inventory from
its [Cargo lockfile](examples/can-inventory/Cargo.lock).

Add the hooks you need to `.pre-commit-config.yaml`.

```yaml
repos:
  - repo: https://github.com/C-Nucifora/m1-ci
    rev: vX.Y.Z          # same tag as `uses: …@vX.Y.Z` in your workflow
    hooks:
      - id: m1-fmt
      - id: m1-lint
      - id: m1-typecheck
      - id: m1-project-validate
      - id: m1-can-export-check
      # Enable the optional checks that apply to your project.
      # - id: m1-can-simulate
      #   args: [checks/can/suite.toml]
      # - id: m1-regression
      #   args: [checks/regression/suite.toml]
      # - id: m1-scenario
      #   args: [checks/scenarios/suite.toml]
      # - id: m1-conformance
      #   args: [checks/conformance/suite.toml]
      # - id: m1-release-verify
      #   args: [releases/candidate/release.toml]
      # - id: m1-can-interface
      #   args: [--project, Project.m1prj, --interface, checks/can/interface.toml]
      # - id: m1-can-load
      #   args: [checks/can/suite.toml]
      # - id: m1-can-budget
      #   args: [--project, Project.m1prj, --budget, checks/can/budget.toml]
      # - id: m1-calibration-check
      #   args: [Project.m1prj, parameters.m1cfg]
```

| Hook | Runs | Triggers on |
|------|------|-------------|
| `m1-fmt` | `m1-fmt --check` | `*.m1scr` |
| `m1-lint` | `m1-lint` | `*.m1scr` |
| `m1-typecheck` | `m1-typecheck` | `*.m1scr` |
| `m1-project-validate` | `m1-project validate --project` | `Project.m1prj` |
| `m1-can-export-check` | `m1-can export --check` | `*.m1dbc`, `*.dbc`, `m1-tools.toml` |
| `m1-can-simulate` | Runs the suite in `args` with `m1-eval` | Every commit when enabled, including deletions |
| `m1-impact` | Reviews the comparison in `args` and enforces its policies | Every commit when enabled, including deletions |
| `m1-regression` | Compares the suite in `args` with reviewed samples and optional CAN traffic | Every commit when enabled, including deletions |
| `m1-scenario` | Tests timed responses, simulated faults and CAN transmit periods | Every commit when enabled, including deletions |
| `m1-conformance` | Checks each capture in the supplied suite | Every commit when enabled, including deletions |
| `m1-release-verify` | Verifies the local release manifest and listed files | Every commit when enabled, including deletions |
| `m1-can-interface` | Compares DBC frames and signals with the reviewed manifest in `args` | Every commit when enabled, including deletions |
| `m1-can-load` | Checks scheduled and simulated traffic in the suite in `args` | Every commit when enabled, including deletions |
| `m1-can-budget` | Checks the project and budget in `args` | Every commit when enabled, including deletions |
| `m1-calibration-check` | Checks the project and calibration in `args` | Every commit when enabled, including deletions |

`m1-can-export-check` catches a `.m1dbc` edited without regenerating its
committed Vector `.dbc` export. It passes no filenames: the run is whole-config,
driven by the `[dbc]` section of the `m1-tools.toml` found by walking up from
the working directory, and `--check` writes nothing into your tree (it
generates into a temp dir and compares). Exit codes mirror the CLI — `0` in
sync, `1` an export is stale (run `m1-can export` and commit), `2` the config
or a file could not be read. A repo whose `m1-tools.toml` has no `[dbc]`
section — or that has no `m1-tools.toml` at all — is a **clean no-op**, so the
hook is safe to enable everywhere, including in repos that ship no CAN
databases.

Hooks cache prebuilt binaries in `~/.cache/m1-ci/bin`. The installer
checks the tool name and version on cache hits, downloads and source builds.
If a cached binary reports the wrong version, move it out of the cache and
run `m1 install` again. If a release has no binary for your platform or a
Linux evaluator needs a newer glibc, the installer builds the pinned tag
with Cargo and a C compiler.

The hook checks release downloads with `gh attestation verify`. Authenticate
the [GitHub CLI](https://cli.github.com) before installing tools. A missing
attestation on an older release produces a warning. A failed verification
stops the install. Without an authenticated CLI the hook refuses downloads
unless you explicitly set `M1_CI_ALLOW_UNVERIFIED=1`. That option prints a
warning and skips the provenance check. Use it only for a trusted source.

## Releasing

Bump [`VERSION`](VERSION) in a PR; on merge, `release.yml` cuts the matching
tag and GitHub Release. CI enforces that the workflow's tool-version defaults
match `tools.env` and that the self-referencing pins match `VERSION`, so the
pins can't drift from the release.

## License

GPL-3.0 — see [LICENSE](LICENSE).

## Trademark

Independent, community-built open-source tooling for the MoTeC® M1 script
language. Not affiliated with, authorised, or endorsed by MoTeC Pty Ltd.
"MoTeC" and "M1" are trademarks of MoTeC Pty Ltd.

## Project metadata normalization

The optional `m1-project-normalize` pre-commit hook requires Python 3.11 or
newer and Perl. It reads `[project-baseline]` and `[project-baseline.system]`
from `m1-tools.toml` as TOML. Pins must be nonempty strings. Invalid configuration
fails before any project files are changed. Locale values are XML-escaped;
product, file-format and firmware pins are checked without rewriting them.
