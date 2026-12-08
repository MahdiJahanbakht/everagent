"""Failure taxonomy, retry, post-approval edit, and cancellation for the writer.

Every test drives the public CLI as a subprocess against a throwaway vault and
the JSON Jira fixture, or calls the documented ``writer.write_task`` seam for a
vault-write fault that a subprocess cannot inject. The assertions are the
envelope, the Draft, the audit, the ordered tool calls, the notification
payloads, and the class-specific retry state.
"""

from __future__ import annotations

import json
import subprocess
import sys
import unittest
from pathlib import Path

SKILLS_DIR = Path(__file__).resolve().parents[2]
if str(SKILLS_DIR) not in sys.path:
    sys.path.insert(0, str(SKILLS_DIR))

from tasklib import writer  # noqa: E402
from tasklib.commands import review as review_commands  # noqa: E402
from tasklib.transports.fixture import FixtureWriteTransport  # noqa: E402

from .test_writer import (  # noqa: E402
    ADMIN,
    DEVELOPER,
    OTHER,
    SPRINT,
    WriterHarness,
)


class FailureHarness(WriterHarness):
    """Writer harness plus deterministic provider-failure injection."""

    def failure(self, tool, error_class, *, times=1, reason=None, message=None):
        document = self.fixture_document()
        entry = {
            "tool": tool,
            "class": error_class,
            "times": times,
            "message": message or f"fixture {error_class} for {tool}",
        }
        if reason:
            entry["reason"] = reason
        document.setdefault("failures", []).append(entry)
        self.fixture_path.write_text(json.dumps(document), encoding="utf-8")
        return entry

    def result_for(self, tool, payload, *, times=1):
        document = self.fixture_document()
        results = document.setdefault("results", {})
        entry = dict(payload)
        entry["times"] = times
        current = results.get(tool)
        if current is None:
            results[tool] = [entry]
        elif isinstance(current, list):
            current.append(entry)
        else:
            results[tool] = [current, entry]
        self.fixture_path.write_text(json.dumps(document), encoding="utf-8")
        return entry

    def writer_env(self):
        return {**self.env(), "MM_ADMIN_USERS": ADMIN}

    def post_approve(self, *extra, env=None):
        return self.ok(
            "tasks",
            "post-approve",
            "--sprint",
            SPRINT,
            "--admin",
            ADMIN,
            *extra,
            env=env or self.writer_env(),
        )

    def cancel(self, *extra, env=None):
        return self.ok(
            "tasks",
            "cancel",
            "--sprint",
            SPRINT,
            "--admin",
            ADMIN,
            *extra,
            env=env or self.writer_env(),
        )


class SilentFailureTest(FailureHarness):
    def test_operations_failed_is_a_failure(self):
        self.seed([self.task()])
        self.activate()
        self.result_for("jira_create_issue", {"key": "PROJ-201", "operations_failed": ["assignee"]})
        payload = self.write_ok()
        result = self.result(payload)
        self.assertEqual(result["status"], "partial")
        self.assertEqual(result["error_class"], "partial")
        self.assertNotEqual(self.draft()["tasks"][0]["state"], "written")
        actions = [entry["action"] for entry in self.draft()["audit"]]
        self.assertIn("jira.write.partial", actions)

    def test_error_key_with_is_error_false_is_a_failure(self):
        self.seed([self.task()])
        self.activate()
        self.result_for(
            "jira_create_issue",
            {"isError": False, "key": "PROJ-201", "error": "could not set the assignee"},
        )
        payload = self.write_ok()
        result = self.result(payload)
        self.assertEqual(result["status"], "partial")
        self.assertEqual(result["error_class"], "partial")
        self.assertEqual(self.draft()["tasks"][0]["jira"]["write_status"], "partial")

    def test_a_failure_message_without_a_structured_payload_is_a_failure(self):
        self.seed([self.task()])
        self.activate()
        self.result_for(
            "jira_create_issue",
            {"success": False, "message": "the create was rejected as invalid"},
        )
        payload = self.write_ok()
        self.assertIn(self.result(payload)["status"], ("failed", "partial", "blocked"))
        self.assertNotEqual(self.draft()["tasks"][0]["state"], "written")


