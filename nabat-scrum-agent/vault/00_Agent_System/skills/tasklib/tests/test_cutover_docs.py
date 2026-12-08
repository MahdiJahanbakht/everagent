"""The cutover is documented, not just implemented.

These are prose and configuration contracts: the Scrum kickoff skill refuses
task blocks, the switch docs name the new skills and the single writer, and the
backlog and SOUL record the follow-ons. They fail when the text drifts away
from the runtime.
"""

from __future__ import annotations

import re
import unittest
from pathlib import Path

import yaml

from .support import CLI, CONFIG

SYSTEM = CLI.parents[2]
VAULT = CLI.parents[3]
SKILLS = CLI.parent.parent


def read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


class SprintKickoffScopeTest(unittest.TestCase):
    def setUp(self):
        self.text = read(SKILLS / "sprint-kickoff" / "SKILL.md")
        self.lower = self.text.lower()

    def test_scrum_kickoff_refuses_task_blocks_with_a_task_intake_pointer(self):
        self.assertIn("task-intake", self.text)
        self.assertRegex(self.lower, r"(refuse[sd]?\b[\s\S]{0,80}task block|تسک اسکرام)")
        self.assertRegex(
            self.lower,
            r"(task block[\s\S]{0,120}task-intake|تسک اسکرام[\s\S]{0,120}task-intake)",
        )

    def test_scrum_kickoff_never_names_a_jira_task_write_tool(self):
        for forbidden in (
            "jira_create_issue",
            "jira_update_issue",
            "jira_add_issues_to_sprint",
            "jira_transition_issue",
            "createIssue",
            "updateIssue",
        ):
            self.assertNotIn(forbidden, self.text)

    def test_scrum_kickoff_does_not_parse_or_validate_task_fields(self):
        for field in ("hours_needed", "acceptance_criteria", "proposed_solution"):
            self.assertNotIn(field, self.text)

    def test_kickoff_announces_only_planning_opened_with_no_task_counts(self):
        self.assertRegex(self.lower, r"planning opened")
        self.assertNotRegex(self.lower, r"\btasks?:?\s*<n>")
        self.assertNotIn("tasks across", self.lower)
        self.assertNotIn("key deliverables", self.lower)
        self.assertRegex(self.lower, r"no task counts?")

    def test_kanban_legacy_path_stays_behind_a_hard_method_guard(self):
        self.assertIn("Kanban", self.text)
        self.assertRegex(self.lower, r"hard method guard")
        self.assertIn("BL-005", self.text)
        self.assertRegex(self.lower, r"retir(e|ed|ement)")


class CapabilitiesTest(unittest.TestCase):
    def setUp(self):
        self.text = read(SYSTEM / "capabilities.md")
        self.lower = self.text.lower()

    def test_the_three_task_skills_are_active(self):
        for skill in ("task-intake", "task-approval", "task-scheduler"):
            row = next(
                line for line in self.text.splitlines() if line.startswith(f"| `{skill}`")
            )
            self.assertIn("active", row)

    def test_inventory_and_approval_are_manual_and_the_scheduler_is_cron(self):
        intake = next(
            line for line in self.text.splitlines() if line.startswith("| `task-intake`")
        )
        approval = next(
            line for line in self.text.splitlines() if line.startswith("| `task-approval`")
        )
        scheduler = next(
            line for line in self.text.splitlines() if line.startswith("| `task-scheduler`")
        )
        self.assertIn("all-users", intake)
        self.assertIn("manual", intake)
        self.assertIn("admin-only", approval)
        self.assertIn("manual", approval)
        self.assertIn("cron", scheduler)
        self.assertIn("0 9,12,17 * * *", scheduler)

    def test_sprint_kickoff_is_rescoped(self):
        row = next(
            line for line in self.text.splitlines() if line.startswith("| `sprint-kickoff`")
        )
        self.assertIn("planning opened", row.lower())
        self.assertRegex(row.lower(), r"no (scrum )?task (writes|parsing)")
        self.assertNotIn("sync to jira", row.lower())

    def test_rbac_is_helper_enforced_via_mm_admin_users(self):
        self.assertIn("MM_ADMIN_USERS", self.text)
        self.assertIn("helper-enforced", self.lower)

    def test_the_single_writer_gate_is_recorded(self):
        self.assertIn("single-writer", self.lower)
        self.assertRegex(self.lower, r"only `tasks write`")


class ConfigTest(unittest.TestCase):
    def setUp(self):
        self.document = yaml.safe_load(read(CONFIG))

    def test_rbac_lists_are_documentation_only(self):
        rbac = self.document["gateway"]["mattermost"]["rbac"]
        self.assertIs(rbac.get("documentation_only"), True)
        self.assertEqual(rbac["admins"], "${MM_ADMIN_USERS}")

    def test_the_new_skills_are_listed_without_becoming_authority(self):
        allowlists = self.document["gateway"]["mattermost"]["rbac"]["allowlists"]
        self.assertIn("task-approval", allowlists["admin_only"])
        self.assertIn("task-intake", allowlists["all_users"])

    def test_the_task_sweep_is_a_pointer_to_the_authoritative_entrypoint(self):
        sweep = self.document["schedules"]["task-sweep"]
        self.assertEqual(sweep["cron"], "0 9,12,17 * * *")
        self.assertEqual(sweep["skill"], "task-scheduler")
        self.assertIn("entrypoint.sh", read(CONFIG))
        self.assertIs(sweep.get("documentation_only"), True)


class BacklogTest(unittest.TestCase):
    def setUp(self):
        self.text = read(SYSTEM / "backlog.md")

    def test_bl_005_retires_the_legacy_kanban_path(self):
        entry = self.text.split("### BL-005", 1)[1].split("---", 1)[0]
        self.assertIn("Kanban", entry)
        self.assertRegex(entry.lower(), r"retire")
        self.assertIn("**Status:** proposed", entry)
        self.assertIn("**Priority:** low", entry)

    def test_bl_006_covers_dm_copy_and_tone(self):
        entry = self.text.split("### BL-006", 1)[1].split("---", 1)[0]
        self.assertRegex(entry.lower(), r"dm (copy|wording|tone)|copy and tone")
        self.assertIn("**Status:** proposed", entry)
        self.assertIn("**Priority:** medium", entry)


class SoulTest(unittest.TestCase):
    def setUp(self):
        self.text = read(SYSTEM / "SOUL.md")
        self.lower = self.text.lower()

    def test_section_seven_is_private_metrics_and_faults(self):
        self.assertIsNotNone(
            re.search(
                r"^#+ 7\. Private Metrics & Faults$",
                self.text,
                re.MULTILINE,
            )
        )

    def test_the_privacy_rules_are_present(self):
        section = self.text.split("### 7. Private Metrics & Faults", 1)[1].split("\n---", 1)[0]
        for phrase in (
            "process observation",
            "private",
            "consent",
            "dismiss",
            "correction path",
            "self-decision",
            "`my metrics`",
            "team channel",
        ):
            self.assertIn(phrase, section.lower(), phrase)

    def test_the_companion_never_bullets_are_present(self):
        never = self.text.split("## What I Will Never Do", 1)[1]
        self.assertRegex(never.lower(), r"record or disclose.{0,60}without consent")
        self.assertRegex(never.lower(), r"individual metrics.{0,60}team channel")
        self.assertRegex(never.lower(), r"scrum task write.{0,80}outside the writer")


if __name__ == "__main__":
    unittest.main()
