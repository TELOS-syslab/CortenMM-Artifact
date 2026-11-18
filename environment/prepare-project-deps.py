#!/usr/bin/env python3
"""Fetch locked project/SDK/rust-src dependencies, then verify offline resolution.
Run inside the development container against a disposable exact source extraction.
No compilation, toolchain installation, or lockfile update is performed.
"""
import argparse
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import time

TOOLCHAIN = 'nightly-2026-07-21'
STD = Path('/root/.rustup/toolchains') / (TOOLCHAIN + '-x86_64-unknown-linux-gnu/lib/rustlib/src/rust/library')

def read_lock(path):
    return path.read_bytes()

def run_owned(cmd, **kwargs):
    proc = subprocess.Popen(cmd, start_new_session=True, **kwargs)
    try:
        return proc.wait(timeout=900)
    except BaseException:
        try:
            os.killpg(proc.pid, signal.SIGTERM)
        except ProcessLookupError:
            pass
        try:
            proc.wait(timeout=15)
        except subprocess.TimeoutExpired:
            pass
        # The leader can exit before Git children; always finish the owned group.
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        proc.wait(timeout=15)
        raise

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--source', type=Path, required=True)
    ap.add_argument('--output', type=Path, required=True)
    ap.add_argument('--proxy', default='http://localhost:32451')
    args = ap.parse_args()
    source = args.source.resolve()
    out = args.output.resolve()
    out.mkdir(parents=True, exist_ok=False)
    paths = {'kernel': source/'Cargo.lock', 'sdk': source/'osdk/Cargo.lock', 'installed_std': STD/'Cargo.lock'}
    before = {name: read_lock(path) for name, path in paths.items()}
    report = {'status': 'running', 'toolchain': TOOLCHAIN, 'commands': [], 'builds': 0, 'guests': 0}
    def save():
        (out/'result.json').write_text(json.dumps(report, indent=2)+'\n')
    save()
    try:
        # A private copy keeps Cargo's manifest traversal away from installed sources.
        shutil.copytree(STD, out/'rust-library', symlinks=True)
        paths['private_std'] = out/'rust-library/Cargo.lock'
        before['private_std'] = read_lock(paths['private_std'])
        assert before['private_std'] == before['installed_std']
        env = {'PATH': '/root/.cargo/bin:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin',
               'HOME': '/root', 'CARGO_HOME': '/root/.cargo', 'RUSTUP_HOME': '/root/.rustup',
               'RUSTUP_TOOLCHAIN': TOOLCHAIN, 'RUSTUP_AUTO_INSTALL': '0',
               'CARGO_TARGET_DIR': str(out/'unused-target'),
               'CARGO_HTTP_PROXY': args.proxy, 'HTTP_PROXY': args.proxy, 'HTTPS_PROXY': args.proxy,
               'http_proxy': args.proxy, 'https_proxy': args.proxy, 'CARGO_NET_RETRY': '2',
               'CARGO_HTTP_TIMEOUT': '60'}
        manifests = [('sdk', source/'osdk/Cargo.toml'), ('kernel', source/'Cargo.toml'), ('std', out/'rust-library/Cargo.toml')]
        for phase in ['fetch', 'offline-fetch', 'offline-metadata']:
            for name, manifest in manifests:
                cmd = ['cargo', '+'+TOOLCHAIN]
                cmd += ['metadata', '--format-version', '1'] if phase == 'offline-metadata' else ['fetch']
                cmd += ['--locked', '--manifest-path', str(manifest)]
                if phase.startswith('offline'):
                    cmd += ['--offline']
                entry = {'phase':phase, 'manifest':name, 'argv':cmd, 'start_unix':time.time()}
                report['commands'].append(entry); save()
                with (out/f'{phase}-{name}.stdout').open('w') as stdout, (out/f'{phase}-{name}.stderr').open('w') as stderr:
                    code = run_owned(cmd, cwd=out, env={**env, 'CARGO_NET_OFFLINE': str(phase.startswith('offline')).lower()}, stdout=stdout, stderr=stderr)
                entry.update(returncode=code, end_unix=time.time()); save()
                if code:
                    raise RuntimeError(f'{phase} {name} failed: {code}')
                assert all(read_lock(path) == before[key] for key, path in paths.items()), 'Lockfile changed'
        report['status'] = 'passed'
    except BaseException as exc:
        report.update(status='failed', error=str(exc))
        raise
    finally:
        report['locks_unchanged'] = all(read_lock(path) == before[name] for name,path in paths.items())
        save()

if __name__ == '__main__':
    main()