class TransientRetryTest(FailureHarness):
    def test_transient_retries_once_then_fails(self):
        self.seed([self.task()])
        self.activate()
        self.failure("jira_create_issue", "transient", times=2, message="timeout")
        payload = self.write_ok()
        result = self.result(payload)
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["error_class"], "transient")
        self.assertEqual(len(self.calls("jira_create_issue")), 2)
        task = self.draft()["tasks"][0]
        self.assertEqual(task["state"], "approved")
        self.assertEqual(task["jira"]["write_status"], "failed")
        self.assertEqual(task["jira"]["attempts"], 1)

        document = self.fixture_document()
        for entry in document.get("failures") or []:
            entry["times"] = 0
        self.fixture_path.write_text(json.dumps(document), encoding="utf-8")
        payload = self.write_ok()
        self.assertEqual(self.result(payload)["status"], "written")
        self.assertEqual(self.draft()["tasks"][0]["jira"]["attempts"], 0)

    def test_unknown_is_treated_as_transient_once(self):
        self.seed([self.task()])
        self.activate()
        self.failure("jira_create_issue", "unknown", times=2, message="provider said no")
        payload = self.write_ok()
        result = self.result(payload)
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["error_class"], "unknown")
        self.assertEqual(len(self.calls("jira_create_issue")), 2)

    def test_three_retryable_failures_set_write_stuck_and_notify_once(self):
        self.seed([self.task()])
        self.activate()
        self.failure("jira_create_issue", "transient", times=20, message="timeout")
        notifications = []
        for _run in range(3):
            payload = self.write_ok()
            notifications.append(self.result(payload)["notifications"])
        task = self.draft()["tasks"][0]
        self.assertIs(task["jira"]["write_stuck"], True)
        self.assertGreaterEqual(task["jira"]["consecutive_failures"], 3)
        self.assertEqual(self.result(payload)["status"], "failed")
        self.assertTrue(notifications[2], "the third failure must notify once")
        stuck = [
            entry
            for entry in self.draft()["audit"]
            if entry["action"] == "jira.write.stuck"
        ]
        self.assertEqual(len(stuck), 1)

        payload = self.write_ok()
        self.assertIs(self.result(payload)["stuck"], True)
        self.assertEqual(self.result(payload)["notifications"], [])
        stuck = [
            entry
            for entry in self.draft()["audit"]
            if entry["action"] == "jira.write.stuck"
        ]
        self.assertEqual(len(stuck), 1, "write_stuck is notified once, not every run")
        self.assertNotEqual(self.draft()["tasks"][0]["state"], "cancelled")


class PermissionTest(FailureHarness):
    def test_permission_stops_the_run_and_cools_down(self):
        self.seed([self.task(number=1), self.task(number=2)])
        self.activate()
        self.failure(
            "jira_create_issue",
            "permission",
            times=20,
            message="403 Forbidden: insufficient scope",
        )
        payload = self.write_ok()
        result = self.result(payload, task_id=f"{DEVELOPER}-T1")
        self.assertEqual(result["status"], "gated")
        self.assertEqual(result["gate_reason"], "permission")
        self.assertIsNotNone(payload["data"]["stopped"])
        self.assertEqual(len(self.calls("jira_create_issue")), 1)
        self.assertEqual(len(payload["data"]["results"]), 1, "the endpoint stopped for this run")

        recipients = {item["recipient"] for item in payload["data"]["notifications"]}
        self.assertIn(DEVELOPER, recipients)
        self.assertIn("management", recipients)
        note = self.root / "vault/02_Daily_Reports/agent-failures"
        self.assertTrue(list(note.glob("*.md")), "a permission failure writes the note")

        task = self.draft()["tasks"][0]
        self.assertEqual(task["jira"]["write_status"], "gated")
        self.assertEqual(task["jira"]["gate_reason"], "permission")

        payload = self.write_ok()
        self.assertEqual(self.result(payload)["notifications"], [], "24h cooldown")
        self.assertEqual(len(self.calls("jira_create_issue")), 2, "the next run probes once")

    def test_permission_fix_resumes_without_a_new_consent(self):
        self.seed([self.task()])
        self.activate()
        self.failure("jira_create_issue", "permission", times=1, message="401 Unauthorized")
        self.assertEqual(self.result(self.write_ok())["status"], "gated")

        document = self.fixture_document()
        for entry in document.get("failures") or []:
            entry["times"] = 0
        self.fixture_path.write_text(json.dumps(document), encoding="utf-8")
        payload = self.write_ok()
        self.assertEqual(self.result(payload)["status"], "written")
        self.assertEqual(self.draft()["tasks"][0]["state"], "written")


