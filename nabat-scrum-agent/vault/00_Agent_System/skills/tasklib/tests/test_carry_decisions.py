"""Carry-over decisions, Jira apply, late edits, and the successor import.

Every test drives ``tasklib/cli.py`` as a subprocess against a throwaway vault.
Jira is the JSON fixture selected by ``TASK_JIRA_FIXTURE`` and Mattermost is the
fixture selected by ``TASK_MATTERMOST_FIXTURE``; the assertions are the JSON
envelope, the ``planning/carry-over-review.md`` record, the Drafts, the fixture's
Jira calls, and the sprint overview.
"""

from __future__ import annotations

import json

import yaml

from .support import ready_task
from .test_carry import (
    ADMIN,
    DEVELOPER,
    MANAGEMENT_CHANNEL,
    OTHER,
    SPRINT,
    TEN_CLOSE_TICK,
    TEN_OPEN,
    CarryHarness,
)

SUCCESSOR = "Sprint-12"
SUCCESSOR_START = "2026-12-05"
SUCCESSOR_END = "2026-12-16"
SUCCESSOR_CLOSE_TICK = "2026-12-17T00:05:00+03:30"
BOB = "bob.admin"


def description(
    task_id: str = f"{DEVELOPER}-T1",
    estimate: str = "6h",
    remaining: str = "6h",
) -> str:
    return "\n".join(
        [
            f"Nabat-Draft-ID: {task_id}",
            f"Nabat-Estimate: {estimate}",
            f"Nabat-Remaining: {remaining}",
            "",
            "## Cause",
            "A short sprint must not be planned like a long one.",
            "",
            "## Proposed Solution",
            "Derive capacity from the real window.",
            "",
            "## Acceptance Criteria",
            "- Part 1 works.",
        ]
    )


