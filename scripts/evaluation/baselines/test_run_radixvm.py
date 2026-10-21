#!/usr/bin/env python3
"""Exercise collection failures without launching a VM."""
import json
from pathlib import Path
import sys
import tempfile
import unittest

from run_radixvm import guest_command, run_trial, validate_output


class RadixCollectionTests(unittest.TestCase):
    def trial(self, behavior):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            code = "import sys,time\nprint('$ ',flush=True)\nline=input()\n" + behavior
            result = run_trial([sys.executable, "-c", code], root, root / "result",
                               "./s_pf 0 1", "pf", 1, 1, None, [], 3, .3)
            self.assertEqual(result, json.loads((root / "result/result.json").read_text()))
            return result

    def test_complete_micro(self):
        result = self.trial("print('RESULTS of 1 threads'); print(' Avg Lat (ns):'+' 100'*32); print(line.split('echo ')[1],flush=True); time.sleep(30)")
        self.assertEqual(result["status"], "passed")
        self.assertEqual(result["measurement"]["throughput_ops_per_us_last16"], 10)
        self.assertIsNotNone(result["launcher_exit_code"])

    def test_marker_does_not_hide_abort(self):
        result = self.trial("print('Abort.'); print(line.split('echo ')[1],flush=True); time.sleep(30)")
        self.assertEqual(result["status"], "error")
        self.assertNotIn("measurement", result)

    def test_incomplete_output_is_error(self):
        result = self.trial("print('RESULTS of 1 threads'); print(' Avg Lat (ns): 100'); print(line.split('echo ')[1],flush=True); time.sleep(30)")
        self.assertEqual(result["status"], "error")

    def test_timeout_and_early_exit(self):
        for behavior in ["time.sleep(30)", "sys.exit(0)"]:
            with self.subTest(behavior=behavior):
                self.assertEqual(self.trial(behavior)["status"], "error")

    def test_actual_thread_count_retained(self):
        self.assertEqual(validate_output(b"127, 750\n", "metis", 127)["threads"], 127)
        with self.assertRaises(ValueError):
            validate_output(b"127, 750\n", "metis", 128)

    def test_all_original_mapping_modes(self):
        self.assertEqual(guest_command("mmap", 64), "./s_mmap unfixed 64")
        self.assertEqual(guest_command("mmap", 64, "low", "fixed"), "./s_mmap fixed 0 64")
        self.assertEqual(guest_command("mmap_pf", 64, "high"), "./s_mmap_pf fixed 1 64")
        self.assertEqual(guest_command("munmap_virt", 127, "high"), "./s_munmap_v 1 127")

    def test_metis_duplicate_rows_rejected(self):
        with self.assertRaises(ValueError):
            validate_output(b"1, 750\n1, 751\n", "metis", 1)


if __name__ == "__main__":
    unittest.main()
