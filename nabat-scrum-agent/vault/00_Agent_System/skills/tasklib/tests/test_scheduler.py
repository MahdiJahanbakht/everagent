"""Reminder sweep and notification ledger through the public CLI.

Every test drives ``tasklib/cli.py`` as a subprocess against a throwaway vault
with a fake Mattermost transport selected by ``TASK_MATTERMOST_FIXTURE``. The
assertions are the JSON envelope, the exit code, the per-sprint
``planning/notifications.yaml`` ledger, and the DM history the fixture records.
"""

from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

import frontmatter
import yaml

from .support import CliTestCase, ready_task

SKILLS_DIR = Path(__file__).resolve().parents[2]
if str(SKILLS_DIR) not in sys.path:
    sys.path.insert(0, str(SKILLS_DIR))

from tasklib import model, locking  # noqa: E402

DEVELOPER = "jane.doe"
OTHER = "john.smith"
ADMIN = "alice.admin"
SPRINT = "Sprint-12"
START = "2026-12-05"
T2 = "2026-12-01T12:00:00+03:30"
T1 = "2026-12-02T12:00:00+03:30"
DAY1 = "2026-12-05T12:00:00+03:30"
DAY2 = "2026-12-06T09:00:00+03:30"
MANAGEMENT_CHANNEL = "channel-management"


class SchedulerHarness(CliTestCase):
    def setUp(self):
        super().setUp()
        self.write_team_mapping()
        self.write_registry()
        self.write_root_config()
        self.make_live()
        self.fixture_path = self.root / "mattermost-fixture.json"
        self.fixture()

    # ── Fixtures ────────────────────────────────────────────────────────────

    def write_root_config(self):
        data = {"config_version": 2, "nabat": {"sprint": {"timezone": "Asia/Tehran"}}}
        (self.root / "config.yaml").write_text(
            yaml.safe_dump(data, sort_keys=False), encoding="utf-8"
        )

    def fixture(self, **overrides):
        document = {
            "unavailable": False,
            "fail_channel": False,
            "channel_id": MANAGEMENT_CHANNEL,
            "channel_name": "management",
            "post_id": "post-abc",
            "permalink": "https://mattermost.example/nabat/pl/post-abc",
            "dm_channel_prefix": "dm-",
            "fail_dm": False,
            "crash_after_dm": False,
            "dm_posts": [],
        }
        document.update(overrides)
        self.fixture_path.write_text(json.dumps(document), encoding="utf-8")
        return self.fixture_path

    def env(self, **overrides):
        values = {
            "TASK_MATTERMOST_FIXTURE": str(self.fixture_path),
            "MM_ADMIN_USERS": ADMIN,
        }
        values.update(overrides)
        return values

    def seed(self, developer: str, tasks, *, registry=None, extra=None):
        if registry is not None:
            self.write_registry(registry)
        self.ok(
            "draft", "init", "--sprint", SPRINT, "--actor", developer, env=self.env()
        )
        metadata, _body = self.read_draft(SPRINT, developer)
        metadata["tasks"] = list(tasks)
        metadata["planned_hours"] = sum(
            float(task.get("hours_needed") or 0)
            for task in tasks
            if task.get("state") != "cancelled"
        )
        metadata["state"], metadata["state_reason"] = model.derive_state(tasks)
        if extra:
            metadata.update(extra)
        self.write_draft(SPRINT, developer, metadata)
        if tasks:
            self.ok(
                "capacity",
                "compute",
                "--sprint",
                SPRINT,
                "--developer",
                developer,
                "--actor",
                developer,
                env=self.env(),
            )
        return metadata

    def seed_no_tasks(self, developer: str):
        return self.ok(
            "draft", "init", "--sprint", SPRINT, "--actor", developer, env=self.env()
        )

    def seed_provisional(self, developer: str = OTHER, sprint: str = "Sprint-99"):
        return self.ok(
            "draft",
            "init",
            "--sprint",
            sprint,
            "--actor",
            developer,
            "--provisional",
            env=self.env(),
        )

    def open_primary_batch(self, now: str = "2026-12-02T12:00:00+03:30"):
        return self.payload(
            self.vault_cli(
                "review",
                "open",
                "--sprint",
                SPRINT,
                "--actor",
                ADMIN,
                "--now",
                now,
                "--no-send",
                env=self.env(),
            ),
            0,
        )

    def task(self, developer: str = DEVELOPER, number: int = 1, hours: float = 6, **overrides):
        return ready_task(developer=developer, number=number, hours=hours, **overrides)

    # ── Invocations ─────────────────────────────────────────────────────────

    def sweep(self, now: str, *extra, env=None):
        return self.vault_cli(
            "scheduler", "sweep", "--now", now, *extra, env=env or self.env()
        )

    def sweep_ok(self, now: str, *extra, env=None):
        payload = self.payload(self.sweep(now, *extra, env=env), 0)
        self.assertIs(payload["ok"], True, payload)
        return payload

    def status_ok(self, *extra, env=None):
        payload = self.payload(
            self.vault_cli("scheduler", "status", *extra, env=env or self.env()), 0
        )
        self.assertIs(payload["ok"], True, payload)
        return payload

    # ── Reading the ledger and the fake Mattermost history ──────────────────

    def ledger_path(self, sprint: str = SPRINT) -> Path:
        return self.sprint_root / sprint / "planning" / "notifications.yaml"

    def ledger(self, sprint: str = SPRINT) -> dict:
        return yaml.safe_load(self.ledger_path(sprint).read_text(encoding="utf-8"))

    def entries(self, sprint: str = SPRINT) -> dict:
        return {entry["key"]: entry for entry in self.ledger(sprint)["entries"]}

    def history(self) -> list[dict]:
        path = self.fixture_path.with_suffix(".sent.json")
        if not path.exists():
            return []
        return json.loads(path.read_text(encoding="utf-8"))

    def dm_history(self, recipient: str | None = None) -> list[dict]:
        return [
            record
            for record in self.history()
            if record.get("recipient")
            and (recipient is None or record.get("recipient") == recipient)
        ]

    def team_posts(self) -> list[dict]:
        return [
            record
            for record in self.history()
            if record.get("channel_id") == MANAGEMENT_CHANNEL
        ]


