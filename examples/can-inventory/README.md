# CAN receive inventory

Run this read-only prototype from this directory with Rust 1.88 or newer
and a C compiler. The [virtual CAN example](../virtual-can/) has one
receive-open call site and no DBC definitions.

```sh
cargo run --quiet --locked -- --project ../virtual-can/Project.m1prj
```

Replace the path with your `Project.m1prj`. The default report prints counts
only. Add `--details` locally to see file locations, call expressions, DBC
message names, buses and IDs. Keep that output out of shared logs.

- `m1-core` parses each discovered `.m1scr`. The inventory counts each
  `CanComms.RxOpen*` call in the `m1-typecheck` catalogue once per source
  location, including `Library.` calls. A missing or nonliteral bus, match
  or mask leaves the site unresolved. Two-argument buffered opens can set
  filters later with `RxFindMessage`.
- `m1-can` reports `.m1dbc` messages marked `RX` and infers their buses from
  `Init` calls. Unknown directions stay separate. The prototype loads no
  calibration or installed modules.

One site can run repeatedly or never run. Two sites can use the same filter.
A DBC definition can go unused. Keep the counts separate. They cannot tell
you how many receive resources the ECU allocates.

Discovery includes unused files under the project directory. The shared
libraries skip symlinks and unreadable directories, search 64 levels deep
and reject files over 64 MiB. Script syntax errors, nesting beyond 1,024
syntax tree nodes or a file read or XML parse error stop the report.
