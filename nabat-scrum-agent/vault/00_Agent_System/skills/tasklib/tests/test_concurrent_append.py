"""Concurrent appenders never lose an entry or leave a truncated record.

The two unlocked read-modify-write paths fixed here are the agent-failure note
and the metrics replay queue. Each worker is a separate process, so the record
lock is the only thing that can serialize them; a plain ``write_text`` loses
one of two overlapping appends and can expose a half-written file.
"""

from __future__ import annotations

import json
import subprocess
import sys
import unittest
from pathlib import Path

from .support import CliTestCase

SKILLS_DIR = Path(__file__).resolve().parents[2]

WORKER = r"""
import json
import sys
from pathlib import Path

sys.path.insert(0, sys.argv[3])

from tasklib import metrics, writer
from tasklib.transports.jira_write import JiraWriteFailure

vault = Path(sys.argv[1])
index = sys.argv[2]
failure = JiraWriteFailure(
    "permission denied",
    error_class="permission",
    reason=f"permission_denied_{index}",
)
writer.write_agent_failure_note(
    vault,
    task={"id": f"jane.doe-T{index}", "jira": {}},
    failure=failure,
    deliverables={"draft": "saved"},
)
metrics.record_append_failure(
    vault,
    "jane.doe",
    {
        "event_id": f"evt-{index}",
        "subject": "jane.doe",
        "sprint": "Sprint-12",
        "at": "2026-12-01T00:00:00+00:00",
    },
)
"""


class ConcurrentAppendTest(CliTestCase):
    def spawn(self):
        workers = [
            subprocess.Popen(
                [
                    sys.executable,
                    "-c",
                    WORKER,
                    str(self.vault),
                    str(index),
                    str(SKILLS_DIR),
                ],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                env=self.environment(),
            )
            for index in range(12)
        ]
        for worker in workers:
            stdout, stderr = worker.communicate(timeout=60)
            self.assertEqual(worker.returncode, 0, f"{stdout}\n{stderr}")

    def test_concurrent_failure_notes_and_replay_queue_keep_every_entry(self):
        self.spawn()

        notes = list((self.vault / "02_Daily_Reports" / "agent-failures").glob("*.md"))
        self.assertEqual(len(notes), 1, notes)
        text = notes[0].read_text(encoding="utf-8")
        for index in range(12):
            self.assertIn(f"jane.doe-T{index}", text)
        self.assertEqual(text.count("Jira write permission failure"), 12)

        queue_path = (
            self.vault / "02_Daily_Reports" / "team-metrics" / ".sync-queue" / "jane.doe.json"
        )
        document = json.loads(queue_path.read_text(encoding="utf-8"))
        self.assertEqual(
            sorted(document["event_ids"]), sorted(f"evt-{index}" for index in range(12))
        )

        leftovers = [
            path.name
            for path in (self.vault / "02_Daily_Reports").rglob("*")
            if path.is_file() and path.name.endswith(".tmp")
        ]
        self.assertEqual(leftovers, [])


if __name__ == "__main__":
    unittest.main()