class IntakeWindowTest(SchedulerHarness):
    def test_intake_reminder_lands_inside_the_preferred_window(self):
        self.seed(OTHER, [self.task(OTHER, state="drafting")])

        # 09:00 is before John's 10:00 preferred window: nothing is due yet.
        self.sweep_ok("2026-12-01T09:00:00+03:30")
        self.assertEqual(self.dm_history(), [])
        self.assertFalse(self.ledger_path().exists())

        # The 12:00 sweep is the first one inside the window: T-2 is delivered.
        self.sweep_ok(T2)

        posts = self.dm_history(OTHER)
        self.assertEqual(len(posts), 1, posts)
        self.assertIn(SPRINT, posts[0]["message"])
        self.assertIn("ref: ", posts[0]["message"])

        entries = self.entries()
        self.assertEqual(len(entries), 1, entries)
        entry = next(iter(entries.values()))
        self.assertEqual(entry["state"], "sent")
        self.assertEqual(entry["kind"], "intake_reminder")
        self.assertEqual(entry["recipient"], OTHER)
        self.assertEqual(entry["due_at"][:10], "2026-12-01")
        self.assertEqual(entry["attempts"], 1)
        self.assertTrue(entry["message_id"])
        self.assertEqual(entry["channel_id"], f"dm-{OTHER}")
        self.assertIsNone(entry["skip_reason"])
        self.assertIsNone(entry["last_error"])

        # No reminder may reach the management/team channel.
        self.assertEqual(self.team_posts(), [])


