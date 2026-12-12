"""Synthetic tests for archive release, checkpoint gates and the Linux disk guard."""
import hashlib
import io
import json
from datetime import timedelta
import os
from pathlib import Path
import subprocess
import tarfile
import tempfile
import unittest
from unittest.mock import patch
from types import SimpleNamespace

import v3_archive_server as server
import v3_archive_windows as windows_archive
import v3_checkpoint as checkpoint
import v3_development_audit as auditor


RUN = "kraken-v3-dev-20261213T000000Z-aabbccdd-1234-1234-1234-aabbccddeeff"


class WindowsArchiveTests(unittest.TestCase):
    def test_verified_archive_is_published_and_can_retry_release(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            payload = b"synthetic capture"
            buffer = io.BytesIO()
            with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
                member = tarfile.TarInfo("fixture")
                member.size = len(payload)
                archive.addfile(member, io.BytesIO(payload))
            blob = buffer.getvalue()
            index = json.dumps({"run": RUN, "files": {"fixture": {
                "bytes": len(payload), "sha256": hashlib.sha256(payload).hexdigest()}}}).encode()
            final = root / (RUN + ".tar.gz")
            actions = []

            def run_command(args, **kwargs):
                actions.append(args[1])
                if args[1] == "pack":
                    kwargs["stdout"].write(blob)
                else:
                    self.assertEqual(args[1], "release")
                    self.assertEqual(final.read_bytes(), blob)
                    self.assertEqual((root / (RUN + ".index.json")).read_bytes(), index)
                    self.assertEqual(args[3:], [hashlib.sha256(index).hexdigest(), hashlib.sha256(blob).hexdigest()])

            with (patch.object(windows_archive.subprocess, "check_output", return_value=index),
                  patch.object(windows_archive.subprocess, "run", side_effect=run_command),
                  patch.object(windows_archive.shutil, "disk_usage", return_value=SimpleNamespace(free=2**40))):
                windows_archive.transfer(["fixture"], root, RUN)
                windows_archive.transfer(["fixture"], root, RUN)
            self.assertEqual(actions, ["pack", "release", "release"])

    @unittest.skipUnless(os.name == "nt", "requires Windows write-through publication")
    def test_publish_does_not_replace_existing_archive(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            partial, published = root / "partial", root / "published"
            partial.write_bytes(b"verified archive")
            windows_archive.publish(partial, published)
            self.assertFalse(partial.exists())
            self.assertEqual(published.read_bytes(), b"verified archive")
            partial.write_bytes(b"second copy")
            with self.assertRaises(OSError):
                windows_archive.publish(partial, published)
            self.assertEqual(published.read_bytes(), b"verified archive")
            self.assertEqual(partial.read_bytes(), b"second copy")

    def test_failed_archive_publication_keeps_server_copy(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            index = json.dumps({"run": RUN, "files": {"one": {"bytes": 4}}}).encode()
            published = windows_archive.publish

            def fail_archive_publish(source, destination):
                if destination.suffix == ".gz":
                    raise OSError("simulated Windows publication failure")
                published(source, destination)

            with (patch.object(windows_archive.subprocess, "check_output", return_value=index),
                  patch.object(windows_archive.subprocess, "run") as commands,
                  patch.object(windows_archive.shutil, "disk_usage", return_value=SimpleNamespace(free=2**40)),
                  patch.object(windows_archive, "verify") as verify,
                  patch.object(windows_archive, "publish", side_effect=fail_archive_publish)):
                with self.assertRaisesRegex(OSError, "publication failure"):
                    windows_archive.transfer(["fixture"], root, RUN)
                self.assertEqual(commands.call_count, 1)
                self.assertEqual(commands.call_args.args[0][1], "pack")
                verify.assert_called_once()
                self.assertFalse((root / (RUN + ".tar.gz")).exists())

    def test_failed_flush_of_existing_archive_blocks_retry_release(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / (RUN + ".tar.gz")).write_bytes(b"verified archive")
            index = json.dumps({"run": RUN, "files": {"one": {"bytes": 4}}}).encode()
            with (patch.object(windows_archive.subprocess, "check_output", return_value=index),
                  patch.object(windows_archive.subprocess, "run") as commands,
                  patch.object(windows_archive, "store_index"),
                  patch.object(windows_archive, "verify"),
                  patch.object(windows_archive.os, "fsync", side_effect=OSError("simulated flush failure"))):
                with self.assertRaisesRegex(OSError, "flush failure"):
                    windows_archive.transfer(["fixture"], root, RUN)
                commands.assert_not_called()


class ArchiveTests(unittest.TestCase):
    def setUp(self):
        self.scratch = tempfile.TemporaryDirectory()
        self.addCleanup(self.scratch.cleanup)
        self.root = Path(self.scratch.name)
        self.receipts = self.root / "archive-receipts"
        self.receipts.mkdir()
        (self.root / RUN).mkdir()
        self.segment = f"{RUN}-000001.raw"
        self.names = {f"{RUN}/{name}" for name in server.JOURNALS}
        self.names.update((f"{RUN}.manifest.json", f"{RUN}.log", server.parity_name(RUN), self.segment))
        for name in self.names:
            (self.root / name).write_bytes(b"fixture")
        self.files = {name: {"bytes": 7, "sha256": hashlib.sha256(b"fixture").hexdigest()}
                      for name in self.names}

    def index(self):
        data = json.dumps({"version": 2, "run": RUN, "files": self.files}).encode()
        (self.receipts / f"{RUN}.index").write_bytes(data)
        return hashlib.sha256(data).hexdigest()

    @unittest.skipUnless(os.name == "posix", "server release requires Linux directory fsync")
    def test_release_preflights_all_bytes_and_is_retryable(self):
        index = self.index()
        with patch.object(server, "eligible", return_value=True):
            (self.root / self.segment).write_bytes(b"tampered")
            with self.assertRaisesRegex(ValueError, "source changed"):
                server.release(self.root, RUN, index, "a" * 64)
            self.assertTrue(all((self.root / name).exists() for name in self.names))
            self.assertFalse(server.receipt_path(self.root, RUN).exists())
            (self.root / self.segment).write_bytes(b"fixture")
            server.release(self.root, RUN, index, "a" * 64)
        server.release(self.root, RUN, index, "a" * 64)
        survivor = (self.root / server.parity_name(RUN))
        self.assertTrue(survivor.exists())
        self.assertTrue(server.receipt_path(self.root, RUN).with_suffix(".released").exists())
        self.assertFalse(any((self.root / name).exists() for name in self.names if name != server.parity_name(RUN)))

    def test_index_cannot_select_other_paths(self):
        self.files["../accepted-v0"] = self.files[self.segment]
        with self.assertRaisesRegex(ValueError, "unexpected member paths"):
            server.release(self.root, RUN, self.index(), "a" * 64)
        self.assertTrue((self.root / self.segment).exists())

    def test_resume_leaves_maintenance_or_low_disk_stopped(self):
        (self.root / "maintenance").touch()
        with patch.object(server.subprocess, "run") as cmd:
            server.resume(self.root)
            cmd.assert_not_called()
        (self.root / "maintenance").unlink()
        with patch.object(server.subprocess, "run", return_value=subprocess.CompletedProcess([], 1)) as cmd:
            with patch.object(server.shutil, "disk_usage", return_value=server.shutil._ntuple_diskusage(100, 99, 1)):
                server.resume(self.root)
            self.assertEqual(cmd.call_count, 1)

    @unittest.skipUnless(os.name == "posix", "requires Linux process priority")
    def test_archive_worker_requests_lower_cpu_and_io_priority(self):
        with (patch.object(server.os, "nice") as nice,
              patch.object(server.os, "getpid", return_value=123),
              patch.object(server.shutil, "which", return_value="/usr/bin/ionice") as which,
              patch.object(server.subprocess, "run") as cmd):
            server.lower_archive_priority()
            nice.assert_called_once_with(10)
            which.assert_called_once_with("ionice")
            cmd.assert_called_once_with(["/usr/bin/ionice", "-c", "3", "-p", "123"],
                                        stdout=subprocess.DEVNULL, check=False)

    def test_status_can_read_receipt_while_hot_report_disappears(self):
        data = json.dumps({"version": 2, "run": RUN, "files": self.files,
                           "first_usable": "2026-12-13T00:00:00Z", "last_usable": "2026-12-13T01:00:00Z",
                           "manifest_sha256": "a" * 64}).encode()
        (self.receipts / f"{RUN}.index").write_bytes(data)
        receipt = server.receipt_path(self.root, RUN)
        receipt.write_text(json.dumps({"run": RUN, "index_sha256": auditor.sha(data),
                                       "archive_sha256": "b" * 64}))
        receipt.with_suffix(".released").touch()
        (self.root / RUN / "run-report.json").unlink()
        event, = server.inventory(self.root)
        self.assertEqual(event["state"], "ARCHIVED")
        self.assertEqual(event["archive_sha256"], "b" * 64)


class CheckpointTests(unittest.TestCase):
    def test_inventory_defers_in_progress_archive(self):
        end = checkpoint.START + timedelta(days=7)
        with self.assertRaisesRegex(ValueError, "pending"):
            checkpoint.checkpoint_inventory(
                {"active_run": RUN, "runs": [{"run": RUN, "state": "COMPLETE"}]}, end)
        event = {"run": RUN, "state": "ARCHIVED", "first_usable": checkpoint.START.isoformat(),
                 "last_usable": (checkpoint.START + timedelta(days=1)).isoformat(),
                 "manifest_sha256": "a" * 64, "index_sha256": "b" * 64, "archive_sha256": "c" * 64}
        self.assertEqual(checkpoint.checkpoint_inventory({"runs": [{**event, "evidence_bytes": 42}]}, end),
                         ([event], []))

    def test_interrupted_or_missing_committed_result_cannot_trigger_refit(self):
        for shape in ("partial_result", "receipt_only"):
            with self.subTest(shape=shape), tempfile.TemporaryDirectory() as directory:
                output = Path(directory)
                destination = output / "v3-002-7d"
                destination.mkdir()
                if shape == "partial_result":
                    (destination / "result").mkdir()
                    (destination / "result" / "report.json").write_text("{}")
                else:
                    (destination / "validation-receipt.json").write_text("{}")
                args = SimpleNamespace(days=7, output=output)
                with patch.object(checkpoint, "datetime") as clock, patch.object(checkpoint, "subprocess") as process:
                    clock.now.return_value = checkpoint.START + timedelta(days=7)
                    with self.assertRaisesRegex(ValueError, "recover its original files"):
                        checkpoint.execute(args)
                    process.check_output.assert_not_called()
                    process.run.assert_not_called()

    def test_result_must_use_exact_opening_inventory_and_bytes(self):
        start = checkpoint.START
        next_run = RUN.replace("20261213", "20261214")
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            result = root / "result"
            result.mkdir()
            sources, planned, parts = [], [], []
            for i, run in enumerate((RUN, next_run)):
                export = root / "exports" / run
                export.mkdir(parents=True)
                rows = f'{{"synthetic_run":{i}}}\n'.encode()
                (export / "rows.jsonl").write_bytes(rows)
                (export / "report.json").write_text("{}\n")
                bounds = {"first_usable": (start + timedelta(days=i)).isoformat(),
                          "last_usable": (start + timedelta(days=i, hours=1)).isoformat()}
                manifest = str(i) * 64
                planned.append({"run": run, "manifest_sha256": manifest, **bounds})
                sources.append({"run_id": run, "manifest_sha256": manifest, "run": bounds,
                                "report_sha256": checkpoint.sha(export / "report.json"),
                                "rows_sha256": auditor.sha(rows)})
                parts.append(rows)
            finish = (start + timedelta(days=7)).isoformat()
            plan_path = root / "opening-plan.json"
            plan = {"start": start.isoformat(), "end": finish, "included": planned, "excluded": []}
            plan_path.write_text(json.dumps(plan))
            manifest_path = result / "dataset.json"
            manifest = {"start": start.isoformat(), "end_exclusive": finish, "inputs": sources,
                        "rows_sha256": auditor.sha(b"".join(parts))}
            manifest_path.write_text(json.dumps(manifest))
            (result / "report.json").write_text("{}\n")
            receipt = root / "validation-receipt.json"
            with patch.object(checkpoint, "audit") as score_audit:
                checkpoint.audit_opening(root, 7)
                self.assertTrue(receipt.is_file())
                checkpoint.audit_opening(root, 7)
                self.assertEqual(score_audit.call_count, 2)

                manifest_path.write_text(json.dumps({**manifest, "inputs": sources[:1]}))
                with self.assertRaisesRegex(ValueError, "inventory differs"):
                    checkpoint.audit_opening(root, 7)
                manifest_path.write_text(json.dumps({**manifest, "inputs": sources[::-1]}))
                with self.assertRaisesRegex(ValueError, "exact ordered union"):
                    checkpoint.audit_opening(root, 7)
                manifest_path.write_text(json.dumps(manifest))

                export = root / "exports" / next_run / "rows.jsonl"
                export.write_bytes(b"modified\n")
                with self.assertRaisesRegex(ValueError, "source rows differ"):
                    checkpoint.audit_opening(root, 7)
                export.write_bytes(parts[1])
                plan_path.write_text(json.dumps({**plan, "excluded": [{"run": "edited"}]}))
                with self.assertRaisesRegex(ValueError, "validation-receipt.json already recorded"):
                    checkpoint.audit_opening(root, 7)
                self.assertEqual(score_audit.call_count, 2)

    def test_independent_audit_rejects_changed_fold_membership(self):
        start = checkpoint.START
        dates = [start, start + timedelta(minutes=10), start + timedelta(days=3)]
        rows = []
        for i, date in enumerate(dates, 1):
            rows.append({"run_id": RUN, "decision_time": date.isoformat(), "decision_ordinal": str(i),
                         "entry_time": (date + timedelta(seconds=2)).isoformat(),
                         "exit_time": (date + timedelta(seconds=302)).isoformat(),
                         "source_manifest_sha256": "a" * 64, "quote_book_ordinal": "1", "quote_generation": "1",
                         "features": [0.0] * 7,
                         "depth_up": i != 1, "long_depth_bps": -1 if i == 1 else 1})
        with tempfile.TemporaryDirectory() as directory:
            result = Path(directory)
            raw = "".join(json.dumps(row) + "\n" for row in rows).encode()
            (result / "rows.jsonl").write_bytes(raw)
            finish = start + timedelta(days=7)
            dataset = {"protocol": "v3.development.utc.v1", "start": start.isoformat(),
                       "end_exclusive": finish.isoformat(), "rows_sha256": auditor.sha(raw),
                       "inputs": [{"run_id": RUN, "manifest_sha256": "a" * 64, "run":
                                  {"first_usable": start.isoformat(), "last_usable": finish.isoformat(),
                                   "checkpoint_days": 7, "capture": {"status": "COMPLETE"}}}]}
            data = json.dumps(dataset).encode()
            (result / "dataset.json").write_bytes(data)
            def metrics():
                return {name: {"log_loss": 0.6931471805599453, "brier": 0.25, "rows": 1,
                               "positive": 1, "negative": 0, "nonoverlapping_episodes": 1}
                        for name in ("null", *auditor.VARIANTS)}
            report = {"dataset_manifest_sha256": auditor.sha(data), "rows": 3,
                      "effective_episodes": 3, "effective_days": 2, "effective_positive": 2, "folds": [],
                      "oof_all_metrics": metrics(), "oof_effective_metrics": metrics(),
                      "calibration": {name: {"fit_rows": 1, "later_oof_rows": 0, "later_count_gate": False}
                                      for name in auditor.MODELS}}
            for fold in range(4):
                day = start + timedelta(days=fold + 3)
                cutoff = day - timedelta(minutes=6)
                train, valid = (rows[:2], rows[2:]) if fold == 0 else (rows, [])
                report["folds"].append({"index": fold, "train_start": start.isoformat(),
                                        "validation_start": day.isoformat(),
                                        "validation_end": (day + timedelta(days=1)).isoformat(),
                                        "train_cutoff": cutoff.isoformat(), "purge_start": cutoff.isoformat(),
                                        "embargo_end": (day + timedelta(days=1, minutes=30)).isoformat(),
                                        "train_membership_sha256": auditor.membership(train),
                                        "validation_membership_sha256": auditor.membership(valid),
                                        "train_rows": len(train), "train_positive": len(train) - 1,
                                        "train_max_exit": train[-1]["exit_time"], "validation_rows": len(valid),
                                        "effective_validation_rows": len(valid), "status": "SCORED" if valid else
                                        "UNAVAILABLE_EMPTY_VALIDATION_OR_SINGLE_CLASS_TRAINING"})
            report["folds"][0].update(
                coefficients={name: [0.0] * 8 for name in auditor.VARIANTS},
                fold_transforms={name: {"mean": [0.0] * 7, "scale": [1.0] * 7, "excluded": excluded}
                                 for name, excluded in auditor.VARIANTS.items()},
                metrics=metrics(), effective_null_minus_model_log_loss={name: 0 for name in auditor.VARIANTS})
            target = result / "report.json"
            target.write_text(json.dumps(report))
            auditor.audit(result)
            report["oof_all_metrics"]["lambda_1"]["log_loss"] = 0.01
            target.write_text(json.dumps(report))
            with self.assertRaisesRegex(ValueError, "metric mismatch"):
                auditor.audit(result)
            report["oof_all_metrics"] = metrics()
            report["folds"][0]["fold_transforms"]["lambda_1"]["mean"][0] = 1.0
            target.write_text(json.dumps(report))
            with self.assertRaisesRegex(ValueError, "training mean"):
                auditor.audit(result)
            report["folds"][0]["fold_transforms"]["lambda_1"]["mean"][0] = 0.0
            report["folds"][0]["coefficients"]["lambda_1"][1] = 1.0
            target.write_text(json.dumps(report))
            with self.assertRaisesRegex(ValueError, "not stationary"):
                auditor.audit(result)
            report["folds"][0]["coefficients"]["lambda_1"][1] = 0.0
            report["folds"][0]["train_membership_sha256"] = auditor.membership(rows)
            target.write_text(json.dumps(report))
            with self.assertRaisesRegex(ValueError, "fold membership"):
                auditor.audit(result)

            # Truncating to datetime microseconds would let this equally
            # hashed input pass the nominal two-second entry check.
            rows[0]["decision_time"] = "2026-12-13T00:00:00.000000001Z"
            tampered = "".join(json.dumps(row) + "\n" for row in rows).encode()
            (result / "rows.jsonl").write_bytes(tampered)
            dataset["rows_sha256"] = auditor.sha(tampered)
            data = json.dumps(dataset).encode()
            (result / "dataset.json").write_bytes(data)
            report["dataset_manifest_sha256"] = auditor.sha(data)
            target.write_text(json.dumps(report))
            with self.assertRaisesRegex(ValueError, "endpoint provenance"):
                auditor.audit(result)


@unittest.skipUnless(os.name == "posix", "requires Linux supervisor")
class DiskGuardTests(unittest.TestCase):
    def test_size_rotation_closes_and_restarts_above_the_disk_reserve(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            scripts = {
                "df": "echo header; echo fake 0 0 20971520\n",
                "sleep": "/bin/sleep .05\n",
                "collector": """echo "$4" >>"$FIXTURE/invocations"
if [[ -e "$FIXTURE/closed" ]]; then touch "$FIXTURE/maintenance"; exit 0; fi
trap 'touch "$FIXTURE/closed"; exit 0' TERM
mkdir "$2/$4"
echo '{"evidence_files_bytes":{"raw":3221225472,"normalized":4294967296,"state":1073741824}}' >"$2/$4/run-report.json"
while :; do /bin/sleep .05; done
""",
            }
            for name, script in scripts.items():
                path = root / name
                path.write_text("#!/bin/bash\n" + script)
                path.chmod(0o755)
            proc = subprocess.run(["bash", Path(__file__).with_name("v3_collect_development.sh"),
                                   root / "collector", root], capture_output=True, text=True, timeout=10,
                                  env={**os.environ, "FIXTURE": str(root), "PATH": f"{root}:{os.environ['PATH']}"})
            self.assertEqual(proc.returncode, 0, proc.stderr)
            original, successor = (root / "invocations").read_text().splitlines()
            self.assertNotEqual(original, successor)
            self.assertIn(f"closing {original} at the 8 GiB archive rotation threshold", proc.stderr)
            self.assertNotIn("at the development disk reserve", proc.stderr)

    def test_low_disk_terminates_child_without_restarting(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            def executable(name, content):
                path = root / name
                path.write_text("#!/bin/bash\n" + content)
                path.chmod(0o755)
                return path
            executable("df", 'echo Filesystem 1024-blocks Used Available; '
                       'if [[ -e "$FIXTURE/started" ]]; then echo fake 0 0 100; '
                       'else echo fake 0 0 20971520; fi\n')
            executable("sleep", '/bin/sleep .05\n')
            collector = executable("collector", 'trap \'touch "$FIXTURE/closed"; exit 0\' TERM\n'
                                   'touch "$FIXTURE/started"\nwhile :; do /bin/sleep .05; done\n')
            proc = subprocess.run(["bash", Path(__file__).with_name("v3_collect_development.sh"),
                                   collector, root], capture_output=True, text=True, timeout=10,
                                  env={**os.environ, "FIXTURE": str(root), "PATH": f"{root}:{os.environ['PATH']}"})
            self.assertEqual(proc.returncode, 1, proc.stderr)
            self.assertTrue((root / "closed").exists())
            self.assertEqual(len(list(root.glob("kraken-v3-dev-*.log"))), 1)

    def test_utc_rotation_uses_a_fresh_run_and_duration(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            scripts = {
                "df": "echo header; echo fake 0 0 20971520\n",
                "sleep": "/bin/sleep .01\n",
                "date": """if [[ -e "$FIXTURE/rotated" ]]; then
case "$*" in
  '-u -d tomorrow 00:00 +%s') echo 172800 ;;
  '-u +%s') echo 86400 ;;
  '-u +%Y%m%dT%H%M%SZ') echo 20261214T000000Z ;;
  *) echo 2026-12-14T00:00:00Z ;;
esac
else
case "$*" in
  '-u -d tomorrow 00:00 +%s') echo 86400 ;;
  '-u +%s') echo 86395 ;;
  '-u +%Y%m%dT%H%M%SZ') echo 20261213T235955Z ;;
  *) echo 2026-12-13T23:59:55Z ;;
esac
fi
""",
                "collector": """echo "$4 $6" >>"$FIXTURE/invocations"
if [[ -e "$FIXTURE/rotated" ]]; then touch "$FIXTURE/maintenance"
else touch "$FIXTURE/rotated"; fi
""",
            }
            for name, script in scripts.items():
                path = root / name
                path.write_text("#!/bin/bash\n" + script)
                path.chmod(0o755)
            proc = subprocess.run(["bash", Path(__file__).with_name("v3_collect_development.sh"),
                                   root / "collector", root], capture_output=True, text=True, timeout=10,
                                  env={**os.environ, "FIXTURE": str(root), "PATH": f"{root}:{os.environ['PATH']}"})
            self.assertEqual(proc.returncode, 0, proc.stderr)
            first, second = (line.split() for line in (root / "invocations").read_text().splitlines())
            self.assertRegex(first[0], r"^kraken-v3-dev-20261213T235955Z-")
            self.assertRegex(second[0], r"^kraken-v3-dev-20261214T000000Z-")
            self.assertEqual([first[1], second[1]], ["5s", "86400s"])


if __name__ == "__main__":
    unittest.main()
