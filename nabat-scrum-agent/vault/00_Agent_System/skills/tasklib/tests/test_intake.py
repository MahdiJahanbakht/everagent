"""Task capture, validation, resume, and submit, observed through the CLI.

Every assertion is about the JSON envelope, the exit code, or the files in the
temp vault. The intake state machine, the question order, parking, expiry, and
checkpoint commits are all exercised as a skill would drive them: one helper
command per turn.
"""

from __future__ import annotations

import re
import subprocess

import yaml

from .support import CliTestCase

DEVELOPER = "jane.doe"
SPRINT = "Sprint-12"
PERSIAN = re.compile(r"[\u0600-\u06FF]")


def assert_intake_commit(case: CliTestCase, message: str, *details: str) -> None:
    """An intake checkpoint: the fixed Persian subject, Latin ids after it."""
    subject, separator, rest = message.partition(": ")
    case.assertEqual(separator, ": ", message)
    case.assertEqual(subject, "دریافت برنامه", message)
    case.assertTrue(PERSIAN.search(rest), message)
    for detail in details:
        case.assertIn(detail, rest, message)
GOOD = {
    "title": "Add SSO callback validation",
    "cause": "The SSO callback accepts unsigned state and can be replayed.",
    "solution": "Validate state and nonce, reject replays, and add tests.",
    "criterion": "State and nonce are validated on every callback.",
    "hours": "6",
}


class IntakeTestCase(CliTestCase):
    """A temp vault with a registry, a team mapping, and a live switch."""

    DEVELOPER = DEVELOPER
    SPRINT = SPRINT

    def setUp(self):
        super().setUp()
        self.write_team_mapping()
        self.write_registry()
        self.make_live()

    # ── CLI turn helpers ────────────────────────────────────────────────────

    def add(self, *extra, actor=None, sprint=None, developer=None):
        return self.vault_cli(
            "task",
            "add",
            "--sprint",
            sprint or self.SPRINT,
            "--developer",
            developer or self.DEVELOPER,
            "--actor",
            actor or self.DEVELOPER,
            *extra,
        )

    def add_ok(self, *extra, **kwargs) -> dict:
        payload = self.payload(self.add(*extra, **kwargs), 0)
        self.assertIs(payload["ok"], True, payload)
        return payload

    def add_fail(self, code, *extra, exit_code=2, **kwargs) -> dict:
        payload = self.payload(self.add(*extra, **kwargs), exit_code)
        self.assertIs(payload["ok"], False, payload)
        self.assertEqual(payload["code"], code, payload)
        return payload

    def answer(self, value=None, *extra, confirm=False, actor=None, sprint=None):
        args = [
            "pending",
            "answer",
            "--sprint",
            sprint or self.SPRINT,
            "--developer",
            self.DEVELOPER,
            "--actor",
            actor or self.DEVELOPER,
        ]
        if value is not None:
            args += ["--value", value]
        if confirm:
            args += ["--confirm"]
        args += list(extra)
        return self.vault_cli(*args)

    def answer_ok(self, value=None, *extra, confirm=False, **kwargs) -> dict:
        payload = self.payload(self.answer(value, *extra, confirm=confirm, **kwargs), 0)
        self.assertIs(payload["ok"], True, payload)
        return payload

    def answer_fail(self, code, value=None, *extra, exit_code=2, **kwargs) -> dict:
        payload = self.payload(self.answer(value, *extra, **kwargs), exit_code)
        self.assertIs(payload["ok"], False, payload)
        self.assertEqual(payload["code"], code, payload)
        return payload

    def show_pending(self) -> dict:
        payload = self.payload(
            self.vault_cli(
                "pending",
                "show",
                "--sprint",
                self.SPRINT,
                "--developer",
                self.DEVELOPER,
                "--actor",
                self.DEVELOPER,
            ),
            0,
        )
        self.assertIs(payload["ok"], True, payload)
        return payload

    def list_tasks(self) -> dict:
        payload = self.payload(
            self.vault_cli(
                "task",
                "list",
                "--sprint",
                self.SPRINT,
                "--developer",
                self.DEVELOPER,
                "--actor",
                self.DEVELOPER,
            ),
            0,
        )
        self.assertIs(payload["ok"], True, payload)
        return payload

    def submit(self, *extra):
        return self.vault_cli(
            "submit",
            "--sprint",
            self.SPRINT,
            "--developer",
            self.DEVELOPER,
            "--actor",
            self.DEVELOPER,
            *extra,
        )

    def submit_ok(self, *extra) -> dict:
        payload = self.payload(self.submit(*extra), 0)
        self.assertIs(payload["ok"], True, payload)
        return payload

    def submit_fail(self, code, *extra, exit_code=2) -> dict:
        payload = self.payload(self.submit(*extra), exit_code)
        self.assertIs(payload["ok"], False, payload)
        self.assertEqual(payload["code"], code, payload)
        return payload

    # ── Fixtures and inspection ─────────────────────────────────────────────

    def metadata(self) -> dict:
        return self.read_draft(self.SPRINT, self.DEVELOPER)[0]

    def task(self, task_id="jane.doe-T1") -> dict:
        for item in self.metadata()["tasks"]:
            if item["id"] == task_id:
                return item
        self.fail(f"task {task_id!r} not found")

    def answers(self) -> list[str]:
        """The remaining questions, answered in order, as the skill would."""
        values = {
            "title": GOOD["title"],
            "cause": GOOD["cause"],
            "proposed_solution": GOOD["solution"],
            "acceptance_criteria": GOOD["criterion"],
            "hours_needed": GOOD["hours"],
        }
        names = {
            "title": "title",
            "cause": "cause",
            "proposed_solution": "proposed_solution",
            "acceptance_criteria": "acceptance_criteria",
            "hours_needed": "hours_needed",
        }
        seen = []
        for field in names:
            payload = self.show_pending()["data"]
            if payload["pending"] is None:
                break
            current = payload["pending"]["field"]
            seen.append(current)
            self.answer_ok(values[current], confirm=True)
        return seen

    def draft_body(self) -> str:
        return self.read_draft(self.SPRINT, self.DEVELOPER)[1]