class IntakeSequenceTest(SchedulerHarness):
    def test_saturday_sprint_gets_three_reminders_and_repeats_change_nothing(self):
        self.seed(OTHER, [self.task(OTHER, state="drafting")])

        self.sweep_ok(T2)
        self.sweep_ok(T2)  # a second sweep on the same day is a no-op
        self.sweep_ok(T1)
        self.sweep_ok(DAY1)

        entries = self.entries()
        self.assertEqual(len(entries), 3, entries)
        self.assertEqual(
            sorted(entry["due_at"][:10] for entry in entries.values()),
            ["2026-12-01", "2026-12-02", "2026-12-05"],
        )
        self.assertEqual(len(self.dm_history(OTHER)), 3)
        for entry in entries.values():
            self.assertEqual(entry["state"], "sent")
            self.assertEqual(entry["attempts"], 1)

        payload = self.status_ok()
        row = next(
            item for item in payload["data"]["sprints"] if item["sprint"] == SPRINT
        )
        self.assertEqual(row["entries"], 3)
        self.assertEqual(row["states"]["sent"], 3)


class DeadlineAndRollTest(SchedulerHarness):
    def test_non_working_due_date_rolls_and_late_reminders_are_skipped(self):
        # The day-2 escalation falls on Sunday; a team holiday rolls it to Monday.
        self.write_yaml(
            "01_Sprints/Sprint-12/planning/calendar.yaml",
            {
                "schema_version": 1,
                "team_holidays": [{"date": "2026-12-06", "name": "Team holiday"}],
            },
        )
        self.seed(OTHER, [self.task(OTHER, state="drafting")])

        # Sunday is non-working: no escalation and no stale intake reminder.
        self.sweep_ok("2026-12-06T09:00:00+03:30")
        self.assertEqual(self.dm_history(), [])

        # Monday 09:00: the escalation rolls here, and the missed reminders are
        # skipped rather than sent late.
        self.sweep_ok("2026-12-07T09:00:00+03:30")

        entries = self.entries()
        intake = [
            entry
            for entry in entries.values()
            if entry["kind"] == "intake_reminder"
        ]
        self.assertEqual(len(intake), 3, entries)
        for entry in intake:
            self.assertEqual(entry["state"], "skipped")
            self.assertEqual(entry["skip_reason"], "deadline_passed")
        self.assertEqual(self.dm_history(OTHER), [])

        admin_posts = self.dm_history(ADMIN)
        escalation = [
            post for post in admin_posts if "ارجاع روز دوم" in post["message"]
        ]
        self.assertEqual(len(escalation), 1, admin_posts)
        self.assertIn("بدون ارسال", escalation[0]["message"])
        self.assertIn(OTHER, escalation[0]["message"])
        self.assertEqual(self.team_posts(), [])


class RetryTest(SchedulerHarness):
    def test_a_failed_send_is_recorded_and_retried(self):
        self.seed(OTHER, [self.task(OTHER, state="drafting")])
        self.fixture(fail_dm=True)

        self.sweep_ok(T2)
        entry = next(iter(self.entries().values()))
        self.assertEqual(entry["state"], "failed")
        self.assertEqual(entry["attempts"], 1)
        self.assertTrue(entry["last_error"])
        self.assertEqual(entry["message_id"], None)
        self.assertEqual(self.dm_history(OTHER), [])

        self.fixture()  # Mattermost is healthy again
        self.sweep_ok(T2)
        entry = next(iter(self.entries().values()))
        self.assertEqual(entry["state"], "sent")
        self.assertEqual(entry["attempts"], 2)
        self.assertTrue(entry["message_id"])
        self.assertEqual(len(self.dm_history(OTHER)), 1)