class ClassSpecificTest(FailureHarness):
    def test_validation_content_moves_to_needs_refinement(self):
        self.seed([self.task()])
        self.activate()
        self.failure(
            "jira_create_issue",
            "validation",
            times=1,
            reason="validation_content",
            message="400 invalid description content",
        )
        payload = self.write_ok()
        result = self.result(payload)
        self.assertEqual(result["status"], "blocked")
        self.assertEqual(result["gate_reason"], "validation_content")
        self.assertEqual(self.draft()["tasks"][0]["state"], "needs_refinement")
        self.assertEqual(len(self.calls("jira_create_issue")), 1)

    def test_validation_config_keeps_the_task_approved_and_reports_admins(self):
        self.seed([self.task()])
        self.activate()
        self.failure(
            "jira_create_issue",
            "validation",
            times=1,
            reason="validation_config",
            message="400 field configuration rejects the assignee screen",
        )
        payload = self.write_ok()
        result = self.result(payload)
        self.assertEqual(result["status"], "blocked")
        self.assertEqual(result["gate_reason"], "validation_config")
        self.assertEqual(self.draft()["tasks"][0]["state"], "approved")
        self.assertIn(
            "management", {item["recipient"] for item in payload["data"]["notifications"]}
        )

    def test_a_jql_error_is_a_config_validation_block(self):
        self.seed([self.task()])
        self.activate()
        self.failure(
            "jira_search",
            "validation",
            times=1,
            reason="validation_config",
            message="400 JQL is invalid",
        )
        payload = self.write_ok()
        result = self.result(payload)
        self.assertEqual(result["status"], "blocked")
        self.assertEqual(result["gate_reason"], "validation_config")
        self.assertEqual(self.calls("jira_create_issue"), [])

    def test_a_missing_update_target_blocks_and_never_creates(self):
        task = self.task(
            dedup_resolution="update_existing", dedup_resolution_key="PROJ-100"
        )
        self.seed([task])
        self.activate()
        payload = self.write_ok()
        self.assertEqual(self.result(payload)["status"], "blocked")
        self.assertEqual(self.result(payload)["gate_reason"], "update_target_missing")
        self.assertEqual(self.calls("jira_create_issue"), [])

    def test_a_done_update_target_blocks_and_never_creates(self):
        task = self.task(
            dedup_resolution="update_existing", dedup_resolution_key="PROJ-100"
        )
        self.seed([task])
        self.activate()
        issue = self.issue(key="PROJ-100", task_id=None)
        issue["fields"]["status"] = {"name": "Done", "statusCategory": {"key": "done"}}
        self.fixture(issues=[issue])
        payload = self.write_ok()
        self.assertEqual(self.result(payload)["status"], "blocked")
        self.assertEqual(self.result(payload)["gate_reason"], "update_target_done")
        self.assertEqual(self.calls("jira_create_issue"), [])
        self.assertEqual(self.calls("jira_update_issue"), [])


