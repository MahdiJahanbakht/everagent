"""Exclusive locking and atomic writes, observed through the CLI."""

from __future__ import annotations

import json
import subprocess
import sys
import time

from .support import CLI, CliTestCase


class LockAndWriteTest(CliTestCase):
    def setUp(self):
        super().setUp()
        self.make_live()

    def spawn(self, *args):
        return subprocess.Popen(
            [sys.executable, str(CLI), *args, "--vault", str(self.vault)],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            env=self.environment(),
        )

    def test_concurrent_writers_serialize_on_the_record_lock(self):
        workers = [self.spawn("sample", "--hold-ms", "200") for _ in range(5)]
        results = [worker.communicate(timeout=30) for worker in workers]

        for worker, (stdout, stderr) in zip(workers, results):
            self.assertEqual(worker.returncode, 0, stderr)
            self.assertIs(json.loads(stdout)["ok"], True)

        self.assertEqual(self.read_record()["counter"], 5)
        self.assert_no_temp_files()

    def test_busy_record_returns_lock_timeout_and_writes_nothing(self):
        holder = self.spawn("sample", "--hold-ms", "2000")
        try:
            time.sleep(0.4)
            payload = self.fail("LOCK_TIMEOUT", "sample", "--lock-timeout", "0.2")
        finally:
            stdout, stderr = holder.communicate(timeout=30)

        self.assertEqual(holder.returncode, 0, stderr)
        self.assertEqual(json.loads(stdout)["data"]["counter"], 1)
        self.assertEqual(payload["details"]["timeout_seconds"], 0.2)
        self.assertEqual(self.read_record()["counter"], 1)
        self.assert_no_temp_files()

    def test_each_write_replaces_a_complete_file(self):
        for expected in (1, 2, 3):
            self.ok("sample")
            document = self.read_record()
            self.assertEqual(document["counter"], expected)
            self.assertEqual(document["schema_version"], 1)
            self.assertTrue(document["updated_at"])
            self.assert_no_temp_files()

    def test_record_must_stay_inside_the_vault(self):
        payload = self.fail(
            "USAGE_ERROR",
            "sample",
            "--record",
            str(self.root / "outside.json"),
            exit_code=4,
        )
        self.assertFalse((self.root / "outside.json").exists())
        self.assertIn("outside the vault", payload["message"])

    def test_explicit_record_path_is_honoured(self):
        target = self.vault / "02_Daily_Reports" / "probe.json"
        payload = self.ok("sample", "--record", str(target), "--actor", "@Developer")
        self.assertEqual(payload["data"]["record"], str(target.resolve()))
        document = json.loads(target.read_text())
        self.assertEqual(document["counter"], 1)
        self.assertEqual(document["updated_by"], "Developer")
