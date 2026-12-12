"""S11 / D7: every review decision reaches the developer as a ledgered DM.

The suite drives the public CLI. Assertions are the private DM the fixture
transport recorded, the ``review_decision`` row in the notification ledger, and
the envelope's ``data.notice`` / ``data.notices``.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import yaml

from .support import ready_task
from .test_adhoc import AdhocHarness
from .test_review import ADMIN, DEVELOPER, OTHER, SPRINT
from .test_review_decisions import DecisionHarness

SKILLS_DIR = Path(__file__).resolve().parents[2]
if str(SKILLS_DIR) not in sys.path:
    sys.path.insert(0, str(SKILLS_DIR))

from tasklib import review as review_engine  # noqa: E402

INSIDE = "2026-12-02T10:30:00+03:30"  # Wednesday, inside jane's 09:00-17:00 window
OUTSIDE = "2026-12-02T21:00:00+03:30"  # Wednesday night, outside every window
NEXT_SLOT = "2026-12-05T09:00:00+03:30"
EXPIRY_TICK = "2026-12-16T00:05:00+03:30"  # the sprint's close tick
EXPIRY_SLOT = "2026-12-16T12:30:00+03:30"


class NoticeHarness(DecisionHarness):
    """The review harness plus the fixture DM history and the ledger."""

    def dms(self):
        path = self.fixture_path.with_suffix(".sent.json")
        if not path.exists():
            return []
        keys = {str(entry.get("key")) for entry in self.decision_rows()}
        return [
            item
            for item in json.loads(path.read_text(encoding="utf-8"))
            if item.get("recipient")
            and any(f"ref: nabat-reminder/{key}" in item.get("message", "") for key in keys)
        ]

    def ledger(self):
        path = self.sprint_root / SPRINT / "planning" / "notifications.yaml"
        if not path.exists():
            return []
        document = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        return list(document.get("entries") or [])

    def decision_rows(self):
        return [
            entry
            for entry in self.ledger()
            if entry.get("kind") == "review_decision"
        ]

    def edit_notice(self, task_id, field, value, now=INSIDE, *extra):
        return self.payload(
            self.vault_cli(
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
                "--now",
                now,
                *extra,
                env=self.env(),
            ),
            0,
        )

    def send_back_notice(self, now=INSIDE, note="Split both tasks.", developer=DEVELOPER):
        return self.payload(
            self.vault_cli(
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
                "--now",
                now,
                env=self.env(),
            ),
            0,
        )

    def cancel_notice(self, task_id, now=INSIDE, reason="No longer needed."):
        return self.payload(
            self.vault_cli(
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
                "--now",
                now,
                env=self.env(),
            ),
            0,
        )

    def sweep(self, now):
        return self.payload(
            self.vault_cli("scheduler", "sweep", "--now", now, env=self.env()), 0
        )

    def show(self):
        return self.payload(
            self.vault_cli("review", "show", "--sprint", SPRINT, env=self.env()), 0
        )

    def status(self):
        return self.payload(
            self.vault_cli("review", "status", "--sprint", SPRINT, env=self.env()), 0
        )


class AcceptNoticeTest(NoticeHarness):
    def seed_primary(self):
        self.seed(DEVELOPER, [self.task(DEVELOPER, hours=6)])
        self.open_ok()

    def test_a_primary_accept_dms_a_truthful_no_write_line(self):
        self.seed_primary()

        payload = self.payload(
            self.accept(DEVELOPER, "--now", INSIDE), 0
        )
        notice = payload["data"]["notice"]
        self.assertEqual(notice["status"], "sent")
        messages = self.dms()
        self.assertEqual(len(messages), 1, messages)
        message = messages[0]["message"]
        self.assertIn(f"Nabat · {SPRINT} · تأیید شد", message)
        self.assertIn(f"مدیر ({ADMIN})", message)
        self.assertIn(
            f"- {DEVELOPER}-T1 · 6 ساعت · ثبت در Jira طبق زمان‌بندی انجام می‌شود",
            message,
        )
        self.assertNotIn("در Jira ثبت شد", message)

        rows = self.decision_rows()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["state"], "sent")
        self.assertEqual(rows[0]["recipient"], DEVELOPER)
        self.assertEqual(rows[0]["body"], "")
        self.assertEqual(rows[0]["key"], notice["key"])
        self.assertTrue(rows[0]["key"].startswith(f"{SPRINT}:{DEVELOPER}:R1:accept:"))
        self.assertEqual(notice["message_id"], rows[0]["message_id"])

    def test_an_off_day_decision_inside_quiet_hours_sends_inline(self):
        self.seed_primary()

        # 2026-12-03 is a Thursday: no working day, but 10:30 is inside the
        # developer's quiet hours, so the notice goes now rather than waiting.
        payload = self.payload(
            self.accept(DEVELOPER, "--now", "2026-12-03T10:30:00+03:30"), 0
        )

        self.assertEqual(payload["data"]["notice"]["status"], "sent")
        self.assertEqual(len(self.dms()), 1)

    def test_a_decision_outside_the_window_queues_for_the_real_slot(self):
        self.seed_primary()

        payload = self.payload(self.accept(DEVELOPER, "--now", OUTSIDE), 0)
        notice = payload["data"]["notice"]
        self.assertEqual(notice["status"], "deferred")
        self.assertEqual(notice["due_at"], NEXT_SLOT)
        self.assertEqual(self.dms(), [])
        rows = self.decision_rows()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["state"], "pending")
        self.assertEqual(rows[0]["due_at"], NEXT_SLOT)
        self.assertEqual(rows[0]["deadline"], "2026-12-05T23:59:59+03:30")
        self.assertIn("در صف است", payload["message"])

        self.sweep(NEXT_SLOT)
        delivered = self.dms()
        self.assertEqual(len(delivered), 1)
        self.assertIn("Nabat · Sprint-12 · تأیید شد", delivered[0]["message"])
        self.assertEqual(self.decision_rows()[0]["state"], "sent")

        # A second sweep is a no-op: the retry is idempotent by key.
        self.sweep("2026-12-05T12:00:00+03:30")
        self.assertEqual(len(self.dms()), 1)

    def test_a_failed_notice_is_a_warning_and_the_accept_stands(self):
        self.seed_primary()
        self.fixture()
        document = json.loads(self.fixture_path.read_text(encoding="utf-8"))
        document["fail_dm_users"] = [DEVELOPER]
        self.fixture_path.write_text(json.dumps(document), encoding="utf-8")

        payload = self.payload(self.accept(DEVELOPER, "--now", INSIDE), 0)
        self.assertIs(payload["ok"], True, payload)
        self.assertEqual(payload["data"]["notice"]["status"], "failed")
        self.assertTrue(payload["warnings"])
        self.assertTrue(
            any("اطلاع تصمیم" in warning for warning in payload["warnings"]),
            payload["warnings"],
        )
        self.assertTrue(
            any(
                "fixture: the DM to 'jane.doe' failed" in warning
                for warning in payload["warnings"]
            ),
            payload["warnings"],
        )
        self.assertIn("ناموفق", payload["message"])
        metadata, _body = self.read_draft(SPRINT, DEVELOPER)
        self.assertEqual(metadata["tasks"][0]["state"], "approved")
        self.assertEqual(self.decision_rows()[0]["state"], "failed")
        failed_key = self.decision_rows()[0]["key"]

        # The next healthy sweep retries the same row, no duplicate.
        self.fixture()
        self.sweep(NEXT_SLOT)
        self.assertEqual(len(self.dms()), 1)
        self.assertEqual(self.decision_rows()[0]["state"], "sent")
        self.assertEqual(self.decision_rows()[0]["key"], failed_key)

    def test_a_crash_before_the_ledger_write_is_recovered_without_a_duplicate(self):
        self.seed_primary()
        self.fixture()
        document = json.loads(self.fixture_path.read_text(encoding="utf-8"))
        document["crash_after_dm"] = True
        self.fixture_path.write_text(json.dumps(document), encoding="utf-8")

        crashed = self.vault_cli(
            "review",
            "edit",
            "--sprint",
            SPRINT,
            "--admin",
            ADMIN,
            "--task-id",
            f"{DEVELOPER}-T1",
            "--field",
            "title",
            "--value",
            "Crash-safe title",
            "--now",
            INSIDE,
            env=self.env(),
        )
        self.assertNotEqual(crashed.returncode, 0)
        rows = self.decision_rows()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["state"], "sending")
        self.assertEqual(len(self.dms()), 1)
        self.assertIn(f"ref: {rows[0]['ref']}", self.dms()[0]["message"])

        self.fixture()
        self.sweep("2026-12-05T10:00:00+03:30")
        adopted = self.decision_rows()
        self.assertEqual(len(adopted), 1)
        self.assertEqual(adopted[0]["state"], "sent")
        self.assertEqual(len(self.dms()), 1)


class EditCancelSendBackNoticeTest(NoticeHarness):
    def test_edit_dms_the_old_and_new_title(self):
        self.seed(DEVELOPER, [self.task(DEVELOPER)])
        self.open_ok()

        payload = self.edit_notice(f"{DEVELOPER}-T1", "title", "A sharper title")
        notice = payload["data"]["notice"]
        self.assertEqual(notice["status"], "sent")
        message = self.dms()[0]["message"]
        self.assertIn(f"Nabat · {SPRINT} · ویرایش شد", message)
        self.assertIn(f"مدیر ({ADMIN})", message)
        self.assertIn("عنوان:", message)
        self.assertIn("→ A sharper title", message)
        rows = self.decision_rows()
        self.assertEqual(len(rows), 1)
        self.assertIn(f":edit:{DEVELOPER}-T1:", rows[0]["key"])
        self.assertEqual(rows[0]["body"], "")

    def test_an_overload_pause_tells_the_developer_to_consent(self):
        self.seed(DEVELOPER, [self.task(DEVELOPER, hours=6)])
        self.open_ok()

        self.edit_notice(f"{DEVELOPER}-T1", "hours_needed", "200")

        message = self.dms()[0]["message"]
        self.assertIn("از ظرفیت گذشت", message)
        self.assertIn("consent overload", message)

    def test_hours_render_old_to_new_in_latin_digits(self):
        self.seed(DEVELOPER, [self.task(DEVELOPER, hours=6)])
        self.open_ok()

        self.edit_notice(f"{DEVELOPER}-T1", "hours_needed", "8")

        message = self.dms()[0]["message"]
        self.assertIn("ساعت: 6 ساعت → 8 ساعت", message)

    def test_send_back_names_submit_and_the_round(self):
        self.seed(DEVELOPER, [self.task(DEVELOPER)])
        self.open_ok()

        payload = self.send_back_notice(note="Split the task.")
        notice = payload["data"]["notice"]
        self.assertEqual(notice["status"], "sent")
        message = self.dms()[0]["message"]
        self.assertIn(f"Nabat · {SPRINT} · بازگردانده شد", message)
        self.assertIn("Split the task.", message)
        self.assertIn("دور 1", message)
        self.assertIn("اصلاح 1 از 3", message)
        self.assertIn("`submit`", message)
        self.assertIn(":send-back:", self.decision_rows()[0]["key"])

    def test_cancel_names_the_reason_and_that_the_batch_stays_open(self):
        self.seed(
            DEVELOPER,
            [self.task(DEVELOPER, 1), self.task(DEVELOPER, 2)],
        )
        self.open_ok()

        payload = self.cancel_notice(f"{DEVELOPER}-T1", reason="Withdrawn.")
        notice = payload["data"]["notice"]
        self.assertEqual(notice["status"], "sent")
        message = self.dms()[0]["message"]
        self.assertIn(f"Nabat · {SPRINT} · لغو شد", message)
        self.assertIn("دلیل: Withdrawn.", message)
        self.assertIn("دسته باز می‌ماند", message)
        self.assertIn(f":cancel-task:{DEVELOPER}-T1:", self.decision_rows()[0]["key"])

    def test_cancel_of_the_last_task_says_the_batch_closed(self):
        self.seed(DEVELOPER, [self.task(DEVELOPER)])
        self.open_ok()

        self.cancel_notice(f"{DEVELOPER}-T1")

        self.assertIn("دسته بسته شد", self.dms()[0]["message"])


class ExpiryNoticeTest(NoticeHarness):
    def test_close_expiry_dms_each_developer_once_and_names_the_facts(self):
        self.seed(DEVELOPER, [self.task(DEVELOPER)])
        self.seed(OTHER, [self.task(OTHER)])
        self.open_ok()

        payload = self.payload(self.expire("--now", EXPIRY_TICK), 0)
        notices = payload["data"]["notices"]
        self.assertEqual(sorted(item["developer"] for item in notices), [DEVELOPER, OTHER])
        self.assertTrue(all(item["status"] == "deferred" for item in notices))
        self.assertEqual(self.dms(), [])
        rows = self.decision_rows()
        self.assertEqual(len(rows), 2)
        for row in rows:
            self.assertTrue(row["key"].endswith(":expired"), row["key"])
            self.assertEqual(row["body"], "")
            self.assertEqual(row["state"], "pending")

        self.sweep(EXPIRY_SLOT)
        delivered = {item["recipient"]: item["message"] for item in self.dms()}
        self.assertEqual(sorted(delivered), [DEVELOPER, OTHER])
        for message in delivered.values():
            self.assertIn(f"Nabat · {SPRINT} · پایان اسپرینت", message)
            self.assertIn("هیچ چیزی در Jira نوشته نشد", message)
            self.assertNotIn(str(ADMIN), message)

    def test_expiry_never_messages_at_the_midnight_tick(self):
        self.seed(DEVELOPER, [self.task(DEVELOPER)])
        self.open_ok()

        payload = self.payload(self.expire("--now", EXPIRY_TICK), 0)

        self.assertEqual(payload["data"]["notices"][0]["status"], "deferred")
        self.assertEqual(self.dms(), [])
        row = self.decision_rows()[0]
        self.assertEqual(row["state"], "pending")
        self.assertGreater(row["due_at"], EXPIRY_TICK)

    def test_an_admin_developer_still_gets_the_close_time_notice(self):
        self.seed(ADMIN, [self.task(ADMIN)])
        self.open_ok()

        payload = self.payload(self.expire("--now", EXPIRY_TICK), 0)

        self.assertEqual(
            [item["developer"] for item in payload["data"]["notices"]], [ADMIN]
        )
        self.assertEqual(payload["data"]["notices"][0]["status"], "deferred")


class JiraAcceptNoticeTest(AdhocHarness):
    """The written variant: a key appears only because the writer returned it."""

    def dms(self):
        path = self.mattermost_fixture.with_suffix(".sent.json")
        if not path.exists():
            return []
        keys = {
            str(entry.get("key"))
            for entry in self.ledger()
            if entry.get("kind") == "review_decision"
        }
        return [
            item
            for item in json.loads(path.read_text(encoding="utf-8"))
            if item.get("recipient")
            and any(f"ref: nabat-reminder/{key}" in item.get("message", "") for key in keys)
        ]

    def ledger(self):
        path = self.sprint_root / SPRINT / "planning" / "notifications.yaml"
        if not path.exists():
            return []
        document = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        return list(document.get("entries") or [])

    def test_the_accept_dm_prints_the_key_only_when_the_writer_returned_one(self):
        self.registry(status="active", jira_sprint_id="7")
        self.adhoc_ok("--no-send")

        payload = self.payload(
            self.vault_cli(
                "review",
                "accept",
                "--sprint",
                SPRINT,
                "--admin",
                ADMIN,
                "--developer",
                DEVELOPER,
                "--now",
                "2026-12-02T10:30:00+03:30",
                env=self.env(),
            ),
            0,
        )

        written = payload["data"]["write"]["results"][0]
        self.assertEqual(written["status"], "written")
        key = written["jira_key"]
        self.assertTrue(key)
        message = self.dms()[0]["message"]
        self.assertIn(f"در Jira ثبت شد ({key})", message)
        self.assertIn("4 ساعت", message)


class SelfDecisionTest(NoticeHarness):
    def test_accepting_own_batch_sends_nothing(self):
        self.seed(ADMIN, [self.task(ADMIN)])
        self.open_ok()

        payload = self.payload(
            self.accept(ADMIN, "--now", INSIDE, env=self.env(MM_ADMIN_USERS=f"{ADMIN},{DEVELOPER}")),
            0,
        )

        self.assertEqual(payload["data"]["notice"]["status"], "skipped")
        self.assertEqual(self.dms(), [])
        rows = self.decision_rows()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["state"], "skipped")
        self.assertEqual(rows[0]["skip_reason"], "self_decision")

    def test_accept_all_skips_only_the_deciders_batch(self):
        self.seed(ADMIN, [self.task(ADMIN)])
        self.seed(DEVELOPER, [self.task(DEVELOPER)])
        self.open_ok()

        payload = self.payload(
            self.vault_cli(
                "review",
                "accept-all",
                "--sprint",
                SPRINT,
                "--admin",
                ADMIN,
                "--now",
                INSIDE,
                env=self.env(MM_ADMIN_USERS=f"{ADMIN},{DEVELOPER}"),
            ),
            0,
        )

        results = {item["developer"]: item for item in payload["data"]["results"]}
        self.assertEqual(results[ADMIN]["notice"]["status"], "skipped")
        self.assertEqual(results[DEVELOPER]["notice"]["status"], "sent")
        recipients = [item["recipient"] for item in self.dms()]
        self.assertEqual(recipients, [DEVELOPER])


class EvidenceTest(NoticeHarness):
    def test_review_show_carries_the_decision_notice(self):
        self.seed(DEVELOPER, [self.task(DEVELOPER)])
        self.open_ok()
        self.edit_notice(f"{DEVELOPER}-T1", "title", "Proven title")

        payload = self.show()
        rows = [item for item in payload["data"]["notified"] if item["decisions"]]
        self.assertEqual(len(rows), 1)
        decision = rows[0]["decisions"][0]
        self.assertEqual(decision["recipient"], DEVELOPER)
        self.assertEqual(decision["state"], "sent")
        self.assertEqual(decision["action"], "edit")
        self.assertTrue(decision["sent_at"])
        logged = [
            entry
            for entry in self.review_record()["report_log"]
            if entry["kind"] == "decision_notice"
        ]
        self.assertTrue(logged)
        self.assertIn("Nabat · Sprint-12 · ویرایش شد", logged[-1]["text"])
        metadata, _body = self.read_draft(SPRINT, DEVELOPER)
        self.assertNotIn(
            "notice", {entry["action"] for entry in metadata["audit"]}
        )

    def test_an_unsent_notice_appears_in_review_status(self):
        self.seed(DEVELOPER, [self.task(DEVELOPER)])
        self.open_ok()
        document = json.loads(self.fixture_path.read_text(encoding="utf-8"))
        document["fail_dm_users"] = [DEVELOPER]
        self.fixture_path.write_text(json.dumps(document), encoding="utf-8")
        self.edit_notice(f"{DEVELOPER}-T1", "title", "Undelivered title")

        payload = self.status()
        unsent = payload["data"]["unsent_notices"]
        self.assertEqual(len(unsent), 1)
        self.assertEqual(unsent[0]["recipient"], DEVELOPER)
        self.assertEqual(unsent[0]["state"], "failed")


class NoticeCopyTest(NoticeHarness):
    """The copy contract, at the renderer seam (no I/O)."""

    def test_the_cap_send_back_says_the_admin_now_decides(self):
        text = review_engine.render_decision_notice(
            {
                "action": "send-back",
                "sprint": SPRINT,
                "admin": ADMIN,
                "developer": DEVELOPER,
                "at": INSIDE,
                "note": "Final note.",
                "round": 4,
                "refinement_rounds": 4,
                "cap": 3,
                "escalated": True,
            }
        )
        self.assertIn("مدیر اکنون", text)
        self.assertNotIn("از 3", text)
        self.assertIn("دور 4", text)

    def test_a_missing_key_is_never_printed(self):
        text = review_engine.render_decision_notice(
            {
                "action": "accept",
                "sprint": SPRINT,
                "admin": ADMIN,
                "at": INSIDE,
                "tasks": [
                    {"id": "jane.doe-T1", "hours": 8, "write": {"status": "written"}},
                    {"id": "jane.doe-T2", "hours": 4, "write": {"status": "failed"}},
                ],
            }
        )
        self.assertIn("- jane.doe-T1 · 8 ساعت · در Jira ثبت شد\n", text)
        self.assertIn("ناموفق بود؛ تلاش دوباره انجام می‌شود", text)
        self.assertNotIn("(None)", text)

    def test_numbers_stay_latin_and_there_is_no_emoji(self):
        text = review_engine.render_decision_notice(
            {
                "action": "accept",
                "sprint": SPRINT,
                "admin": ADMIN,
                "at": INSIDE,
                "tasks": [
                    {"id": "jane.doe-T1", "hours": 8, "write": {"status": "scheduled"}}
                ],
            }
        )
        self.assertIn("8 ساعت", text)
        self.assertNotIn("۸", text)
        self.assertTrue(all(ord(char) < 0x1F000 for char in text))

    def test_expiry_speaks_as_the_sprint_end(self):
        text = review_engine.render_decision_notice(
            {
                "action": "expired",
                "sprint": SPRINT,
                "developer": DEVELOPER,
                "at": EXPIRY_TICK,
                "task_ids": ["jane.doe-T1"],
                "assignee_task_ids": [],
                "hours": 8,
            }
        )
        self.assertTrue(text.startswith(f"Nabat · {SPRINT} · پایان اسپرینت"))
        self.assertIn("هیچ چیزی در Jira نوشته نشد", text)
        self.assertIn("مجموع: 8 ساعت", text)
