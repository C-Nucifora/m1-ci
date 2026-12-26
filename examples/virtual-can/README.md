# Check a virtual CAN exchange

From the m1-ci checkout, run the [repeater suite](suite.toml) with the
evaluator pinned in [tools.env](../../tools.env).

```sh
./hooks/m1-can-simulate examples/virtual-can/suite.toml
```

If you already have that version of `m1-eval` on `PATH`, you can skip the
installer. Both commands need Python 3.11 or newer.

```sh
python3 -I scripts/check-can.py examples/virtual-can/suite.toml
```

## What the repeater checks

The [script](Repeater%20Update.m1scr) polls bus 0 every 10 ms. It reads
two bytes on `0x241` as a big-endian sample and repeats them on `0x341`.
Each case starts a new evaluator process with fresh CAN state.

| Input | Expected behaviour |
| --- | --- |
| [Two samples and an unrelated ID](scenario.toml) | Reply at ticks 0 and 3. Hold the first sample until the second arrives. |
| [Only an unrelated ID](quiet.toml) | Poll the bus for three ticks without consuming or sending a frame. |
| [A short frame between valid samples](recovery.toml) | Consume the short frame at tick 1 without replying. Hold 42 until the next poll after 21 ms, then reply and update to 43. |

For a signal-level example, run the [DBC suite](../virtual-can-dbc/suite.toml).
Its input byte `7D` represents 22.5 °C. The reply reports the difference
from 25 °C in quarter degrees. The signed result is -10, or `F6 FF` on the wire.

## Write a suite

Keep the scenario inputs and the expected results in separate files.
Use the [m1-eval scenario format](https://github.com/C-Nucifora/m1-eval/blob/main/docs/virtual-can.md)
for the inputs. A `[[can.rx]]` entry makes a frame available at or after
`time_s`. Only a successful read adds an RX event to the trace, so omit
filtered frames from your expected events.

Copy [suite.toml](suite.toml) and add one `[[case]]` per run. Paths are
relative to the suite file. The workflow's `project-file` and
`scripts-path` inputs apply to static checks, independently of this suite.

| Field | Meaning |
| --- | --- |
| `project` | Path to the project's `Project.m1prj`. The evaluator searches its directory recursively for scripts and DBCs. |
| `scenario` | TOML or JSON input file for `m1-eval`. |
| `config` | Optional path to the calibration file for this case. |
| `ticks`, `base_rate_hz` | Expected number of samples and scheduler rate. At 100 Hz, five ticks cover 0, 10, 20, 30 and 40 ms. |
| `events` | All consumed and transmitted frames, in order. Write `events = []` for silence. At least one virtual CAN call must run. |
| `[case.channels]` | Optional table of quoted channel paths. Give one exact number or boolean per tick, starting at tick 0. Seed channels that have no value on the first tick. |

Each event needs a zero-based `tick`, a `direction` of `"rx"` or `"tx"`,
a `bus` from 0 to 2, an `id` and a `bytes` array of zero to eight wire-order
bytes. The default frame format is `"standard"` with an 11-bit ID. For a
29-bit ID, set `extended = true` on the scenario input and
`format = "extended"` on the expected event. The default phase is
`"periodic"`. Use `phase = "startup"` for startup events.

The evaluator models classic CAN. It does not drive a device or model CAN
FD, arbitration, electrical faults or the exact timing of a physical ECU.

## Diagnose a failure

The runner reports the first difference in each case, then runs the next
case. Exit status 0 means every case passed, 1 means an expectation failed
and 2 means a case or the suite could not run. Setup errors take precedence.

For example, changing the first expected reply byte produces
`CAN case 1 failed on event 2 bytes`. Events and cases count from 1.
Run the following command in a private terminal to see the values.

```sh
./hooks/m1-can-simulate --details examples/virtual-can/suite.toml
```

The runner deletes its temporary JSON trace when each case finishes.
The default report omits payloads, channel names, paths and evaluator
diagnostics. GitHub can still show workflow inputs such as the suite path.
Use synthetic inputs in public examples and keep private data in a private
checkout.
