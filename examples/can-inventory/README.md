# CAN receive inventory

Run these commands from this directory with Rust 1.88 or newer and a C
compiler. The first prints the inventory. The second also checks the
[repeater](../virtual-can/) against its [example budget](budget.toml).

```sh
cargo run --quiet --locked -- --project ../virtual-can/Project.m1prj
cargo run --quiet --locked -- --project ../virtual-can/Project.m1prj --budget budget.toml
```

The same binary can [check a reviewed CAN interface](../can-interface/)
with `--interface`. Run that check separately from `--budget`.

The budget counts source locations and DBC definitions. One call site can
run repeatedly or never run. Two sites can share a filter. A DBC definition
can go unused. Only the ECU can confirm how many resources it allocates.

The default report shows counts, configured limits and check results.
It numbers configured buses in ascending order, starting at `bus #1`.
Add `--details` locally to see actual bus numbers, the target, paths,
source expressions, DBC names, IDs and error details. Keep that output
out of shared logs.

## Set a budget

Choose limits for your project. The [example](budget.toml) records the
repeater's current source counts. It makes no assumptions about ECU capacity.
There are no built-in CAN budgets.

The checker matches the project's `TargetHardware` exactly to a key under
`targets`. It accepts a single `Project` as the document root or a direct
child of `MoTeCM1BuildSession`. A missing, blank or unmatched target stops
the check. One file can cover several targets.

This variation adds a warning when the repeater reaches its maximum and
checks its single raw receive site on bus 0.

```toml
[targets.ecu120]
raw_rx_opens = { max = 1, warn_at = 1 }

[targets.ecu120.buses."0"]
raw_rx_opens = { max = 1 }
```

Target limits cover all buses. A bus table checks only that bus. You can
specify either or both. Use nonnegative decimal bus numbers without
leading zeros. Omit a metric to leave it unchecked in that scope.

Each metric requires a nonnegative integer `max`. Counts above it fail.
An optional nonnegative integer `warn_at` must be at most `max`. Counts
at or above `warn_at` through `max` warn. Add `--fail-on-warning` to fail
on warnings too. The checker validates the whole file, including unused
targets, and rejects unknown fields and empty budgets.

| Metric | What counts |
| --- | --- |
| `raw_rx_opens` | Each `CanComms.RxOpen*` call in the pinned `m1-typecheck` catalogue, including `Library.` calls and buffered opens. |
| `buffered_sites` | The subset of raw sites that use a buffered open. |
| `unresolved_filters` | Raw sites with a missing or nonliteral bus, match or mask. Two-argument buffered opens can defer filtering to `RxFindMessage`. |
| `dbc_rx_definitions` | DBC messages marked `RX`, including those with an unknown ID. |

### When a count is uncertain

An `ERROR` line identifies the metric and scope when an unknown bus or
direction prevents a check. Other metrics still run. An incomplete count
takes precedence over a threshold violation.

For raw sites, the checker recognises decimal and hexadecimal integer
literals. A symbolic bus still counts towards the target's raw and
unresolved totals. A per-bus check stops if an unassigned site could
affect its metric. For example, a nonbuffered open on an unknown bus
doesn't affect a `buffered_sites` check.

For DBCs, `m1-can` collects `Init` calls. The ordinary inventory can infer
a bus from a project constant. A budget requires an agreed literal for
bus-specific checks because a local variable can shadow a constant.

- A known RX direction counts towards the target even without a bus or ID.
- An unknown RX bus stops per-bus `dbc_rx_definitions` checks.
- An unknown direction stops DBC checks for the target and any bus the
  message could use. Raw checks can still run.
- Neither mode loads calibration or installed modules. The counts do not
  validate CAN ID ranges, bus availability or script types.

## Scan coverage and exit codes

The inventory and budget count all scripts and DBC files under the project
directory, including unused files.
The ordinary inventory uses `m1-workspace` discovery, which skips symlinks
and unreadable directories and stops at 64 levels. With `--budget`, the
checker skips Git metadata and walks the rest of the directory tree.
It matches `.m1scr` and `.m1dbc` extensions case-insensitively and verifies
that explicit script filenames and declared DBC modules are present.
Inherited methods can omit `Filename`. Symlinks and unreadable directories
stop this scan.

The pinned libraries reject M1 files over 64 MiB. File read errors, invalid
XML, script syntax errors and syntax trees deeper than 1,024 nodes stop
either mode.

| Exit | Budget check |
| --- | --- |
| 0 | All configured limits pass, or only warnings occurred with the default policy. |
| 1 | A maximum was exceeded, or a warning occurred with `--fail-on-warning`. |
| 2 | Invalid arguments, project or budget, or an incomplete count. |

The standalone inventory exits 0 on success and 1 on a scan error.
The [budget job and pre-commit hook](../../README.md) require a budget.
