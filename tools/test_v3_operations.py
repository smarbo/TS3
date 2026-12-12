"""Synthetic tests for archive release, checkpoint gates and the Linux disk guard."""
import hashlib
import json
from datetime import timedelta
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import v3_archive_server as server
import v3_checkpoint as checkpoint


RUN = "kraken-v3-dev-20261213T000000Z-aabbccdd-1234-1234-1234-aabbccddeeff"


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


class CheckpointTests(unittest.TestCase):
    def test_inventory_defers_in_progress_archive(self):
        end = checkpoint.START + timedelta(days=7)
        with self.assertRaisesRegex(ValueError, "pending"):
            checkpoint.checkpoint_inventory(
                {"active_run": RUN, "runs": [{"run": RUN, "state": "COMPLETE"}]}, end)
        event = {"run": RUN, "state": "ARCHIVED", "first_usable": checkpoint.START.isoformat(),
                 "last_usable": (checkpoint.START + timedelta(days=1)).isoformat()}
        self.assertEqual(checkpoint.checkpoint_inventory({"runs": [event]}, end), ([event], []))


@unittest.skipUnless(os.name == "posix", "requires Linux supervisor")
class DiskGuardTests(unittest.TestCase):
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


if __name__ == "__main__":
    unittest.main()