class CrashRecoveryTest(SchedulerHarness):
    def test_crash_between_send_and_ledger_write_is_recovered_by_ref(self):
        self.seed(OTHER, [self.task(OTHER, state="drafting")])
        self.fixture(crash_after_dm=True)

        crashed = self.sweep(T2)
        self.assertNotEqual(crashed.returncode, 0)

        entry = next(iter(self.entries().values()))
        self.assertEqual(entry["state"], "sending")  # the ledger write never happened
        posts = self.dm_history(OTHER)
        self.assertEqual(len(posts), 1)
        self.assertIn(f"ref: {entry['ref']}", posts[0]["message"])

        # Before ten minutes the entry is still considered in flight.
        self.sweep_ok("2026-12-01T12:05:00+03:30")
        self.assertEqual(len(self.dm_history(OTHER)), 1)
        self.assertEqual(next(iter(self.entries().values()))["state"], "sending")

        # After ten minutes the sweep adopts the existing post: no duplicate.
        self.fixture()
        self.sweep_ok("2026-12-01T12:11:00+03:30")
        entry = next(iter(self.entries().values()))
        self.assertEqual(entry["state"], "sent")
        self.assertEqual(entry["message_id"], posts[0]["id"])
        self.assertEqual(len(self.dm_history(OTHER)), 1)


class StaleSendingTest(SchedulerHarness):
    def test_a_stale_sending_entry_without_a_post_is_resent(self):
        self.seed(OTHER, [self.task(OTHER, state="drafting")])
        # Simulate a process that died after writing `sending`, before the send.
        self.write_yaml(
            "01_Sprints/Sprint-12/planning/notifications.yaml",
            {
                "schema_version": 1,
                "sprint": SPRINT,
                "entries": [
                    {
                        "key": f"{SPRINT}:{OTHER}:intake_reminder:2026-12-01:1",
                        "flow": "intake",
                        "kind": "intake_reminder",
                        "recipient": OTHER,
                        "due_at": "2026-12-01T09:00:00+03:30",
                        "window": "10:00-18:00",
                        "state": "sending",
                        "attempts": 1,
                        "first_attempt_at": "2026-12-01T11:49:00+03:30",
                        "last_attempt_at": "2026-12-01T11:49:00+03:30",
                        "sent_at": None,
                        "message_id": None,
                        "channel_id": None,
                        "ref": f"nabat-reminder/{SPRINT}:{OTHER}:intake_reminder:2026-12-01:1",
                        "skip_reason": None,
                        "last_error": None,
                    }
                ],
            },
        )

        self.sweep_ok(T2)

        entry = next(iter(self.entries().values()))
        self.assertEqual(entry["state"], "sent")
        self.assertEqual(entry["attempts"], 2)
        self.assertEqual(len(self.dm_history(OTHER)), 1)


class ReadySkipTest(SchedulerHarness):
    def test_a_developer_who_becomes_ready_loses_remaining_intake_reminders(self):
        self.seed(OTHER, [self.task(OTHER, state="drafting")])
        self.sweep_ok(T2)
        self.assertEqual(len(self.dm_history(OTHER)), 1)

        metadata, _body = self.read_draft(SPRINT, OTHER)
        metadata["tasks"][0]["state"] = "ready"
        metadata["state"], metadata["state_reason"] = model.derive_state(
            metadata["tasks"]
        )
        self.write_draft(SPRINT, OTHER, metadata)
        self.ok(
            "capacity",
            "compute",
            "--sprint",
            SPRINT,
            "--developer",
            OTHER,
            "--actor",
            OTHER,
            env=self.env(),
        )
        self.ok(
            "submit",
            "--sprint",
            SPRINT,
            "--developer",
            OTHER,
            "--actor",
            OTHER,
            env=self.env(),
        )

        self.sweep_ok(T1)

        entries = self.entries()
        t1 = entries[f"{SPRINT}:{OTHER}:intake_reminder:2026-12-02:1"]
        self.assertEqual(t1["state"], "skipped")
        self.assertEqual(t1["skip_reason"], "ready")
        self.assertEqual(len(self.dm_history(OTHER)), 1)


class ZeroTaskTest(SchedulerHarness):
    def test_a_zero_task_sprint_sends_no_intake_reminder_or_escalation(self):
        self.seed_no_tasks(OTHER)

        self.sweep_ok(T2)
        self.sweep_ok(T1)
        self.sweep_ok(DAY1)
        self.sweep_ok(DAY2)

        self.assertEqual(self.history(), [])
        self.assertFalse(self.ledger_path().exists())


