# Compare firmware revisions offline

Run the [suite](suite.toml) from an m1-ci checkout with Python 3.11 or newer.
The hook installs the evaluator pinned in [tools.env](../../tools.env).

```sh
./hooks/m1-regression examples/regression/suite.toml
```

With that release of `m1-eval` on `PATH`, you can also run the check directly.
Use `--eval-bin PATH` to select a local binary.

```sh
python3 -I scripts/check-regression.py examples/regression/suite.toml
```

The first case drives a [bench controller](Controller%20Update.m1scr) at
100 Hz. The [request](scenario.toml) rises to 90, holds for two ticks and
falls to 8. The controller halves the request and caps the output at 40.
The [approved samples](approved.json) are `[12.5, 40, 40, 4, 0]`. Changing
the cap to 45 should fail on channel 1 at tick 1.

The second case reuses the [CAN repeater](../virtual-can/README.md). It
checks the [held sample and ordered frames](repeater.json). Moving a CAN
call to a different line leaves this comparison unchanged.

## Choose what to compare

Add one `[[case]]` per run. Each starts a fresh evaluator process. All paths
are relative to the suite file.

| Field | Meaning |
| --- | --- |
| `project` | Path to `Project.m1prj`. Its directory contains the scripts and any DBCs. |
| `scenario` | TOML or JSON input for `m1-eval` in function, cone or whole-project mode. |
| `config` | Optional calibration file for the run. |
| `reference` | JSON file with the approved results for this case. |
| `channels` | Ordered list of exact channel paths. The pinned evaluator requires a number, boolean or string at every tick. |
| `can` | Set to `true` to compare every consumed and transmitted frame. At least one virtual CAN call must run, even for a silent bus. |
| `abs_tol`, `rel_tol` | Optional nonnegative tolerances for all numeric channel samples in this case. Both default to zero. |

Select at least one channel or set `can = true`. For example, `abs_tol = 0.01`
and `rel_tol = 0.001` allow a difference of 0.01 or 0.1% of the larger
absolute sample, whichever is greater. Booleans and strings, including
enum names, always compare exactly. A boolean cannot match a number.

Every case checks the base period and each sample time exactly. A rate
change still fails a one-tick case where the only sample is at time zero.
CAN checks also compare event order, direction, phase, tick, bus, frame
format, ID and wire bytes exactly. The pinned evaluator supports buses
0 to 2 and classic CAN frames with up to eight data bytes. Handles,
source paths and call offsets stay out of the reference.

Choose outputs that the firmware computes. An input that supplies the
same value can mask a missed assignment. The runner checks which selected
channels `m1-eval` marked as externally driven at any point in the run.
Before recording, the runner checks each input, override and initial
state against the project. With the pinned evaluator, give the exact path
of a declared channel, parameter or constant. An unknown name in a trace
does not establish that the firmware used it.

With an evaluator that supports `--strict-inputs` and aligned traces, the
same runner checks scoped names and records version 2 references. These
preserve leading gaps as `null` and compare each sample's source, including
held and externally supplied values. No sample moves to an earlier tick.
Version 1 references still work. Replaying a version 2 reference requires
an aligned evaluator. Use the [private replay option](../../docs/cli.md#replay-a-failure)
to investigate a mismatch.

## Record and review a change

1. Start with a known good revision. For a new case, choose a fresh
   `reference` filename. To update one case, copy just its table into
   `candidate.toml` beside the suite and set `reference = "candidate.json"`.
2. Run `./hooks/m1-regression --record examples/regression/candidate.toml`.
   Recording requires a new JSON file for every case under the suite
   directory. Create any parent directories first. CI and pre-commit
   refuse to record.
3. Review the samples and frames against the intended behaviour. For the
   controller, run the command below. Git exits with status 1 when the
   files differ.

   ```sh
   git -C examples/regression diff --no-index approved.json candidate.json
   ```

4. After review, replace the approved file with the candidate or point
   the suite at the new file. Remove the temporary suite. Run the original
   command without `--record` and commit the reviewed inputs and references.

The reference pins the channel order, CAN selection, tolerances and SHA-256
digests of the scenario and optional calibration. Digests treat CRLF and
LF alike. Other input edits, even comments, require review. You can change
the project and scripts between revisions without recording again.

## Read a failure

Cases, channels and events count from 1. Ticks count from 0. The runner
reports the first difference in each case and continues with the next case.
It exits with 0 for a match, 1 for a regression or 2 for an invalid suite,
reference or run. Setup errors take precedence.

Use `--details` in a private terminal to see channel names, values and
evaluator diagnostics. The default report omits them. The runner deletes
each temporary trace, but reference files contain the selected samples
and CAN payloads. Keep private references in a private checkout.
