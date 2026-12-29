# Test firmware responses in simulation

Run the [suite](suite.toml) from the m1-ci checkout with Python 3.11 or
newer and an authenticated GitHub CLI. The hook installs the pinned
`m1-eval` release.

```sh
./hooks/m1-scenario examples/scenarios/suite.toml
```

The first case feeds a [sensor](Project.m1prj) one sample every 10 ms.
The second case reuses the same [input file](sensor.toml) and removes
three frames. The [script](Sensor%20Update.m1scr) must keep transmitting
status while the sensor is offline.

| Time | Input | Required response |
| --- | --- | --- |
| 0 ms | First good sample | Wait for another sample. |
| 10 ms | Second good sample | Set the valid flag. |
| 30 and 40 ms | No sample | Keep the flag set. |
| 50 ms | Third missed sample | Clear the flag. |
| 60 ms | First fresh sample | Keep the flag clear. |
| 70 ms | Second fresh sample | Set the flag again. |

The third case freezes the [bench controller](../regression/README.md)
request for two samples. The output must follow the original request
again when the fault ends. The fourth case removes four frames. The
counter must stay at three on the fourth miss and the sensor must stay
invalid until it has received two fresh samples. These thresholds belong to the examples.
Choose timing and recovery rules for the device you are testing.

## Write a suite

Keep your TOML suite beside your tests. Add one or more `[[case]]` tables.
Each case runs once with fresh evaluator state. The runner resolves
`project`, `scenario` and optional `config` paths relative to the suite.
Use a TOML or JSON scenario and an optional `.m1cfg` calibration.
The pinned evaluator accepts virtual CAN input frames but ignores
`simulation` tables. The suite rejects a model unless the selected
evaluator advertises support for every requested setting.
Choose a descriptive `name` if you want one in local diagnostics.

```toml
[[case]]
name = "Sensor timeout"
project = "Project.m1prj"
scenario = "sensor.toml"

[[case.fault]]
kind = "can_drop"
bus = 0
id = 0x231
start_ms = 30
end_ms = 60

[[case.assertion]]
when = "Root.Sensor.Received == false"
expect = "Root.Sensor.Valid == false"
within_ms = 20
hold_ms = 10

[[case.cadence]]
bus = 0
id = 0x331
period_ms = 10
```

- [Assertions](assertions.md) check a value on every tick or require a
  response to each trigger. A trigger that never fires fails the case.
- [Faults](faults.md) drop, delay or replace received CAN frames, or
  freeze or force a channel. The runner edits a temporary copy. Match
  each fault with a rule that checks the intended effect and recovery.
  Changing a declared input alone cannot prove the script used it.
- A case needs at least one assertion or cadence check. Use a healthy
  case alongside each fault case to test the same project without the fault.

## Check periodic CAN traffic

Add one `[[case.cadence]]` per message. Each rule selects periodic
transmissions by `bus`, `id` and `extended` (default `false`). The checker
ignores startup frames, received traffic and other messages.

| Field | Meaning |
| --- | --- |
| `period_ms` | Required positive interval between scheduled transmissions. |
| `first_ms` | First scheduled transmission time, measured from tick zero. Defaults to zero. |
| `tolerance_ms` | Allowed early or late arrival at each scheduled time. Defaults to zero. Must be less than half the period so windows cannot overlap. |

At 100 Hz a 100 ms scenario has ten ticks, at 0 through 90 ms. A period
of 20 ms and a first transmission at 10 ms require frames at 10, 30, 50,
70 and 90 ms. The checker uses the original schedule for every frame.
One late frame never shifts the next deadline. Missing, extra, duplicate
or mistimed frames fail. Include at least two scheduled transmissions by
the final sampled tick. Choose a period and tolerance the base clock can
represent.

Use the [virtual CAN suite](../virtual-can/README.md) to compare frame
payloads and ordering. The simulation works in base ticks and never
opens a physical CAN device. Check arbitration, electrical faults and
ECU timing on the bench.

## Run in CI

Set the reusable workflow input to the suite path in your checkout.

```yaml
with:
  scenario-suite: checks/scenarios/suite.toml
```

For pre-commit, choose the same m1-ci revision as the workflow and
add the hook to its `hooks` list.

```yaml
- id: m1-scenario
  args: [checks/scenarios/suite.toml]
```

The job reports case and rule numbers starting at 1 and ticks starting
at 0. It uploads no trace. Use `--details` in a private terminal for
names, values and evaluator messages. GitHub may show workflow input
paths.

Exit 0 means all rules passed. Exit 1 means a response or transmission
failed a rule. Exit 2 means the suite, scenario or trace could not
support a check. The runner continues through the suite and returns 2
if any case had a setup error.