class PostApprovalTest(FailureHarness):
    def written(self, **overrides):
        self.seed([self.task(**overrides)])
        self.activate()
        self.write_ok()

    def test_post_approve_changes_only_summary_and_description(self):
        self.written()
        before = len(self.calls("jira_create_issue"))
        payload = self.post_approve(
            "--task-id", f"{DEVELOPER}-T1", "--field", "title", "--value", "Renamed title"
        )
        result = payload["data"]["result"]
        self.assertEqual(result["status"], "written")
        self.assertEqual(len(self.calls("jira_create_issue")), before)
        updates = self.calls("jira_update_issue")
        self.assertEqual(len(updates), 1)
        self.assertEqual(set(updates[0]["args"]["fields"]), {"summary", "description"})
        self.assertEqual(updates[0]["args"]["fields"]["summary"], "Renamed title")
        task = self.draft()["tasks"][0]
        self.assertEqual(task["title"], "Renamed title")
        self.assertEqual(task["state"], "written")
        self.assertIsNone(task["jira"]["pending_action"])
        actions = [entry["action"] for entry in self.draft()["audit"]]
        self.assertIn("task.post_approval_edit", actions)
        self.assertIn("jira.write.succeeded", actions)

    def test_post_approve_updates_the_managed_hours_block(self):
        self.written()
        self.post_approve(
            "--task-id", f"{DEVELOPER}-T1", "--field", "hours_needed", "--value", "4.5"
        )
        description = self.calls("jira_update_issue")[0]["args"]["fields"]["description"]
        self.assertIn("Nabat-Estimate: 4.5h", description)
        self.assertIn("Nabat-Remaining: 4.5h", description)

    def test_post_approve_rejects_identity_fields(self):
        self.written()
        payload = self.payload(
            self.vault_cli(
                "tasks",
                "post-approve",
                "--sprint",
                SPRINT,
                "--admin",
                ADMIN,
                "--task-id",
                f"{DEVELOPER}-T1",
                "--field",
                "assignee",
                "--value",
                OTHER,
                env=self.writer_env(),
            ),
            2,
        )
        self.assertEqual(payload["code"], "FIELD_NOT_EDITABLE")
        self.assertEqual(self.calls("jira_update_issue"), [])

    def test_post_approve_blocks_a_done_target_without_creating(self):
        self.written()
        created = len(self.calls("jira_create_issue"))
        document = self.fixture_document()
        document["issues"][0]["fields"]["status"] = {
            "name": "Done",
            "statusCategory": {"key": "done"},
        }
        self.fixture_path.write_text(json.dumps(document), encoding="utf-8")
        payload = self.post_approve(
            "--task-id", f"{DEVELOPER}-T1", "--field", "title", "--value", "Renamed title"
        )
        result = payload["data"]["result"]
        self.assertEqual(result["status"], "blocked")
        self.assertEqual(result["gate_reason"], "update_target_done")
        self.assertEqual(len(self.calls("jira_create_issue")), created)
        self.assertEqual(self.calls("jira_update_issue"), [])

    def test_post_approve_blocks_a_missing_target_without_creating(self):
        self.written()
        created = len(self.calls("jira_create_issue"))
        document = self.fixture_document()
        document["issues"] = []
        self.fixture_path.write_text(json.dumps(document), encoding="utf-8")
        payload = self.post_approve(
            "--task-id", f"{DEVELOPER}-T1", "--field", "title", "--value", "Renamed title"
        )
        result = payload["data"]["result"]
        self.assertEqual(result["status"], "blocked")
        self.assertEqual(result["gate_reason"], "update_target_missing")
        self.assertEqual(len(self.calls("jira_create_issue")), created)


class CancelTest(FailureHarness):
    def transitions(self):
        document = self.fixture_document()
        document["transitions"] = [
            {
                "id": "31",
                "name": "Won't Do",
                "to": {"name": "Won't Do", "statusCategory": {"key": "done"}},
            },
            {
                "id": "41",
                "name": "Done",
                "to": {"name": "Done", "statusCategory": {"key": "done"}},
            },
        ]
        self.fixture_path.write_text(json.dumps(document), encoding="utf-8")

    def written(self):
        self.seed([self.task()])
        self.activate()
        self.write_ok()

    def test_cancel_prefers_the_configured_status(self):
        self.written()
        self.write_root_config(
            cancel_status="Done",
            project_keys=("PROJ",),
            service="nabat-service",
            board="42",
        )
        self.transitions()
        payload = self.cancel(
            "--task-id", f"{DEVELOPER}-T1", "--reason", "scope changed"
        )
        self.assertEqual(payload["data"]["status"], "cancelled")
        transitions = self.calls("jira_transition_issue")
        self.assertEqual([call["args"]["transition_id"] for call in transitions], ["41"])
        task = self.draft()["tasks"][0]
        self.assertEqual(task["state"], "cancelled")
        self.assertEqual(task["jira"]["write_status"], "cancelled")
        self.assertEqual(task["jira"]["cancel_mode"], "transition")

    def test_cancel_falls_back_to_a_done_category_transition(self):
        self.written()
        self.transitions()
        payload = self.cancel(
            "--task-id", f"{DEVELOPER}-T1", "--reason", "duplicate"
        )
        self.assertEqual(payload["data"]["status"], "cancelled")
        transitions = self.calls("jira_transition_issue")
        self.assertEqual([call["args"]["transition_id"] for call in transitions], ["31"])

    def test_cancel_without_a_done_transition_adds_one_marked_comment(self):
        self.written()
        payload = self.cancel(
            "--task-id", f"{DEVELOPER}-T1", "--reason", "scope changed"
        )
        self.assertEqual(payload["data"]["status"], "cancelled")
        self.assertEqual(self.calls("jira_transition_issue"), [])
        comments = self.calls("jira_add_comment")
        self.assertEqual(len(comments), 1)
        self.assertTrue(comments[0]["args"]["comment"].startswith("Nabat-Cancel:"))
        self.assertEqual(self.draft()["tasks"][0]["jira"]["cancel_mode"], "comment_only")

    def test_cancel_is_idempotent(self):
        self.written()
        self.transitions()
        self.cancel("--task-id", f"{DEVELOPER}-T1", "--reason", "scope changed")
        payload = self.cancel("--task-id", f"{DEVELOPER}-T1", "--reason", "scope changed")
        self.assertIs(payload["data"].get("already"), True)
        self.assertEqual(len(self.calls("jira_transition_issue")), 1)
        self.assertEqual(self.calls("jira_add_comment"), [])

    def test_cancel_without_a_key_is_vault_only(self):
        self.seed([self.task()])
        self.activate()
        payload = self.cancel(
            "--task-id", f"{DEVELOPER}-T1", "--reason", "no longer needed"
        )
        self.assertEqual(payload["data"]["status"], "cancelled")
        self.assertEqual(self.calls(), [])
        task = self.draft()["tasks"][0]
        self.assertEqual(task["state"], "cancelled")
        self.assertEqual(task["jira"]["write_status"], "cancelled")
        self.assertEqual(task["jira"]["cancel_mode"], "vault_only")

    def test_cancel_of_a_partial_issue_cancels_it_and_does_not_attach(self):
        self.seed([self.task()])
        self.activate()
        self.fixture(attach_unavailable=True)
        partial = self.write_ok()
        self.assertEqual(self.result(partial)["status"], "partial")
        attach_calls = len(self.calls("jira_add_issues_to_sprint"))
        self.transitions()
        payload = self.cancel(
            "--task-id", f"{DEVELOPER}-T1", "--reason", "cancelled while partial"
        )
        self.assertEqual(payload["data"]["status"], "cancelled")
        self.assertEqual(len(self.calls("jira_add_issues_to_sprint")), attach_calls)
        self.assertEqual(len(self.calls("jira_transition_issue")), 1)
        self.assertEqual(self.draft()["tasks"][0]["jira"]["cancel_mode"], "transition")


