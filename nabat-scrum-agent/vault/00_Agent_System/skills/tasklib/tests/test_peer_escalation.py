"""Peer deadlines, reminders, escalation, and manager decisions through the CLI.

The peer request never becomes a Task until the target accepts or a manager
overrides a missed deadline. A missed deadline is escalated by the reminder
sweep to every admin, privately. Override creates an approved task with manager
consent but never overload consent; extend moves the deadline once; cancel
closes the request; a decline cannot be overridden.

Every test drives ``tasklib/cli.py`` as a subprocess against a throwaway vault
with a fake Mattermost transport and asserts the JSON envelope, the exit code,
the Draft files, the notification ledger, and the DM history.
"""

from __future__ import annotations

import json
from pathlib import Path

import yaml

from .support import CliTestCase

DEVELOPER = "jane.doe"
TARGET = "john.smith"
ADMIN = "alice.admin"
SPRINT = "Sprint-12"
NOW = "2026-12-05T11:00:00+03:30"  # Saturday, inside John's 10:00-18:00 window
DEADLINE = "2026-12-06T18:00:00+03:30"  # close of Sunday's target window
TITLE = "Ship the peer widget"
CAUSE = "A peer must be able to hand work over without changing their own plan."
SOLUTION = "Propose it in the creator's Draft and let the target accept."
CRITERION = "The request never counts against the creator."
MANAGEMENT_CHANNEL = "channel-management"


class PeerEscalationHarness(CliTestCase):
    def setUp(self):
        super().setUp()
        self.write_team_mapping()
        self.write_registry()
        self.write_root_config()
        self.make_live()
        self.fixture_path = self.root / "mattermost-fixture.json"
        self.jira_path = self.root / "jira-fixture.json"
        self.fixture()
        self.jira_fixture()

    # ── Fixtures ────────────────────────────────────────────────────────────

    def write_root_config(self):
        data = {
            "config_version": 2,
            "nabat": {
                "sprint": {"timezone": "Asia/Tehran"},
                "jira": {"project_keys": ["NAB"]},
            },
        }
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
            "dm_posts": [],
        }
        document.update(overrides)
        self.fixture_path.write_text(json.dumps(document), encoding="utf-8")
        return self.fixture_path

    def jira_fixture(self, *, issues=None, unavailable=False):
        document = {
            "issues": issues or [],
            "total": len(issues or []),
            "unavailable": unavailable,
        }
        self.jira_path.write_text(json.dumps(document), encoding="utf-8")
        return self.jira_path

    def env(self, **overrides):
        values = {
            "TASK_MATTERMOST_FIXTURE": str(self.fixture_path),
            "TASK_JIRA_FIXTURE": str(self.jira_path),
            "MM_ADMIN_USERS": ADMIN,
        }
        values.update(overrides)
        return values

    def history(self):
        path = Path(str(self.fixture_path.with_suffix(".sent.json")))
        if not path.is_file():
            return []
        return json.loads(path.read_text(encoding="utf-8"))

    def dm_history(self, recipient=None):
        return [
            record
            for record in self.history()
            if record.get("recipient")
            and (recipient is None or record.get("recipient") == recipient)
        ]

    def team_posts(self):
        return [
            record
            for record in self.history()
            if record.get("channel_id") == MANAGEMENT_CHANNEL
        ]

    def ledger(self):
        path = self.sprint_root / SPRINT / "planning" / "notifications.yaml"
        return yaml.safe_load(path.read_text(encoding="utf-8"))

    def entries(self):
        return {entry["key"]: entry for entry in self.ledger()["entries"]}

    # ── Seeding ─────────────────────────────────────────────────────────────

    def init_draft(self, developer, sprint=SPRINT):
        return self.ok(
            "draft", "init", "--sprint", sprint, "--actor", developer, env=self.env()
        )

    def add_task(self, developer, *, title, hours, sprint=SPRINT):
        return self.ok(
            "task",
            "add",
            "--sprint",
            sprint,
            "--developer",
            developer,
            "--title",
            title,
            "--cause",
            "Some work matters.",
            "--proposed-solution",
            "Do it carefully.",
            "--criterion",
            "It works.",
            "--hours",
            str(hours),
            "--actor",
            developer,
            env=self.env(),
        )

    def seed_target(self, hours=6):
        self.init_draft(TARGET)
        self.add_task(TARGET, title="Existing target work", hours=hours)
        self.ok(
            "capacity",
            "compute",
            "--sprint",
            SPRINT,
            "--developer",
            TARGET,
            "--actor",
            TARGET,
            env=self.env(),
        )

    def create_request(self, *, target=TARGET, title=TITLE, hours="4", now=NOW):
        return self.ok(
            "request",
            "create",
            "--sprint",
            SPRINT,
            "--developer",
            DEVELOPER,
            "--target",
            target,
            "--title",
            title,
            "--cause",
            CAUSE,
            "--proposed-solution",
            SOLUTION,
            "--criterion",
            CRITERION,
            "--hours",
            str(hours),
            "--actor",
            DEVELOPER,
            "--now",
            now,
            env=self.env(),
        )

    def sweep(self, now, *extra, env=None):
        return self.vault_cli(
            "scheduler", "sweep", "--now", now, *extra, env=env or self.env()
        )

    def sweep_ok(self, now, *extra, env=None):
        payload = self.payload(self.sweep(now, *extra, env=env), 0)
        self.assertIs(payload["ok"], True, payload)
        return payload

    def request(self, request_id="jane.doe-R1", sprint=SPRINT):
        metadata, _body = self.read_draft(sprint, DEVELOPER)
        for item in metadata.get("requests") or []:
            if item.get("id") == request_id:
                return item
        raise AssertionError(f"request {request_id} not found in the creator Draft")

    def target_task(self, task_id="john.smith-T2"):
        metadata, _body = self.read_draft(SPRINT, TARGET)
        for item in metadata.get("tasks") or []:
            if item.get("id") == task_id:
                return item
        raise AssertionError(f"task {task_id} not found in the target Draft")

    def manager(self, verb, *extra, admin=ADMIN, env=None):
        return self.ok(
            "request",
            verb,
            "--sprint",
            SPRINT,
            "--admin",
            admin,
            *extra,
            env=env or self.env(),
        )

    def escalate(self):
        """Drive the deadline sweep that escalates the request to admins."""
        self.sweep_ok(DEADLINE)
        self.assertEqual(self.request()["state"], "escalated")