class TaskAddTest(IntakeTestCase):
    def test_add_creates_a_drafting_task_and_asks_for_the_title(self):
        payload = self.add_ok()

        data = payload["data"]
        self.assertEqual(data["task"]["id"], "jane.doe-T1")
        self.assertEqual(data["task"]["state"], "drafting")
        self.assertEqual(data["question"]["field"], "title")
        self.assertEqual(data["pending"]["action"], "intake_question")
        self.assertEqual(data["pending"]["task_id"], "jane.doe-T1")
        self.assertEqual(data["pending"]["attempts"], 0)
        self.assertTrue(data["pending"]["asked_at"])
        self.assertTrue(data["pending"]["expires_at"])
        self.assertEqual(data["revision"], 2)

        metadata = self.metadata()
        self.assertEqual(len(metadata["tasks"]), 1)
        self.assertEqual(metadata["state"], "drafting")
        self.assertEqual(metadata["revision"], 2)
        actions = [entry["action"] for entry in metadata["audit"]]
        self.assertEqual(actions, ["intake.started", "task.added"])
        self.assertEqual(metadata["audit"][-1]["task_id"], "jane.doe-T1")

    def test_self_intake_infers_the_assignee_and_never_asks_who_they_are(self):
        payload = self.add_ok("--title", GOOD["title"])

        self.assertEqual(payload["data"]["task"]["assignee"], self.DEVELOPER)
        self.assertEqual(payload["data"]["question"]["field"], "cause")
        seen = self.answers()
        self.assertEqual(
            seen, ["cause", "proposed_solution", "acceptance_criteria", "hours_needed"]
        )

    def test_all_supplied_fields_reach_ready_in_one_add(self):
        payload = self.add_ok(
            "--title",
            GOOD["title"],
            "--cause",
            GOOD["cause"],
            "--proposed-solution",
            GOOD["solution"],
            "--criterion",
            GOOD["criterion"],
            "--hours",
            GOOD["hours"],
        )

        data = payload["data"]
        self.assertEqual(data["task"]["state"], "ready")
        self.assertIsNone(data["question"])
        self.assertIsNone(data["pending"])
        self.assertEqual(data["derived_state"], "ready")
        self.assertEqual(data["planned_hours"], 6)

        metadata = self.metadata()
        task = metadata["tasks"][0]
        self.assertEqual(task["title"], GOOD["title"])
        self.assertEqual(task["cause"], GOOD["cause"])
        self.assertEqual(task["proposed_solution"], GOOD["solution"])
        self.assertEqual(task["acceptance_criteria"], [GOOD["criterion"]])
        self.assertEqual(task["hours_needed"], 6)
        self.assertEqual(task["state"], "ready")
        self.assertEqual(metadata["planned_hours"], 6)
        self.assertEqual(metadata["audit"][-1]["action"], "task.ready")

    def test_two_adds_allocate_sequential_ids_and_keep_one_question(self):
        self.add_ok("--title", GOOD["title"])
        payload = self.add_ok("--title", "A second task")

        self.assertEqual(payload["data"]["task"]["id"], "jane.doe-T2")
        self.assertEqual(payload["data"]["pending"]["task_id"], "jane.doe-T1")
        self.assertEqual(payload["data"]["pending"]["field"], "cause")
        self.assertEqual([task["id"] for task in self.metadata()["tasks"]], [
            "jane.doe-T1",
            "jane.doe-T2",
        ])

    def test_task_list_reports_states_and_missing_fields(self):
        self.add_ok("--title", GOOD["title"])
        payload = self.list_tasks()

        self.assertEqual(payload["data"]["derived_state"], "drafting")
        self.assertEqual(payload["data"]["tasks"][0]["id"], "jane.doe-T1")
        self.assertEqual(
            payload["data"]["tasks"][0]["missing_fields"],
            ["cause", "proposed_solution", "acceptance_criteria", "hours_needed"],
        )

    def test_pending_show_is_read_only(self):
        self.add_ok("--title", GOOD["title"])
        before = self.metadata()

        lock = self.draft_path(self.SPRINT, self.DEVELOPER).with_suffix(".md.lock")
        if lock.exists():
            lock.unlink()
        payload = self.show_pending()

        self.assertEqual(payload["data"]["pending"]["field"], "cause")
        self.assertIs(payload["data"]["pending"]["expired"], False)
        self.assertEqual(self.metadata()["revision"], before["revision"])
        self.assertFalse(lock.exists())

    def test_task_add_is_dry_runnable(self):
        payload = self.payload(
            self.add("--title", GOOD["title"], "--dry-run"), 0
        )
        self.assertEqual(payload["code"], "DRY_RUN")
        self.assertIs(payload["dry_run"], True)
        self.assertEqual(payload["details"]["planned"][0]["action"], "add_task")
        self.assertFalse(self.draft_path(self.SPRINT, self.DEVELOPER).exists())

    def test_pending_answer_is_dry_runnable(self):
        self.add_ok("--title", GOOD["title"])
        before = self.metadata()
        payload = self.payload(
            self.answer(GOOD["cause"], "--dry-run", confirm=True), 0
        )
        self.assertEqual(payload["code"], "DRY_RUN")
        self.assertEqual(self.metadata()["revision"], before["revision"])
        self.assertIsNone(self.task()["cause"])

    def test_draft_show_includes_tasks_missing_fields_and_pending(self):
        self.add_ok("--title", GOOD["title"])
        payload = self.payload(
            self.vault_cli(
                "draft", "show", "--sprint", self.SPRINT, "--actor", self.DEVELOPER
            ),
            0,
        )
        data = payload["data"]
        self.assertEqual(data["tasks"][0]["id"], "jane.doe-T1")
        self.assertIn("cause", data["tasks"][0]["missing_fields"])
        self.assertEqual(data["pending"]["field"], "cause")
        self.assertIn("capacity", data)
        self.assertIn("plan", data)