class CarryDecisionHarness(CarryHarness):
    def write_root_config(self):
        data = {
            "config_version": 2,
            "nabat": {
                "sprint": {"timezone": "Asia/Tehran"},
                "jira": {
                    "project_keys": ["PROJ"],
                    "service_username": "nabat-service",
                },
            },
        }
        (self.root / "config.yaml").write_text(
            yaml.safe_dump(data, sort_keys=False), encoding="utf-8"
        )

    def registry_with_successor(self, *, closing_status="active", successor_status="planned"):
        return [
            {
                "number": 11,
                "name": SPRINT,
                "goal": "Close the sprint",
                "start_date": "2026-11-21",
                "end_date": "2026-12-03",
                "status": closing_status,
                "method": "scrum",
                "jira_sprint_id": "7",
            },
            {
                "number": 12,
                "name": SUCCESSOR,
                "goal": "Carry the remainder",
                "start_date": SUCCESSOR_START,
                "end_date": SUCCESSOR_END,
                "status": successor_status,
                "method": "scrum",
                "jira_sprint_id": "8",
            },
        ]

    def issue(self, key="PROJ-101", summary="Ship part 1", **kwargs):
        return super().issue(key, summary, **kwargs)

    def jira_issue(
        self,
        key="PROJ-101",
        summary="Ship part 1",
        *,
        description_text=None,
        category="indeterminate",
        sprint_id="7",
        sprint_name=SPRINT,
        comments=None,
    ):
        issue = super().issue(
            key,
            summary,
            category=category,
            sprint_id=sprint_id,
            sprint_name=sprint_name,
        )
        if description_text is not None:
            issue["fields"]["description"] = description_text
        if comments:
            issue["fields"]["comment"] = {
                "comments": [{"body": text} for text in comments]
            }
        return issue

    def decide(
        self,
        decision,
        *extra,
        task_id=f"{DEVELOPER}-T1",
        actor=ADMIN,
        env=None,
        now="2026-12-01T12:00:00+03:30",
    ):
        return self.vault_cli(
            "carry",
            "decide",
            "--sprint",
            SPRINT,
            "--admin",
            actor,
            "--task-id",
            task_id,
            "--decision",
            decision,
            "--now",
            now,
            *extra,
            env=env or self.env(),
        )

    def decide_ok(self, *args, **kwargs):
        payload = self.payload(self.decide(*args, **kwargs), 0)
        self.assertIs(payload["ok"], True, payload)
        return payload

    def decide_fail(self, code, *args, **kwargs):
        payload = self.payload(self.decide(*args, **kwargs), 2)
        self.assertEqual(payload["code"], code, payload)
        return payload

    def apply(self, *extra, actor=ADMIN, env=None, now="2026-12-01T12:05:00+03:30"):
        return self.vault_cli(
            "carry",
            "apply",
            "--sprint",
            SPRINT,
            "--actor",
            actor,
            "--now",
            now,
            *extra,
            env=env or self.env(),
        )

    def apply_ok(self, *args, **kwargs):
        payload = self.payload(self.apply(*args, **kwargs), 0)
        self.assertIs(payload["ok"], True, payload)
        return payload

    def import_carry(
        self,
        *extra,
        actor=ADMIN,
        env=None,
        now="2026-12-03T00:08:00+03:30",
    ):
        return self.vault_cli(
            "carry",
            "import",
            "--sprint",
            SPRINT,
            "--actor",
            actor,
            "--now",
            now,
            *extra,
            env=env or self.env(),
        )

    def import_ok(self, *args, **kwargs):
        payload = self.payload(self.import_carry(*args, **kwargs), 0)
        self.assertIs(payload["ok"], True, payload)
        return payload

    # ── Fixture helpers ──────────────────────────────────────────────────────

    def document(self) -> dict:
        return json.loads(self.jira_path.read_text(encoding="utf-8"))

    def calls(self, tool=None) -> list[dict]:
        values = self.document().get("calls") or []
        if tool is None:
            return values
        return [entry for entry in values if entry.get("tool") == tool]

    def set_result(self, tool, payload, times=None):
        document = self.document()
        results = document.setdefault("results", {})
        entry = dict(payload)
        if times is not None:
            entry["times"] = times
        results[tool] = entry
        self.jira_path.write_text(json.dumps(document), encoding="utf-8")

    def set_failure(self, tool, error_class="transient", message="timeout", times=1):
        document = self.document()
        document.setdefault("failures", []).append(
            {"tool": tool, "class": error_class, "message": message, "times": times}
        )
        self.jira_path.write_text(json.dumps(document), encoding="utf-8")

    def proposal(self, task_id=f"{DEVELOPER}-T1", record=None):
        record = record or self.record()
        for item in record["proposals"]:
            if item["task_id"] == task_id:
                return item
        self.fail(f"no proposal for {task_id}")

    def edit_record(self, mutate):
        record = self.record()
        mutate(record)
        path = self.record_path()
        front = yaml.safe_dump(record, sort_keys=False, allow_unicode=True)
        path.write_text(f"---\n{front}---\n\n# Carry-Over Review\n", encoding="utf-8")

    def successor_task(self, developer=DEVELOPER, number=None):
        metadata, _body = self.read_draft(SUCCESSOR, developer)
        if number is None:
            return metadata, metadata["tasks"][0]
        for task in metadata["tasks"]:
            if task["id"] == f"{developer}-T{number}":
                return metadata, task
        self.fail(f"no {developer}-T{number} in the successor")

    def overview(self):
        return (
            self.sprint_root / SUCCESSOR / "00_Sprint_Overview.md"
        ).read_text(encoding="utf-8")

    def jira_sprint(self, sprint_id="8"):
        document = self.document()
        document["sprints"] = [
            {"id": "7", "name": SPRINT, "state": "active"},
            {"id": "8", "name": SUCCESSOR, "state": "future"},
        ]
        self.jira_path.write_text(json.dumps(document), encoding="utf-8")


def _opened(harness, *, remaining=None, issue_description=None, comments=None):
    task = harness.written_task(number=1, key="PROJ-101", hours=6)
    if remaining is not None:
        task["carry"]["last_known_remaining"] = remaining
    harness.seed(tasks=[task])
    harness.jira(
        [
            harness.jira_issue(
                "PROJ-101",
                description_text=issue_description or description(),
                comments=comments,
            )
        ]
    )
    harness.open_ok(TEN_OPEN)