# ── Reminders ───────────────────────────────────────────────────────────────


class DeadlineReminderTest(PeerEscalationHarness):
    def test_target_reminder_is_sent_at_0900_on_the_deadline_day(self):
        self.init_draft(DEVELOPER)
        self.seed_target(6)
        self.create_request()

        # 09:00 is before John's 10:00 window: the first sweep inside it sends.
        self.sweep_ok("2026-12-06T09:00:00+03:30")
        self.assertEqual(len(self.dm_history(TARGET)), 1)  # only the original request
        self.assertNotIn(
            f"{SPRINT}:{TARGET}:peer_deadline:2026-12-06:jane.doe-R1", self.entries()
        )

        self.sweep_ok("2026-12-06T12:00:00+03:30")
        posts = self.dm_history(TARGET)
        self.assertEqual(len(posts), 2, posts)
        self.assertIn("deadline", posts[-1]["message"])
        self.assertIn("jane.doe-R1", posts[-1]["message"])
        self.assertIn(DEADLINE[:10], posts[-1]["message"])

        entries = self.entries()
        reminder = entries[f"{SPRINT}:{TARGET}:peer_deadline:2026-12-06:jane.doe-R1"]
        self.assertEqual(reminder["state"], "sent")
        self.assertEqual(reminder["flow"], "peer")
        self.assertEqual(self.request()["state"], "pending_target")
        self.assertEqual(self.request()["deadline_at"], DEADLINE)
        self.assertEqual(self.team_posts(), [])

    def test_no_deadline_reminder_after_the_target_responded(self):
        self.init_draft(DEVELOPER)
        self.seed_target(6)
        self.create_request()
        self.ok(
            "request",
            "accept",
            "--sprint",
            SPRINT,
            "--request-id",
            "jane.doe-R1",
            "--actor",
            TARGET,
            "--now",
            "2026-12-05T12:00:00+03:30",
            env=self.env(),
        )

        self.sweep_ok("2026-12-06T12:00:00+03:30")

        self.assertNotIn(
            f"{SPRINT}:{TARGET}:peer_deadline:2026-12-06:jane.doe-R1", self.entries()
        )
        self.assertEqual(self.request()["state"], "target_accepted")

    def test_creator_counter_reminder_is_sent_on_the_counter_deadline_day(self):
        self.init_draft(DEVELOPER)
        self.seed_target(6)
        self.create_request()
        self.ok(
            "request",
            "counter",
            "--sprint",
            SPRINT,
            "--request-id",
            "jane.doe-R1",
            "--hours",
            "6",
            "--actor",
            TARGET,
            "--now",
            "2026-12-05T12:00:00+03:30",
            env=self.env(),
        )

        self.sweep_ok("2026-12-06T09:00:00+03:30")

        posts = [
            post
            for post in self.dm_history(DEVELOPER)
            if ":peer_counter_deadline:" in post["message"]
        ]
        self.assertEqual(len(posts), 1, posts)
        self.assertIn("request accept-counter", posts[-1]["message"])
        self.assertIn("2026-12-06", posts[-1]["message"])

        entries = self.entries()
        reminder = entries[f"{SPRINT}:{DEVELOPER}:peer_counter_deadline:2026-12-06:jane.doe-R1"]
        self.assertEqual(reminder["state"], "sent")
        self.assertEqual(self.request()["state"], "target_countered")
        self.assertEqual(self.team_posts(), [])