class PendingAnswerTest(IntakeTestCase):
    def expire(self, field=None):
        metadata, body = self.read_draft(self.SPRINT, self.DEVELOPER)
        if field is not None:
            self.assertEqual(metadata["pending"]["field"], field)
        metadata["pending"]["asked_at"] = "2020-01-01T00:00:00+00:00"
        metadata["pending"]["expires_at"] = "2020-01-01T00:00:00+00:00"
        self.write_draft(self.SPRINT, self.DEVELOPER, metadata, body)

    def make_ready(self, hours=GOOD["hours"]):
        self.add_ok("--title", GOOD["title"])
        for value in (GOOD["cause"], GOOD["solution"], GOOD["criterion"], hours):
            self.answer_ok(value, confirm=True)

    def test_answering_each_question_reaches_ready(self):
        self.add_ok("--title", GOOD["title"])
        for value in (GOOD["cause"], GOOD["solution"], GOOD["criterion"], GOOD["hours"]):
            payload = self.answer_ok(value, confirm=True)
        self.assertEqual(payload["data"]["task"]["state"], "ready")
        self.assertIsNone(payload["data"]["pending"]["action"] if payload["data"]["pending"] else None)
        self.assertEqual(payload["data"]["planned_hours"], 6)
        self.assertEqual(payload["data"]["derived_state"], "ready")

        task = self.task()
        self.assertEqual(task["cause"], GOOD["cause"])
        self.assertEqual(task["proposed_solution"], GOOD["solution"])
        self.assertEqual(task["acceptance_criteria"], [GOOD["criterion"]])
        self.assertEqual(task["hours_needed"], 6)
        self.assertEqual(task["title"], GOOD["title"])

        actions = [entry["action"] for entry in self.metadata()["audit"]]
        self.assertIn("intake.answered", actions)
        self.assertEqual(actions[-1], "task.ready")
        self.assertIn(GOOD["cause"], self.draft_body())

    def test_an_unconfirmed_value_waits_in_the_proposal(self):
        self.add_ok("--title", GOOD["title"])
        payload = self.answer_ok(GOOD["cause"])

        data = payload["data"]
        self.assertIn("cause", data["task"]["missing_fields"])
        self.assertEqual(data["pending"]["field"], "cause")
        self.assertEqual(data["pending"]["proposal"]["cause"], GOOD["cause"])
        self.assertEqual(data["pending"]["attempts"], 0)
        self.assertIsNone(self.task()["cause"])

    def test_confirming_the_stored_proposal_without_a_value(self):
        self.add_ok("--title", GOOD["title"])
        self.answer_ok(GOOD["cause"])
        payload = self.answer_ok(None, confirm=True)

        self.assertEqual(payload["data"]["pending"]["field"], "proposed_solution")
        self.assertEqual(self.task()["cause"], GOOD["cause"])
        self.assertIsNone(payload["data"]["pending"]["proposal"]["cause"])

    def test_invalid_hours_are_rejected_with_the_message_shape_and_no_data_loss(self):
        self.add_ok(
            "--title",
            GOOD["title"],
            "--cause",
            GOOD["cause"],
            "--proposed-solution",
            GOOD["solution"],
            "--criterion",
            GOOD["criterion"],
        )
        self.assertEqual(self.metadata()["pending"]["field"], "hours_needed")
        payload = self.answer_fail("INVALID_HOURS", "3.3", confirm=True)

        self.assertIn("0.5", payload["message"])
        self.assertIn("پذیرفته‌شده:", payload["message"])
        self.assertIn("دوباره پاسخ را بفرستید", payload["message"])
        details = payload["details"]
        self.assertEqual(details["field"], "hours_needed")
        self.assertEqual(details["attempts"], 1)
        self.assertIs(details["parked"], False)

        task = self.task()
        self.assertEqual(task["title"], GOOD["title"])
        self.assertEqual(task["cause"], GOOD["cause"])
        self.assertEqual(task["acceptance_criteria"], [GOOD["criterion"]])
        self.assertIsNone(task["hours_needed"])
        self.assertEqual(self.metadata()["pending"]["field"], "hours_needed")
        self.assertEqual(self.metadata()["pending"]["proposal"]["hours_needed"], "3.3")

    def test_empty_criteria_are_rejected_and_the_question_stays_open(self):
        self.add_ok("--title", GOOD["title"], "--cause", GOOD["cause"], "--proposed-solution", GOOD["solution"])
        payload = self.answer_fail("INVALID_CRITERIA", "   ;  ", confirm=True)
        self.assertIn("معیار پذیرش", payload["message"])
        self.assertEqual(self.metadata()["pending"]["field"], "acceptance_criteria")
        self.assertEqual(self.metadata()["pending"]["attempts"], 1)

    def test_title_accepts_255_characters_and_rejects_256(self):
        self.add_ok(
            "--cause",
            GOOD["cause"],
            "--proposed-solution",
            GOOD["solution"],
            "--criterion",
            GOOD["criterion"],
            "--hours",
            GOOD["hours"],
        )
        self.assertEqual(self.metadata()["pending"]["field"], "title")

        payload = self.answer_fail("INVALID_TITLE", "y" * 256, confirm=True)
        self.assertIn("255", payload["message"])
        self.assertEqual(self.metadata()["pending"]["field"], "title")

        accepted = self.answer_ok("x" * 255, confirm=True)
        self.assertEqual(self.task()["title"], "x" * 255)
        self.assertEqual(accepted["data"]["task"]["state"], "ready")

    def test_an_over_long_title_on_add_is_rejected_but_the_task_is_kept(self):
        payload = self.add_fail("INVALID_TITLE", "--title", "z" * 300, "--cause", GOOD["cause"])

        self.assertIn("ساخته شد", payload["message"])
        self.assertEqual(payload["data"]["task"]["id"], "jane.doe-T1")
        self.assertIsNone(self.task()["title"])
        self.assertEqual(self.task()["cause"], GOOD["cause"])
        self.assertEqual(payload["data"]["pending"]["field"], "title")
        self.assertEqual(payload["data"]["pending"]["proposal"]["title"], "z" * 300)

    def test_invalid_hours_on_add_keep_the_valid_fields_and_ask_again(self):
        payload = self.add_fail("INVALID_HOURS", "--title", GOOD["title"], "--hours", "0")

        self.assertEqual(payload["data"]["task"]["title"], GOOD["title"])
        self.assertIsNone(self.task()["hours_needed"])
        self.assertEqual(payload["data"]["pending"]["field"], "hours_needed")
        self.assertEqual(payload["details"]["attempts"] if "attempts" in payload["details"] else 0, 0)

    def test_two_failed_attempts_park_the_task_and_stop_asking(self):
        self.add_ok("--title", GOOD["title"])
        first = self.answer_fail("INVALID_VALUE", "", confirm=True)
        self.assertIs(first["details"]["parked"], False)
        second = self.answer_fail("INVALID_VALUE", "  ", confirm=True)
        self.assertIs(second["details"]["parked"], True)

        metadata = self.metadata()
        self.assertIsNone(metadata["pending"]["action"])
        self.assertEqual(metadata["pending"]["attempts"], 2)
        self.assertEqual(metadata["pending"]["proposal"]["cause"], "  ")
        self.assertEqual(metadata["tasks"][0]["state"], "drafting")
        self.assertEqual(self.list_tasks()["data"]["parked_tasks"], ["jane.doe-T1"])
        self.assertNotIn("intake.parked", [entry["action"] for entry in metadata["audit"]][:-1])

        payload = self.answer_fail("NO_PENDING", "still trying", confirm=True)
        self.assertEqual(payload["details"]["reason"], "there is no open question to answer")

        payload = self.payload(
            self.vault_cli(
                "task",
                "edit",
                "--sprint",
                self.SPRINT,
                "--developer",
                self.DEVELOPER,
                "--actor",
                self.DEVELOPER,
                "--task-id",
                "jane.doe-T1",
                "--field",
                "cause",
                "--value",
                GOOD["cause"],
            ),
            0,
        )
        self.assertEqual(payload["data"]["pending"]["field"], "proposed_solution")
        self.assertEqual(self.list_tasks()["data"]["parked_tasks"], [])

    def test_a_restart_resumes_the_same_question_from_the_draft(self):
        self.add_ok("--title", GOOD["title"])
        first = self.show_pending()["data"]["pending"]
        second = self.show_pending()["data"]["pending"]
        self.assertEqual(first["field"], second["field"])
        self.assertEqual(first["asked_at"], second["asked_at"])
        self.assertEqual(second["task_id"], "jane.doe-T1")

    def test_a_24_hour_expiry_re_asks_once_without_blame(self):
        self.add_ok("--title", GOOD["title"])
        self.expire("cause")

        payload = self.answer_ok(GOOD["cause"], confirm=True)
        actions = [entry["action"] for entry in self.metadata()["audit"]]
        self.assertIn("intake.reasked", actions)
        self.assertIn("re-asked", " ".join(payload["warnings"]))
        self.assertEqual(self.metadata()["pending"]["field"], "proposed_solution")
        self.assertNotEqual(self.metadata()["pending"]["expires_at"], "2020-01-01T00:00:00+00:00")

    def test_a_second_expiry_does_not_loop_the_same_question(self):
        self.add_ok("--title", GOOD["title"])
        self.expire("cause")
        self.answer_fail("INVALID_VALUE", "", confirm=True)
        self.expire("cause")
        payload = self.answer_fail("INVALID_VALUE", "  ", confirm=True)
        self.assertIs(payload["details"]["parked"], True)
        reasks = [
            entry
            for entry in self.metadata()["audit"]
            if entry["action"] == "intake.reasked" and "field=cause" in str(entry["detail"])
        ]
        self.assertEqual(len(reasks), 1)


