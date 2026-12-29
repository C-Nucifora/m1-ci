# Review a firmware release

Run these commands from the m1-ci checkout with Python 3.11 or newer.
The [sample](release.toml) uses a text placeholder for the firmware,
a calibration, a CAN database and synthetic bench results.

```sh
work=$(mktemp -d)
cp -R examples/firmware-release "$work/demo"
release="$work/demo/release.toml"
python3 -I scripts/firmware-release.py build "$release"
python3 -I scripts/firmware-release.py verify "$release"
```

`build` creates `manifest.json` beside the TOML file. It refuses to
overwrite a file. Either command accepts `--manifest` with a different
JSON filename in that directory. Try adding a bench result to the copy.
Both `verify` and `diff` below should exit 1.

```sh
printf '60,30,29\n' >> "$work/demo/evidence/gain.csv"
python3 -I scripts/firmware-release.py verify "$release"
python3 -I scripts/firmware-release.py build "$release" \
  --manifest candidate.json
diff -u "$work/demo/manifest.json" "$work/demo/candidate.json"
```

## Prepare your release

Set `version` to a release label such as `1.2.0-rc.1`. Start with an ASCII
letter or digit and use only letters, digits, dots, hyphens, underscores
and plus signs. Set `source_revision` to the full lowercase Git commit ID.

List at least one file, with one `[[artifact]]` per file. Use `firmware`,
`calibration`, `dbc` or `test-evidence` for `kind`. Choose distinct regular
files under the TOML directory. Use relative paths with forward slashes.
Spaces are fine.
Links, absolute artifact paths, `..` and wildcards fail. Use the absolute
path to your TOML file if a relative path would need `..`.

Keep the reviewed JSON and TOML private. The JSON records the release
labels, relative paths, kinds, byte counts, SHA-256 digests and the
[tool pins](../../tools.env) in this m1-ci checkout. It sorts files by
path and omits timestamps. The script never scans for files or uploads
anything. Its messages omit paths and file contents.

## What verification proves

`verify` rebuilds the expected JSON in memory from the TOML and compares
every byte with the reviewed manifest. Changing a pin, converting artifact
line endings or reformatting the JSON fails the check. Use the same
m1-ci revision for both commands. Exit 0 means success, 1 means the
manifest differs and 2 means the command could not complete.

Protect the approved manifest separately. Anyone who can replace both
the files and the manifest can make them agree. The version, source ID
and tool pins are claims about the build. The script cannot establish
which tools or source produced the image, validate file formats or confirm
that a test ran or passed.
