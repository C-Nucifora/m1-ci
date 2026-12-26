# CAN interface compatibility

The [thermometer](../virtual-can-dbc/) receives a temperature on frame
`0x451` and sends a signed deviation on `0x452`. Its
[reviewed manifest](interface.toml) stores the IDs as decimal 1105 and 1106.

Run the check from the m1-ci repository root with Rust 1.88 or newer and a C
compiler. The hook builds the [locked inventory](../can-inventory/).

```sh
./hooks/m1-can-interface \
  --project examples/virtual-can-dbc/Project.m1prj \
  --interface examples/can-interface/interface.toml
```

Exit 0 means the interface matches. Exit 1 reports each changed field by
frame and signal number. The checker sorts the union of reviewed and current
names, starting at 1. A rename appears as a removal and an addition.
Run again locally with `--details` for names, old and new values and error
details. Keep that output and your project's manifest private.

## Review a change

Record the proposed interface at a new path. Compare it with the last
reviewed file and check each change with the systems that send or receive
those frames. Replace the reviewed file only after approval.

```sh
./hooks/m1-can-interface --project firmware/Project.m1prj \
  --interface proposed.toml --record
diff -u interface.toml proposed.toml
```

`--record` creates an owner-only file on Unix. It never overwrites a
file and refuses to run when `CI`,
`GITHUB_ACTIONS` or `PRE_COMMIT` is set. Run budget checks separately.

## What the check covers

Version 1 uses the pinned `m1-can` runtime model. It compares each M1 frame
name, bus, standard or extended format, ID, DLC and RX or TX direction.
Each signal has a name, start bit, width, byte order, raw type, signedness,
scale and offset. Physical values equal `raw * scale + offset`. XML order,
file locations and numeric spelling do not enter the manifest.

The checker reads the project and all scripts and DBCs beneath its directory
except Git metadata. Each registered DBC needs a matching source and at
least one `Init` call. Use the same nonnegative integer literal in every
call for that module. A local variable can shadow a project constant.

Exit 2 means the check could not finish. Examples include missing sources,
symlinks, skipped definitions, ambiguous buses, unknown directions and an
invalid or empty reference. The pinned readers reject projects and scripts
over 64 MiB and script trees deeper than 1,024 nodes. The check covers DBC
definitions only. It cannot verify raw CAN calls, traffic timing, ECU bus
availability or which code paths run.
