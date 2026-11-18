"""Small native process tests; these are not paper measurements."""
import argparse
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import collect_rss_tree as collector


class DiscoveryTests(unittest.TestCase):
    def without_children_api(self):
        original = Path.read_text

        def read(path, *args, **kwargs):
            if path.name == 'children':
                raise FileNotFoundError(str(path))
            return original(path, *args, **kwargs)

        return patch.object(Path, 'read_text', read)

    def test_missing_optional_api_finds_live_child(self):
        child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(10)'])
        try:
            with self.without_children_api():
                self.assertIn(child.pid, collector.children(os.getpid()))
        finally:
            child.terminate()
            child.wait()

    def test_available_empty_api_does_not_scan_proc(self):
        with patch.object(Path, 'read_text', return_value=''), \
                patch.object(collector, 'identity', side_effect=AssertionError('unexpected scan')):
            self.assertEqual(collector.children(os.getpid()), set())

    def test_shared_snapshot_avoids_reprobing_each_process(self):
        child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(10)'])
        original = Path.read_text
        probes = []

        def read(path, *args, **kwargs):
            if path.name == 'children':
                probes.append(str(path))
                raise FileNotFoundError(str(path))
            return original(path, *args, **kwargs)

        try:
            with patch.object(Path, 'read_text', read):
                snapshot = {}
                self.assertIn(child.pid, collector.children(os.getpid(), snapshot))
                first_probes = list(probes)
                self.assertTrue(first_probes)
                self.assertEqual(collector.children(child.pid, snapshot), set())
                self.assertEqual(probes, first_probes)
        finally:
            child.terminate()
            child.wait()

    def test_fallback_samples_and_reaps_adopted_descendant(self):
        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary) / 'observations'
            args = argparse.Namespace(output=output, proc_profile='linux', smaps_rollup=False,
                workload_id='discovery-regression', system_label='local', boot_run_id='test',
                threads=1, interval_ms=20, timeout=10, no_sampling=False)
            # The root exits while its child retains live memory. The collector
            # must sample and reap that adopted child through ECHILD.
            child_code = 'import time; memory=bytearray(16*1024*1024); time.sleep(0.6)'
            root_code = 'import subprocess,sys; subprocess.Popen([sys.executable,"-c",' + repr(child_code) + '])'
            with self.without_children_api():
                self.assertEqual(collector.collect(args, [sys.executable, '-c', root_code]), 0)
            report = json.loads((output / 'summary.json').read_text())
            self.assertEqual(report['status'], 'passed')
            self.assertTrue(report['all_descendants_reaped'])
            self.assertGreaterEqual(report['nonempty_samples'], 10)
            self.assertGreater(report['sampled_peak_sum_rss_bytes'], 16*1024*1024)
            self.assertEqual(len(report['reaped_processes']), 2)
            self.assertTrue(all(row['exit_code'] == 0 for row in report['reaped_processes']))

    def test_status_retains_discovery_identity_and_rejects_pid_reuse(self):
        child = subprocess.Popen(['sleep', '10'])
        try:
            row = collector.identity(child.pid)
            status = collector.selected_status(row)
            self.assertEqual(collector.key(status), collector.key(row))
            self.assertEqual(status['raw_stat_before'], row['raw_stat'])
            self.assertIn('VmRSS', status['raw_status_fields'])
            reused = dict(row, start_ticks=row['start_ticks'] + 1)
            with patch.object(collector, 'identity', return_value=reused):
                self.assertIsNone(collector.selected_status(row))
        finally:
            child.terminate()
            child.wait()

    def test_snapshot_never_admits_a_new_unrelated_identity(self):
        tree = collector.OwnedTree.__new__(collector.OwnedTree)
        tree.self = dict(pid=100)
        tree.root = dict(pid=200)
        tree.known = {(200, 10): dict(pid=200, start_ticks=10, ppid=100)}
        tree.events = io.StringIO()

        def snapshot(parent, fallback):
            if parent != 100:
                return set()
            # The old PID is now a new identity. A stale PPID edge cannot
            # override the actual new process's unrelated parentage.
            fallback['identities'] = {200: dict(pid=200, start_ticks=20, ppid=100)}
            return {200}

        unrelated = dict(pid=200, start_ticks=20, ppid=999)
        with patch.object(collector, 'children', side_effect=snapshot), \
                patch.object(collector, 'identity', return_value=unrelated):
            self.assertEqual(tree.discover(), {})
        self.assertEqual(set(tree.known), {(200, 10)})

    def test_baseline_exclusion_ends_with_the_actual_process(self):
        child = subprocess.Popen(['sleep', '10'])
        baseline = None
        try:
            row = collector.identity(child.pid)
            baseline = collector.UnownedBaseline({child.pid: row}, os.getpid())
            self.assertTrue(baseline.excludes(child.pid))
            self.assertEqual(baseline.identities, [row])
            child.terminate()
            child.wait()
            self.assertFalse(baseline.excludes(child.pid))
            self.assertNotIn(child.pid, baseline.entries)
        finally:
            if child.poll() is None:
                child.terminate()
                child.wait()
            if baseline is not None:
                baseline.close()

    def test_reused_pid_is_not_added_to_baseline(self):
        child = subprocess.Popen(['sleep', '10'])
        try:
            row = collector.identity(child.pid)
            with patch.object(collector, 'identity', return_value=dict(row, start_ticks=row['start_ticks'] + 1)):
                baseline = collector.UnownedBaseline({child.pid: row}, os.getpid())
            try:
                self.assertFalse(baseline.excludes(child.pid))
                self.assertEqual(baseline.identities, [])
            finally:
                baseline.close()
        finally:
            child.terminate()
            child.wait()

    def test_new_process_is_discovered_beside_live_baseline_process(self):
        old = subprocess.Popen(['sleep', '10'])
        new = None
        baseline = None
        try:
            baseline = collector.UnownedBaseline({old.pid: collector.identity(old.pid)}, os.getpid())
            new = subprocess.Popen(['sleep', '10'])
            with self.without_children_api():
                snapshot = {'unowned_baseline': baseline}
                children = collector.children(os.getpid(), snapshot)
            self.assertNotIn(old.pid, children)
            self.assertIn(new.pid, children)
            self.assertEqual(collector.key(snapshot['identities'][new.pid]), collector.key(collector.identity(new.pid)))
        finally:
            for child in (new, old):
                if child is not None:
                    child.terminate()
                    child.wait()
            if baseline is not None:
                baseline.close()

    def test_unavailable_pidfd_keeps_full_discovery(self):
        child = subprocess.Popen(['sleep', '10'])
        baseline = None
        try:
            with patch.object(collector.os, 'pidfd_open', side_effect=PermissionError('unavailable')):
                baseline = collector.UnownedBaseline({child.pid: collector.identity(child.pid)}, os.getpid())
            self.assertFalse(baseline.excludes(child.pid))
            with self.without_children_api():
                self.assertIn(child.pid, collector.children(os.getpid(), {'unowned_baseline': baseline}))
        finally:
            child.terminate()
            child.wait()
            if baseline is not None:
                baseline.close()

    def test_exited_baseline_pid_is_reread_after_directory_scan(self):
        class Baseline:
            def live_snapshot(self):
                return {200}

            def retired(self):
                return {200}

        replacement = dict(pid=200, start_ticks=20, ppid=100)
        snapshot = {'unowned_baseline': Baseline()}
        with patch.object(Path, 'iterdir', return_value=[Path('/proc/100/task/100')]), \
                self.without_children_api(), \
                patch.object(collector.os, 'listdir', return_value=['200']), \
                patch.object(collector, 'identity', return_value=replacement) as read:
            self.assertEqual(collector.children(100, snapshot), {200})
        read.assert_called_once_with(200)
        self.assertEqual(snapshot['identities'][200], replacement)

    def test_live_baseline_snapshot_does_not_read_excluded_stat(self):
        class Baseline:
            def live_snapshot(self):
                return {200}

            def retired(self):
                return set()

        with patch.object(Path, 'iterdir', return_value=[Path('/proc/100/task/100')]), \
                self.without_children_api(), \
                patch.object(collector.os, 'listdir', return_value=['200']), \
                patch.object(collector, 'identity', side_effect=AssertionError('live unrelated stat read')):
            self.assertEqual(collector.children(100, {'unowned_baseline': Baseline()}), set())


if __name__ == '__main__':
    unittest.main()