class EscalationTest(PeerEscalationHarness):
    def test_missed_deadline_escalates_privately_with_the_capacity_snapshot(self):
        self.init_draft(DEVELOPER)
        self.seed_target(6)
        self.create_request()

        payload = self.sweep_ok(DEADLINE)

        request = self.request()
        self.assertEqual(request["state"], "escalated")
        self.assertIsNotNone(request["escalated_at"])

        sprint = next(
            item for item in payload["data"]["sprints"] if item["sprint"] == SPRINT
        )
        self.assertEqual(
            [item["request_id"] for item in sprint["escalated"]], ["jane.doe-R1"]
        )

        posts = [
            post
            for post in self.dm_history(ADMIN)
            if ":peer_escalation:" in post["message"]
        ]
        self.assertEqual(len(posts), 1, posts)
        message = posts[0]["message"]
        self.assertIn("درخواست همتا", message)
        self.assertIn("jane.doe-R1", message)
        self.assertIn("6h", message)
        self.assertIn("72h", message)
        self.assertIn("request override", message)
        self.assertIn("request extend", message)
        self.assertIn("request cancel", message)
        self.assertIn("خصوصی", message)
        self.assertEqual(self.team_posts(), [])

        entries = self.entries()
        reminder = entries[f"{SPRINT}:{ADMIN}:peer_escalation:2026-12-06:jane.doe-R1"]
        self.assertEqual(reminder["state"], "sent")

        # Idempotent: a second sweep never sends a second escalation or rewrites it.
        revision = request["escalated_at"]
        self.sweep_ok(DEADLINE)
        self.assertEqual(self.request()["escalated_at"], revision)
        self.assertEqual(
            [
                post
                for post in self.dm_history(ADMIN)
                if ":peer_escalation:" in post["message"]
            ],
            posts,
        )

    def test_a_closed_sprint_does_not_escalate(self):
        self.init_draft(DEVELOPER)
        self.seed_target(6)
        self.create_request()
        self.write_registry(
            [
                {
                    "number": 12,
                    "name": SPRINT,
                    "goal": "Closed",
                    "start_date": "2026-12-05",
                    "end_date": "2026-12-16",
                    "status": "completed",
                    "method": "scrum",
                }
            ]
        )

        self.sweep_ok("2026-12-17T09:00:00+03:30")

        self.assertEqual(self.request()["state"], "pending_target")
        self.assertEqual(self.dm_history(ADMIN), [])

    def test_a_dry_run_plans_the_escalation_without_writing_or_sending(self):
        self.init_draft(DEVELOPER)
        self.seed_target(6)
        self.create_request()

        payload = self.sweep_ok(DEADLINE, "--dry-run")

        self.assertEqual(payload["code"], "DRY_RUN")
        self.assertEqual(self.request()["state"], "pending_target")
        sprint = next(
            item for item in payload["data"]["sprints"] if item["sprint"] == SPRINT
        )
        self.assertEqual(
            [item["request_id"] for item in sprint["escalated"]], ["jane.doe-R1"]
        )
        self.assertEqual(self.dm_history(ADMIN), [])
        self.assertFalse(
            any(
                entry["kind"] == "peer_escalation"
                for entry in self.entries().values()
            )
        )


# ── Manager override ────────────────────────────────────────────────────────


