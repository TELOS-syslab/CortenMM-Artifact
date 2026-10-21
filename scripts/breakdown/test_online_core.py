#!/usr/bin/env python3
"""Compile and run the production allocation-free Rust accounting tests on host."""
import argparse
from pathlib import Path
import subprocess
import tempfile


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--tree', type=Path, default=Path(__file__).resolve().parents[2] / 'cortenmm-adv')
    args = parser.parse_args()
    source = (args.tree / 'ostd/src/mm/breakdown.rs').read_text()
    # Use the actual phase enum so accidental ordinal drift is covered.
    enum = source[source.index('pub enum Phase {'):source.index('\nimpl Phase {')]
    module = (args.tree / 'ostd/src/mm/breakdown/aggregate.rs').resolve()
    with tempfile.TemporaryDirectory(prefix='online-core-') as temp:
        temp = Path(temp)
        harness = temp / 'test.rs'
        harness.write_text('#![allow(dead_code)]\n#[derive(Clone, Copy)]\n#[repr(u8)]\n' + enum +
                           '\n#[path=' + __import__('json').dumps(str(module)) + ']\nmod aggregate;\n')
        subprocess.run(['rustc', '--test', str(harness), '-o', str(temp/'tests')], check=True)
        subprocess.run([str(temp/'tests')], check=True)


if __name__ == '__main__': main()
