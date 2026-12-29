# Run M1 checks locally

Use the same m1-ci revision as your workflow and pre-commit configuration.
Keep the checkout together. [`bin/m1`](../bin/m1) reads the pins in
[`tools.env`](../tools.env) through the [hook installer](../hooks/lib.sh).
Use Bash 3.2 or newer. In Git Bash on Windows, keep LF line endings for
the scripts and `tools.env`.

From the m1-ci checkout, add its `bin` directory to this shell's `PATH`.
Try the bundled demo before switching to your project.

```sh
export PATH="$PWD/bin:$PATH"
m1 --version
m1 install fmt lint typecheck project
m1 doctor fmt lint typecheck project
m1 check tests/fixture
```

## Install and inspect tools

`m1 install` installs the full toolchain. To select a subset, pass any of
`fmt`, `lint`, `typecheck`, `project`, `can`, `eval` and `visualiser`. Full names such as
`m1-eval` also work. Commands that run a tool install it on first use.

The hooks download release assets with curl and check build provenance
with an authenticated GitHub CLI. Run `gh auth login` before installing.
The [hook verification rules](../README.md#one-pin-one-toolchain) also
apply here. When a prebuilt asset is unavailable, the installer builds
the pinned tag with Cargo. Source builds need Rust and a C compiler.

The cache defaults to `~/.cache/m1-ci/bin` and honours `XDG_CACHE_HOME`.
Set `M1_CI_CACHE` to use a different binary directory. Use a directory
you trust. The CLI and hooks run the executables in it. They check the
reported tool name and version before using a cached binary. If they
disagree with the pin, move the mismatched file out of the cache and run
`m1 install` again.

`m1 doctor` accepts the same tool names as `install`. It checks each
pinned cache entry with `--version` and exits 1 if a tool is missing,
cannot start or reports a different version. It never creates the cache,
downloads files or contacts GitHub. Use `m1 doctor eval` before going
offline. It also warns if `python3` lacks the TOML reader needed by
`m1 test`. `m1 --help` works with an empty cache. Tool help
such as `m1 can inspect --help` uses the cached binary when available.

## Check a project

Run these commands from your project root. The first is optional.

```sh
m1 init
m1 check
```

`m1 init [DIR]` creates `m1-tools.toml` in an existing directory. It sets
tab indentation and Allman braces under `[format]`. It refuses to replace
an existing file or symlink. Tool versions stay in m1-ci.

`m1 check [DIR]` searches the directory recursively for `.m1scr` files.
It skips Git metadata and the m1-ci checkout. It runs the format check,
lint and type check, then validates `Project.m1prj` in that directory.
It runs the remaining checks after a failure and leaves scripts unchanged.
Warnings alone pass. If the search finds another `Project.m1prj`, the
command stops before running any checks. Run it once per project or narrow
the script directory. This keeps captures and other revisions out of the
diagnostics for your working project.

Pass a project file to search its parent directory. To check a specific
script tree against that project, supply both paths. If a script belongs
to a different project, the command stops before running any checks, even
when the other project file sits above the selected directory.

```sh
m1 check "Revision 2/Project.m1prj"
m1 check "Revision 2/Scripts" --project "Revision 2/Project.m1prj"
```

Without a project file, the type checker uses its own discovery rules and
`m1 check` skips structural validation. If the directory contains a project
file but no scripts, it runs validation alone. The command exits 1 if a
check fails and 2 for invalid arguments or a directory with nothing to check.

### Check several projects

Use Python 3.9 or newer for project discovery, the typecheck hook and
`m1 check`. From a repository that contains several firmware revisions, run

```sh
m1 projects firmware
m1 check --all firmware
```

The first command prints a JSON object with an `include` list. Each entry
contains a `scripts-path` and `project-file` relative to the current directory.
The second command checks every selected script against its nearest project
and validates all selected descriptors. A failure in one project leaves the
remaining projects eligible for checking. The hook groups staged scripts
using the same rule. Project markers and extensions ignore ASCII case.

The pinned type checker searches below the project even when you select
one script. For each project, m1-ci gives it a temporary copy of the
descriptor, owned scripts and CAN databases. Nested revisions cannot hide
diagnostics in the parent. The copy is removed after the check. Checkers
that advertise `--whole-project` handle discovery themselves. Keep a full
local m1-ci checkout outside the firmware tree so those tools cannot pick
up sample databases. Both workflow type checks fetch only the helpers.

To show one status per project, use the JSON as a GitHub Actions matrix.
The discovery step needs a checkout of m1-ci alongside the firmware.
These steps assume it lives at `.m1-ci` and matches the reusable workflow.

```yaml
# Inside the discovery job
outputs:
  projects: ${{ steps.projects.outputs.matrix }}
steps:
  # Check out your firmware and m1-ci here.
  - id: projects
    run: echo "matrix=$(.m1-ci/bin/m1 projects firmware)" >> "$GITHUB_OUTPUT"
```

```yaml
# Inside the calling job
needs: discover
strategy:
  fail-fast: false
  matrix: ${{ fromJSON(needs.discover.outputs.projects) }}
# Use the same pinned check.yml as in your existing workflow.
with:
  scripts-path: ${{ matrix.scripts-path }}
  project-file: ${{ matrix.project-file }}
```

Type checking keeps all scripts from one project in a single invocation.
If an operating system rejects the argument list, the check stops with
a setup error. Shorten the checkout path or use a smaller selection.

## Test firmware

Suite hooks need Python 3.11 or newer and the pinned evaluator. Try the
synthetic suites from the m1-ci checkout.

```sh
m1 install eval
m1 test impact examples/impact/review.toml
m1 test regression examples/regression/suite.toml
m1 test scenario examples/scenarios/suite.toml
m1 test can examples/virtual-can/suite.toml
m1 test virtual-can examples/virtual-can-dbc/suite.toml
m1 test can-load examples/can-load/suite.toml
```

See the [regression](../examples/regression/README.md),
[scenario](../examples/scenarios/README.md) and
[virtual CAN](../examples/virtual-can/README.md) guides for suite formats.
`can` and `virtual-can` select the same hook. Add `--details` locally to
see values and diagnostics. For regression only, `--record` writes new
reference files for review. Choose unused filenames before recording.

The [impact review](../examples/impact/README.md) accepts `--report FILE.json`
and `--markdown FILE.md` to save private results. If the review names a
regression suite, run `m1 test regression SUITE.toml --impact FILE.json`
to run the affected cases first. Every case still runs.

The [CAN traffic suite](../examples/can-load/README.md) also uses `m1-can`.
Add `--fail-on-warning` to enforce warning thresholds or `--report FILE.json`
to write a new private load report.

To compare against M1 Sim, point the conformance hook at your own suite.

```sh
m1 test conformance checks/conformance/suite.toml
```

Each case needs an M1 Sim capture. The [synthetic example](../examples/conformance/suite.toml)
deliberately fails this check. The CLI accepts only a suite path for
conformance. No suite command accepts an evaluator override.

Suite runners exit 0 for a pass, 1 for a mismatch and 2 for invalid inputs
or a case that could not run.

### Replay a failure

Add `--failure-file` to a scenario, regression or CAN test to save the
first mismatch. Use a new filename in a private, ignored directory.

```sh
mkdir -p .local
m1 test scenario checks/suite.toml --workspace . --failure-file .local/m1-failure.json
```

The workspace defaults to the current directory. The suite, project,
scenario, optional calibration and report must be inside it. The report
contains relative paths, the one-based case index, a zero-based tick and
the mismatched values when available. Open it from the same workspace in
an editor with M1 replay support. For a fault case, keep the companion
`m1-failure.scenario.json` with it. That file contains the exact modified
inputs the evaluator ran. Replays use the current project and scripts.

Nothing is written on a pass. The runner refuses to replace existing
files. Neither the hooks nor the reusable workflow upload replays.
Treat both files as private firmware data.

## Verify a release

Use `m1 release build releases/candidate/release.toml` to create a private
`manifest.json` beside the TOML. Review that file, then run
`m1 release verify releases/candidate/release.toml` against the same inputs.
The [release example](../examples/firmware-release/README.md) shows how to
check the result and detect a change to a listed file.

## Run a tool directly

`m1 simulate` passes arguments to `m1-eval`. From the m1-ci checkout,
run the controller scenario and print its JSON trace.

```sh
m1 simulate --project examples/regression/Project.m1prj \
  --scenario examples/regression/scenario.toml
```

The other commands pass arguments and exit codes through to their
corresponding binaries. Use the tool's own flags to control writes.
For example, `m1 fmt --check` leaves the file untouched and `m1 fmt -i`
edits it in place.

```sh
m1 fmt --check "Scripts/Engine Update.m1scr"
m1 lint "Scripts/Engine Update.m1scr"
m1 typecheck --project Project.m1prj "Scripts/Engine Update.m1scr"
m1 project validate --project Project.m1prj
m1 can inspect --project Project.m1prj
```
