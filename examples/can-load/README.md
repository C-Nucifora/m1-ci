# Check CAN traffic budgets

The [example](suite.toml) uses a 500 kbit/s classic CAN bus. The
[thermometer](../virtual-can-dbc/Project.m1prj) receives a one-byte reading
and sends a two-byte reply every 10 ms. With intermission and worst-case
bit stuffing the two frames cost 65 and 75 bits. At 100 Hz that is 14,000
bits/s, or 2.8%. Both the simulated average and the busiest 10 ms window
match the schedule.

```sh
./bin/m1 test can-load examples/can-load/suite.toml --details
```

Try adding this virtual device to a copy of [schedule.toml](schedule.toml).
The offered load rises to 16.3% and exceeds this example's 10% budget. The
number of receive handles in the controller stays the same.

```toml
[[virtual_messages]]
device = "Encoder"
name = "Speed"
bus = 0
can_id = 0x120
format = "standard"
dlc = 8
rate_hz = 500
```

## Write a suite

Each `[[case]]` names a schedule and an optional project. Paths are relative
to the suite. Use a project for DBC messages or simulation. A virtual-only
schedule can run without one. The schedule uses the
[m1-can load format](https://github.com/nedlane/m1-can). Declare one bitrate
in bits/s for each bus, then one `rate_hz` or `period_ms` per message.
Use the exact DBC message path. List intentional omissions in
`allow_unscheduled = ["Module.Message"]` on the case. Missing or stale
exceptions, duplicate wire IDs, unresolved buses and skipped scripts fail.

Add one `[[case.bus]]` for every bus. Set `bus` and at least one budget.
There are no default thresholds. Values equal to a limit pass.

| Setting | What it checks |
| --- | --- |
| `warn_percent`, `max_percent` | Scheduled load with conservative bit stuffing. Use `--fail-on-warning` to block on a warning. |
| `max_delta_points` | Increase in percentage points from the same case index and bus in a reviewed `baseline` JSON report. |
| `max_observed_percent` | Average offered traffic in the scenario. |
| `max_peak_percent`, `window_ms` | Busiest rolling window, including its start and excluding its end. Supply both fields. |
| `max_buffer_depth`, `max_buffer_drops` | Highest occupancy of any traced receive buffer and total dropped deliveries across handles. |
| `max_queue_ms`, `max_outstanding` | Longest arbitration delay and requests still queued or transmitting when the simulation ends. |

Add `scenario` to the case to measure simulated traffic. Each injected frame
counts once, even when several handles read it. Simulated totals include
the injected and transmitted frames only. The nominal schedule stays
separate. An observed frame outside the schedule or with a different
length fails the check. Add a `[[case.tx]]` for each periodic transmission
to enforce its schedule. Set `bus`, `id`, optional `extended`, `first_ms`
and `tolerance_ms`. The two timing fields default to zero. The scenario
must cover at least two expected transmissions. Jitter is the greatest
absolute difference between a measured interval and the scheduled period.

## Review changes

Use `--report FILE.json` to write a new private report. A later case can
set `baseline = "reviewed.json"` to compare it with a passing report.
Review changes to case order and the baseline together. CI prints only
case numbers, counts and setup errors. A failed budget exits 1. Invalid
inputs or missing measurements exit 2.

The runner uses `m1-can load` when available. With the pinned release it
reads the full `inspect --limit 0` inventory and uses the same classic
CAN wire costs for payloads up to eight bytes. The check gives both tools the same project sources
and calibration, excluding Git metadata and nested project directories.
Set `config` to choose a calibration explicitly. The inspector
retains its existing limit of 2,000 project scripts. Buffer and queue
budgets require an evaluator that reports those measurements. When
`[[simulation.buses]]` is present, the declared bitrate must match the bus
schedule. The runner checks every request against the arbitration trace,
including incomplete transmissions. The private report records the first
overflow time in seconds when a receive buffer drops frames. To test
candidate tools, run `python3 -I scripts/check-can-load.py` with
`--can-bin PATH --eval-bin PATH` and the suite path. The hook and workflow
always use the selected releases.

The estimates omit retransmissions and error frames. Verify timing and
traffic with a bus capture before relying on them in a vehicle.
