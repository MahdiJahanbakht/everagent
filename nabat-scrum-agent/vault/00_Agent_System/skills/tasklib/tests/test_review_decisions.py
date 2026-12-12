"""Manager decisions through the public CLI: edit, send-back, cancel, expiry.

The suite extends the review harness (temp vault, fake Mattermost transport) and
asserts the JSON envelope, the Draft, and ``manager-review.md`` on disk.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

from .support import ready_task
from .test_review import ADMIN, DEVELOPER, FALLBACK, SPRINT, ReviewHarness

SKILLS_DIR = Path(__file__).resolve().parents[2]
if str(SKILLS_DIR) not in sys.path:
    sys.path.insert(0, str(SKILLS_DIR))

from tasklib import plan as plan_engine  # noqa: E402


class DecisionHarness(ReviewHarness):
    def edit(self, task_id, field, value, *extra, env=None):
        return self.vault_cli(
            "review",
            "edit",
            "--sprint",
            SPRINT,
            "--admin",
            ADMIN,
            "--task-id",
            task_id,
            "--field",
            field,
            "--value",
            value,
            *extra,
            env=env or self.env(),
        )

    def edit_ok(self, task_id, field, value, *extra):
        payload = self.payload(self.edit(task_id, field, value, *extra), 0)
        self.assertIs(payload["ok"], True, payload)
        return payload

    def send_back(self, developer=DEVELOPER, note="Please split the task.", *extra, env=None):
        return self.vault_cli(
            "review",
            "send-back",
            "--sprint",
            SPRINT,
            "--admin",
            ADMIN,
            "--developer",
            developer,
            "--note",
            note,
            *extra,
            env=env or self.env(),
        )

    def send_back_ok(self, developer=DEVELOPER, note="Please split the task.", *extra):
        payload = self.payload(self.send_back(developer, note, *extra), 0)
        self.assertIs(payload["ok"], True, payload)
        return payload

    def cancel_task(self, task_id, reason="No longer needed.", *extra, env=None):
        return self.vault_cli(
            "review",
            "cancel-task",
            "--sprint",
            SPRINT,
            "--admin",
            ADMIN,
            "--task-id",
            task_id,
            "--reason",
            reason,
            *extra,
            env=env or self.env(),
        )

    def cancel_task_ok(self, task_id, reason="No longer needed.", *extra):
        payload = self.payload(self.cancel_task(task_id, reason, *extra), 0)
        self.assertIs(payload["ok"], True, payload)
        return payload

    def expire(self, *extra, env=None):
        return self.vault_cli(
            "review", "expire", "--sprint", SPRINT, *extra, env=env or self.env()
        )


class SelfConsentTest(DecisionHarness):
    """D2: an admin consents to their own work, explicitly and marked."""

    def as_admin(self, admin, *args, env=None):
        return self.vault_cli(*args, "--admin", admin, env=env or self.env())

    def accept_as(self, admin, developer, *extra, env=None):
        return self.as_admin(
            admin,
            "review",
            "accept",
            "--sprint",
            SPRINT,
            "--developer",
            developer,
            *extra,
            env=env,
        )

    def test_the_developing_admin_consents_to_their_own_batch_and_the_consent_is_marked(self):
        self.seed(ADMIN, [self.task(ADMIN)])
        self.open_ok()

        payload = self.payload(
            self.accept_as(ADMIN, ADMIN, env=self.env(MM_ADMIN_USERS=f"{ADMIN},{DEVELOPER}")),
            0,
        )
        self.assertIs(payload["ok"], True, payload)
        self.assertIs(payload["data"]["self_consented"], True)
        self.assertEqual(payload["data"]["self_consent_roles"], ["developer", "assignee"])

        metadata, _body = self.read_draft(SPRINT, ADMIN)
        task = metadata["tasks"][0]
        self.assertEqual(task["state"], "approved")
        self.assertEqual(task["manager_consent_by"], ADMIN)
        self.assertIs(task["self_consented"], True)
        self.assertEqual(task["consent_source"], "self_consent")
        self.assertEqual(task["consent_hash"], plan_engine.task_hash(task))

        actions = [entry["action"] for entry in metadata["audit"]]
        self.assertIn("review.self_consented", actions)
        batch = self.batch(ADMIN)
        self.assertIs(batch["self_consented"], True)
        self.assertEqual(batch["self_consent_roles"], ["developer", "assignee"])

    def test_a_single_admin_consents_instead_of_deadlocking(self):
        self.seed(ADMIN, [self.task(ADMIN)])
        self.open_ok()

        payload = self.payload(
            self.accept_as(ADMIN, ADMIN, env=self.env(MM_ADMIN_USERS=ADMIN)),
            0,
        )
        self.assertIs(payload["ok"], True, payload)
        metadata, _body = self.read_draft(SPRINT, ADMIN)
        self.assertEqual(metadata["tasks"][0]["state"], "approved")
        self.assertIs(metadata["tasks"][0]["self_consented"], True)

    def test_an_admin_who_created_a_task_for_someone_else_approves_it_unmarked(self):
        task = self.task(DEVELOPER, creator=ADMIN, assignee=DEVELOPER)
        self.seed(DEVELOPER, [task])
        self.open_ok()

        payload = self.payload(
            self.accept_as(ADMIN, DEVELOPER, env=self.env(MM_ADMIN_USERS=f"{ADMIN},{DEVELOPER}")),
            0,
        )
        self.assertIs(payload["ok"], True, payload)
        self.assertIs(payload["data"]["self_consented"], False)
        metadata, _body = self.read_draft(SPRINT, DEVELOPER)
        self.assertEqual(metadata["tasks"][0]["state"], "approved")
        self.assertEqual(metadata["tasks"][0]["consent_source"], "review")
        self.assertIs(metadata["tasks"][0]["self_consented"], False)

    def test_edit_and_send_back_on_the_admins_own_batch_are_allowed(self):
        self.seed(ADMIN, [self.task(ADMIN)])
        self.open_ok()
        env = self.env(MM_ADMIN_USERS=f"{ADMIN},{DEVELOPER}")

        edited = self.payload(
            self.as_admin(
                ADMIN,
                "review",
                "edit",
                "--sprint",
                SPRINT,
                "--task-id",
                f"{ADMIN}-T1",
                "--field",
                "title",
                "--value",
                "My own sharper title",
                env=env,
            ),
            0,
        )
        self.assertIs(edited["ok"], True, edited)
        sent_back = self.payload(
            self.as_admin(
                ADMIN,
                "review",
                "send-back",
                "--sprint",
                SPRINT,
                "--developer",
                ADMIN,
                "--note",
                "split it",
                env=env,
            ),
            0,
        )
        self.assertIs(sent_back["ok"], True, sent_back)
        metadata, _body = self.read_draft(SPRINT, ADMIN)
        self.assertEqual(metadata["tasks"][0]["state"], "needs_refinement")

    def test_cancel_task_on_the_admins_own_batch_is_allowed(self):
        self.seed(ADMIN, [self.task(ADMIN)])
        self.open_ok()

        payload = self.payload(
            self.as_admin(
                ADMIN,
                "review",
                "cancel-task",
                "--sprint",
                SPRINT,
                "--task-id",
                f"{ADMIN}-T1",
                "--reason",
                "withdrawn",
                env=self.env(MM_ADMIN_USERS=f"{ADMIN},{DEVELOPER}"),
            ),
            0,
        )
        self.assertIs(payload["ok"], True, payload)
        metadata, _body = self.read_draft(SPRINT, ADMIN)
        self.assertEqual(metadata["tasks"][0]["state"], "cancelled")

    def test_accept_all_includes_the_admins_own_batch(self):
        self.seed(ADMIN, [self.task(ADMIN)])
        self.seed(DEVELOPER, [self.task(DEVELOPER)])
        self.open_ok()

        payload = self.payload(
            self.as_admin(
                ADMIN,
                "review",
                "accept-all",
                "--sprint",
                SPRINT,
                env=self.env(MM_ADMIN_USERS=f"{ADMIN},{DEVELOPER}"),
            ),
            0,
        )
        self.assertIs(payload["ok"], True, payload)
        results = {item["developer"]: item for item in payload["data"]["results"]}
        self.assertEqual(sorted(results), [ADMIN, DEVELOPER])
        self.assertIs(results[ADMIN]["self_consented"], True)
        self.assertIs(results[DEVELOPER]["self_consented"], False)
        for developer in (ADMIN, DEVELOPER):
            metadata, _body = self.read_draft(SPRINT, developer)
            self.assertEqual(metadata["tasks"][0]["state"], "approved")

    def test_the_daily_digest_carries_exactly_one_line_per_self_consent(self):
        self.seed(ADMIN, [self.task(ADMIN)])
        self.open_ok()
        self.payload(
            self.accept_as(ADMIN, ADMIN, env=self.env(MM_ADMIN_USERS=ADMIN)),
            0,
        )
        metadata, _body = self.read_draft(SPRINT, ADMIN)
        entry = next(
            item for item in metadata["audit"] if item["action"] == "review.self_consented"
        )

        payload = self.ok(
            "metrics",
            "daily",
            "--sprint",
            SPRINT,
            "--actor",
            ADMIN,
            "--now",
            entry["at"],
            env=self.env(MM_ADMIN_USERS=ADMIN),
        )
        rows = payload["data"]["self_decisions"]
        self.assertEqual(len(rows), 1, rows)
        self.assertEqual(rows[0]["kind"], "review")
        self.assertEqual(rows[0]["admin"], ADMIN)
        self.assertIn("تأیید شخصی", rows[0]["line"])
        self.assertIn(f"دسته {SPRINT}:{ADMIN}:R1", rows[0]["line"])
        self.assertEqual(payload["data"]["section"].count("تأیید شخصی"), 1)


class EditTest(DecisionHarness):
    def test_edit_rehashes_the_plan_records_the_diff_and_audits(self):
        self.seed(DEVELOPER, [self.task(DEVELOPER, hours=6)])
        self.open_ok()
        before = self.batch(DEVELOPER)
        old_title = ready_task(DEVELOPER)["title"]
        revision_before = self.read_draft(SPRINT, DEVELOPER)[0]["revision"]

        payload = self.edit_ok(f"{DEVELOPER}-T1", "title", "A sharper title")

        diff = payload["data"]["diff"]
        self.assertEqual(diff["field"], "title")
        self.assertEqual(diff["from"], old_title)
        self.assertEqual(diff["to"], "A sharper title")
        self.assertEqual(diff["plan_version_before"], before["plan_version"])
        self.assertNotEqual(diff["plan_version_after"], before["plan_version"])
        self.assertIn(old_title, payload["data"]["developer_message"])
        self.assertIn("A sharper title", payload["data"]["developer_message"])
        self.assertIn("A sharper title", payload["data"]["amendment"])

        after = self.batch(DEVELOPER)
        self.assertEqual(after["plan_version"], diff["plan_version_after"])
        self.assertNotEqual(after["tasks"][0]["task_hash"], before["tasks"][0]["task_hash"])
        self.assertEqual(after["edits"][-1]["by"], ADMIN)
        self.assertEqual(after["edits"][-1]["plan_version_after"], after["plan_version"])
        self.assertEqual(
            [
                entry
                for entry in self.review_record()["report_log"]
                if entry["kind"] == "amendment"
            ][-1]["text"],
            payload["data"]["amendment"],
        )

        metadata, _body = self.read_draft(SPRINT, DEVELOPER)
        self.assertEqual(metadata["tasks"][0]["title"], "A sharper title")
        self.assertEqual(metadata["revision"], revision_before + 1)
        self.assertEqual(metadata["review"]["plan_version"], after["plan_version"])
        last = metadata["audit"][-1]
        self.assertEqual(last["role"], "manager")
        self.assertEqual(last["by"], ADMIN)
        self.assertEqual(last["action"], "review.edited")

        # The developer does not re-approve: the edited plan can be accepted.
        accepted = self.payload(self.accept(), 0)
        self.assertIs(accepted["ok"], True, accepted)
        metadata, _body = self.read_draft(SPRINT, DEVELOPER)
        self.assertEqual(metadata["tasks"][0]["state"], "approved")

    def test_non_content_fields_are_not_editable(self):
        self.seed(DEVELOPER, [self.task(DEVELOPER)])
        self.open_ok()

        for field, value in (
            ("id", f"{DEVELOPER}-T9"),
            ("assignee", "john.smith"),
            ("creator", "john.smith"),
            ("origin", "ad-hoc"),
            ("phase", "mid-sprint"),
            ("peer_request_id", "john.smith-R1"),
            ("jira", "PROJ-1"),
        ):
            payload = self.payload(
                self.edit(f"{DEVELOPER}-T1", field, value), 2
            )
            self.assertEqual(payload["code"], "FIELD_NOT_EDITABLE", field)

    def test_hours_edit_recomputes_planned_capacity_and_plan_version(self):
        self.seed(DEVELOPER, [self.task(DEVELOPER, hours=6)])
        self.open_ok()
        before = self.batch(DEVELOPER)

        payload = self.edit_ok(f"{DEVELOPER}-T1", "hours_needed", "4.5")

        metadata, _body = self.read_draft(SPRINT, DEVELOPER)
        self.assertEqual(metadata["tasks"][0]["hours_needed"], 4.5)
        self.assertEqual(metadata["planned_hours"], 4.5)
        self.assertEqual(metadata["capacity_status"], "computed")
        self.assertEqual(metadata["capacity_basis"]["snapshot"]["planned"]["hours"], 4.5)
        self.assertEqual(
            metadata["capacity_basis"]["snapshot"]["planned"]["utilization_pct"], 6.2
        )
        self.assertNotEqual(payload["data"]["diff"]["plan_version_after"], before["plan_version"])
        self.assertEqual(self.batch(DEVELOPER)["tasks"][0]["hours"], 4.5)

    def test_overload_edit_pauses_and_consent_resumes(self):
        self.seed(DEVELOPER, [self.task(DEVELOPER, hours=6)])
        self.open_ok()

        payload = self.edit_ok(f"{DEVELOPER}-T1", "hours_needed", "200")
        self.assertTrue(payload["data"]["paused"])
        self.assertEqual(self.batch(DEVELOPER)["state"], "overload_consent_required")

        blocked = self.payload(self.accept(), 2)
        self.assertEqual(blocked["code"], "OVERLOAD_CONSENT_REQUIRED")

        self.ok(
            "consent",
            "overload",
            "--sprint",
            SPRINT,
            "--developer",
            DEVELOPER,
            "--actor",
            DEVELOPER,
            env=self.env(),
        )

        accepted = self.payload(self.accept(), 0)
        self.assertIs(accepted["ok"], True, accepted)
        self.assertEqual(self.batch(DEVELOPER)["decision"], "accepted")
        metadata, _body = self.read_draft(SPRINT, DEVELOPER)
        self.assertEqual(metadata["tasks"][0]["state"], "approved")

    def test_hours_reduction_lifts_a_pause(self):
        self.seed(DEVELOPER, [self.task(DEVELOPER, hours=6)])
        self.open_ok()
        self.edit_ok(f"{DEVELOPER}-T1", "hours_needed", "200")
        self.assertEqual(self.batch(DEVELOPER)["state"], "overload_consent_required")

        self.edit_ok(f"{DEVELOPER}-T1", "hours_needed", "6")

        self.assertEqual(self.batch(DEVELOPER)["state"], "open")
        accepted = self.payload(self.accept(), 0)
        self.assertIs(accepted["ok"], True, accepted)


class SendBackTest(DecisionHarness):
    def test_send_back_moves_the_whole_batch_and_records_the_round(self):
        self.seed(DEVELOPER, [self.task(DEVELOPER, 1), self.task(DEVELOPER, 2)])
        self.open_ok()

        payload = self.send_back_ok(DEVELOPER, "Split both tasks.")

        self.assertEqual(payload["data"]["round"], 1)
        self.assertEqual(payload["data"]["note"], "Split both tasks.")
        self.assertFalse(payload["data"]["escalated"])
        self.assertIn("Split both tasks.", payload["data"]["developer_message"])
        self.assertEqual(payload["data"]["notification"]["recipient"], DEVELOPER)

        batch = self.batch(DEVELOPER)
        self.assertEqual(batch["decision"], "sent_back")
        self.assertEqual(batch["notes"], "Split both tasks.")
        self.assertEqual(batch["round"], 1)
        self.assertEqual(
            sorted(item["decision"] for item in batch["tasks"]),
            ["sent_back", "sent_back"],
        )

        metadata, _body = self.read_draft(SPRINT, DEVELOPER)
        self.assertEqual(metadata["review"]["open_batch"], [])
        self.assertEqual(metadata["review"]["last_decision"], "sent_back")
        for task in metadata["tasks"]:
            self.assertEqual(task["state"], "needs_refinement")
            self.assertEqual(task["manager_consent"], "sent_back")
            self.assertEqual(task["manager_consent_round"], 1)
        self.assertEqual(metadata["audit"][-1]["action"], "review.sent_back")
        self.assertEqual(metadata["audit"][-1]["role"], "manager")

    def test_the_third_send_back_escalates_and_a_fourth_open_is_rejected(self):
        self.seed(DEVELOPER, [self.task(DEVELOPER)])
        for refinement in (1, 2):
            self.open_ok(now="2026-12-03T10:00:00+03:30")
            payload = self.send_back_ok(DEVELOPER, f"Refinement {refinement} notes")
            self.assertEqual(payload["data"]["refinement_rounds"], refinement)
            metadata, _body = self.read_draft(SPRINT, DEVELOPER)
            self.assertEqual(metadata["tasks"][0]["state"], "needs_refinement")
            self.assertFalse(metadata["review"]["escalated"])
            # Refine and resubmit: one title edit moves the task to ready.
            self.ok(
                "task",
                "edit",
                "--sprint",
                SPRINT,
                "--developer",
                DEVELOPER,
                "--actor",
                DEVELOPER,
                "--task-id",
                f"{DEVELOPER}-T1",
                "--field",
                "title",
                "--value",
                f"Refined title {refinement}",
                env=self.env(),
            )
            self.ok(
                "capacity",
                "compute",
                "--sprint",
                SPRINT,
                "--developer",
                DEVELOPER,
                "--actor",
                DEVELOPER,
                env=self.env(),
            )

        # Round 3 opens, then its send-back is the last one: it escalates
        # immediately and no fourth round may open.
        self.open_ok(now="2026-12-03T10:00:00+03:30")
        payload = self.payload(self.send_back(DEVELOPER, "Refinement 3 notes"), 2)

        self.assertEqual(payload["code"], "REFINEMENT_CAP_REACHED")
        self.assertTrue(payload["data"]["escalated"])
        self.assertEqual(payload["data"]["refinement_rounds"], 3)
        metadata, _body = self.read_draft(SPRINT, DEVELOPER)
        self.assertTrue(metadata["review"]["escalated"])
        self.assertEqual(metadata["review"]["escalation_reason"], "round_cap")
        self.assertEqual(metadata["review"]["refinement_rounds"], 3)
        batch = self.review_record()["batches"][-1]
        self.assertEqual(batch["round"], 3)
        self.assertEqual(batch["escalation"]["reason"], "round_cap")
        self.assertIsNone(batch["decision"])
        self.assertEqual(
            [item["kind"] for item in self.review_record()["primary_report"]["exceptions"]],
            ["round_cap"],
        )

        reopened = self.payload(
            self.review_open("--developer", DEVELOPER, "--now", "2026-12-03T11:00:00+03:30"),
            2,
        )
        self.assertEqual(reopened["code"], "ROUND_CAP_REACHED")

        # The escalated batch still allows the admin's final accept.
        accepted = self.payload(self.accept(), 0)
        self.assertIs(accepted["ok"], True, accepted)
        metadata, _body = self.read_draft(SPRINT, DEVELOPER)
        self.assertFalse(metadata["review"]["escalated"])
        self.assertEqual(metadata["tasks"][0]["state"], "approved")


class CancelTaskTest(DecisionHarness):
    def test_cancel_task_recomputes_the_batch_and_closes_when_empty(self):
        self.seed(DEVELOPER, [self.task(DEVELOPER, 1), self.task(DEVELOPER, 2)])
        self.open_ok()
        before = self.batch(DEVELOPER)

        payload = self.cancel_task_ok(f"{DEVELOPER}-T1", "Withdrawn by the manager.")
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["data"]["remaining"], [f"{DEVELOPER}-T2"])
        self.assertNotEqual(payload["data"]["plan_version"], before["plan_version"])

        batch = self.batch(DEVELOPER)
        self.assertEqual(
            sorted(
                (item["id"], item["decision"]) for item in batch["tasks"]
            ),
            [(f"{DEVELOPER}-T1", "cancelled"), (f"{DEVELOPER}-T2", "pending")],
        )
        metadata, _body = self.read_draft(SPRINT, DEVELOPER)
        self.assertEqual(metadata["review"]["open_batch"], [f"{DEVELOPER}-T2"])
        self.assertEqual(metadata["planned_hours"], 6)
        self.assertEqual(metadata["tasks"][0]["state"], "cancelled")
        self.assertEqual(
            [entry for entry in metadata["audit"] if entry["task_id"] == f"{DEVELOPER}-T1"][-1][
                "role"
            ],
            "manager",
        )

        self.cancel_task_ok(f"{DEVELOPER}-T2", "Whole batch withdrawn.")

        batch = self.batch(DEVELOPER)
        self.assertEqual(batch["decision"], "cancelled")
        metadata, _body = self.read_draft(SPRINT, DEVELOPER)
        self.assertEqual(metadata["review"]["open_batch"], [])
        self.assertEqual(metadata["review"]["last_decision"], "cancelled")
        self.assertEqual(metadata["state"], "cancelled")


class LateConsentTest(DecisionHarness):
    def test_accept_after_the_start_records_a_late_consent(self):
        self.seed(DEVELOPER, [self.task(DEVELOPER)])
        self.open_ok()

        payload = self.payload(
            self.accept(DEVELOPER, "--now", "2026-12-05T10:00:00+03:30"), 0
        )
        self.assertIs(payload["ok"], True, payload)
        self.assertTrue(payload["data"]["late"])
        self.assertEqual(payload["data"]["sprint_started_at"], "2026-12-05T00:05:00+03:30")

        batch = self.batch(DEVELOPER)
        self.assertTrue(batch["late"])
        self.assertEqual(batch["consent_at"], batch["decided_at"])
        self.assertEqual(batch["sprint_started_at"], "2026-12-05T00:05:00+03:30")

        metadata, _body = self.read_draft(SPRINT, DEVELOPER)
        self.assertTrue(metadata["review"]["late_consent"])
        self.assertEqual(
            metadata["review"]["sprint_started_at"], "2026-12-05T00:05:00+03:30"
        )
        self.assertIsNotNone(metadata["review"]["consent_at"])

    def test_accept_before_the_start_is_not_late(self):
        self.seed(DEVELOPER, [self.task(DEVELOPER)])
        self.open_ok()

        payload = self.payload(
            self.accept(DEVELOPER, "--now", "2026-12-04T23:00:00+03:30"), 0
        )
        self.assertFalse(payload["data"]["late"])
        metadata, _body = self.read_draft(SPRINT, DEVELOPER)
        self.assertFalse(metadata["review"]["late_consent"])


class ExpireTest(DecisionHarness):
    def test_close_expiry_cancels_undecided_batches_and_is_idempotent(self):
        self.seed(DEVELOPER, [self.task(DEVELOPER)])
        self.open_ok()

        payload = self.payload(
            self.expire("--now", "2026-12-16T09:00:00+03:30"), 0
        )
        self.assertIs(payload["ok"], True, payload)
        self.assertEqual(payload["data"]["expired"], [f"{SPRINT}:{DEVELOPER}:R1"])

        batch = self.batch(DEVELOPER)
        self.assertEqual(batch["decision"], "expired")
        metadata, _body = self.read_draft(SPRINT, DEVELOPER)
        self.assertEqual(metadata["tasks"][0]["state"], "cancelled")
        self.assertEqual(metadata["review"]["open_batch"], [])
        self.assertEqual(metadata["review"]["last_decision"], "expired")
        self.assertEqual(metadata["tasks"][0]["jira"]["pending_action"], None)
        self.assertEqual(metadata["tasks"][0]["carry"]["apply_status"], "none")
        self.assertEqual(
            [entry for entry in metadata["audit"] if entry["task_id"] == f"{DEVELOPER}-T1"][-1][
                "action"
            ],
            "review.expired",
        )

        draft_before = self.read_draft(SPRINT, DEVELOPER)[0]
        record_before = self.review_path().read_text(encoding="utf-8")
        again = self.payload(self.expire("--now", "2026-12-16T10:00:00+03:30"), 0)
        self.assertEqual(again["data"]["expired"], [])
        self.assertEqual(self.read_draft(SPRINT, DEVELOPER)[0]["revision"], draft_before["revision"])
        self.assertEqual(self.review_path().read_text(encoding="utf-8"), record_before)

    def test_expire_dry_run_writes_nothing(self):
        self.seed(DEVELOPER, [self.task(DEVELOPER)])
        self.open_ok()
        draft_before = self.draft_path(SPRINT, DEVELOPER).read_text(encoding="utf-8")
        record_before = self.review_path().read_text(encoding="utf-8")

        payload = self.payload(
            self.expire("--now", "2026-12-16T09:00:00+03:30", "--dry-run"), 0
        )
        self.assertEqual(payload["code"], "DRY_RUN")
        self.assertEqual(
            payload["details"]["planned"][0]["review_id"], f"{SPRINT}:{DEVELOPER}:R1"
        )
        self.assertEqual(
            self.draft_path(SPRINT, DEVELOPER).read_text(encoding="utf-8"), draft_before
        )
        self.assertEqual(self.review_path().read_text(encoding="utf-8"), record_before)


class StaleAndDecidedTest(DecisionHarness):
    PERSIAN = re.compile(r"[\u0600-\u06FF]")

    def make_stale(self):
        metadata, body = self.read_draft(SPRINT, DEVELOPER)
        metadata["tasks"][0]["title"] = "A different plan"
        metadata["revision"] = int(metadata["revision"]) + 1
        self.write_draft(SPRINT, DEVELOPER, metadata, body=body)

    def test_stale_plan_blocks_every_decision(self):
        self.seed(DEVELOPER, [self.task(DEVELOPER)])
        self.open_ok()
        self.make_stale()

        for result in (
            self.edit(f"{DEVELOPER}-T1", "title", "Another title"),
            self.send_back(),
            self.cancel_task(f"{DEVELOPER}-T1"),
        ):
            payload = self.payload(result, 2)
            self.assertEqual(payload["code"], "STALE_PLAN")

    def test_second_decision_returns_already_decided(self):
        self.seed(DEVELOPER, [self.task(DEVELOPER)])
        self.open_ok()
        self.payload(self.accept(), 0)

        for result in (
            self.send_back(),
            self.edit(f"{DEVELOPER}-T1", "title", "Too late"),
            self.cancel_task(f"{DEVELOPER}-T1"),
        ):
            payload = self.payload(result, 2)
            self.assertEqual(payload["code"], "ALREADY_DECIDED")
            self.assertEqual(payload["details"]["winner"], "accepted")
            self.assertEqual(payload["reader"], "person")
            self.assertTrue(self.PERSIAN.search(payload["message"]), payload["message"])
            self.assertNotIn("first valid decision wins", payload["message"])


class DryRunTest(DecisionHarness):
    def test_decisions_dry_run_writes_nothing(self):
        self.seed(DEVELOPER, [self.task(DEVELOPER)])
        self.open_ok()
        draft_before = self.draft_path(SPRINT, DEVELOPER).read_text(encoding="utf-8")
        record_before = self.review_path().read_text(encoding="utf-8")

        for result in (
            self.edit(f"{DEVELOPER}-T1", "title", "Dry title", "--dry-run"),
            self.send_back(DEVELOPER, "Dry note", "--dry-run"),
            self.cancel_task(f"{DEVELOPER}-T1", "Dry reason", "--dry-run"),
        ):
            payload = self.payload(result, 0)
            self.assertEqual(payload["code"], "DRY_RUN")

        self.assertEqual(
            self.draft_path(SPRINT, DEVELOPER).read_text(encoding="utf-8"), draft_before
        )
        self.assertEqual(self.review_path().read_text(encoding="utf-8"), record_before)