class TaskEditCancelTest(IntakeTestCase):
    def make_ready(self, title=GOOD["title"], hours=GOOD["hours"]):
        self.add_ok(
            "--title",
            title,
            "--cause",
            GOOD["cause"],
            "--proposed-solution",
            GOOD["solution"],
            "--criterion",
            GOOD["criterion"],
            "--hours",
            hours,
        )

    def edit(self, *extra):
        return self.vault_cli(
            "task",
            "edit",
            "--sprint",
            self.SPRINT,
            "--developer",
            self.DEVELOPER,
            "--actor",
            self.DEVELOPER,
            *extra,
        )

    def cancel(self, *extra):
        return self.vault_cli(
            "task",
            "cancel",
            "--sprint",
            self.SPRINT,
            "--developer",
            self.DEVELOPER,
            "--actor",
            self.DEVELOPER,
            *extra,
        )

    def test_edit_before_review_updates_the_task_and_planned_hours(self):
        self.make_ready()
        payload = self.payload(
            self.edit("--task-id", "jane.doe-T1", "--field", "hours_needed", "--value", "8"), 0
        )
        self.assertEqual(payload["data"]["task"]["hours_needed"], 8)
        self.assertEqual(payload["data"]["planned_hours"], 8)
        self.assertEqual(payload["data"]["task"]["state"], "ready")
        self.assertEqual(self.metadata()["revision"], 3)

    def test_edit_fills_a_drafting_task_and_moves_to_the_next_question(self):
        self.add_ok("--title", GOOD["title"])
        payload = self.payload(
            self.edit("--task-id", "jane.doe-T1", "--field", "cause", "--value", GOOD["cause"]), 0
        )
        self.assertEqual(payload["data"]["pending"]["field"], "proposed_solution")
        self.assertEqual(self.task()["cause"], GOOD["cause"])

    def test_edit_of_an_unknown_task_is_rejected(self):
        self.make_ready()
        payload = self.payload(
            self.edit("--task-id", "jane.doe-T9", "--field", "title", "--value", "x"), 2
        )
        self.assertEqual(payload["code"], "TASK_NOT_FOUND")

    def test_an_invalid_edit_changes_nothing(self):
        self.make_ready()
        before = self.metadata()
        payload = self.payload(
            self.edit("--task-id", "jane.doe-T1", "--field", "hours_needed", "--value", "3.3"), 2
        )
        self.assertEqual(payload["code"], "INVALID_HOURS")
        self.assertEqual(self.task()["hours_needed"], 6)
        self.assertEqual(self.metadata()["revision"], before["revision"])

    def test_cancel_before_review_recomputes_state_and_hours(self):
        self.make_ready()
        payload = self.payload(
            self.cancel("--task-id", "jane.doe-T1", "--reason", "Duplicate of last sprint"), 0
        )
        self.assertEqual(payload["data"]["task"]["state"], "cancelled")
        self.assertEqual(payload["data"]["planned_hours"], 0)
        self.assertEqual(payload["data"]["derived_state"], "cancelled")
        self.assertEqual(self.task()["state"], "cancelled")
        self.assertEqual(self.metadata()["audit"][-1]["action"], "task.cancelled")
        self.assertEqual(self.metadata()["audit"][-1]["detail"], "Duplicate of last sprint")

        again = self.payload(
            self.cancel("--task-id", "jane.doe-T1", "--reason", "again"), 0
        )
        self.assertIn("از قبل لغو شده", again["message"])

        rejected = self.payload(
            self.edit("--task-id", "jane.doe-T1", "--field", "title", "--value", "x"), 2
        )
        self.assertEqual(rejected["code"], "TASK_NOT_EDITABLE")

    def test_cancelling_the_asked_task_moves_the_question_to_the_next_task(self):
        self.add_ok("--title", GOOD["title"])
        self.add_ok("--title", "Second task", "--cause", GOOD["cause"])
        self.assertEqual(self.metadata()["pending"]["task_id"], "jane.doe-T1")

        self.payload(self.cancel("--task-id", "jane.doe-T1", "--reason", "no longer needed"), 0)
        self.assertEqual(self.metadata()["pending"]["task_id"], "jane.doe-T2")
        self.assertEqual(self.metadata()["pending"]["field"], "proposed_solution")

    def test_a_frozen_developer_edit_is_deferred_not_applied(self):
        self.make_ready()
        metadata, body = self.read_draft(self.SPRINT, self.DEVELOPER)
        metadata["review"]["open_batch"] = ["jane.doe-T1"]
        metadata["tasks"][0]["state"] = "manager_review"
        metadata["state"] = "manager_review"
        metadata["state_reason"] = "1 task(s) awaiting manager consent"
        self.write_draft(self.SPRINT, self.DEVELOPER, metadata, body)

        payload = self.payload(
            self.edit("--task-id", "jane.doe-T1", "--field", "title", "--value", "Changed"), 2
        )
        self.assertEqual(payload["code"], "DRAFT_FROZEN")
        self.assertEqual(payload["details"]["deferred"]["task_id"], "jane.doe-T1")
        self.assertEqual(self.task()["title"], GOOD["title"])

        metadata = self.metadata()
        self.assertEqual(len(metadata["deferred"]), 1)
        self.assertEqual(metadata["deferred"][0]["field"], "title")
        self.assertEqual(metadata["tasks"][0]["state"], "manager_review")

    def test_a_frozen_cancel_is_deferred_not_applied(self):
        self.make_ready()
        metadata, body = self.read_draft(self.SPRINT, self.DEVELOPER)
        metadata["review"]["open_batch"] = ["jane.doe-T1"]
        metadata["tasks"][0]["state"] = "manager_review"
        metadata["state"] = "manager_review"
        self.write_draft(self.SPRINT, self.DEVELOPER, metadata, body)

        payload = self.payload(
            self.cancel("--task-id", "jane.doe-T1", "--reason", "nope"), 2
        )
        self.assertEqual(payload["code"], "DRAFT_FROZEN")
        self.assertEqual(self.task()["state"], "manager_review")
        self.assertEqual(self.metadata()["deferred"][0]["field"], "state")

    def test_an_admin_edit_inside_the_batch_is_allowed(self):
        self.make_ready()
        metadata, body = self.read_draft(self.SPRINT, self.DEVELOPER)
        metadata["review"]["open_batch"] = ["jane.doe-T1"]
        metadata["tasks"][0]["state"] = "manager_review"
        metadata["state"] = "manager_review"
        self.write_draft(self.SPRINT, self.DEVELOPER, metadata, body)

        payload = self.payload(
            self.vault_cli(
                "task",
                "edit",
                "--sprint",
                self.SPRINT,
                "--developer",
                self.DEVELOPER,
                "--actor",
                "alice.admin",
                "--task-id",
                "jane.doe-T1",
                "--field",
                "title",
                "--value",
                "Admin edited",
                env=self.admin_env("alice.admin"),
            ),
            0,
        )
        self.assertEqual(payload["data"]["task"]["title"], "Admin edited")
        self.assertEqual(self.metadata()["deferred"], [])