class OverrideTest(PeerEscalationHarness):
    def test_override_creates_an_approved_task_with_manager_consent(self):
        self.init_draft(DEVELOPER)
        self.seed_target(6)
        self.create_request()
        self.escalate()

        payload = self.manager(
            "override",
            "--request-id",
            "jane.doe-R1",
            "--reason",
            "Deadline passed and the work is urgent",
        )

        task = self.target_task("john.smith-T2")
        self.assertEqual(task["origin"], "peer-assigned")
        self.assertEqual(task["state"], "approved")
        self.assertEqual(task["peer_request_id"], "jane.doe-R1")
        self.assertIs(task["peer_override"], True)
        self.assertEqual(task["override_by"], ADMIN)
        self.assertIsNotNone(task["override_at"])
        self.assertEqual(task["override_reason"], "Deadline passed and the work is urgent")
        self.assertEqual(task["manager_consent"], "approved")
        self.assertEqual(task["manager_consent_by"], ADMIN)
        self.assertEqual(task["consent_source"], "peer_override")
        self.assertEqual(task["hours_needed"], 4)
        self.assertIsNone(task["peer_accepted_by"])

        request = self.request()
        self.assertEqual(request["state"], "overridden")
        self.assertEqual(request["task_id"], "john.smith-T2")
        self.assertEqual(request["override"]["by"], ADMIN)
        self.assertEqual(request["manager_consent"], "approved")
        self.assertIsNone(payload["data"]["gate"])

        target_metadata, _body = self.read_draft(SPRINT, TARGET)
        self.assertEqual(target_metadata["planned_hours"], 10)

        notices = [
            post
            for post in self.dm_history(TARGET)
            if "تصمیم جایگزین مدیر" in post["message"]
        ]
        self.assertEqual(len(notices), 1, notices)
        message = notices[0]["message"]
        self.assertIn("Deadline passed and the work is urgent", message)
        self.assertIn("ساعت: 4h", message)
        self.assertIn("برنامه‌ریزی‌شده 10h / ظرفیت 72h", message)
        self.assertIn("تأیید اضافه‌بار", message)
        self.assertEqual(self.team_posts(), [])

    def test_override_still_requires_overload_consent(self):
        self.init_draft(DEVELOPER)
        self.seed_target(70)
        self.create_request(hours="6")
        self.escalate()

        payload = self.manager(
            "override",
            "--request-id",
            "jane.doe-R1",
            "--reason",
            "Urgent work after the deadline",
        )
        self.assertEqual(payload["data"]["gate"]["reason"], "overload_consent_required")

        task = self.target_task("john.smith-T2")
        self.assertEqual(task["state"], "approved")
        self.assertEqual(task["manager_consent"], "approved")
        self.assertEqual(task["jira"]["gate_reason"], "overload_consent_required")
        self.assertEqual(task["jira"]["write_status"], "gated")

        target_metadata, _body = self.read_draft(SPRINT, TARGET)
        self.assertIs(target_metadata["overload_consent"]["consented"], False)
        self.assertEqual(target_metadata["planned_hours"], 76)

        # The target never consented, so the manager reduces or cancels the work.
        self.ok(
            "task",
            "edit",
            "--sprint",
            SPRINT,
            "--developer",
            TARGET,
            "--task-id",
            "john.smith-T2",
            "--field",
            "hours_needed",
            "--value",
            "2",
            "--actor",
            ADMIN,
            env=self.env(),
        )
        self.assertEqual(self.target_task("john.smith-T2")["hours_needed"], 2)

        notice = [
            post
            for post in self.dm_history(TARGET)
            if "تصمیم جایگزین مدیر" in post["message"]
        ][0]["message"]
        self.assertIn("فراتر می‌برد", notice)
        self.assertIn("اضافه‌بار را تأیید", notice)

    def test_override_is_not_allowed_on_a_decline(self):
        self.init_draft(DEVELOPER)
        self.seed_target(6)
        self.create_request()
        self.ok(
            "request",
            "decline",
            "--sprint",
            SPRINT,
            "--request-id",
            "jane.doe-R1",
            "--reason-code",
            "capacity",
            "--actor",
            TARGET,
            "--now",
            "2026-12-05T12:00:00+03:30",
            env=self.env(),
        )

        payload = self.fail(
            "ALREADY_DECIDED",
            "request",
            "override",
            "--sprint",
            SPRINT,
            "--admin",
            ADMIN,
            "--request-id",
            "jane.doe-R1",
            "--reason",
            "Try anyway",
            env=self.env(),
        )
        self.assertIn("تسک واگذارشده", payload["message"])
        target_metadata, _body = self.read_draft(SPRINT, TARGET)
        self.assertEqual(len(target_metadata["tasks"]), 1)

    def test_first_valid_manager_action_wins(self):
        self.init_draft(DEVELOPER)
        self.seed_target(6)
        self.create_request()
        self.escalate()
        self.manager(
            "override",
            "--request-id",
            "jane.doe-R1",
            "--reason",
            "First decision",
        )

        for verb, extra in (
            ("override", ("--reason", "Second decision")),
            ("extend", ()),
            ("cancel", ("--reason", "Second decision")),
        ):
            self.fail(
                "ALREADY_DECIDED",
                "request",
                verb,
                "--sprint",
                SPRINT,
                "--admin",
                ADMIN,
                "--request-id",
                "jane.doe-R1",
                *extra,
                env=self.env(),
            )

        target_metadata, _body = self.read_draft(SPRINT, TARGET)
        self.assertEqual(
            [task["id"] for task in target_metadata["tasks"]],
            ["john.smith-T1", "john.smith-T2"],
        )
        self.assertEqual(self.request()["state"], "overridden")

    def test_only_an_admin_may_override(self):
        self.init_draft(DEVELOPER)
        self.seed_target(6)
        self.create_request()
        self.escalate()

        self.fail(
            "UNAUTHORIZED",
            "request",
            "override",
            "--sprint",
            SPRINT,
            "--admin",
            TARGET,
            "--request-id",
            "jane.doe-R1",
            "--reason",
            "Not my decision",
            env=self.env(),
        )
        target_metadata, _body = self.read_draft(SPRINT, TARGET)
        self.assertEqual(len(target_metadata["tasks"]), 1)

    def test_the_creator_admin_decides_their_own_escalated_request_and_it_is_marked(self):
        self.init_draft(DEVELOPER)
        self.seed_target(6)
        self.create_request()
        self.escalate()

        payload = self.ok(
            "request",
            "override",
            "--sprint",
            SPRINT,
            "--admin",
            DEVELOPER,
            "--request-id",
            "jane.doe-R1",
            "--reason",
            "My own request, nobody else online",
            env=self.env(MM_ADMIN_USERS=f"{ADMIN},{DEVELOPER}"),
        )
        self.assertIs(payload["data"]["self_decided"], True)
        self.assertEqual(payload["data"]["conflict_roles"], ["creator"])

        request = self.request()
        self.assertEqual(request["state"], "overridden")
        self.assertIs(request["self_decided"], True)
        self.assertEqual(request["conflict_roles"], ["creator"])
        self.assertTrue(request["self_decided_at"])

        task = self.target_task()
        self.assertIs(task["self_decided"], True)
        self.assertEqual(task["conflict_roles"], ["creator"])
        self.assertEqual(task["consent_source"], "peer_override")

        metadata, _body = self.read_draft(SPRINT, DEVELOPER)
        actions = [entry["action"] for entry in metadata["audit"]]
        self.assertIn("request.overridden", actions)
        self.assertIn("request.self_decided", actions)
        self.assertEqual(actions.count("request.self_decided"), 1)

        posts = self.dm_history(TARGET)
        self.assertEqual(len(posts), 2, posts)
        self.assertIn("طرف‌های همین درخواست", posts[-1]["message"])
        self.assertEqual(self.team_posts(), [])

    def test_a_single_admin_creator_decides_instead_of_deadlocking(self):
        self.init_draft(DEVELOPER)
        self.seed_target(6)
        self.create_request()
        self.escalate()

        payload = self.ok(
            "request",
            "override",
            "--sprint",
            SPRINT,
            "--admin",
            DEVELOPER,
            "--request-id",
            "jane.doe-R1",
            "--reason",
            "Sole admin creator",
            env=self.env(MM_ADMIN_USERS=DEVELOPER),
        )
        self.assertIs(payload["data"]["self_decided"], True)
        self.assertEqual(self.request()["state"], "overridden")

    def test_the_target_admin_decides_their_own_escalated_request_without_a_dm(self):
        self.init_draft(DEVELOPER)
        self.seed_target(6)
        self.create_request()
        self.escalate()
        before = len(self.dm_history(TARGET))

        payload = self.ok(
            "request",
            "cancel",
            "--sprint",
            SPRINT,
            "--admin",
            TARGET,
            "--request-id",
            "jane.doe-R1",
            "--reason",
            "I am the target and the only decider",
            env=self.env(MM_ADMIN_USERS=TARGET),
        )
        self.assertIs(payload["data"]["self_decided"], True)
        self.assertEqual(payload["data"]["conflict_roles"], ["target"])
        request = self.request()
        self.assertEqual(request["state"], "cancelled")
        self.assertIs(request["self_decided"], True)
        self.assertEqual(request["conflict_roles"], ["target"])
        self.assertEqual(len(self.dm_history(TARGET)), before)
        self.assertEqual(self.team_posts(), [])

    def test_a_party_may_extend_their_own_escalated_request(self):
        self.init_draft(DEVELOPER)
        self.seed_target(6)
        self.create_request()
        self.escalate()

        payload = self.ok(
            "request",
            "extend",
            "--sprint",
            SPRINT,
            "--admin",
            DEVELOPER,
            "--request-id",
            "jane.doe-R1",
            env=self.env(MM_ADMIN_USERS=f"{ADMIN},{DEVELOPER}"),
        )
        self.assertIs(payload["data"]["self_decided"], True)
        request = self.request()
        self.assertEqual(request["state"], "pending_target")
        self.assertIs(request["self_decided"], True)
        self.assertEqual(request["conflict_roles"], ["creator"])

    def test_the_daily_digest_carries_one_line_per_self_decided_request(self):
        self.init_draft(DEVELOPER)
        self.seed_target(6)
        self.create_request()
        self.escalate()
        self.ok(
            "request",
            "override",
            "--sprint",
            SPRINT,
            "--admin",
            DEVELOPER,
            "--request-id",
            "jane.doe-R1",
            "--reason",
            "My own request",
            env=self.env(MM_ADMIN_USERS=f"{ADMIN},{DEVELOPER}"),
        )
        metadata, _body = self.read_draft(SPRINT, DEVELOPER)
        entry = next(
            item for item in metadata["audit"] if item["action"] == "request.self_decided"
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
            env=self.env(),
        )
        rows = payload["data"]["self_decisions"]
        self.assertEqual(len(rows), 1, rows)
        self.assertEqual(rows[0]["kind"], "peer")
        self.assertEqual(rows[0]["subject"], "jane.doe-R1")
        self.assertEqual(rows[0]["creator"], DEVELOPER)
        self.assertEqual(rows[0]["target"], TARGET)
        self.assertEqual(rows[0]["role"], "creator")
        self.assertIn("جایگزینی", rows[0]["line"])
        self.assertIn("سازنده", rows[0]["line"])

    def test_override_is_refused_before_the_deadline(self):
        self.init_draft(DEVELOPER)
        self.seed_target(6)
        self.create_request()

        self.fail(
            "REQUEST_NOT_ESCALATED",
            "request",
            "override",
            "--sprint",
            SPRINT,
            "--admin",
            ADMIN,
            "--request-id",
            "jane.doe-R1",
            "--reason",
            "Too early",
            env=self.env(),
        )

    def test_a_question_does_not_answer_or_move_the_deadline(self):
        self.init_draft(DEVELOPER)
        self.seed_target(6)
        self.create_request()

        payload = self.ok(
            "request",
            "question",
            "--sprint",
            SPRINT,
            "--request-id",
            "jane.doe-R1",
            "--question",
            "Which widget version should this target?",
            "--actor",
            TARGET,
            "--now",
            "2026-12-05T12:00:00+03:30",
            env=self.env(),
        )
        self.assertEqual(payload["data"]["deadline_at"], DEADLINE)
        self.assertEqual(self.request()["state"], "pending_target")
        self.assertEqual(self.request()["deadline_at"], DEADLINE)
        self.assertIn("Which widget version", self.request()["question"]["text"])

        relayed = [
            post
            for post in self.dm_history(DEVELOPER)
            if "پرسش روی درخواست همتا" in post["message"]
        ]
        self.assertEqual(len(relayed), 1, relayed)
        self.assertIn(DEADLINE[:10], relayed[0]["message"])

        # The question did not stop the deadline from escalating later.
        self.sweep_ok(DEADLINE)
        self.assertEqual(self.request()["state"], "escalated")