class EscalationTest(SchedulerHarness):
    def test_day2_escalation_is_one_dm_that_separates_both_groups(self):
        self.seed(DEVELOPER, [self.task(DEVELOPER)])
        self.seed(OTHER, [self.task(OTHER, state="drafting")])
        # Open the primary batch at the T-1 fallback, without posting a report.
        self.open_primary_batch()

        self.sweep_ok(DAY2)
        self.sweep_ok("2026-12-06T12:00:00+03:30")

        escalations = [
            post
            for post in self.dm_history(ADMIN)
            if "ارجاع روز دوم" in post["message"]
        ]
        self.assertEqual(len(escalations), 1, self.dm_history(ADMIN))
        message = escalations[0]["message"]
        self.assertIn("بدون ارسال", message)
        self.assertIn(OTHER, message)
        self.assertIn("در انتظار تأیید", message)
        self.assertIn(DEVELOPER, message)
        self.assertIn("در کانال تیم منتشر نشد", message)

        # The sweep never decides: the batch is still undecided.
        record = frontmatter.loads(
            (self.sprint_root / SPRINT / "planning" / "manager-review.md").read_text(
                encoding="utf-8"
            )
        ).metadata
        self.assertIsNone(record["batches"][0]["decision"])

        # No reminder ever reaches the team/management channel.
        self.assertEqual(self.team_posts(), [])


class FeatureGateTest(SchedulerHarness):
    def test_dry_run_sends_nothing_and_writes_nothing(self):
        self.seed(OTHER, [self.task(OTHER, state="drafting")])
        self.feature_mode("dry_run")

        payload = self.sweep_ok(T2)

        self.assertEqual(payload["code"], "DRY_RUN")
        self.assertIs(payload["dry_run"], True)
        self.assertEqual(self.history(), [])
        self.assertFalse(self.ledger_path().exists())
        self.assertFalse(
            (self.sprint_root / ".locks" / "scheduler.lock").exists()
        )

    def test_feature_off_refuses_and_sends_nothing(self):
        self.seed(OTHER, [self.task(OTHER, state="drafting")])
        self.feature_mode("off")

        payload = self.payload(self.sweep(T2), 2)

        self.assertEqual(payload["code"], "FEATURE_DISABLED")
        self.assertIs(payload["ok"], False)
        self.assertEqual(self.history(), [])
        self.assertFalse(self.ledger_path().exists())

    def test_the_dry_run_flag_plans_without_writing(self):
        self.seed(OTHER, [self.task(OTHER, state="drafting")])

        payload = self.sweep_ok(T2, "--dry-run")

        self.assertEqual(payload["code"], "DRY_RUN")
        self.assertEqual(payload["data"]["counts"]["planned"], 1)
        self.assertEqual(self.history(), [])
        self.assertFalse(self.ledger_path().exists())


class PendingExpiryTest(SchedulerHarness):
    def test_an_expired_question_is_reasked_once(self):
        self.seed(OTHER, [self.task(OTHER, state="drafting")])
        metadata, _body = self.read_draft(SPRINT, OTHER)
        metadata["pending"] = {
            "action": "intake_question",
            "task_id": f"{OTHER}-T1",
            "field": "cause",
            "question": "Why does this work matter?",
            "proposal": {
                "title": None,
                "cause": None,
                "proposed_solution": None,
                "acceptance_criteria": [],
                "hours_needed": None,
            },
            "attempts": 1,
            "asked_at": "2026-12-01T10:00:00+03:30",
            "expires_at": "2026-12-02T10:00:00+03:30",
        }
        self.write_draft(SPRINT, OTHER, metadata)

        self.sweep_ok(T1)
        entries = self.entries()
        pending = [
            entry for entry in entries.values() if entry["kind"] == "pending_expiry"
        ]
        self.assertEqual(len(pending), 1, entries)
        self.assertEqual(pending[0]["state"], "sent")
        posts = [
            post
            for post in self.dm_history(OTHER)
            if "منقضی شد" in post["message"]
        ]
        self.assertEqual(len(posts), 1)

        self.sweep_ok(T1)
        posts = [
            post
            for post in self.dm_history(OTHER)
            if "منقضی شد" in post["message"]
        ]
        self.assertEqual(len(posts), 1)


