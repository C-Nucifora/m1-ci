# Compare a calculation with M1 Sim

The [hook](../../hooks/m1-conformance) replays a local suite with the
`m1-eval` release pinned in [tools.env](../../tools.env). Each case needs
its own authorised M1 Sim capture. A pass covers only the recorded project,
inputs, outputs and tolerances. Someone with access to the original export
must verify where the expected values came from.

## Run the public example

The [example](synthetic.toml) checks the runner with hand calculations.
At 100 Hz the [filter](project/Half%20Step.m1scr) moves halfway towards
its input each tick. Starting at zero, inputs of 12, 12 and -1 give
outputs of 6, 9 and 4. The second tick holds the first input. All three
results fit exactly in binary32, so the tolerance is zero.

From the m1-ci checkout, use Bash and Python 3.11 or newer. Keep LF line
endings in the example project so the file hashes match. The installer
uses an authenticated GitHub CLI to verify a new download.

```bash
(
  . ./hooks/lib.sh
  bin="$(ensure_tool m1-eval)"
  python3 -I -B scripts/check-conformance.py examples/conformance/suite.toml \
    --eval-bin "$bin" --synthetic
)
```

Only the standalone [runner](../../scripts/check-conformance.py) accepts
`--synthetic`. That mode requires `kind = "synthetic"` in every fixture
and reports no M1 Sim evidence. The command below **must exit 1**.

```sh
./hooks/m1-conformance examples/conformance/suite.toml
```

## Prepare a private suite

Keep the suite, fixtures and project files together on an authorised
machine. Give each distinct TOML or JSON fixture one entry in the
[suite](suite.toml). Use `fixture` for the path to each capture.

```toml
[[case]]
fixture = "captures/startup.toml"

[[case]]
fixture = "captures/step response.json"
```

The runner resolves fixture paths from the suite directory and
`project.root` from the fixture directory. For example, a capture in
`captures/` can use `root = "../project"` for a sibling project inside
the suite. Use relative paths with forward slashes. Keep every input
under the suite directory and avoid symlinks. The descriptor, optional
calibration and manifest paths are relative to `project.root`.

The runner copies each fixture and its verified inputs to a private
temporary directory, preserving their bytes and relative paths. It
checks the SHA-256 of every copy against the manifest before replay.
Include every script and database below the descriptor directory, except
those under `.git` or another `Project.m1prj`. The runner rejects links,
repeated paths, duplicate script filenames and missing or extra inputs.

If the fixture uses `[simulation]`, the evaluator must report support
for each requested model. An unsupported model stops that case before
replay.

### Include CAN databases

The pinned evaluator loads `.m1dbc` files but rejects them in
`project.files`. For each case with CAN databases, include a `[case.dbc]`
table in the suite. Use exact paths relative to `project.root`
and the lowercase SHA-256 of each file at capture time.

```toml
[[case]]
fixture = "captures/step response.json"

[case.dbc]
"dbc/Bench.m1dbc" = "<replace with the 64 hex digits from shasum -a 256>"
```

If your evaluator supports DBCs in `project.files`, put the hashes there
and omit `[case.dbc]`. The runner checks the complete set either way.
Adding, deleting or editing a database invalidates the case.

## Capture expected values

1. Confirm that the licence and project owner permit the capture, storage
   and replay. Use a licensed installation of M1 Build and M1 Sim. If you
   reduce the project, capture the reduced version itself.
2. Follow the [fixture schema and capture procedure][capture]. Record the
   project and calibration used, calculation rate, target and run mode.
   Include the lowercase SHA-256 digest of the descriptor, selected
   calibration and every loaded `.m1scr`. Hash the exact file bytes with
   `sha256sum` or `shasum -a 256`. Preserve line endings during transfer.
3. Reset M1 Sim and set the initial channel values before tick zero.
   Include any warm-up ticks. Apply input changes before each calculation
   and export the outputs after it runs. Record every tick at the declared
   rate with the same set of computed output channels.
4. Keep the original M1 types, including raw fixed-point storage and
   round-trip decimal strings for binary32. Choose tolerances from the
   export precision and the calculation's requirements before comparing.
5. For a genuine capture, set `provenance.kind = "m1-sim"`. Record the
   session in `source`, reproducible steps in `procedure`, both tool
   versions in `tool_version` and the UTC capture time in `captured_at_utc`.
   Review the fixture against the original export. Never derive expected
   values with m1-eval or relabel synthetic or independent references.

## Run and interpret the gate

```sh
./hooks/m1-conformance /secure/checks/suite.toml
python3 -I -B scripts/check-conformance.py /secure/checks/suite.toml \
  --eval-bin /path/to/m1-eval
```

The evaluator requires at least one M1 Sim capture per invocation. The
runner starts a separate process for each case, so a passing capture
cannot cover a synthetic fixture or an `independent` reference in the
same suite. Case numbers start at 1. The runner continues after failures.

| Exit | Meaning |
| --- | --- |
| 0 | All cases passed in the selected mode. |
| 1 | A fixture lacked M1 Sim evidence or the evaluator rejected its data or results. |
| 2 | A suite, input, hash, setup or evaluator report error prevented a check. This takes precedence. |

The runner prints no project names, file paths, channel values or raw
evaluator messages. It writes no trace and uploads nothing. To diagnose
a failure, replay just that fixture in a private terminal. The following
command can print restricted names and values.

```sh
/path/to/m1-eval --conformance /secure/checks/captures/startup.toml \
  --require-m1-sim-capture
```

Keep licensed projects, calibrations, raw exports and restricted fixtures
out of public repositories, job logs and artifacts. Use a local checkout
or an approved private runner. Workflow inputs and process arguments can
reveal paths. Choose neutral names and keep the original export with the
review record under the same access controls as the project.

[capture]: https://github.com/C-Nucifora/m1-eval/blob/v0.6.2/docs/conformance.md#capturing-from-m1-sim
