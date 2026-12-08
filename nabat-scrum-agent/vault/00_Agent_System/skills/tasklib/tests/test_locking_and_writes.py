"""Exclusive locking and atomic replacement, observed through the CLI.

The old runtime smoke command existed partly to give these tests a counter to
increment. With it gone, the same contract is exercised through a real Draft
mutation: concurrent ``draft init`` calls serialise under one record lock,
repeated ``task add`` calls replace a complete file, and a busy lock times out
without a partial write.
"""

from __future__ import annotations

import json
import subprocess
import sys

import frontmatter

from .support import CLI, CliTestCase

SPRINT = "Sprint-12"
DEVELOPER = "jane.doe"


class LockAndWriteTest(CliTestCase):
    def setUp(self):
        super().setUp()
        self.write_team_mapping()
        self.write_registry()
        self.make_live()

    def spawn(self, *args):
        return subprocess.Popen(
            [sys.executable, str(CLI), *args, "--vault", str(self.vault)],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            env=self.environment(),
        )

    def draft_path(self):
        return self.sprint_root / SPRINT / "drafts" / f"{DEVELOPER}.md"

    def draft(self) -> dict:
        return dict(frontmatter.loads(self.draft_path().read_text(encoding="utf-8")).metadata)

    def no_temp_files(self):
        drafts = self.sprint_root / SPRINT / "drafts"
        leftovers = [path.name for path in drafts.glob("*.tmp")]
        self.assertEqual(leftovers, [], f"temp files left behind in {drafts}")

    def test_concurrent_initialisers_serialise_and_write_one_complete_draft(self):
        workers = [
            self.spawn(
                "draft", "init", "--sprint", SPRINT, "--actor", DEVELOPER
            )
            for _ in range(5)
        ]
        results = [worker.communicate(timeout=30) for worker in workers]

        for worker, (stdout, stderr) in zip(workers, results):
            self.assertEqual(worker.returncode, 0, stderr)
            self.assertIs(json.loads(stdout)["ok"], True)

        drafts = list((self.sprint_root / SPRINT / "drafts").glob("*.md"))
        self.assertEqual(len(drafts), 1)
        metadata = self.draft()
        self.assertEqual(metadata["revision"], 1)
        self.assertEqual(metadata["developer"], DEVELOPER)
        self.no_temp_files()

    def test_each_write_replaces_a_complete_file(self):
        self.ok("draft", "init", "--sprint", SPRINT, "--actor", DEVELOPER)
        for number in (1, 2, 3):
            self.ok(
                "task",
                "add",
                "--sprint",
                SPRINT,
                "--developer",
                DEVELOPER,
                "--actor",
                DEVELOPER,
                "--title",
                f"Title {number}",
            )
            metadata = self.draft()
            ids = [task["id"] for task in metadata["tasks"]]
            self.assertEqual(ids, [f"{DEVELOPER}-T{index}" for index in range(1, number + 1)])
            self.assertTrue(metadata["updated_at"])
            self.no_temp_files()

    def test_a_busy_record_lock_returns_lock_timeout_and_writes_nothing(self):
        self.ok("draft", "init", "--sprint", SPRINT, "--actor", DEVELOPER)
        lock = self.draft_path().with_suffix(".md.lock")

        import fcntl
        import os

        descriptor = os.open(str(lock), os.O_RDWR | os.O_CREAT, 0o600)
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
            payload = self.fail(
                "LOCK_TIMEOUT",
                "task",
                "add",
                "--sprint",
                SPRINT,
                "--developer",
                DEVELOPER,
                "--actor",
                DEVELOPER,
                "--title",
                "Blocked write",
                env={"TASK_LOCK_TIMEOUT": "0.1"},
            )
            self.assertEqual(payload["details"]["timeout_seconds"], 0.1)
        finally:
            fcntl.flock(descriptor, fcntl.LOCK_UN)
            os.close(descriptor)
        self.assertEqual(self.draft()["tasks"], [])
        self.no_temp_files()