class NightlyNudgeTest(SchedulerHarness):
    def test_the_0005_awaiting_consent_nudge_is_allowed_outside_the_window(self):
        self.seed(DEVELOPER, [self.task(DEVELOPER)])
        self.open_primary_batch()

        # Alice's window is 08:00-19:00; 00:05 is outside it, and this is the
        # one message allowed outside a preferred window.
        self.sweep_ok("2026-12-06T00:05:00+03:30")

        admin_posts = self.dm_history(ADMIN)
        self.assertEqual(len(admin_posts), 1, admin_posts)
        self.assertIn("در انتظار بازبینی", admin_posts[0]["message"])
        entries = self.entries()
        nudge = entries[f"{SPRINT}:{ADMIN}:awaiting_consent:2026-12-06:0005"]
        self.assertEqual(nudge["state"], "sent")
        self.assertEqual(nudge["window"], "outside")
        self.assertEqual(self.team_posts(), [])


class ProposalRowTest(SchedulerHarness):
    """The daily-report row escalates after one full working day, no deadline."""

    def seed_proposal(self, opened_at: str) -> None:
        record = {
            "schema_version": 1,
            "sprint": SPRINT,
            "sprint_number": 12,
            "timezone": "Asia/Tehran",
            "primary_report": None,
            "batches": [
                {
                    "review_id": "Sprint-12:jane.doe:R1",
                    "developer": DEVELOPER,
                    "kind": "adhoc",
                    "decision": None,
                    "opened_at": opened_at,
                    "tasks": [{"id": "jane.doe-T1", "hours": 4}],
                }
            ],
            "report_log": [],
            "created_at": opened_at,
            "updated_at": opened_at,
        }
        path = self.sprint_root / SPRINT / "planning" / "manager-review.md"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            "---\n"
            + yaml.safe_dump(record, sort_keys=False, allow_unicode=True)
            + "---\n",
            encoding="utf-8",
        )

    def row(self, now: str) -> dict:
        payload = self.ok(
            "review", "show", "--sprint", SPRINT, "--now", now, env=self.env()
        )
        proposals = payload["data"]["proposals"]
        self.assertEqual(len(proposals), 1, proposals)
        return proposals[0]

    def test_escalates_only_after_one_full_working_day(self):
        self.seed_proposal("2026-12-07T10:00:00+03:30")
        same_day = self.row("2026-12-07T17:00:00+03:30")
        self.assertEqual(same_day["working_days"], 0)
        self.assertFalse(same_day["escalated"])
        self.assertEqual(same_day["close_date"], "2026-12-15")

        next_day = self.row("2026-12-08T09:00:00+03:30")
        self.assertEqual(next_day["working_days"], 1)
        self.assertIs(next_day["escalated"], True)
        self.assertEqual(next_day["hours"], 4)
        self.assertEqual(next_day["task_ids"], ["jane.doe-T1"])