class SubmitTest(IntakeTestCase):
    def make_ready(self, sprint=None, developer=None):
        self.add_ok(
            "--title",
            GOOD["title"],
            "--cause",
            GOOD["cause"],
            "--proposed-solution",
            GOOD["solution"],
            "--criterion",
            GOOD["criterion"],
            "--hours",
            GOOD["hours"],
            sprint=sprint,
            developer=developer,
        )

    def compute(self, sprint=None, developer=None):
        return self.ok(
            "capacity",
            "compute",
            "--sprint",
            sprint or self.SPRINT,
            "--developer",
            developer or self.DEVELOPER,
        )

    def test_submit_of_an_incomplete_draft_reports_outstanding_issues(self):
        self.add_ok("--title", GOOD["title"])
        payload = self.submit_ok()

        self.assertIs(payload["data"]["ready"], False)
        codes = [issue["code"] for issue in payload["data"]["outstanding"]]
        self.assertIn("task_incomplete", codes)
        self.assertIn("capacity_pending", codes)
        self.assertIsNone(payload["data"]["pending"])

        metadata = self.metadata()
        self.assertIsNone(metadata["pending"]["action"])
        self.assertEqual(metadata["audit"][-1]["action"], "intake.submitted")
        self.assertIsNotNone(payload["data"]["intake_submitted"])
        self.assertEqual(payload["data"]["tasks"][0]["missing_fields"][0], "cause")

    def test_submit_of_a_ready_plan_records_readiness_without_opening_a_batch(self):
        self.make_ready()
        self.compute()
        payload = self.submit_ok()

        self.assertIs(payload["data"]["ready"], True)
        self.assertEqual(payload["data"]["outstanding"], [])
        self.assertIsNotNone(payload["data"]["intake_submitted"])

        metadata = self.metadata()
        self.assertEqual(metadata["review"]["open_batch"], [])
        self.assertIsNone(metadata["review"]["last_decision"])
        self.assertIsNone(metadata["review"]["report_sent_at"])
        self.assertEqual(metadata["state"], "ready")
        self.assertEqual(payload["data"]["derived_state"], "ready")
        self.assertEqual(metadata["audit"][-1]["action"], "intake.submitted")
        self.assertFalse((self.sprint_root / self.SPRINT / "planning").exists())

    def test_zero_capacity_with_tasks_blocks_submit(self):
        self.write_registry(
            [
                {
                    "number": 16,
                    "name": "Sprint-16",
                    "start_date": "2026-12-03",
                    "end_date": "2026-12-05",
                    "status": "planned",
                    "method": "scrum",
                }
            ]
        )
        self.make_ready(sprint="Sprint-16")
        self.compute(sprint="Sprint-16")
        before, _body = self.read_draft("Sprint-16", self.DEVELOPER)

        payload = self.submit_fail("REVIEW_BLOCKED", "--sprint", "Sprint-16")
        self.assertIn("ظرفیت", payload["message"])
        self.assertIn("صفر", payload["message"])
        self.assertIn("zero_capacity_with_tasks", payload["details"]["reasons"])

        after, _body = self.read_draft("Sprint-16", self.DEVELOPER)
        self.assertEqual(after["revision"], before["revision"])
        self.assertNotIn(
            "intake.submitted", [entry["action"] for entry in after["audit"]]
        )

    def test_submit_does_not_send_a_report_or_open_a_review(self):
        self.make_ready()
        self.compute()
        payload = self.submit_ok()
        self.assertIs(payload["data"]["review_batch_open"], False)
        self.assertEqual(
            [item.name for item in (self.sprint_root / self.SPRINT).iterdir()], ["drafts"]
        )