class ExtendAndCancelTest(PeerEscalationHarness):
    def test_extend_moves_the_deadline_one_working_day_once_and_reminds_again(self):
        self.init_draft(DEVELOPER)
        self.seed_target(6)
        self.create_request()
        self.escalate()
        self.assertEqual(len(self.dm_history(TARGET)), 1)  # original request only

        payload = self.manager("extend", "--request-id", "jane.doe-R1")
        self.assertEqual(self.request()["state"], "pending_target")
        self.assertEqual(self.request()["deadline_at"], "2026-12-07T18:00:00+03:30")
        self.assertIs(self.request()["extended"], True)
        self.assertEqual(payload["data"]["deadline_at"], "2026-12-07T18:00:00+03:30")
        self.assertEqual(payload["data"]["reminder_due_at"], "2026-12-07T09:00:00+03:30")

        self.sweep_ok("2026-12-07T09:00:00+03:30")
        self.assertEqual(len(self.dm_history(TARGET)), 1)
        self.sweep_ok("2026-12-07T12:00:00+03:30")

        reminders = [
            post
            for post in self.dm_history(TARGET)
            if "2026-12-07" in post["message"]
        ]
        self.assertEqual(len(reminders), 1, reminders)
        entries = self.entries()
        self.assertIn(
            f"{SPRINT}:{TARGET}:peer_deadline:2026-12-07:jane.doe-R1", entries
        )

        # A second missed deadline escalates again, but extend is spent.
        self.sweep_ok("2026-12-07T18:00:00+03:30")
        self.assertEqual(self.request()["state"], "escalated")
        self.fail(
            "REQUEST_ALREADY_EXTENDED",
            "request",
            "extend",
            "--sprint",
            SPRINT,
            "--admin",
            ADMIN,
            "--request-id",
            "jane.doe-R1",
            env=self.env(),
        )

    def test_cancel_closes_the_request_with_a_reason(self):
        self.init_draft(DEVELOPER)
        self.seed_target(6)
        self.create_request()
        self.escalate()

        payload = self.manager(
            "cancel",
            "--request-id",
            "jane.doe-R1",
            "--reason",
            "The work moved to next sprint",
        )
        request = self.request()
        self.assertEqual(request["state"], "cancelled")
        self.assertEqual(request["cancellation_reason"], "manager_cancelled")
        self.assertEqual(request["note"], "The work moved to next sprint")
        self.assertEqual(payload["data"]["request"]["state"], "cancelled")

        target_metadata, _body = self.read_draft(SPRINT, TARGET)
        self.assertEqual(len(target_metadata["tasks"]), 1)

        self.fail(
            "ALREADY_DECIDED",
            "request",
            "override",
            "--sprint",
            SPRINT,
            "--admin",
            ADMIN,
            "--request-id",
            "jane.doe-R1",
            "--reason",
            "After cancel",
            env=self.env(),
        )

    def test_manager_actions_are_dry_runnable(self):
        self.init_draft(DEVELOPER)
        self.seed_target(6)
        self.create_request()
        self.escalate()

        payload = self.ok(
            "request",
            "override",
            "--sprint",
            SPRINT,
            "--admin",
            ADMIN,
            "--request-id",
            "jane.doe-R1",
            "--reason",
            "Rehearsal",
            "--dry-run",
            env=self.env(),
        )
        self.assertEqual(payload["code"], "DRY_RUN")
        self.assertEqual(self.request()["state"], "escalated")
        target_metadata, _body = self.read_draft(SPRINT, TARGET)
        self.assertEqual(len(target_metadata["tasks"]), 1)