class CarryDecideTest(CarryDecisionHarness):
    def test_approve_apply_rewrites_only_remaining_and_adds_one_comment(self):
        _opened(self)
        self.collect_ok(DEVELOPER, "jane.doe-T1: remain 4 reduced", "--confirm")

        decided = self.decide_ok("approve")
        self.assertEqual(decided["data"]["decision"], "approved")
        self.assertEqual(decided["data"]["effective_remaining"], 4)
        proposal = self.proposal()
        self.assertEqual(proposal["apply_status"], "pending")

        applied = self.apply_ok()

        self.assertEqual(len(applied["data"]["applied"]), 1)
        updates = self.calls("jira_update_issue")
        self.assertEqual(len(updates), 1, self.calls())
        text = updates[0]["args"]["fields"]["description"]
        lines = dict(
            line.split(": ", 1) for line in text.splitlines() if line.startswith("Nabat-")
        )
        self.assertEqual(lines["Nabat-Estimate"], "6h")
        self.assertEqual(lines["Nabat-Remaining"], "4h")
        self.assertIn("Nabat-Reviewed", lines)
        self.assertTrue(lines["Nabat-Reviewed"].startswith(ADMIN))
        self.assertIn("Derive capacity from the real window.", text)

        comments = [entry for entry in self.calls("jira_add_comment") if "comment" in entry.get("args", {})]
        self.assertEqual(len(comments), 1, comments)
        body = comments[0]["args"]["comment"]
        self.assertTrue(body.startswith(f"Nabat-Carry: {proposal['proposal_version']}"))
        self.assertIn("6h -> 4h", body)
        self.assertIn(ADMIN, body)

        record = self.record()
        applied_proposal = self.proposal(record=record)
        self.assertEqual(applied_proposal["apply_status"], "applied")
        self.assertEqual(applied_proposal["applied_at"], "2026-12-01T12:05:00+03:30")
        closing, _body = self.read_draft(SPRINT, DEVELOPER)
        self.assertEqual(closing["tasks"][0]["carry"]["apply_status"], "applied")

        # A retry is idempotent: no second update and no second comment.
        before_updates = len(self.calls("jira_update_issue"))
        before_comments = len(self.calls("jira_add_comment"))
        self.apply_ok()
        self.assertEqual(len(self.calls("jira_update_issue")), before_updates)
        self.assertEqual(len(self.calls("jira_add_comment")), before_comments)

    def test_extend_above_the_original_changes_only_remaining(self):
        _opened(self)
        self.collect_ok(DEVELOPER, "jane.doe-T1: remain 9 extend", "--confirm")
        self.decide_ok("approve")
        self.apply_ok()

        text = self.calls("jira_update_issue")[0]["args"]["fields"]["description"]
        lines = dict(
            line.split(": ", 1) for line in text.splitlines() if line.startswith("Nabat-")
        )
        self.assertEqual(lines["Nabat-Estimate"], "6h")
        self.assertEqual(lines["Nabat-Remaining"], "9h")

    def test_modify_replaces_the_proposed_hours(self):
        _opened(self)
        self.collect_ok(DEVELOPER, "jane.doe-T1: remain 4 reduced", "--confirm")

        payload = self.decide_ok("modify", "--hours", "2.5")

        self.assertEqual(payload["data"]["decision"], "modified")
        self.assertEqual(payload["data"]["effective_remaining"], 2.5)
        self.assertEqual(self.proposal()["proposed_remaining"], 2.5)

    def test_reject_keeps_the_last_known_and_writes_nothing(self):
        _opened(self, remaining=4)
        self.collect_ok(DEVELOPER, "jane.doe-T1: remain 3 reduced", "--confirm")
        before_calls = len(self.calls())

        payload = self.decide_ok("reject", "--reason", "not enough progress")

        self.assertEqual(payload["data"]["decision"], "rejected")
        proposal = self.proposal()
        self.assertEqual(proposal["decision"], "rejected")
        self.assertEqual(proposal["apply_status"], "skipped")
        closing, _body = self.read_draft(SPRINT, DEVELOPER)
        self.assertEqual(closing["tasks"][0]["hours_needed"], 6)
        self.assertEqual(closing["tasks"][0]["carry"]["status"], "rejected")
        self.assertEqual(closing["tasks"][0]["carry"]["proposed_remaining"], 4)

        self.apply_ok()
        self.assertEqual(len(self.calls()), before_calls, "reject must write no Jira")

    def test_blocked_and_scope_changed_are_not_estimate_edits(self):
        _opened(self)
        self.collect_ok(DEVELOPER, "jane.doe-T1: blocked vendor sandbox")

        self.decide_fail("CARRY_NOT_ESTIMATE", "approve")
        self.decide_fail("CARRY_NOT_ESTIMATE", "modify", "--hours", "3")

    def test_first_valid_decision_wins(self):
        _opened(self)
        self.collect_ok(DEVELOPER, "jane.doe-T1: remain 4 reduced", "--confirm")
        self.decide_ok("approve")

        payload = self.decide_fail("ALREADY_DECIDED", "reject", "--reason", "late")

        self.assertEqual(payload["details"]["winner"], "approved")

    def test_stale_proposal_version_is_refused(self):
        _opened(self)
        self.collect_ok(DEVELOPER, "jane.doe-T1: remain 4 reduced", "--confirm")
        first = self.proposal()["proposal_version"]
        self.collect_ok(DEVELOPER, "jane.doe-T1: remain 8 extend", "--confirm")
        second = self.proposal()["proposal_version"]
        self.assertNotEqual(first, second)

        payload = self.decide_fail(
            "STALE_PROPOSAL", "approve", "--base-revision", first
        )
        self.assertEqual(payload["details"]["current_proposal_version"], second)

        self.decide_ok("approve", "--base-revision", second)
        self.assertEqual(self.proposal()["decision"], "approved")

    def test_the_assignee_admin_decides_their_own_estimate_change(self):
        task = self.written_task(ADMIN, 1, "PROJ-201", hours=6)
        self.seed(ADMIN, [task])
        self.jira(
            [
                self.jira_issue(
                    "PROJ-201",
                    description_text=description(f"{ADMIN}-T1"),
                )
            ]
        )
        self.open_ok(TEN_OPEN)
        both = self.env(MM_ADMIN_USERS=f"{ADMIN},{BOB}")
        self.payload(
            self.vault_cli(
                "carry",
                "propose",
                "--sprint",
                SPRINT,
                "--admin",
                BOB,
                "--developer",
                ADMIN,
                "--task-id",
                f"{ADMIN}-T1",
                "--kind",
                "reduced",
                "--hours",
                "3",
                "--now",
                "2026-12-01T11:00:00+03:30",
                env=both,
            ),
            0,
        )

        self.decide_ok("approve", task_id=f"{ADMIN}-T1", env=both)
        self.assertEqual(self.proposal(f"{ADMIN}-T1")["decision"], "approved")
        self.assertEqual(self.proposal(f"{ADMIN}-T1")["decided_by"], ADMIN)

    def test_operations_failed_and_error_are_failures_even_with_isError_false(self):
        _opened(self)
        self.collect_ok(DEVELOPER, "jane.doe-T1: remain 4 reduced", "--confirm")
        self.decide_ok("approve")

        self.set_result(
            "jira_update_issue",
            {"isError": False, "operations_failed": ["description"]},
        )
        payload = self.apply_ok()
        self.assertEqual(payload["data"]["failed"][0]["error_class"], "partial")
        self.assertEqual(self.proposal()["apply_status"], "failed")

        self.jira(
            [
                self.jira_issue("PROJ-101", description_text=description())
            ]
        )
        self.set_result(
            "jira_update_issue", {"isError": False, "error": "description rejected"}
        )
        payload = self.apply_ok()
        self.assertEqual(payload["data"]["failed"][0]["error_class"], "partial")
        self.assertIn("description rejected", payload["data"]["failed"][0]["last_error"])

    def test_closed_moved_and_deleted_issues_are_skipped_with_a_reason(self):
        _opened(self)
        self.collect_ok(DEVELOPER, "jane.doe-T1: remain 4 reduced", "--confirm")
        self.decide_ok("approve")

        self.jira(
            [
                self.jira_issue(
                    "PROJ-101", description_text=description(), category="done"
                )
            ]
        )
        payload = self.apply_ok()
        self.assertEqual(payload["data"]["skipped"][0]["reason"], "closed")

        def reset(record):
            for item in record["proposals"]:
                item["apply_status"] = "pending"
                item["applied_at"] = None

        self.edit_record(reset)
        self.jira(
            [
                self.jira_issue(
                    "PROJ-101", description_text=description(), sprint_id="99"
                )
            ]
        )
        payload = self.apply_ok()
        self.assertEqual(payload["data"]["skipped"][0]["reason"], "moved_sprint")

        self.edit_record(reset)
        self.jira([])
        before = len(self.calls("jira_create_issue"))
        payload = self.apply_ok()
        self.assertEqual(payload["data"]["skipped"][0]["reason"], "not_found")
        self.assertEqual(len(self.calls("jira_create_issue")), before)

    def test_comment_is_adopted_when_it_already_exists(self):
        _opened(self)
        self.collect_ok(DEVELOPER, "jane.doe-T1: remain 4 reduced", "--confirm")
        self.decide_ok("approve")
        self.apply_ok()
        proposal_version = self.proposal()["proposal_version"]
        real_comments = [
            entry for entry in self.calls("jira_add_comment") if "comment" in entry.get("args", {})
        ]
        self.assertEqual(len(real_comments), 1)

        # Simulate Jira accepting the comment while the vault write failed: the
        # record still says pending, but the issue already carries the marker.
        document = self.document()
        issue = next(item for item in document["issues"] if item.get("key") == "PROJ-101")
        issue.setdefault("fields", {})["comment"] = {
            "comments": [
                {
                    "body": f"Nabat-Carry: {proposal_version}\n"
                    "jane.doe-T1: remaining 6h -> 4h; approved by alice.admin."
                }
            ]
        }
        self.jira_path.write_text(json.dumps(document), encoding="utf-8")

        def reset(record):
            for item in record["proposals"]:
                item["apply_status"] = "pending"
                item["applied_at"] = None

        self.edit_record(reset)
        payload = self.apply_ok()
        self.assertTrue(payload["data"]["applied"][0]["comment_adopted"])
        real_comments = [
            entry for entry in self.calls("jira_add_comment") if "comment" in entry.get("args", {})
        ]
        self.assertEqual(len(real_comments), 1, "the retry must adopt the existing comment")

    def test_apply_never_moves_sprints_transitions_or_logs_work(self):
        _opened(self)
        self.collect_ok(DEVELOPER, "jane.doe-T1: remain 4 reduced", "--confirm")
        self.decide_ok("approve")
        self.apply_ok()

        tools = [entry["tool"] for entry in self.calls()]
        self.assertNotIn("jira_add_issues_to_sprint", tools)
        self.assertNotIn("jira_transition_issue", tools)
        self.assertFalse([name for name in tools if "worklog" in name], tools)
        self.assertEqual(len(self.calls("jira_update_issue")), 1)

    def test_dry_run_apply_calls_nothing(self):
        _opened(self)
        self.collect_ok(DEVELOPER, "jane.doe-T1: remain 4 reduced", "--confirm")
        self.decide_ok("approve")
        before = len(self.calls())

        payload = self.payload(self.apply("--dry-run"), 0)

        self.assertEqual(payload["code"], "DRY_RUN")
        self.assertEqual(len(self.calls()), before)
        self.assertEqual(self.proposal()["apply_status"], "pending")

    def test_scope_changed_cancels_through_the_post_approval_path(self):
        _opened(self)
        self.collect_ok(DEVELOPER, "jane.doe-T1: scope add the CSV export")

        payload = self.decide_ok("cancel", "--reason", "scope changed; route to intake")

        self.assertEqual(payload["data"]["decision"], "cancelled")
        self.assertEqual(payload["data"]["cancel"]["status"], "applied")
        closing, _body = self.read_draft(SPRINT, DEVELOPER)
        self.assertEqual(closing["tasks"][0]["state"], "cancelled")
        self.assertEqual(closing["tasks"][0]["jira"]["write_status"], "cancelled")
        self.assertEqual(self.proposal()["apply_status"], "applied")
        comments = [
            entry["args"]["comment"]
            for entry in self.calls("jira_add_comment")
            if "comment" in entry.get("args", {})
        ]
        self.assertTrue(any(text.startswith("Nabat-Cancel:") for text in comments), comments)
        self.assertEqual(self.calls("jira_update_issue"), [])