class SprintTargetTest(IntakeTestCase):
    def test_an_unknown_sprint_lists_the_registry_candidates_and_writes_nothing(self):
        payload = self.add_fail("UNKNOWN_SPRINT", sprint="Sprint-99")
        self.assertEqual(payload["details"]["candidates"], ["Sprint-12"])
        self.assertFalse((self.sprint_root / "Sprint-99").exists())

    def test_provisional_is_allowed_when_no_sprint_is_registered(self):
        self.write_registry([])
        payload = self.add_ok("--title", GOOD["title"], sprint="Sprint-99")
        self.assertIs(payload["data"]["sprint_registered"], False)
        metadata, _body = self.read_draft("Sprint-99", self.DEVELOPER)
        self.assertEqual(metadata["sprint"], "Sprint-99")

    def test_provisional_flag_allows_an_unregistered_sprint(self):
        payload = self.add_ok("--title", GOOD["title"], "--provisional", sprint="Sprint-99")
        self.assertIs(payload["data"]["sprint_registered"], False)

    def test_a_kanban_sprint_is_refused(self):
        self.write_registry(
            [
                {
                    "number": 18,
                    "name": "Sprint-18",
                    "start_date": "2026-12-05",
                    "end_date": "2026-12-19",
                    "status": "planned",
                    "method": "kanban",
                }
            ]
        )
        payload = self.add_fail("SPRINT_NOT_SCRUM", sprint="Sprint-18")
        self.assertEqual(payload["details"]["method"], "kanban")
        self.assertFalse((self.sprint_root / "Sprint-18").exists())

    def test_submit_of_a_provisional_draft_reports_the_missing_registration(self):
        self.write_registry([])
        self.add_ok("--title", GOOD["title"], sprint="Sprint-99")
        payload = self.payload(
            self.vault_cli(
                "submit",
                "--sprint",
                "Sprint-99",
                "--developer",
                self.DEVELOPER,
                "--actor",
                self.DEVELOPER,
            ),
            0,
        )
        self.assertIs(payload["data"]["ready"], False)
        codes = [issue["code"] for issue in payload["data"]["outstanding"]]
        self.assertIn("sprint_not_registered", codes)

    def test_task_add_creates_the_draft_when_it_does_not_exist_yet(self):
        self.add_ok("--title", GOOD["title"])
        metadata = self.metadata()
        actions = [entry["action"] for entry in metadata["audit"]]
        self.assertEqual(actions, ["intake.started", "task.added"])


