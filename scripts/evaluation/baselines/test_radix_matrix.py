#!/usr/bin/env python3
"""Check resume safety without starting QEMU."""
import argparse
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import radix_matrix


class MatrixTests(unittest.TestCase):
    def fixture(self, root):
        artifact = root / "kernel"
        artifact.write_bytes(b"kernel")
        plan = root / "plan.json"
        trials = [{"id": name, "output": str(root / name), "argv": ["unused"]}
                  for name in ("passed", "failed", "pending")]
        plan.write_text(json.dumps({"artifacts": {str(artifact): radix_matrix.digest(artifact)}, "trials": trials}))
        for name, status in (("passed", "passed"), ("failed", "error")):
            (root / name).mkdir()
            (root / name / "result.json").write_text(json.dumps({"status": status}))
        return argparse.Namespace(plan=plan, max_trials=0, max_seconds=None, stop_on_error=False)

    def test_terminal_failures_are_preserved_and_not_retried(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            args = self.fixture(root)
            with patch("radix_matrix.subprocess.run") as launch:
                self.assertEqual(radix_matrix.run(args), 1)
                launch.assert_not_called()
            summary = json.loads((root / "summary.json").read_text())
            self.assertEqual(summary["error"], ["failed"])
            self.assertEqual(summary["unrun"], ["pending"])

    def test_changed_artifact_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            args = self.fixture(root)
            (root / "kernel").write_bytes(b"different kernel")
            with self.assertRaisesRegex(ValueError, "artifact changed"):
                radix_matrix.run(args)

    def test_incomplete_attempt_not_overwritten(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            args = self.fixture(root)
            (root / "pending").mkdir()
            with self.assertRaisesRegex(ValueError, "Interrupted attempt"):
                radix_matrix.run(args)


if __name__ == "__main__":
    unittest.main()
