# Check a calibration against a project

This read-only check parses both XML files, then compares the expected
parameters from `m1-cfg-export` with calibration entries. The names
`Root.Demo.Gain.Value` and `Demo.Gain.Value` count as the same parameter.
Each parameter needs one scalar cell. Duplicate or ambiguous names fail
even in a partial calibration. The check does not judge tuning values,
types or extra entries.

Run this from the m1-ci checkout with Python 3.9 or newer and an
authenticated GitHub CLI. The [sample calibration](parameters.m1cfg)
contains one synthetic parameter for the [demo project](../../tests/fixture/Project.m1prj).

```sh
./hooks/m1-calibration-check --require-all tests/fixture/Project.m1prj examples/calibration-check/parameters.m1cfg
```

The hook installs `m1-cfg-export` from the
[m1-typecheck release](https://github.com/C-Nucifora/m1-typecheck/releases)
pinned in [tools.env](../../tools.env). With that exporter already on
`PATH`, run the script directly on your own files.

```sh
python3 -I scripts/check-calibration.py Project.m1prj parameters.m1cfg
```

The script prints a count and keeps file paths, parameter names and tool
diagnostics out of its output. Add `--require-all` to fail the check when
the count is nonzero. To validate the calibration against your own trusted
local XSD, add `--schema calibration.xsd`. This step requires `xmllint` and
runs with `--nonet`. No schema ships with the example. In the reusable
workflow use [calibration-file](../../README.md#calibration-coverage),
`calibration-schema` and `require-all-parameters` for the same checks.

The XML and schema checks honour explicit encoding declarations. Without one,
they try UTF-8 first and fall back to Windows-1252 for legacy files, including
those with a bare degree sign. The exporter reads the original files and
chooses UTF-8 whenever the bytes are valid UTF-8, even if the declaration
says Windows-1252. Use UTF-8 for ambiguous names.

| Exit | Meaning |
| --- | --- |
| 0 | Checks passed. Missing parameters are advisory by default. |
| 1 | Invalid XML, unexpected document structure, schema mismatch or required parameters missing. |
| 2 | Invalid arguments, unreadable file, broken schema or tool failure. |