# ── Decline catalogue and the one-day contest path ──────────────────────────

CONTEST_DEADLINE = "2026-12-06T17:00:00+03:30"  # Sunday, Jane's window close


class DeclineContestHarness(PeerEscalationHarness):
    def decline(self, request_id="jane.doe-R1", *, code="capacity", note=None, now=NOW):
        extra = ["--reason-code", code]
        if note:
            extra.extend(["--note", note])
        return self.ok(
            "request",
            "decline",
            "--sprint",
            SPRINT,
            "--request-id",
            request_id,
            *extra,
            "--actor",
            TARGET,
            "--now",
            now,
            env=self.env(),
        )

    def contest(self, request_id="jane.doe-R1", *, reason="This is the right ask", actor=DEVELOPER, now=NOW, env=None):
        return self.ok(
            "request",
            "contest",
            "--sprint",
            SPRINT,
            "--request-id",
            request_id,
            "--reason",
            reason,
            "--actor",
            actor,
            "--now",
            now,
            env=env or self.env(),
        )

    def uphold(self, request_id="jane.doe-R1", *, reason="The decline was right", admin=ADMIN):
        return self.ok(
            "request",
            "uphold",
            "--sprint",
            SPRINT,
            "--admin",
            admin,
            "--request-id",
            request_id,
            "--reason",
            reason,
            env=self.env(),
        )

    def target_declines(self, request_id="jane.doe-R1"):
        metadata, _body = self.read_draft(SPRINT, TARGET)
        return [
            item
            for item in metadata.get("peer_declines") or []
            if item.get("request_id") == request_id
        ]


