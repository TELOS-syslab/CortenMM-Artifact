"""Real lightweight script replay: no VM, build, or large artifact reads."""
import contextlib
import importlib.util
import io
import json
import os
from pathlib import Path
import subprocess
import signal
import threading
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

spec = importlib.util.spec_from_file_location("run_matrix", Path(__file__).with_name("run_matrix.py"))
matrix = importlib.util.module_from_spec(spec)
spec.loader.exec_module(matrix)


class MatrixResumeTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.output = self.root / "results"
        self.scripts = self.root / "scripts/step_by_step_scripts"
        self.scripts.mkdir(parents=True)
        subprocess.run(["git", "init", "-q", str(self.root)], check=True)
        self.mode = self.root / "mode"
        self.mode.write_text("pass")
        # Fixture control file is outside source provenance, like VM outcomes.
        script = '''#!/bin/bash
exec python3 - "$CORTEN_RESULTS_DIR" "MODE" <<'SCRIPT'
import hashlib, json, os, pathlib, sys, time
out = pathlib.Path(sys.argv[1])
mode = pathlib.Path(sys.argv[2]).read_text().strip()
if mode == 'error':
    raise SystemExit(7)
if mode == 'hang':
    (out / 'pid').write_text(str(os.getpid()))
    time.sleep(30)
for i in range(1 if mode in ('partial', 'skip') else 2):
    run = out / 'runs' / str(i)
    run.mkdir(parents=True)
    raw = ('***TEST_START*** Using %d threads Time consumed: 1000000 ns ***TEST_END***' % (i + 1)).encode()
    (run / 'serial.log').write_bytes(raw)
    (run / 'result.json').write_text(json.dumps({'status': 'passed', 'guest_exit_code': 0, 'serial_sha256': hashlib.sha256(raw).hexdigest()}))
if mode == 'partial':
    raise SystemExit(9)
SCRIPT
'''.replace('MODE', str(self.mode))
        for name in ["macrojvm", "macrometis"]:
            (self.scripts / (name + ".sh")).write_text(script)
        self.base = ["--output", str(self.output), "--systems", "linux", "--families", "jvm",
                     "--threads", "1 2", "--repeats", "1"]
        self.check_output = patch.object(matrix.subprocess, "check_output", return_value="fixture-revision\n")
        self.check_output.start()
        self.addCleanup(self.check_output.stop)

    def run_matrix(self, *args, base=True):
        with contextlib.redirect_stdout(io.StringIO()) as out, contextlib.redirect_stderr(io.StringIO()) as err:
            code = matrix.main((self.base if base else ["--output", str(self.output)]) + list(args), self.root)
        self.error = err.getvalue()
        self.stdout = out.getvalue()
        return code

    def record(self):
        return json.loads((self.output / "matrix.json").read_text())

    def save_record(self, value):
        (self.output / "matrix.json").write_text(json.dumps(value))

    def test_input_identity_survives_link_changes_but_rejects_changed_bytes(self):
        archive = self.root / 'archive.bin'
        archive.write_bytes(b'original')
        original = matrix.identity(archive)
        linked = self.root / 'bundle-link.bin'
        os.link(archive, linked)
        linked.unlink()
        os.utime(archive, ns=(archive.stat().st_atime_ns, archive.stat().st_mtime_ns + 1000))
        self.assertEqual(matrix.identity(archive), original)
        saved_time = archive.stat().st_mtime_ns
        archive.write_bytes(b'modified')  # Same length, deliberately restore mtime.
        os.utime(archive, ns=(archive.stat().st_atime_ns, saved_time))
        self.assertNotEqual(matrix.identity(archive), original)

    def test_input_cache_is_only_within_one_provenance_invocation(self):
        archive = self.root / 'shared-input.bin'
        archive.write_bytes(b'payload')
        cache = {}
        with patch.object(matrix, 'file_hash', wraps=matrix.file_hash) as hashed:
            self.assertEqual(matrix.identity(archive, cache), matrix.identity(archive, cache))
            self.assertEqual(hashed.call_count, 1)
            matrix.identity(archive, {})
            self.assertEqual(hashed.call_count, 2)

    def test_dry_plan_executes_once_and_inherits_options(self):
        self.assertEqual(self.run_matrix("--dry-run"), 0, self.error)
        self.assertFalse(list(self.output.glob("trial-*")))
        plan = (self.output / "plan.json").read_bytes()
        self.assertEqual(self.run_matrix("--resume", base=False), 0, self.error)
        record = (self.output / "matrix.json").read_bytes()
        self.assertEqual(self.run_matrix("--resume", "--retry-failed", base=False), 0, self.error)
        self.assertEqual((self.output / "matrix.json").read_bytes(), record)
        self.assertEqual((self.output / "plan.json").read_bytes(), plan)
        entry = self.record()["entries"][0]
        self.assertEqual(len(entry["attempts"]), 1)
        self.assertEqual(entry["status"], "passed")

    def test_failed_partial_requires_explicit_retry_preserves_evidence(self):
        self.mode.write_text("partial")
        self.assertEqual(self.run_matrix(), 1)
        entry = self.record()["entries"][0]
        self.assertIsNone(entry["output"])
        old = Path(entry["attempts"][0]["output"])
        original = {str(p): p.read_bytes() for p in old.rglob("*") if p.is_file()}
        self.mode.write_text("pass")
        self.assertEqual(self.run_matrix("--resume", base=False), 1)
        self.assertEqual(len(self.record()["entries"][0]["attempts"]), 1)
        self.assertEqual(self.run_matrix("--resume", "--retry-failed", base=False), 0, self.error)
        entry = self.record()["entries"][0]
        self.assertEqual([a["status"] for a in entry["attempts"]], ["failed", "passed"])
        self.assertTrue(entry["output"].endswith("attempt-0002"))
        for path, data in original.items():
            self.assertEqual(Path(path).read_bytes(), data)

    def test_checkpoint_then_resume_preserves_plan_and_successful_evidence(self):
        self.base += ["--families", "jvm", "metis", "--repeats", "2"]
        self.assertEqual(self.run_matrix("--dry-run", "--max-entries", "1"), 0)
        plan = (self.output / "plan.json").read_bytes()
        self.assertNotIn("max_entries", json.loads(plan)["config"])
        self.assertEqual(self.run_matrix("--resume", "--max-entries", "1", base=False), 3, self.error)
        record = self.record()
        self.assertEqual([e["status"] for e in record["entries"]], ["passed", "planned", "planned", "planned"])
        self.assertEqual(record["checkpoint"]["remaining"], 3)
        self.assertFalse(record["checkpoint"]["matrix_complete"])
        self.assertIn("CHECKPOINT", self.stdout)
        self.assertIn("matrix incomplete", self.stdout)
        first = record["entries"][0]
        retained = {str(p): p.read_bytes() for p in Path(first["output"]).rglob("*") if p.is_file()}
        # The operational limit may change without changing the immutable plan.
        self.assertEqual(self.run_matrix("--resume", "--max-entries", "2", base=False), 3, self.error)
        self.assertEqual(self.record()["checkpoint"]["executed_entries"], 2)
        self.assertEqual(self.record()["checkpoint"]["remaining"], 1)
        self.assertEqual(self.run_matrix("--resume", "--max-entries", "1", base=False), 0, self.error)
        record = self.record()
        self.assertNotIn("checkpoint", record)
        self.assertTrue(all(e["status"] == "passed" and len(e["attempts"]) == 1 for e in record["entries"]))
        self.assertEqual(record["entries"][0], first)
        for path, data in retained.items():
            self.assertEqual(Path(path).read_bytes(), data)
        self.assertEqual((self.output / "plan.json").read_bytes(), plan)

    def test_checkpoint_limit_must_be_positive_before_plan_creation(self):
        for value in ("0", "-1"):
            self.assertEqual(self.run_matrix("--max-entries", value), 2)
            self.assertIn("must be positive", self.error)
            self.assertFalse((self.output / "plan.json").exists())

    def test_fixed_ablation_preserves_labels_flags_scope_and_resume(self):
        self.base = ["--output", str(self.output), "--systems", "corten-adv", "--families", "jvm", "metis",
                     "--threads", "1 2", "--repeats", "2", "--only-ablation", "base"]
        self.assertEqual(self.run_matrix("--dry-run"), 0, self.error)
        original = (self.output / "plan.json").read_bytes()
        plan = json.loads(original)
        self.assertEqual(len(plan['entries']), 4)
        self.assertTrue(all(row['system'] == 'corten-base' and row['make_args'] ==
                            'BENCH_FEATURES=artifact_busy_poll FEATURES=single_vmar_alloc'
                            and row['argv'][-1] == 'corten-adv' for row in plan['entries']))
        self.assertEqual(self.run_matrix("--resume", "--max-entries", "1", base=False), 3, self.error)
        self.assertEqual(self.run_matrix("--resume", base=False), 0, self.error)
        self.assertEqual((self.output / "plan.json").read_bytes(), original)
        self.assertEqual(self.run_matrix("--resume", "--only-ablation", "dva", base=False), 2)

    def test_fixed_ablation_rejects_ambiguous_systems_families_and_overrides(self):
        for extra in (["--systems", "linux"], ["--families", "micro"], ["--no-ablations"]):
            self.assertEqual(self.run_matrix("--systems", "corten-adv", "--only-ablation", "dva", *extra), 2)
            self.assertFalse((self.output / "plan.json").exists())
        with patch.dict(os.environ, {'CORTEN_RUN_ARGS': 'FEATURES=other'}):
            self.assertEqual(self.run_matrix("--systems", "corten-adv", "--only-ablation", "dva"), 2)
            self.assertFalse((self.output / "plan.json").exists())

    def test_fixed_dva_pins_empty_features_against_ambient_base_feature(self):
        with patch.dict(os.environ, {'FEATURES': 'single_vmar_alloc'}):
            self.assertEqual(self.run_matrix("--systems", "corten-adv", "--only-ablation", "dva", "--dry-run"), 0, self.error)
        plan = json.loads((self.output / 'plan.json').read_text())
        self.assertEqual([row['system'] for row in plan['entries']], ['corten-adv-dva'])
        self.assertEqual(plan['entries'][0]['make_args'], 'BENCH_FEATURES=artifact_busy_poll FEATURES=')

    def test_checkpoint_does_not_mask_failures(self):
        self.base += ["--families", "jvm", "metis"]
        self.mode.write_text("error")
        self.assertEqual(self.run_matrix("--max-entries", "1"), 1)
        self.assertNotIn("checkpoint", self.record())
        self.assertEqual(self.run_matrix("--resume", "--retry-failed", "--keep-going",
                                         "--max-entries", "1", base=False), 1)
        record = self.record()
        self.assertEqual([e["status"] for e in record["entries"]], ["failed", "planned"])
        self.assertEqual(record["checkpoint"]["remaining_status_counts"]["failed"], 1)
        self.mode.write_text("pass")
        self.assertEqual(self.run_matrix("--resume", "--retry-failed", "--max-entries", "1", base=False), 3)
        self.assertEqual(self.run_matrix("--resume", base=False), 0)

    def test_zero_exit_with_skipped_guests_is_failure(self):
        self.mode.write_text("skip")
        self.assertEqual(self.run_matrix(), 1)
        self.assertIn("Expected 2", self.record()["entries"][0]["attempts"][0]["error"])
        self.assertIsNone(self.record()["entries"][0]["output"])

    def test_running_attempt_never_becomes_success_without_retry(self):
        self.assertEqual(self.run_matrix("--dry-run"), 0)
        record = self.record()
        entry = record["entries"][0]
        directory = self.output / entry["id"] / "attempt-0001"
        directory.mkdir(parents=True)
        (directory / "partial.log").write_text("keep")
        entry.update(status="running", attempts=[dict(number=1, status="running", output=str(directory), started_unix=1)])
        self.save_record(record)
        self.assertEqual(self.run_matrix("--resume", base=False), 1)
        self.assertIsNone(self.record()["entries"][0]["output"])
        self.assertEqual(self.run_matrix("--resume", "--retry-failed", base=False), 0, self.error)
        entry = self.record()["entries"][0]
        self.assertEqual([a["status"] for a in entry["attempts"]], ["interrupted", "passed"])
        self.assertEqual((directory / "partial.log").read_text(), "keep")

    def test_no_retry_needed_for_planned_tail_and_success_retained(self):
        self.base += ["--families", "jvm", "metis"]
        self.mode.write_text("error")
        self.assertEqual(self.run_matrix(), 1)
        self.mode.write_text("pass")
        self.assertEqual(self.run_matrix("--resume", base=False), 1)
        entries = self.record()["entries"]
        self.assertEqual([e["status"] for e in entries], ["failed", "passed"])
        successful = json.dumps(entries[1], sort_keys=True)
        self.assertEqual(self.run_matrix("--resume", "--retry-failed", base=False), 0)
        self.assertEqual(json.dumps(self.record()["entries"][1], sort_keys=True), successful)

    def test_prebuilt_manifest_is_bound_and_ablations_require_separate_products(self):
        selected = self.root / 'prebuilt.json'
        product = self.root / 'kernel.iso'
        product.write_bytes(b'bound product')
        item = dict(path=str(product), sha256='fixture')
        selected.write_text(json.dumps(dict(kind='retained_ordinary_corten_builds',
            variants={'corten-adv': dict(receipt=item, artifacts=[item], build_evidence=[])}, runtime_inputs={})))
        with patch.dict(os.environ, {'CORTEN_PREBUILT_MANIFEST': str(selected)}):
            self.assertEqual(self.run_matrix('--systems', 'corten-adv', '--dry-run'), 2)
            self.assertIn('require --no-ablations', self.error)
            self.assertEqual(self.run_matrix('--systems', 'corten-adv', '--no-ablations', '--dry-run'), 0, self.error)
            plan = json.loads((self.output / 'plan.json').read_text())
            self.assertEqual(plan['provenance']['prebuilt_corten']['sha256'], matrix.file_hash(selected))
            product.write_bytes(b'changed product bytes')
            self.assertEqual(self.run_matrix('--resume', '--dry-run', base=False), 2)

    def test_config_script_source_and_input_changes_refused(self):
        self.assertEqual(self.run_matrix("--dry-run"), 0)
        self.assertEqual(self.run_matrix("--resume", "--threads", "1", base=False), 2)
        source = self.scripts / "macrojvm.sh"
        old = source.read_text()
        source.write_text(old + "\n# changed\n")
        self.assertEqual(self.run_matrix("--resume", base=False), 2)
        source.write_text(old)
        with patch.dict(os.environ, {"BENCH_MEM_GB": "8"}):
            self.assertEqual(self.run_matrix("--resume", base=False), 2)
        disk = self.root / "cortenmm-adv/test/build/bench_data.img"
        disk.parent.mkdir(parents=True)
        disk.write_text("different input")
        self.assertEqual(self.run_matrix("--resume", base=False), 2)

    def test_tampered_plan_or_guest_evidence_refused(self):
        self.assertEqual(self.run_matrix(), 0)
        record = self.record()
        manifest = next(Path(record["entries"][0]["output"]).rglob("result.json"))
        manifest.write_text('{}')
        self.assertEqual(self.run_matrix("--resume", base=False), 2)
        self.assertIn("evidence changed", self.error)
        plan_path = self.output / "plan.json"
        plan = json.loads(plan_path.read_text())
        plan["entries"][0]["threads"] = "1"
        plan_path.write_text(json.dumps(plan))
        self.assertEqual(self.run_matrix("--resume", base=False), 2)

    def test_duplicate_entries_attempts_and_arguments_refused(self):
        self.assertEqual(self.run_matrix("--threads", "1 1", "--dry-run"), 2)
        self.assertEqual(self.run_matrix("--systems", "linux", "linux", "--dry-run"), 2)
        self.assertEqual(self.run_matrix(), 0)
        record = self.record()
        record["entries"][0]["attempts"].append(record["entries"][0]["attempts"][0])
        self.save_record(record)
        self.assertEqual(self.run_matrix("--resume", base=False), 2)
        record["entries"].append(record["entries"][0])
        self.save_record(record)
        self.assertEqual(self.run_matrix("--resume", base=False), 2)

    def test_unrecorded_attempt_fails_closed(self):
        self.assertEqual(self.run_matrix("--dry-run"), 0)
        (self.output / self.record()["entries"][0]["id"] / "attempt-0001").mkdir(parents=True)
        self.assertEqual(self.run_matrix("--resume", base=False), 2)
        self.assertIn("Unrecorded", self.error)

    def test_global_and_output_exclusive_locks(self):
        for path in [self.root / "experiment_outputs/.primary-matrix.lock", self.output / ".matrix.lock"]:
            with self.subTest(path=path), matrix.lock(path):
                self.assertEqual(self.run_matrix("--dry-run"), 2)
                self.assertIn("Another matrix", self.error)
        self.assertEqual(self.run_matrix("--dry-run"), 0)
        self.assertEqual(self.run_matrix("--dry-run"), 2)

    def test_interrupt_stops_driver_and_retry_uses_new_attempt(self):
        self.mode.write_text("hang")
        timer = threading.Timer(0.3, lambda: os.kill(os.getpid(), signal.SIGINT))
        timer.start()
        try:
            self.assertEqual(self.run_matrix(), 130)
        finally:
            timer.cancel()
            timer.join()
        entry = self.record()["entries"][0]
        self.assertEqual(entry["status"], "interrupted")
        pid = int((Path(entry["attempts"][0]["output"]) / "pid").read_text())
        with self.assertRaises(ProcessLookupError):
            os.kill(pid, 0)
        self.mode.write_text("pass")
        self.assertEqual(self.run_matrix("--resume", "--retry-failed", base=False), 0, self.error)
        self.assertEqual(len(self.record()["entries"][0]["attempts"]), 2)

    def test_summary_excludes_successful_guest_from_failed_script(self):
        self.mode.write_text("partial")
        self.assertEqual(self.run_matrix(), 1)
        self.mode.write_text("pass")
        self.assertEqual(self.run_matrix("--resume", "--retry-failed", base=False), 0)
        destination = self.root / "summary"
        proc = subprocess.run([sys.executable, str(Path(__file__).with_name("summarize_matrix.py")),
                               str(self.output / "matrix.json"), "--output", str(destination)],
                              capture_output=True, text=True)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        index = json.loads((destination / "index.json").read_text())
        self.assertEqual(len(index["excluded_script_attempts"]), 1)
        report = json.loads(Path(index["summaries"][0]["report"]).read_text())
        self.assertEqual([p["trials"] for p in report["points"]], [1, 1])
        self.assertEqual(len(report["trial_manifests"]), 2)
        # Keep legacy schema 1 manifests readable.
        record = self.record()
        record["schema_version"] = 1
        for entry in record["entries"]:
            entry.pop("attempts")
        self.save_record(record)
        proc = subprocess.run([sys.executable, str(Path(__file__).with_name("summarize_matrix.py")),
                               str(self.output / "matrix.json"), "--output", str(self.root / "legacy-summary")],
                              capture_output=True, text=True)
        self.assertEqual(proc.returncode, 0, proc.stderr)

    def test_pinned_archive_mismatch_rejected(self):
        plan = {"provenance": {"inputs": {"ARTIFACT_INITRAMFS": {"path": "/archive", "expected_sha256": "abc"}}}}
        entry = {"expected_guests": 1}
        result = {"status": "passed", "guest_exit_code": 0,
                  "artifacts": [{"path": "/archive", "sha256": "wrong"}]}
        self.assertIn("pinned SHA", matrix.check_guest_results([result], entry, plan))
        result["artifacts"][0]["sha256"] = "abc"
        self.assertIsNone(matrix.check_guest_results([result], entry, plan))

    def test_added_override_in_matrix_is_not_trusted(self):
        self.assertEqual(self.run_matrix("--dry-run"), 0)
        record = self.record()
        record["entries"][0]["make_args"] = "FEATURES=unexpected"
        self.save_record(record)
        self.assertEqual(self.run_matrix("--resume", base=False), 2)

    def test_kernel_source_changes_reject_but_build_outputs_do_not(self):
        source = self.root / "cortenmm-adv/kernel/probe.rs"
        source.parent.mkdir(parents=True)
        source.write_text("const VALUE: usize = 1;")
        self.assertEqual(self.run_matrix("--systems", "corten-adv", "--no-ablations", "--dry-run"), 0)
        generated = self.root / "cortenmm-adv/target/generated.rs"
        generated.parent.mkdir(parents=True)
        generated.write_text("generated build output")
        self.assertEqual(self.run_matrix("--resume", "--dry-run", base=False), 0, self.error)
        source.write_text("const VALUE: usize = 2;")
        self.assertEqual(self.run_matrix("--resume", base=False), 2)

    def test_container_hostname_is_recorded_but_does_not_block_resume(self):
        self.assertEqual(self.run_matrix("--dry-run"), 0)
        host = list(os.uname())
        host[1] = "another-container"
        with patch.object(matrix.os, "uname", return_value=os.uname_result(host)):
            self.assertEqual(self.run_matrix("--resume", base=False), 0, self.error)
        self.assertEqual(self.record()["entries"][0]["attempts"][0]["context"]["hostname"], "another-container")

    def test_reserved_but_uncreated_attempt_is_recovered(self):
        self.assertEqual(self.run_matrix("--dry-run"), 0)
        record = self.record()
        entry = record["entries"][0]
        directory = self.output / entry["id"] / "attempt-0001"
        entry.update(status="running", attempts=[dict(number=1, status="running", output=str(directory), started_unix=1)])
        self.save_record(record)
        self.assertEqual(self.run_matrix("--resume", "--retry-failed", base=False), 0, self.error)
        self.assertEqual(self.record()["entries"][0]["attempts"][0]["status"], "interrupted")
        self.assertTrue((directory / "attempt.json").exists())

    def test_stop_grace_exceeds_vm_cleanup_deadline(self):
        proc = Mock(pid=12345)

        def delayed_cleanup(timeout=None):
            # Model cleanup completing after run_vm's 10s TERM + 10s reap
            # windows without making the regression test sleep for 20 seconds.
            if timeout is not None and timeout <= 20:
                raise subprocess.TimeoutExpired("launcher cleanup", timeout)
            return 0

        proc.wait.side_effect = delayed_cleanup
        with patch.object(matrix.os, "killpg") as killpg:
            matrix.stop(proc)
        proc.wait.assert_called_once_with(timeout=30)
        killpg.assert_called_once_with(proc.pid, signal.SIGINT)

    def test_repeated_sigterm_cannot_interrupt_matrix_cleanup(self):
        self.mode.write_text("hang")
        previous_handler = signal.signal(signal.SIGTERM, matrix.interrupt_on_termination)
        original_stop = matrix.stop

        def stop_with_second_term(proc):
            # First TERM entered the interrupted-attempt path. A second TERM
            # arriving here must not bypass child cleanup or the ledger write.
            os.kill(os.getpid(), signal.SIGTERM)
            original_stop(proc)

        timer = threading.Timer(0.3, lambda: os.kill(os.getpid(), signal.SIGTERM))
        timer.start()
        try:
            with patch.object(matrix, "stop", side_effect=stop_with_second_term) as stop:
                self.assertEqual(self.run_matrix(), 130)
                stop.assert_called_once()
        finally:
            timer.cancel()
            timer.join()
            signal.signal(signal.SIGTERM, previous_handler)
        entry = self.record()["entries"][0]
        self.assertEqual(entry["status"], "interrupted")
        attempt = entry["attempts"][0]
        self.assertIn("terminated by SIGTERM", attempt["error"])
        self.assertEqual(json.loads((Path(attempt["output"]) / "attempt.json").read_text()), attempt)
        pid = int((Path(attempt["output"]) / "pid").read_text())
        with self.assertRaises(ProcessLookupError):
            os.kill(pid, 0)

    def test_full_default_plan_keeps_165_entries(self):
        args = type("Args", (), matrix.DEFAULTS)()
        entries = matrix.make_entries(args, self.root)
        self.assertEqual(len(entries), 165)
        self.assertEqual(len({e["id"] for e in entries}), 165)
        self.assertEqual(entries[0]["system"], "linux")
        self.assertEqual(entries[33]["system"], "corten-rw")


if __name__ == "__main__":
    unittest.main()
