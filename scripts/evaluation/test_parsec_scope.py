"""Replay the actual paper workload wrapper against a recording VM stub."""
import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

import run_matrix


class ParsecScopeTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        source = Path(__file__).resolve().parents[1] / 'step_by_step_scripts/allparsec.sh'
        shutil.copyfile(source, self.root / 'allparsec.sh')
        stub = self.root / 'bench.sh'
        stub.write_text('#!/bin/bash\nprintf "%s\\n" "$3" >> "$SCOPE_RECORD"\n')
        stub.chmod(0o755)
        self.record = self.root / 'invocations'

    def replay(self, apps=None):
        env = dict(os.environ, CORTEN_THREAD_COUNTS='1 8', SCOPE_RECORD=str(self.record))
        env.pop('CORTEN_PARSEC_BENCHES', None)
        if apps is not None:
            env['CORTEN_PARSEC_BENCHES'] = ' '.join(apps)
        return subprocess.run(['bash', str(self.root / 'allparsec.sh'), 'linux'], env=env,
                              capture_output=True, text=True)

    def test_default_paper_selection_and_expected_guest_count_agree(self):
        result = self.replay()
        self.assertEqual(result.returncode, 0, result.stderr)
        commands = self.record.read_text().splitlines()
        self.assertEqual(len(commands), 20)
        self.assertFalse(any(' ferret ' in cmd or ' x264 ' in cmd for cmd in commands))
        args = argparse.Namespace(**dict(run_matrix.DEFAULTS, families=['parsec'], systems=['linux'], repeats=1))
        entry, = run_matrix.make_entries(args, self.root)
        self.assertEqual(entry['expected_guests'], len(commands))
        self.assertEqual(entry['parsec_apps'], run_matrix.PARSEC_PAPER_APPS)

    def test_explicit_all_twelve_selection_includes_excluded_apps(self):
        result = self.replay(run_matrix.PARSEC_ALL_APPS)
        self.assertEqual(result.returncode, 0, result.stderr)
        commands = self.record.read_text().splitlines()
        self.assertEqual(len(commands), 24)
        self.assertTrue(any(' ferret ' in cmd for cmd in commands))
        self.assertTrue(any(' x264 ' in cmd for cmd in commands))

    def test_duplicate_unknown_and_empty_selections_fail_before_guest(self):
        for apps in [['dedup', 'dedup'], ['unknown'], [' ']]:
            with self.subTest(apps=apps):
                self.assertEqual(self.replay(apps).returncode, 2)
                self.assertFalse(self.record.exists())


if __name__ == '__main__':
    unittest.main()