class ContestWindowTest(DeclineContestHarness):
    def test_a_contest_inside_the_window_reopens_the_escalation_with_the_case(self):
        self.init_draft(DEVELOPER)
        self.seed_target(6)
        self.create_request()
        self.decline(note="Two rewrites landed this sprint")

        payload = self.contest(now="2026-12-05T12:05:00+03:30")
        request = self.request()
        self.assertEqual(request["state"], "escalated")
        self.assertEqual(request["escalation_source"], "declined")
        self.assertEqual(request["contest"]["outcome"], "pending")
        self.assertEqual(request["contest"]["by"], DEVELOPER)
        self.assertEqual(payload["data"]["delivery"]["admins"], [ADMIN])

        self.sweep_ok("2026-12-05T12:06:00+03:30")
        posts = [
            post
            for post in self.dm_history(ADMIN)
            if "اعتراض" in post["message"]
        ]
        self.assertEqual(len(posts), 1, posts)
        message = posts[0]["message"]
        self.assertIn("jane.doe-R1", message)
        self.assertIn("capacity", message)          # the exact code
        self.assertIn("Two rewrites", message)      # the note
        self.assertIn("not_now", message)           # the band
        self.assertIn("مهلت اعتراض", message)
        self.assertIn("request override", message)
        self.assertIn("request uphold", message)
        self.assertIn("تمدید", message)

        # The target is never told they were contested.
        target_messages = [post["message"] for post in self.dm_history(TARGET)]
        self.assertTrue(all("اعتراض" not in item for item in target_messages), target_messages)
        self.assertEqual(self.team_posts(), [])
        target_view = self.ok(
            "request", "status", "--sprint", SPRINT, "--request-id", "jane.doe-R1",
            "--actor", TARGET, "--now", "2026-12-05T12:07:00+03:30", env=self.env(),
        )
        self.assertIsNone(target_view["data"]["request"]["contest"])

    def test_a_bare_decline_does_not_escalate_or_dm_admins(self):
        self.init_draft(DEVELOPER)
        self.seed_target(6)
        self.create_request()
        self.decline()

        self.sweep_ok("2026-12-06T12:00:00+03:30")

        self.assertEqual(self.request()["state"], "target_declined")
        self.assertIsNone(self.request().get("escalation_source"))
        escalations = [
            post
            for post in self.dm_history(ADMIN)
            if ":peer_escalation:" in post["message"]
        ]
        self.assertEqual(escalations, [])

    def test_the_unique_contest_refuses_after_the_window_with_a_named_code(self):
        self.init_draft(DEVELOPER)
        self.seed_target(6)
        self.create_request()

        # The window is the close of the next working day's window: Sunday 17:00.
        self.decline(now="2026-12-05T12:00:00+03:30")
        self.contest(now="2026-12-06T11:00:00+03:30")
        self.assertEqual(self.request()["state"], "escalated")

        self.create_request(title="A second piece of work")
        self.decline("jane.doe-R2", now="2026-12-05T12:30:00+03:30")
        payload = self.fail(
            "REQUEST_CONTEST_WINDOW_CLOSED",
            "request", "contest", "--sprint", SPRINT,
            "--request-id", "jane.doe-R2", "--reason", "Too late",
            "--actor", DEVELOPER, "--now", "2026-12-06T17:00:01+03:30",
            env=self.env(),
        )
        self.assertEqual(
            payload["details"]["contest_deadline"], CONTEST_DEADLINE
        )

        self.create_request(title="A third piece of work")
        self.decline("jane.doe-R3", now="2026-12-05T12:40:00+03:30")
        inside = self.contest(
            "jane.doe-R3", now="2026-12-06T16:59:59+03:30"
        )
        self.assertEqual(inside["data"]["request"]["state"], "escalated")

    def test_an_admin_may_contest_on_the_creators_behalf_and_the_target_may_not(self):
        self.init_draft(DEVELOPER)
        self.seed_target(6)
        self.create_request()
        self.decline()

        self.fail(
            "UNAUTHORIZED",
            "request", "contest", "--sprint", SPRINT,
            "--request-id", "jane.doe-R1", "--reason", "My own call",
            "--actor", TARGET, "--now", "2026-12-05T12:05:00+03:30",
            env=self.env(),
        )
        self.assertEqual(self.request()["state"], "target_declined")

        payload = self.contest(
            actor=ADMIN, reason="The band looks wrong", now="2026-12-05T12:06:00+03:30"
        )
        self.assertEqual(payload["data"]["request"]["contest"]["by"], ADMIN)
        self.assertEqual(self.request()["state"], "escalated")

    def test_a_second_contest_is_refused(self):
        self.init_draft(DEVELOPER)
        self.seed_target(6)
        self.create_request()
        self.decline()
        self.contest()

        self.fail(
            "REQUEST_NOT_CONTESTABLE",
            "request", "contest", "--sprint", SPRINT,
            "--request-id", "jane.doe-R1", "--reason", "Again",
            "--actor", DEVELOPER, "--now", "2026-12-05T12:06:00+03:30",
            env=self.env(),
        )


