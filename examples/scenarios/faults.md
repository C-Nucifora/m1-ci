# Inject a fault into a simulated input

Add a `[[case.fault]]` table to a case. The runner changes a temporary
copy of the scenario for that run. It never sends frames to a device.

Set positive `duration_s` and `base_rate_hz` values in the scenario, even
in whole-project mode. Each fault starts at `start_ms` and stops just
before `end_ms`. Both accept fractional milliseconds. Keep the window
inside the run. Windows for the same target can touch but cannot overlap.

## Freeze or force a channel

The [bench controller](../regression/scenario.toml) samples its request
every 10 ms. Freeze it at the previous tick's value of 25 while the
original request rises to 90. At 30 ms, the input resumes at 8 and the
controller output falls to 4.

```toml
[[case.fault]]
kind = "input_freeze"
channel = "Root.Controller.Request"
start_ms = 10
end_ms = 30
```

To force a zero request over those two ticks, change the kind to
`"input_force"` and add `value = 0.0`. The output becomes
`[12.5, 0, 0, 4, 0]`. Use a number, typed M1 number, boolean or string
that matches the input type.

Use the exact channel name from one `[[inputs]]` entry. The runner rejects
a matching `[[overrides]]` entry. A freeze needs a preceding tick. Both
faults restore the value the original constant or series would supply at
the end of the window, including updates that arrived during the fault.
A fault must change at least one sampled value.

## Change incoming CAN frames

Give the [repeater](../virtual-can/scenario.toml) a one-byte payload
instead of its usual two bytes at 30 ms. It consumes the short frame,
sends no reply and holds its previous sample of 291.

```toml
[[case.fault]]
kind = "can_replace"
bus = 0
id = 0x241
start_ms = 30
end_ms = 40
bytes = [0xFF]
```

| Kind | Effect on matching `[[can.rx]]` frames |
| --- | --- |
| `can_replace` | Set `bytes` to 0 through 8 bytes in wire order. At least one payload must change. |
| `can_drop` | Remove the frames. Omit `bytes`. |
| `can_delay` | Set a positive `delay_ms` in place of `bytes`. At least one arrival must move to a later tick. Every delayed frame must arrive by the last tick. |

Match the original arrival time, bus (0 to 2), ID and frame format.
The default is an 11-bit standard ID. Use `extended = true` for a 29-bit
ID. A delay can move a frame past the end of its window. The evaluator
orders arrivals by time and breaks ties in the original declaration order.
The runner rejects windows with no matching frame or with selected frames
that arrive after the last tick.
