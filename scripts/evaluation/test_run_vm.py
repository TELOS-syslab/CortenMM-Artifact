"""Exercise the serial runner against real subprocesses, including failure paths."""

import json
import os
import signal
import time
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


RUNNER = Path(__file__).with_name("run_vm.py")


class SerialRunnerTest(unittest.TestCase):
    def exercise(self, command, launch=None, timeout=2):
        with tempfile.TemporaryDirectory() as output:
            result = subprocess.run(
                [sys.executable, str(RUNNER), "--output", output, "--cwd", output,
                 "--command", command, "--boot-timeout", "3", "--timeout", str(timeout),
                 "--quiet", "--", *(launch or ["env", "PS1=~ # ", "bash", "--noprofile", "--norc", "-i"])],
                capture_output=True, timeout=20,
            )
            record = json.loads((Path(output) / "result.json").read_text())
            serial = (Path(output) / "serial.log").read_text()
            return result, record, serial

    def test_success_captures_output(self):
        result, record, serial = self.exercise("printf 'measurement=42\\n'")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(record["status"], "passed")
        self.assertEqual(record["guest_exit_code"], 0)
        self.assertIn("measurement=42", serial)
        self.assertEqual(len(record["serial_sha256"]), 64)

    def test_guest_failure_is_not_successful_boot(self):
        result, record, _ = self.exercise("exit 7")
        self.assertEqual(result.returncode, 1)
        self.assertEqual(record["status"], "failed")
        self.assertEqual(record["guest_exit_code"], 7)

    def test_launcher_exit_fails_without_waiting_for_prompt(self):
        result, record, _ = self.exercise("true", launch=["/bin/false"])
        self.assertEqual(result.returncode, 1)
        self.assertEqual(record["status"], "error")
        self.assertLess(record["elapsed_seconds"], 3)

    def test_workload_timeout_is_recorded(self):
        result, record, _ = self.exercise("sleep 30", timeout=0.1)
        self.assertEqual(result.returncode, 1)
        self.assertEqual(record["status"], "error")
        self.assertIn("Workload timed out", record["error"])

    def test_sigterm_retains_error_and_cleans_launcher_group(self):
        with tempfile.TemporaryDirectory() as output:
            directory = Path(output)
            launcher = """import os, pathlib, signal, subprocess, sys, time
out = pathlib.Path(sys.argv[1])
child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)'])
def cleanup(*_):
    child.wait(timeout=5)
    (out / 'cleanup-started').touch()
    time.sleep(0.5)
    raise SystemExit(0)
signal.signal(signal.SIGTERM, cleanup)
(out / 'pids').write_text(str(os.getpid()) + ' ' + str(child.pid))
print('launcher ready', flush=True)
time.sleep(30)
"""
            proc = subprocess.Popen([sys.executable, str(RUNNER), "--output", output, "--cwd", output,
                                     "--command", "true", "--boot-timeout", "20", "--quiet", "--",
                                     sys.executable, "-c", launcher, output],
                                    stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            pids = []
            try:
                deadline = time.monotonic() + 5
                while not (directory / 'pids').exists() and proc.poll() is None and time.monotonic() < deadline:
                    time.sleep(0.02)
                self.assertTrue((directory / 'pids').exists(), "Launcher did not start")
                pids = [int(pid) for pid in (directory / 'pids').read_text().split()]
                proc.send_signal(signal.SIGTERM)
                deadline = time.monotonic() + 5
                while not (directory / 'cleanup-started').exists() and proc.poll() is None and time.monotonic() < deadline:
                    time.sleep(0.02)
                self.assertTrue((directory / 'cleanup-started').exists(), "Launcher group was not terminated")
                proc.send_signal(signal.SIGTERM)  # Must not interrupt the finally block.
                _, stderr = proc.communicate(timeout=10)
                self.assertEqual(proc.returncode, 1, stderr)
                record = json.loads((directory / 'result.json').read_text())
                self.assertEqual(record['status'], 'error')
                self.assertIn('KeyboardInterrupt: terminated by SIGTERM', record['error'])
                self.assertEqual(record['launcher_exit_code'], 0)
                self.assertEqual(len(record['serial_sha256']), 64)
                for pid in pids:
                    with self.assertRaises(ProcessLookupError):
                        os.kill(pid, 0)
            finally:
                if proc.poll() is None:
                    proc.kill()
                proc.communicate(timeout=5)
                for pid in pids:
                    try:
                        os.kill(pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass

    def test_serial_carriage_return_translation(self):
        fake_console = (
            "import sys,re,time; print('~ # ',end='',flush=True); "
            "sys.stdin.readline(); line=sys.stdin.readline(); "
            "token=re.search(r'CORTEN_RESULT_[a-f0-9]+',line)[0]; "
            "print('\\r\\r\\n'+token+':0\\r\\r',flush=True); sys.stdin.readline()"
        )
        result, record, _ = self.exercise("true", [sys.executable, "-c", fake_console])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(record["status"], "passed")


if __name__ == "__main__":
    unittest.main()