class SplitTest(FailureHarness):
    def test_jira_success_with_a_draft_write_failure_recovers_by_marker(self):
        self.seed([self.task()])
        self.activate()
        path = self.draft_path(SPRINT, DEVELOPER)
        metadata, _body = self.read_draft(SPRINT, DEVELOPER)
        context = writer.sprint_context(self.vault, SPRINT)
        config = writer.load_config(self.vault)
        transport = FixtureWriteTransport(self.fixture_path)
        record = review_commands.load_review(
            review_commands.review_path(self.vault, SPRINT)
        )

        def broken_persist():
            raise OSError("draft is read-only")

        result = writer.write_task(
            vault=self.vault,
            sprint=context,
            config=config,
            metadata=metadata,
            task=metadata["tasks"][0],
            record=record,
            transport=transport,
            dry_run=False,
            persist=broken_persist,
        )
        self.assertEqual(result.status, "partial")
        self.assertEqual(result.deliverables["draft"], "failed")
        self.assertEqual(result.deliverables["overview"], "done")
        self.assertEqual(len(self.calls("jira_create_issue")), 1)
        # The vault still has no key: the next run adopts the marker.
        self.assertIsNone(self.draft()["tasks"][0]["jira"]["key"])
        payload = self.write_ok()
        self.assertEqual(self.result(payload)["status"], "written")
        self.assertEqual(len(self.calls("jira_create_issue")), 1, "never a second issue")
        self.assertEqual(self.draft()["tasks"][0]["jira"]["key"], "PROJ-201")

    def test_a_git_failure_keeps_the_task_written_and_flags_the_split(self):
        subprocess.run(["git", "init", "-q", str(self.vault)], check=True)
        subprocess.run(
            ["git", "-C", str(self.vault), "remote", "add", "origin", "/nonexistent/nope.git"],
            check=True,
        )
        self.seed([self.task()])
        self.activate()
        payload = self.write_ok()
        self.assertEqual(self.result(payload)["status"], "written")
        task = self.draft()["tasks"][0]
        self.assertEqual(task["state"], "written")
        self.assertEqual(task["jira"]["vault_sync"], "pending")
        self.assertEqual(self.result(payload)["deliverables"]["git"], "pending")
        self.assertTrue(
            any(
                item["deliverables"].get("git") == "pending"
                for item in payload["data"]["notifications"]
            )
        )

    def test_a_repeated_transient_failure_notifies_only_once(self):
        self.seed([self.task()])
        self.activate()
        self.failure("jira_create_issue", "transient", times=20, message="timeout")
        first = self.write_ok()
        second = self.write_ok()
        self.assertTrue(self.result(first)["notifications"])
        self.assertEqual(self.result(second)["notifications"], [])


if __name__ == "__main__":
    unittest.main()
