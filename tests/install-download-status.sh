#!/usr/bin/env bash
# Failed release downloads must not publish partial files as installed binaries.
set -euo pipefail
repo_root="$(cd "$(dirname "$0")/.." && pwd)"
python3 - "$repo_root" <<'PY'
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import textwrap

repo = Path(sys.argv[1])
action = (repo / ".github/actions/install-m1-tool/action.yml").read_text()

def step_script(title):
    step = action.split('    - name: ' + title + '\n', 1)[1]
    lines = step.split('      run: |\n', 1)[1].splitlines()
    body = []
    for line in lines:
        if line.strip() and not line.startswith('        '):
            break
        body.append(line)
    script = textwrap.dedent('\n'.join(body))
    assert '${{' not in script
    return script

script = step_script('Install ${{ inputs.tool }} (prebuilt)')
build_script = step_script('Build ${{ inputs.tool }} from source')
payload = """#!/bin/sh
echo "$1" >> "$PROBE_LOG"
case "$1" in
    --version) echo "$REPORTED"; exit "$PROBE_STATUS" ;;
    --help) echo "$HELP_TEXT" ;;
    *) exit 1 ;;
esac
"""

def run(script, env, case):
    return subprocess.run(['/bin/bash', '--noprofile', '--norc', '-e', '-o', 'pipefail', '-c', script],
                          cwd=case, env=env, capture_output=True, text=True, timeout=5)