class GuardTest(IntakeTestCase):
    def test_an_unknown_sender_cannot_capture_a_task(self):
        payload = self.add_fail("UNAUTHORIZED", actor="stranger")
        self.assertEqual(payload["details"]["reason"], "unknown_sender")
        self.assertFalse(self.draft_path(self.SPRINT, "stranger").exists())

    def test_an_unknown_sender_gets_up_to_three_candidates(self):
        payload = self.add_fail("UNAUTHORIZED", actor="jane")
        self.assertEqual(payload["details"]["candidates"], ["jane.doe"])

    def test_an_unknown_assignee_lists_up_to_three_candidates(self):
        payload = self.add_fail("UNKNOWN_ASSIGNEE", "--assignee", "jane")
        self.assertEqual(payload["details"]["candidates"][:3], ["jane.doe"])
        self.assertIn("team-mapping.yaml", payload["message"])
        self.assertIn("jane.doe", payload["message"])

    def test_another_developer_cannot_be_the_assignee_of_this_draft(self):
        payload = self.add_fail("INVALID_VALUE", "--assignee", "john.smith")
        self.assertEqual(payload["details"]["reason"], "not_self")
        self.assertEqual(payload["details"]["developer"], self.DEVELOPER)

    def test_an_explicit_self_assignee_is_accepted(self):
        payload = self.add_ok("--assignee", "jane.doe", "--title", GOOD["title"])
        self.assertEqual(payload["data"]["task"]["assignee"], self.DEVELOPER)

    def test_base_revision_zero_permits_the_first_capture(self):
        payload = self.add_ok("--title", GOOD["title"], "--base-revision", "0")
        self.assertEqual(payload["data"]["revision"], 2)

        payload = self.add_fail("STALE_REVISION", "--base-revision", "0")
        self.assertEqual(payload["details"]["base_revision"], 0)

    def test_a_stale_base_revision_changes_nothing(self):
        self.add_ok("--title", GOOD["title"])
        before = self.metadata()
        payload = self.answer_fail(
            "STALE_REVISION", GOOD["cause"], "--base-revision", "1", confirm=True
        )
        self.assertEqual(payload["details"]["base_revision"], 1)
        self.assertEqual(self.metadata()["revision"], before["revision"])
        self.assertIsNone(self.task()["cause"])

    def test_a_busy_record_lock_returns_lock_timeout(self):
        self.add_ok("--title", GOOD["title"])
        lock = self.draft_path(self.SPRINT, self.DEVELOPER).with_suffix(".md.lock")

        import fcntl
        import os

        descriptor = os.open(str(lock), os.O_RDWR | os.O_CREAT, 0o600)
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
            payload = self.fail(
                "LOCK_TIMEOUT",
                "pending",
                "answer",
                "--sprint",
                self.SPRINT,
                "--developer",
                self.DEVELOPER,
                "--actor",
                self.DEVELOPER,
                "--value",
                GOOD["cause"],
                "--confirm",
                env={"TASK_LOCK_TIMEOUT": "0.1"},
            )
            self.assertEqual(payload["details"]["timeout_seconds"], 0.1)
        finally:
            fcntl.flock(descriptor, fcntl.LOCK_UN)
            os.close(descriptor)
        self.assertIsNone(self.task()["cause"])

    def test_answering_without_an_open_question_is_refused(self):
        self.add_ok(
            "--title",
            GOOD["title"],
            "--cause",
            GOOD["cause"],
            "--proposed-solution",
            GOOD["solution"],
            "--criterion",
            GOOD["criterion"],
            "--hours",
            GOOD["hours"],
        )
        payload = self.answer_fail("NO_PENDING", "more", confirm=True)
        self.assertIn("task add", payload["details"]["next_action"])

    def test_answering_a_missing_draft_is_not_found(self):
        payload = self.answer_fail("DRAFT_NOT_FOUND", "x", confirm=True)
        self.assertIn("draft init", payload["message"] + payload["details"].get("next_action", ""))


