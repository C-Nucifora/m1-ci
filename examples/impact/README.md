# Follow a calibration change through the firmware

The [review](review.toml) raises a synthetic request from 40 to 50. A
[controller](../regression/Controller%20Update.m1scr) halves it. The output
rises from 20 to 25 on the first tick and stays there for five ticks. The
configured limit allows a change of exactly five. Set `max_abs_delta` to
four to see the check fail.

## Run a review

Run these commands from the m1-ci checkout. Pick a private output directory
outside your repository. The runner creates new files and refuses to
overwrite existing reports.

```sh
out="$(mktemp -d)"
./bin/m1 test impact examples/impact/review.toml \
  --report "$out/m1-impact.json" --markdown "$out/review.md"
./bin/m1 test regression examples/regression/suite.toml \
  --impact "$out/m1-impact.json"
```

In GitHub Actions, set `impact-file: checks/review.toml` on the reusable
workflow. For pre-commit, use `id: m1-impact` and `args: [checks/review.toml]`.
These checks print counts and fixed category names. Only the explicit local
reports contain paths, tuning values, uncovered decisions and CAN payloads.
Unix report files are owner-only. Use a private directory on Windows.
Keep raw reports and calibration files out of public artifacts and commits.

## Choose the two revisions

All paths are relative to the review file. Put both revisions on disk.
The check reads each project's own scripts and CAN databases, skipping
nested projects and Git metadata. It refuses links inside a project.
The comparison keeps the original paths. For older tools that require
exact script basenames, the runner matches the declared names in a private
copy and rejects duplicate basenames. The source project stays unchanged.

- `project` selects the proposed descriptor. Set `base` to the previous
  descriptor for a firmware change. Omit it to compare two tunes on the
  same project.
- Supply `base_config` and `config` together. Name the files explicitly
  even when a calibration sits next to the project.
- Add `scenario` to run the same stimulus twice. Without a scenario the
  report covers dependencies only. Avoid overriding the parameter under
  review with a scenario input.
- Each `[[limit]]` names a full channel path. Set any combination of
  `min`, `max` and `max_abs_delta`. The check tests every sample. Missing
  values fail a numeric limit. The two runs need a common time grid to
  compare channel values.

The dependency graph combines reads and writes from both revisions.
A reachable output might stay constant when a branch or clamp masks
a change. A matching scenario alone cannot establish equivalence.

The pinned project tool predates `m1-project diff`. The XML comparison
covers header and component attributes, permissions, triggers, display
settings, scalar values, table axes and cell coordinates. A changed project
document also triggers a conservative review. A tool with `diff` supplies
the native field comparison, including signatures and user tags. Both
paths compare script and database content. Changes to external modules
require separate review.

## Set a policy

Put `fail_on` before the first `[[limit]]`. For example,
`fail_on = ["permissions", "triggers", "can"]` gates changes in access
settings, trigger settings, DBC sources or observed CAN events. Other
categories are `calibration`, `project`, `scripts`, `unmapped`, `outputs`,
`timing`, `default_inputs` and `uncovered`. Policies are optional. An
explicit numeric limit always gates the result.

The `default_inputs` policy requires an evaluator that distinguishes
explicit inputs from substituted defaults. The `uncovered` policy needs
an evaluator with `--execution-coverage`.
Older evaluators report coverage as unavailable and cannot pass that
policy. Simulated sensor, actuator, serial and bus settings also require
an evaluator that declares the relevant capabilities. Exit 0 means all
configured policies passed, 1 means a violation and 2 means the runner
could not complete the comparison.

## Use the evidence

Set `regression_suite` to record which regression cases to run first.
The runner checks the suite digest, preserves case numbers and runs the
entire suite. Structural changes, unknown paths and missing channel
dependencies keep all cases at equal priority. The order never excuses
a failed regression.

Open `m1-impact.json` with a visualiser supporting `--impact`. Keep a
reviewed report with a private release by listing it as a `test-evidence`
artifact in the [firmware manifest](../firmware-release/README.md).
