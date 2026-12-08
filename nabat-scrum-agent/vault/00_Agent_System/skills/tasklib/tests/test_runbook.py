"""The rollout runbook exists and still carries every required section.

The runbook lives in the code repo (``docs/runbooks``), not in the runtime
vault. The check skips in the image build, where only the vault is copied, and
runs in the repo worktree and in ``verify.sh``'s environment.
"""

from __future__ import annotations

import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[6]
RUNBOOK = REPO_ROOT / "docs" / "runbooks" / "task-management-rollout.md"


@unittest.skipUnless(RUNBOOK.is_file(), f"runbook not present at {RUNBOOK}")
class RunbookTest(unittest.TestCase):
    def setUp(self):
        self.text = RUNBOOK.read_text(encoding="utf-8")
        self.lower = self.text.lower()

    def test_every_stage_is_documented(self):
        for stage in ("Stage 0", "Stage 1", "Stage 2", "Stage 3"):
            self.assertIn(stage, self.text, stage)

    def test_the_cutover_rule_and_six_conditions_are_present(self):
        self.assertIn("cutover", self.lower)
        self.assertIn("registered at or after", self.lower)
        self.assertIn("six production-ready conditions", self.lower)
        for phrase in (
            "verify.sh` 0 failed",
            "zero sends/writes",
            "zero duplicate issues",
            "without current consent",
            "duplicate reminders",
            "write_stuck",
        ):
            self.assertIn(phrase, self.text.lower(), phrase)

    def test_the_kill_switch_drill_is_present(self):
        self.assertIn("kill-switch drill", self.lower)
        self.assertIn("feature mode --mode off", self.text)
        self.assertIn("FEATURE_DISABLED", self.text)
        self.assertIn("feature mode --mode live", self.text)

    def test_rollback_has_triggers_steps_and_the_two_rules(self):
        self.assertIn("### triggers", self.lower)
        self.assertIn("### steps", self.lower)
        self.assertIn("one-file", self.lower)
        self.assertIn("no wholesale rewrite", self.lower)
        self.assertIn("git reset --hard", self.text.lower())
        self.assertIn("leave jira untouched", self.lower)

    def test_the_communication_table_names_every_message(self):
        self.assertIn("## 6. communication plan", self.lower)
        for row in (
            "admins",
            "each pilot developer",
            "team channel",
            "rollback",
            "re-enable",
        ):
            self.assertIn(row, self.lower, row)

    def test_the_signoff_table_and_rehearsal_record_are_present(self):
        self.assertIn("## 9. sign-off", self.lower)
        self.assertIn("## 10. rehearsal record", self.lower)
        self.assertIn("executed", self.lower)
        self.assertIn("documented, not executed", self.lower)

    def test_it_stays_consistent_with_deployment_sync(self):
        self.assertIn("docs/agents/deployment-sync.md", self.text)
        self.assertIn("docker compose exec -T nabat-scrum-agent /app/verify.sh", self.text)
