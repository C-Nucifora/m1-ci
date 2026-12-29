# Check channel behaviour over time

Add a `[[case.assertion]]` table under the case that produces the trace.
This case [drops three frames](faults.md#change-incoming-can-frames) from
the [sensor run](sensor.toml). After the first miss, the controller has
20 ms to clear its valid flag. The flag must stay clear for at least 10 ms.

```toml
[[case]]
project = "Project.m1prj"
scenario = "sensor.toml"

[[case.fault]]
kind = "can_drop"
bus = 0
id = 0x231
start_ms = 30
end_ms = 60

[[case.assertion]]
name = "Reject stale readings"
when = "Root.Sensor.Missed > 0"
expect = "Root.Sensor.Valid == false"
within_ms = 20
hold_ms = 10
```

At 100 Hz the first miss occurs at tick 3. The controller clears the flag
at tick 5, exactly on the deadline, and keeps it clear through tick 6.
A trace ending at tick 5 cannot prove the hold.

## Choose when to check

| Field | Meaning |
| --- | --- |
| `expect` | Required comparison. On its own, this must hold at every tick. |
| `name` | Optional nonblank label for readers of the suite. |
| `when` | Optional trigger condition. The check fails if it never becomes true. |
| `trigger` | `"rising"` by default. Use `"level"` to trigger on every tick where `when` is true. |
| `within_ms` | Time allowed to start a response. Zero, the default, means the trigger tick. |
| `hold_ms` | How long the response must stay true. Zero, the default, needs one matching sample. |

Only use `trigger`, `within_ms` and `hold_ms` with `when`. Both durations
accept finite, nonnegative numbers, including fractional milliseconds.

A rising trigger fires if the condition is true at tick 0 and each time it
changes from false to true. Every trigger counts, even if the condition
clears before the deadline. Two triggers can share a response if it meets
both windows.

The response can start on any tick from the trigger through the deadline,
inclusive. A response already true at the trigger counts. An interrupted
response can restart within that window. A hold can extend past the
deadline. Every sample must match through the first tick at or after the
end of the hold. The checker uses the evaluator's base ticks, so it cannot
see changes between samples.

The controller sets the flag again at tick 7 after two fresh readings.
To check every tick with at least two consecutive readings, add a level
trigger to the same case.

```toml
[[case.assertion]]
when = "Root.Sensor.Fresh >= 2"
trigger = "level"
expect = "Root.Sensor.Valid == true"
```

To check a limit throughout a run, omit `when`. For example, the
[bench controller](../regression/README.md) caps its output at 40.

```toml
[[case.assertion]]
expect = "Root.Controller.Output <= 40"
```

## Write a comparison

Use the exact channel path, one operator and one JSON literal. For example,
a sensor that reports age in seconds could use
`when = "Root.Sensor.Age > 0.5"`. Paths can contain spaces.
For a string value, use double quotes inside a TOML
single-quoted string, as in `expect = 'Root.Test Bench.Mode == "Idle"'`.

- Use `==` or `!=` with finite numbers, booleans (`true`, `false`) or strings.
- Use `<`, `<=`, `>` or `>=` with finite numbers.
- Types must agree at every tick. A boolean cannot stand in for `0` or `1`.
  Numeric comparisons are exact. The checker accepts no arithmetic, calls
  or references to other channels on the right.

Use exact trace paths in the scenario's `inputs` and `overrides`. For
example, use `Root.Controller.Request` even if the evaluator accepts
`Request` in that function. This lets the checker identify an input
after a script writes to it.

Use `when` to read a scenario input or an output. For `expect`, choose an
output that the firmware computes. The checker rejects any channel the
scenario or an override supplies, even if a script writes to it. Otherwise,
copying a supplied value back to the same channel could pass the check.
It also rejects any output that `m1-eval` marks as externally driven at
any tick.

Each channel needs one sample per tick. A missing channel, incomplete
series or unmet response fails the check. Invalid comparisons and
incompatible sample types are setup errors. Default diagnostics identify
ticks by number, starting at 0. Use `--details` in a private terminal to
see channel names and comparison values.