class ContestDecisionTest(DeclineContestHarness):
    def test_uphold_makes_the_decline_final_and_tells_the_creator(self):
        self.init_draft(DEVELOPER)
        self.seed_target(6)
        self.create_request()
        self.decline()
        self.contest()

        before = len(self.dm_history(DEVELOPER))
        payload = self.uphold()
        request = self.request()
        self.assertEqual(request["state"], "target_declined")
        self.assertEqual(request["contest"]["outcome"], "upheld")
        self.assertEqual(request["contest"]["decided_by"], ADMIN)
        self.assertIs(request["decline"]["appealable"], False)
        self.assertEqual(len(self.dm_history(DEVELOPER)), before + 1)
        self.assertIn("به قوت خود می‌ماند", self.dm_history(DEVELOPER)[-1]["message"])
        self.assertEqual(payload["data"]["request"]["decline"]["reason_band"], "not_now")

        self.fail(
            "ALREADY_DECIDED",
            "request", "override", "--sprint", SPRINT, "--admin", ADMIN,
            "--request-id", "jane.doe-R1", "--reason", "Too late now",
            env=self.env(),
        )
        self.fail(
            "ALREADY_DECIDED",
            "request", "decline", "--sprint", SPRINT, "--request-id", "jane.doe-R1",
            "--reason-code", "capacity", "--actor", TARGET, env=self.env(),
        )

    def test_wrong_ask_blocks_override_but_not_now_allows_it(self):
        self.init_draft(DEVELOPER)
        self.seed_target(6)

        self.create_request(title="Write the billing retry policy")
        self.decline(code="scope_unclear")
        self.contest()
        payload = self.fail(
            "REQUEST_OVERRIDE_NOT_ALLOWED_FOR_REASON",
            "request", "override", "--sprint", SPRINT, "--admin", ADMIN,
            "--request-id", "jane.doe-R1", "--reason", "We need it anyway",
            env=self.env(),
        )
        self.assertEqual(payload["details"]["reason_band"], "wrong_ask")
        self.assertEqual(self.request()["state"], "escalated")

        self.create_request(title="Document the invoicing webhook")
        self.decline("jane.doe-R2", code="capacity")
        self.contest("jane.doe-R2")
        overridden = self.ok(
            "request", "override", "--sprint", SPRINT, "--admin", ADMIN,
            "--request-id", "jane.doe-R2", "--reason", "Sprint goal needs it",
            env=self.env(),
        )
        self.assertIs(overridden["data"]["after_decline"], True)
        self.assertEqual(self.request("jane.doe-R2")["state"], "overridden")
        self.assertEqual(self.request("jane.doe-R2")["contest"]["outcome"], "overridden")
        task = overridden["data"]["task"]
        self.assertEqual(task["state"], "approved")
        created = self.target_task(task["id"])
        self.assertIs(created["override_after_decline"], True)
        self.assertEqual(created["consent_source"], "peer_override_after_decline")

    def test_extend_is_refused_after_a_decline(self):
        self.init_draft(DEVELOPER)
        self.seed_target(6)
        self.create_request()
        self.decline()

        self.fail(
            "REQUEST_NOT_EXTENDABLE_AFTER_DECLINE",
            "request", "extend", "--sprint", SPRINT, "--admin", ADMIN,
            "--request-id", "jane.doe-R1",
            env=self.env(),
        )
        self.contest()
        self.fail(
            "REQUEST_NOT_EXTENDABLE_AFTER_DECLINE",
            "request", "extend", "--sprint", SPRINT, "--admin", ADMIN,
            "--request-id", "jane.doe-R1",
            env=self.env(),
        )

    def test_withdraw_ends_the_contest_and_the_decline_stands(self):
        self.init_draft(DEVELOPER)
        self.seed_target(6)
        self.create_request()
        self.decline()
        self.contest()

        payload = self.ok(
            "request", "withdraw", "--sprint", SPRINT, "--request-id", "jane.doe-R1",
            "--reason", "I will rephrase the ask", "--actor", DEVELOPER,
            env=self.env(),
        )
        request = self.request()
        self.assertEqual(request["state"], "target_declined")
        self.assertEqual(request["contest"]["outcome"], "withdrawn")
        self.assertIs(request["decline"]["appealable"], False)
        self.assertIs(payload["data"]["contest"], True)

        self.fail(
            "REQUEST_NOT_ESCALATED",
            "request", "uphold", "--sprint", SPRINT, "--admin", ADMIN,
            "--request-id", "jane.doe-R1", "--reason", "Nothing to uphold",
            env=self.env(),
        )

    def test_a_contest_open_at_close_expires_without_inventing_a_reason(self):
        self.init_draft(DEVELOPER)
        self.seed_target(6)
        self.create_request()
        self.decline(code="conflict", note="I am on leave")
        self.contest()

        self.write_registry(
            [
                {
                    "number": 12,
                    "name": SPRINT,
                    "goal": "Closed",
                    "start_date": "2026-12-05",
                    "end_date": "2026-12-16",
                    "status": "completed",
                    "method": "scrum",
                }
            ]
        )
        payload = self.ok(
            "request", "status", "--sprint", SPRINT, "--request-id", "jane.doe-R1",
            "--actor", DEVELOPER, "--now", "2026-12-17T09:00:00+03:30",
            env=self.env(),
        )
        self.assertIs(payload["data"]["contest_expired"], True)
        request = self.request()
        self.assertEqual(request["state"], "target_declined")
        self.assertEqual(request["contest"]["outcome"], "expired")
        self.assertIs(request["decline"]["appealable"], False)
        self.assertEqual(request["decline"]["reason_band"], "not_now")
        self.assertNotIn("reason_code", request["decline"])
        self.assertEqual(self.target_declines()[0]["reason_code"], "conflict")
