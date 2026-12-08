"""The writer dry-run smoke and the fail-closed feature switch.

The gate runs ``tasks write --all --dry-run`` against the live vault. This test
pins its contract: a registered sprint is planned, the fake Jira is never
called, every vault byte is unchanged, an unreachable Jira is a gate (not a
crash), and a missing switch writes nothing.
"""

from __future__ import annotations

import sys
from pathlib import Path

from . import test_writer
from .support import CliTestCase

SKILLS_DIR = Path(__file__).resolve().parents[2]
if str(SKILLS_DIR) not in sys.path:
    sys.path.insert(0, str(SKILLS_DIR))

SPRINT = "Sprint-12"
ADMIN = "alice.admin"


class SmokeCase(CliTestCase):
    def writer(self):
        harness = test_writer.WriterHarness("runTest")
        harness.setUp()
        self.addCleanup(harness.doCleanups)
        return harness

    def snapshot(self, root: Path) -> dict[str, bytes]:
        return {
            str(path.relative_to(root)): path.read_bytes()
            for path in sorted(root.rglob("*"))
            if path.is_file() and "__pycache__" not in path.parts
        }

    def smoke(self, harness):
        return harness.vault_cli(
            "tasks", "write", "--all", "--dry-run", env=harness.env()
        )

    WRITE_TOOLS = (
        "jira_create_issue",
        "jira_update_issue",
        "jira_add_issues_to_sprint",
        "jira_transition_issue",
        "jira_add_comment",
    )

    def write_calls(self, harness):
        return [
            call
            for call in harness.calls()
            if str(call.get("tool")) in self.WRITE_TOOLS
        ]


class DryRunSmokeTest(SmokeCase):
    def test_an_empty_registry_is_a_clean_no_op(self):
        harness = self.writer()
        harness.write_registry([])
        payload = harness.payload(self.smoke(harness), 0)
        self.assertEqual(payload["code"], "DRY_RUN")
        self.assertEqual(payload["data"]["sprints"], [])
        self.assertEqual(harness.calls(), [])

    def test_a_reachable_jira_is_planned_and_never_called(self):
        harness = self.writer()
        harness.seed([harness.task(number=1)])
        harness.activate()
        before = self.snapshot(harness.vault)

        payload = harness.payload(self.smoke(harness), 0)

        self.assertEqual(payload["code"], "DRY_RUN")
        self.assertTrue(payload["dry_run"])
        self.assertEqual(self.write_calls(harness), [], "the dry run must not write to Jira")
        self.assertEqual(self.snapshot(harness.vault), before, "the vault changed")
        run = payload["data"]["sprints"][0]
        self.assertEqual(run["sprint"], SPRINT)
        planned = [
            call
            for result in run["results"]
            for call in (result.get("planned_calls") or [])
        ]
        self.assertTrue(
            any(call.get("call") == "jira_create_issue" for call in planned), planned
        )

    def test_an_unreachable_jira_is_a_gate_not_a_crash(self):
        harness = self.writer()
        harness.seed([harness.task(number=1)])
        harness.activate()
        harness.fixture(unavailable=True)
        before = self.snapshot(harness.vault)

        payload = harness.payload(self.smoke(harness), 0)

        self.assertEqual(payload["code"], "DRY_RUN")
        self.assertEqual(self.write_calls(harness), [])
        self.assertEqual(self.snapshot(harness.vault), before)
        results = payload["data"]["sprints"][0]["results"]
        self.assertEqual(results[0]["status"], "gated")
        self.assertEqual(results[0]["gate_reason"], "search_unavailable")

    def test_all_without_dry_run_is_a_usage_error(self):
        harness = self.writer()
        payload = harness.payload(
            harness.vault_cli("tasks", "write", "--all", env=harness.env()), 4
        )
        self.assertEqual(payload["code"], "USAGE_ERROR")
        self.assertEqual(harness.calls(), [])

    def test_the_smoke_requires_the_feature_switch(self):
        harness = self.writer()
        harness.seed([harness.task(number=1)])
        (harness.sprint_root / ".task-feature.yaml").write_text(
            "mode: bogus\n", encoding="utf-8"
        )
        before = self.snapshot(harness.vault)

        payload = harness.payload(self.smoke(harness), 2)

        self.assertEqual(payload["code"], "FEATURE_DISABLED")
        self.assertEqual(payload["details"]["mode"], "off")
        self.assertEqual(harness.calls(), [])
        self.assertEqual(self.snapshot(harness.vault), before)


class FailClosedSwitchTest(CliTestCase):
    def test_missing_unreadable_and_unknown_all_resolve_to_off(self):
        (self.vault / "01_Sprints").mkdir(parents=True, exist_ok=True)
        cases = {
            "missing": None,
            "unreadable": "\x00\x01not yaml",
            "unknown": "mode: side_effects\n",
            "not-a-mapping": "- live\n",
        }
        for name, text in cases.items():
            path = self.vault / "01_Sprints" / ".task-feature.yaml"
            if text is None:
                if path.exists():
                    path.unlink()
            else:
                path.write_text(text, encoding="utf-8")
            payload = self.ok("feature", "show")
            self.assertEqual(payload["data"]["mode"], "off", name)
            self.assertFalse(payload["data"].get("enabled", False), name)


class SmokeScopeTest(SmokeCase):
    def test_a_planned_sprint_is_not_a_preflight_failure(self):
        harness = self.writer()
        harness.seed([harness.task(number=1)])
        # Registry stays planned: the writer owns no planned sprint.
        payload = harness.payload(self.smoke(harness), 0)
        self.assertEqual(payload["code"], "DRY_RUN")
        self.assertEqual(payload["data"]["sprints"], [])
        self.assertEqual(self.write_calls(harness), [])

    def test_a_kanban_sprint_is_skipped(self):
        harness = self.writer()
        harness.seed([harness.task(number=1)])
        harness.activate(method="kanban")
        payload = harness.payload(self.smoke(harness), 0)
        self.assertEqual(payload["code"], "DRY_RUN")
        self.assertEqual(payload["data"]["sprints"], [])