with tempfile.TemporaryDirectory(prefix='m1-download-status-') as directory:
    root = Path(directory)
    fakebin = root / 'bin'
    fakebin.mkdir()
    def environment(case, tool, version):
        (case / 'temp').mkdir(parents=True)
        (case / 'outputs').touch()
        (case / 'calls').touch()
        return dict(PATH=str(fakebin) + ':/usr/bin:/bin', TMPDIR=os.environ.get('TMPDIR', directory),
                    HOME=str(case / 'install-root'), RUNNER_TEMP=str(case / 'temp'),
                    GITHUB_ACTION_PATH=str(repo / '.github/actions/install-m1-tool'),
                    GITHUB_PATH=str(case / 'path'), GITHUB_OUTPUT=str(case / 'outputs'),
                    PAYLOAD=payload, PROBE_LOG=str(case / 'probes'), PROBE_STATUS='0',
                    TOOL_LOG=str(case / 'calls'), TOOL=tool, VERSION=version, REPO='fixture/' + tool)

    gh = fakebin / 'gh'
    gh.write_text('''#!/usr/bin/env python3
import json, os, sys
from pathlib import Path
args = sys.argv[1:]
with open(os.environ['TOOL_LOG'], 'a') as log:
    log.write(json.dumps(args) + '\\n')
asset = 'm1-fmt-x86_64-unknown-linux-gnu'
if args[:2] == ['release', 'download']:
    tag = [] if os.environ['VERSION'] == 'latest' else [os.environ['VERSION']]
    assert args == ['release', 'download', *tag, '--repo', 'fixture/m1-fmt', '--pattern', asset,
                    '--dir', os.environ['RUNNER_TEMP'], '--clobber'], args
    mode = os.environ['DOWNLOAD_MODE']
    if mode in ('good', 'partial'):
        (Path(os.environ['RUNNER_TEMP']) / asset).write_text(os.environ['PAYLOAD'] if mode == 'good' else 'partial fixture bytes')
    sys.exit(7 if mode in ('partial', 'missing') else 0)
assert args == ['attestation', 'verify', str(Path(os.environ['RUNNER_TEMP']) / asset), '--repo', 'fixture/m1-fmt'], args
mode = os.environ['ATTEST_MODE']
if mode == 'missing':
    print('no attestations found', file=sys.stderr)
elif mode == 'invalid':
    print('verification failed: synthetic digest mismatch', file=sys.stderr)
sys.exit(0 if mode == 'valid' else 1)
''')
    gh.chmod(0o755)
    for version in ['v1.0.0', 'latest']:
        for label, download, attest in [
            ('partial', 'partial', 'missing'),
            ('partial-invalid', 'partial', 'invalid'),
            ('missing', 'missing', 'valid'),
            ('success-without-file', 'empty', 'valid'),
            ('complete', 'good', 'valid'),
            ('legacy-attestation', 'good', 'missing'),
            ('rejected-attestation', 'good', 'invalid'),
            ('wrong-tool', 'good', 'valid'),
            ('wrong-version', 'good', 'valid'),
        ]:
            if label == 'wrong-version' and version == 'latest':
                continue  # No concrete pin when the latest-release API is unavailable.
            case = root / (version + '-' + label)
            env = environment(case, 'm1-fmt', version)
            output, log = case / 'outputs', case / 'calls'
            probes = case / 'probes'
            reported = {'wrong-tool': 'm1-can 1.0.0', 'wrong-version': 'm1-fmt 2.0.0'}.get(label, 'm1-fmt 1.0.0')
            env.update(REPORTED=reported, CACHE_HIT='false', DOWNLOAD_MODE=download, ATTEST_MODE=attest)
            dest = case / 'install-root/.local/bin/m1-fmt'
            cached = case / 'install-root/.m1-tool-cache/m1-fmt/m1-fmt'
            asset = case / 'temp/m1-fmt-x86_64-unknown-linux-gnu'
            # Even a stale prebuilt pathname must not make an unsuccessful transfer usable.
            asset.write_text('stale fixture bytes')
            for reuse in [False, True] if version != 'latest' else [False]:
                if reuse:
                    env['CACHE_HIT'] = 'true'
                    if dest.exists():
                        dest.unlink()
                    output.write_text('')
                log.write_text('')
                probes.write_text('')
                result = run(script, env, case)
                calls = [json.loads(line) for line in log.read_text().splitlines()]
                failed_transfer = download != 'good'
                invalid = download == 'good' and attest == 'invalid'
                wrong = label.startswith('wrong-')
                assert result.returncode == (1 if invalid or wrong else 0), (version, label, reuse, result)
                assert probes.read_text() == ('' if failed_transfer or invalid else '--version\n'), result
                if failed_transfer:
                    assert not dest.exists() and not cached.exists() and not asset.exists(), (version, label, reuse)
                    assert 'need-source=true\n' in output.read_text(), result
                    assert len(calls) == 1 and calls[0][:2] == ['release', 'download'], calls
                elif invalid or wrong:
                    if wrong:
                        assert 'failed its version check' in result.stdout and reported not in result.stdout, result
                    assert not dest.exists() and not cached.exists(), (version, label, reuse)
                    assert 'need-source=false' not in output.read_text(), result
                    assert [call[:2] for call in calls] == [['release', 'download'], ['attestation', 'verify']], calls
                else:
                    assert dest.read_text() == cached.read_text() == payload
                    assert 'need-source=false\n' in output.read_text(), result
                    assert [call[:2] for call in calls] == ([] if reuse else [['release', 'download'], ['attestation', 'verify']]), calls
            print('ok:', version, label)
    # An incompatible evaluator can fall back to source. A different
    # executable version must fail before touching the cache or PATH.
    for tool, reported, status, outcome in [
        ('m1-eval', 'm1-eval 0.9.9', '0', 'error'),
        ('m1-eval', '', '1', 'fallback'),
        ('m1-fmt', '', '1', 'error'),
        ('m1-cfg-export', 'm1-typecheck 1.0.0', '0', 'ok'),
        ('m1-cfg-export', 'm1-typecheck 1.0.0', '0', 'error'),
    ]:
        case = root / (tool + '-' + outcome)
        env = environment(case, tool, 'v1.0.0')
        home = case / 'install-root'
        cached = home / '.m1-tool-cache' / tool / tool
        cached.parent.mkdir(parents=True)
        cached.write_text(payload)
        cached.chmod(0o755)
        dest = home / '.local/bin' / tool
        output = case / 'outputs'
        env.update(CACHE_HIT='true', REPORTED=reported, PROBE_STATUS=status,
                   HELP_TEXT='--missing-only' if outcome == 'ok' else '')
        result = run(script, env, case)
        assert result.returncode == (1 if outcome == 'error' else 0), result
        assert (case / 'calls').read_text() == '' and cached.read_text() == payload, result
        assert dest.exists() == (outcome == 'ok'), result
        assert ('need-source=true' in output.read_text()) == (outcome == 'fallback'), result
        print('ok: cache', tool, outcome)

    cargo = fakebin / 'cargo'
    cargo.write_text("""#!/usr/bin/env python3
from pathlib import Path
import os, sys
args = sys.argv[1:]
root = Path(args[args.index('--root') + 1])
tag = [] if os.environ['BUILD_VERSION'] == 'latest' else ['--tag', os.environ['BUILD_VERSION']]
assert args == ['install', '--locked', '--git', 'https://github.com/fixture/m1-fmt.git',
                *tag, '--root', str(root), 'm1-fmt'], args
binary = root / 'bin/m1-fmt'
binary.parent.mkdir()
binary.write_text(os.environ['PAYLOAD'])
binary.chmod(0o755)
""")
    cargo.chmod(0o755)
    for tag, reported, expected in [('v1.0.0', 'm1-fmt 2.0.0', 1), ('v1.0.0', 'm1-fmt 1.0.0', 0),
                                    ('latest', 'm1-fmt 2.0.0', 0)]:
        case = root / ('build-' + tag + '-' + str(expected))
        env = environment(case, 'm1-fmt', tag)
        dest = case / 'install-root/.local/bin/m1-fmt'
        dest.parent.mkdir(parents=True)
        dest.write_text('existing tool')
        env.update(PACKAGE='', BUILD_VERSION=tag, BUILD_REPO='fixture/m1-fmt', REPORTED=reported)
        result = run(build_script, env, case)
        assert result.returncode == expected, result
        assert dest.read_text() == (payload if expected == 0 else 'existing tool'), result
        assert not list((case / 'temp').glob('m1-install.*')), 'staging directory left behind'
        print('ok: source build', tag, reported)
print('PASS: install-download-status')
PY