class AdhocNudgeTest(SchedulerHarness):
    def proposal(self, now: str = "2026-12-07T10:00:00+03:30"):
        payload = self.payload(
            self.vault_cli(
                "adhoc",
                "request",
                "--sprint",
                SPRINT,
                "--developer",
                DEVELOPER,
                "--actor",
                DEVELOPER,
                "--title",
                "Handle an urgent customer request",
                "--cause",
                "A customer needs this during the sprint.",
                "--proposed-solution",
                "Do the work now and ship it.",
                "--criterion",
                "The request is handled.",
                "--hours",
                "4",
                "--now",
                now,
                "--no-send",
                env=self.env(),
            ),
            0,
        )
        self.assertIs(payload["ok"], True, payload)
        return payload

    def adhoc_rows(self) -> list[dict]:
        return [
            entry
            for entry in self.entries().values()
            if entry["kind"] == "awaiting_consent"
            and entry["sequence"] in ("0005", "0900", "1700")
        ]

    def test_no_0005_adhoc_ping_is_emitted(self):
        self.proposal()

        self.sweep_ok("2026-12-08T00:05:00+03:30")

        self.assertEqual(self.adhoc_rows(), [])
        self.assertEqual(self.dm_history(ADMIN), [])

    def test_each_nudge_is_ledgered_once_per_slot(self):
        self.proposal()

        self.sweep_ok("2026-12-07T12:00:00+03:30")
        rows = self.adhoc_rows()
        self.assertEqual([entry["sequence"] for entry in rows], ["0900"])
        self.assertEqual(rows[0]["state"], "sent")
        self.assertEqual(len(self.dm_history(ADMIN)), 1)

        self.sweep_ok("2026-12-07T12:10:00+03:30")
        self.assertEqual(len(self.dm_history(ADMIN)), 1)

        self.sweep_ok("2026-12-07T17:00:00+03:30")
        rows = self.adhoc_rows()
        self.assertEqual(sorted(entry["sequence"] for entry in rows), ["0900", "1700"])
        self.assertEqual(len(self.dm_history(ADMIN)), 2)

    def test_after_one_working_day_the_next_nudge_names_it_escalated(self):
        self.proposal()

        self.sweep_ok("2026-12-08T09:00:00+03:30")

        messages = [entry["message"] for entry in self.dm_history(ADMIN)]
        self.assertTrue(any("بیش از یک روز کاری" in text for text in messages), messages)
        self.assertTrue(any("ارجاع‌شده" in text for text in messages), messages)

    def test_the_last_working_day_warns_the_developer_once(self):
        self.proposal()

        self.sweep_ok("2026-12-15T09:00:00+03:30")

        warnings = [
            entry
            for entry in self.entries().values()
            if entry["kind"] == "review_expiry_warning"
        ]
        self.assertEqual(len(warnings), 1)
        self.assertEqual(warnings[0]["recipient"], DEVELOPER)
        self.assertEqual(warnings[0]["state"], "sent")
        messages = [entry["message"] for entry in self.dm_history(DEVELOPER)]
        self.assertTrue(
            any(
                "آخرین روز کاری" in text
                and "2026-12-15" in text
                and f"{DEVELOPER}-T1" in text
                for text in messages
            ),
            messages,
        )
        self.assertTrue(any("4 ساعت" in text for text in messages), messages)
        self.assertFalse(any("۴ ساعت" in text for text in messages), messages)

        self.sweep_ok("2026-12-15T12:00:00+03:30")
        self.assertEqual(len(self.dm_history(DEVELOPER)), 1)


class ProvisionalTest(SchedulerHarness):
    def test_a_provisional_sprint_nudges_admins_once_per_day(self):
        self.seed_provisional()

        self.sweep_ok(T2)
        self.sweep_ok(T2)

        admin_posts = [
            post
            for post in self.dm_history(ADMIN)
            if "Sprint-99" in post["message"] and "ثبت نشده" in post["message"]
        ]
        self.assertEqual(len(admin_posts), 1, self.dm_history(ADMIN))
        ledger = yaml.safe_load(
            (
                self.sprint_root / "Sprint-99" / "planning" / "notifications.yaml"
            ).read_text(encoding="utf-8")
        )
        self.assertEqual(len(ledger["entries"]), 1)
        self.assertEqual(ledger["entries"][0]["state"], "sent")
        self.assertEqual(self.team_posts(), [])


class GlobalLockTest(SchedulerHarness):
    def test_a_held_sweep_lock_exits_without_sending(self):
        self.seed(OTHER, [self.task(OTHER, state="drafting")])
        record = self.sprint_root / ".locks" / "scheduler"
        held = locking.lock_for(record, timeout=0)
        held.acquire()
        try:
            payload = self.sweep_ok(T2)
        finally:
            held.release()

        self.assertIs(payload["data"]["locked"], True)
        self.assertEqual(payload["data"]["counts"]["sent"], 0)
        self.assertEqual(self.history(), [])
        self.assertFalse(self.ledger_path().exists())