class CarryImportTest(CarryDecisionHarness):
    def setUp(self):
        super().setUp()
        self.write_registry(self.registry_with_successor())
        self.jira_sprint()

    def _collected_reduction(self, *, remaining=4):
        _opened(self, remaining=remaining)
        self.collect_ok(DEVELOPER, f"jane.doe-T1: remain {remaining - 1} reduced", "--confirm")

    def test_import_creates_a_preapproved_carryover_task(self):
        _opened(self)
        self.collect_ok(DEVELOPER, "jane.doe-T1: remain 4 reduced", "--confirm")
        self.decide_ok("approve")
        self.apply_ok()

        payload = self.import_ok("--successor", SUCCESSOR)

        self.assertEqual(payload["data"]["status"], "imported")
        metadata, task = self.successor_task()
        self.assertEqual(task["id"], "jane.doe-T1")
        self.assertEqual(task["origin"], "carried")
        self.assertEqual(task["phase"], "carryover")
        self.assertEqual(task["state"], "written")
        self.assertEqual(task["hours_needed"], 4)
        self.assertEqual(task["manager_consent"], "approved")
        self.assertEqual(task["consent_source"], "previous_sprint")
        self.assertEqual(task["jira"]["key"], "PROJ-101")
        self.assertEqual(task["jira"]["write_status"], "written")
        self.assertEqual(task["carry"]["from_sprint"], SPRINT)
        self.assertEqual(task["carry"]["status"], "applied")
        self.assertEqual(task["carry"]["apply_status"], "applied")
        self.assertEqual(task["dedup_status"], "clear")
        self.assertEqual(metadata["capacity_status"], "computed")
        self.assertEqual(metadata["planned_hours"], 4)
        self.assertIn("PROJ-101", self.overview())

    def test_no_successor_defers_as_awaiting_next_sprint(self):
        self.write_registry(
            [
                {
                    "number": 11,
                    "name": SPRINT,
                    "goal": "Close the sprint",
                    "start_date": "2026-11-21",
                    "end_date": "2026-12-03",
                    "status": "active",
                    "method": "scrum",
                    "jira_sprint_id": "7",
                }
            ]
        )
        _opened(self)

        payload = self.import_ok()

        self.assertEqual(payload["data"]["status"], "awaiting_next_sprint")
        self.assertFalse(
            self.draft_path(SUCCESSOR, DEVELOPER).exists()
        )
        record = self.record()
        self.assertEqual(record["imports"][-1]["status"], "deferred")
        self.assertEqual(record["imports"][-1]["reason"], "awaiting_next_sprint")

    def test_import_is_idempotent_and_the_overview_has_one_row(self):
        _opened(self)
        self.import_ok("--successor", SUCCESSOR)
        payload = self.import_ok("--successor", SUCCESSOR)

        self.assertEqual(payload["data"]["status"], "nothing_to_import")
        self.assertEqual(payload["data"]["skipped"][0]["reason"], "already_imported")
        metadata, _task = self.successor_task()
        self.assertEqual(len(metadata["tasks"]), 1)
        rows = [
            line
            for line in self.overview().splitlines()
            if line.startswith("|") and "PROJ-101" in line
        ]
        self.assertEqual(len(rows), 1, self.overview())

    def test_capacity_recomputes_without_touching_an_open_batch(self):
        existing = ready_task(DEVELOPER, hours=5, number=9)
        existing["state"] = "written"
        existing["jira"]["key"] = "PROJ-900"
        existing["jira"]["write_status"] = "written"
        metadata = self.seed(DEVELOPER, [existing], sprint=SUCCESSOR)
        metadata["review"] = {
            "round": 1,
            "refinement_rounds": 0,
            "plan_version": "sha256:keep-me",
            "open_batch": [],
            "last_decision": None,
            "last_reviewed_by": None,
            "last_reviewed_at": None,
            "escalated": False,
            "escalation_reason": None,
            "late_consent": False,
        }
        metadata["capacity_basis"] = {
            "workdays": 10,
            "ceremony_days": 1,
            "hours_per_day": 9,
            "declared_off_hours": 0,
            "holiday_hours": 0,
            "formula": "hours_per_day * (workdays - ceremony_days)",
            "snapshot": {"hash": "sha256:snapshot-keep"},
        }
        self.write_draft(SUCCESSOR, DEVELOPER, metadata)
        _opened(self)
        self.collect_ok(DEVELOPER, "jane.doe-T1: remain 4 reduced", "--confirm")

        self.import_ok("--successor", SUCCESSOR)

        successor, _body = self.read_draft(SUCCESSOR, DEVELOPER)
        self.assertEqual(successor["review"]["plan_version"], "sha256:keep-me")
        self.assertEqual(successor["review"]["open_batch"], [])
        # The batch's own snapshot lives in manager-review.md; the Draft's
        # capacity is recomputed for the carried plan without touching consent.
        self.assertEqual(successor["review"]["plan_version"], "sha256:keep-me")
        untouched = next(task for task in successor["tasks"] if task["id"] == "jane.doe-T9")
        self.assertEqual(untouched["hours_needed"], 5)
        self.assertEqual(untouched["carry"]["from_sprint"], None)
        self.assertEqual(successor["planned_hours"], 11)
        self.assertEqual(successor["capacity_hours"], 72)
        self.assertEqual(successor["capacity_status"], "computed")
        self.assertEqual(successor["utilization_pct"], 15.3)

    def test_zero_capacity_with_a_carried_task_blocks_the_review(self):
        self.write_registry(self.registry_with_successor())
        self.write_yaml(
            f"01_Sprints/{SUCCESSOR}/planning/calendar.yaml",
            {"schema_version": 1, "workdays": ["thu"]},
        )
        _opened(self)

        self.import_ok("--successor", SUCCESSOR)

        payload = self.payload(
            self.vault_cli(
                "draft",
                "show",
                "--sprint",
                SUCCESSOR,
                "--actor",
                DEVELOPER,
                env=self.env(),
            ),
            0,
        )
        self.assertEqual(payload["data"]["capacity"]["capacity_hours"], 0)
        self.assertIs(payload["data"]["plan"]["gate"]["open"], False)
        self.assertIn(
            "zero_capacity_with_tasks", payload["data"]["plan"]["gate"]["reasons"]
        )

    def test_late_decision_updates_the_successor_issue_and_is_flagged(self):
        _opened(self)
        self.collect_ok(DEVELOPER, "jane.doe-T1: remain 3 reduced", "--confirm")
        self.import_ok("--successor", SUCCESSOR, now="2026-12-03T00:08:00+03:30")
        _metadata, task = self.successor_task()
        self.assertEqual(task["hours_needed"], 6)

        decided = self.decide_ok(
            "approve", now="2026-12-03T10:00:00+03:30"
        )
        self.assertTrue(decided["data"]["late_carry_edit"])
        self.assertTrue(self.proposal()["late"])

        payload = self.apply_ok(now="2026-12-03T10:05:00+03:30")

        self.assertTrue(payload["data"]["late"])
        self.assertTrue(payload["data"]["applied"][0]["late"]["late_carry_edit"])
        successor, task = self.successor_task()
        self.assertEqual(task["hours_needed"], 3)
        self.assertTrue(successor["review"]["late_consent"])
        self.assertEqual(
            successor["review"]["sprint_started_at"], f"{SUCCESSOR_START}T00:00:00"
        )
        self.assertTrue(
            any(entry["action"] == "carry.late_edit" for entry in successor["audit"])
        )
        self.assertEqual(self.calls("jira_update_issue")[0]["args"]["issue_key"], "PROJ-101")

        # A second import must not carry the task again or duplicate the row.
        again = self.import_ok("--successor", SUCCESSOR, now="2026-12-03T10:10:00+03:30")
        self.assertEqual(again["data"]["skipped"][0]["reason"], "already_imported")
        _metadata, tasks = self.successor_task()
        self.assertEqual(len(_metadata["tasks"]), 1)
        rows = [
            line
            for line in self.overview().splitlines()
            if line.startswith("|") and "PROJ-101" in line
        ]
        self.assertEqual(len(rows), 1)

    def test_missed_grace_records_and_makes_no_estimate_change(self):
        _opened(self)
        self.collect_ok(DEVELOPER, "jane.doe-T1: remain 3 reduced", "--confirm")
        self.import_ok("--successor", SUCCESSOR, now="2026-12-03T00:08:00+03:30")

        payload = self.apply_ok(now="2026-12-08T10:00:00+03:30")

        self.assertIn(f"{DEVELOPER}-T1", payload["data"]["missed"])
        record = self.record()
        self.assertIsNotNone(record["review_missed_at"])
        self.assertTrue(
            any(
                entry["action"] == "carry.review_missed"
                for entry in record["audit"]
            )
        )
        self.assertEqual(self.proposal()["decision"], "not_approved")
        _metadata, task = self.successor_task()
        self.assertEqual(task["hours_needed"], 6)
        closing, _body = self.read_draft(SPRINT, DEVELOPER)
        self.assertEqual(closing["tasks"][0]["hours_needed"], 6)

        self.decide_fail("CARRY_CLOSED", "approve", now="2026-12-08T11:00:00+03:30")

    def test_dry_run_import_writes_and_calls_nothing(self):
        _opened(self)

        payload = self.payload(self.import_carry("--successor", SUCCESSOR, "--dry-run"), 0)

        self.assertEqual(payload["code"], "DRY_RUN")
        self.assertFalse(self.draft_path(SUCCESSOR, DEVELOPER).exists())
        self.assertFalse((self.sprint_root / SUCCESSOR / "00_Sprint_Overview.md").exists())
        self.assertEqual(self.record()["imports"], [])