class CheckpointTest(IntakeTestCase):
    def make_ready(self):
        return self.add_ok(
            "--title",
            GOOD["title"],
            "--cause",
            GOOD["cause"],
            "--proposed-solution",
            GOOD["solution"],
            "--criterion",
            GOOD["criterion"],
            "--hours",
            GOOD["hours"],
        )

    def test_outside_a_git_repository_the_checkpoint_is_only_a_warning(self):
        payload = self.make_ready()
        self.assertTrue(
            any("not a Git repository" in warning for warning in payload["warnings"]),
            payload["warnings"],
        )
        self.assertTrue(self.draft_path(self.SPRINT, self.DEVELOPER).is_file())

    def test_a_checkpoint_commits_the_vault_with_the_intake_message(self):
        import subprocess

        subprocess.run(
            ["git", "init", "-q", str(self.vault)], check=True, capture_output=True
        )
        payload = self.make_ready()
        self.assertTrue(
            any("no git remote" in warning for warning in payload["warnings"]),
            payload["warnings"],
        )
        log = subprocess.run(
            ["git", "-C", str(self.vault), "log", "-1", "--format=%s"],
            capture_output=True,
            text=True,
            check=True,
        )
        assert_intake_commit(
            self, log.stdout.strip(), "jane.doe", "Sprint-12", "تسک آماده"
        )
        self.ok(
            "capacity",
            "compute",
            "--sprint",
            self.SPRINT,
            "--developer",
            self.DEVELOPER,
        )
        self.submit_ok()
        log = subprocess.run(
            ["git", "-C", str(self.vault), "log", "-1", "--format=%s"],
            capture_output=True,
            text=True,
            check=True,
        )
        assert_intake_commit(
            self, log.stdout.strip(), "jane.doe", "Sprint-12", "پیش‌نویس ارسال شد"
        )

    def test_a_task_cancelled_checkpoint_uses_its_own_event(self):
        import subprocess

        subprocess.run(
            ["git", "init", "-q", str(self.vault)], check=True, capture_output=True
        )
        self.make_ready()
        self.payload(
            self.vault_cli(
                "task",
                "cancel",
                "--sprint",
                self.SPRINT,
                "--developer",
                self.DEVELOPER,
                "--actor",
                self.DEVELOPER,
                "--task-id",
                "jane.doe-T1",
                "--reason",
                "superseded",
            ),
            0,
        )
        log = subprocess.run(
            ["git", "-C", str(self.vault), "log", "-1", "--format=%s"],
            capture_output=True,
            text=True,
            check=True,
        )
        assert_intake_commit(
            self, log.stdout.strip(), "jane.doe", "Sprint-12", "تسک لغو شد"
        )


    def test_a_checkpoint_never_stages_an_unrelated_vault_file(self):
        import subprocess

        subprocess.run(
            ["git", "init", "-q", str(self.vault)], check=True, capture_output=True
        )
        unrelated = self.vault / "00_Agent_System" / "SOUL.md"
        unrelated.parent.mkdir(parents=True, exist_ok=True)
        unrelated.write_text("# Core memory\n\nA hand edit that is not the helper's.\n")

        self.make_ready()

        status = subprocess.run(
            ["git", "-C", str(self.vault), "status", "--porcelain"],
            capture_output=True,
            text=True,
            check=True,
        )
        self.assertIn("00_Agent_System/", status.stdout)
        committed = subprocess.run(
            ["git", "-C", str(self.vault), "show", "--name-only", "--format=", "HEAD"],
            capture_output=True,
            text=True,
            check=True,
        )
        self.assertNotIn("00_Agent_System/SOUL.md", committed.stdout)
        self.assertIn("01_Sprints/", committed.stdout)


class AuditRevisionTest(IntakeTestCase):
    def test_every_turn_bumps_the_revision_and_appends_one_audit_entry(self):
        self.add_ok("--title", GOOD["title"])
        metadata = self.metadata()
        revision = metadata["revision"]
        for value in (
            GOOD["cause"],
            GOOD["solution"],
            GOOD["criterion"],
            GOOD["hours"],
        ):
            before = len(self.metadata()["audit"])
            self.answer_ok(value, confirm=True)
            metadata = self.metadata()
            self.assertEqual(metadata["revision"], revision + 1)
            self.assertGreaterEqual(len(metadata["audit"]), before + 1)
            revision = metadata["revision"]
        self.assertEqual(metadata["planned_hours"], 6)
        self.assertEqual(metadata["state"], "ready")
        self.assertEqual(metadata["audit"][-1]["action"], "task.ready")
        self.assertEqual(metadata["updated_by"], self.DEVELOPER)

    def test_a_material_task_change_marks_a_computed_capacity_stale(self):
        self.add_ok(
            "--title",
            GOOD["title"],
            "--cause",
            GOOD["cause"],
            "--proposed-solution",
            GOOD["solution"],
            "--criterion",
            GOOD["criterion"],
            "--hours",
            GOOD["hours"],
        )
        self.ok(
            "capacity",
            "compute",
            "--sprint",
            self.SPRINT,
            "--developer",
            self.DEVELOPER,
        )
        metadata = self.metadata()
        self.assertEqual(metadata["capacity_status"], "computed")
        self.assertEqual(metadata["utilization_pct"], 8.3)

        self.payload(
            self.vault_cli(
                "task",
                "edit",
                "--sprint",
                self.SPRINT,
                "--developer",
                self.DEVELOPER,
                "--actor",
                self.DEVELOPER,
                "--task-id",
                "jane.doe-T1",
                "--field",
                "hours_needed",
                "--value",
                "9",
            ),
            0,
        )
        metadata = self.metadata()
        self.assertEqual(metadata["capacity_status"], "stale")
        self.assertEqual(metadata["planned_hours"], 9)
        self.assertEqual(metadata["utilization_pct"], 12.5)

    def test_an_unconfirmed_proposal_does_not_change_planned_hours(self):
        self.add_ok("--title", GOOD["title"], "--cause", GOOD["cause"],
                    "--proposed-solution", GOOD["solution"], "--criterion", GOOD["criterion"])
        before = self.metadata()["planned_hours"]
        self.answer_ok("6")
        self.assertEqual(self.metadata()["planned_hours"], before)


class DeclarationCheckpointTest(IntakeTestCase):
    def test_a_confirmed_declaration_is_checkpoint_committed(self):
        import subprocess

        subprocess.run(
            ["git", "init", "-q", str(self.vault)], check=True, capture_output=True
        )
        self.ok("draft", "init", "--sprint", self.SPRINT, "--actor", self.DEVELOPER)
        payload = self.ok(
            "capacity",
            "declare",
            "--sprint",
            self.SPRINT,
            "--developer",
            self.DEVELOPER,
            "--date",
            "2026-12-06",
            "--hours",
            "4.5",
            "--actor",
            self.DEVELOPER,
        )
        self.assertFalse(
            any("git add failed" in warning for warning in payload["warnings"]),
            payload["warnings"],
        )
        log = subprocess.run(
            ["git", "-C", str(self.vault), "log", "-1", "--format=%s"],
            capture_output=True,
            text=True,
            check=True,
        )
        assert_intake_commit(
            self,
            log.stdout.strip(),
            "jane.doe",
            "Sprint-12",
            "اعلام ظرفیت تأیید شد",
        )
