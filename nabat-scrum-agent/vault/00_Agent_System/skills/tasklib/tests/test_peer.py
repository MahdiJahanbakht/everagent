"""Peer requests through the public CLI: create, accept, counter, decline, withdraw.

Every test drives ``tasklib/cli.py`` as a subprocess against a throwaway vault
with fake Mattermost and Jira transports selected by environment variables.
Assertions are the JSON envelope, the exit code, the Draft files, and the DM
history the fake transport recorded — never a private function.

The rule under test throughout: a peer request is a proposal in the creator's
Draft, never a Task, and it contributes nothing to anyone's planned hours until
the target accepts it.
"""

from __future__ import annotations

import json
from pathlib import Path

import yaml

from .support import CliTestCase, ready_task

DEVELOPER = "jane.doe"
TARGET = "john.smith"
ADMIN = "alice.admin"
SPRINT = "Sprint-12"
NOW = "2026-12-05T11:00:00+03:30"  # Saturday, inside John's 10:00–18:00 window
OUTSIDE = "2026-12-05T19:00:00+03:30"  # Saturday, after John's window
TITLE = "Ship the peer widget"
CAUSE = "A peer must be able to hand work over without changing their own plan."
SOLUTION = "Propose it in the creator's Draft and let the target accept."
CRITERION = "The request never counts against the creator."


class PeerHarness(CliTestCase):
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
            "post_id": "post-abc",
            "permalink": "https://mattermost.example/nabat/pl/post-abc",
            "channel_id": "channel-management",
            "channel_name": "management",
        }
        document.update(overrides)
        self.fixture_path.write_text(json.dumps(document), encoding="utf-8")
        return self.fixture_path

    def jira_fixture(self, *, issues=None, unavailable=False):
        document = {"issues": issues or [], "total": len(issues or []), "unavailable": unavailable}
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

    def sent(self):
        path = Path(str(self.fixture_path.with_suffix(".sent.json")))
        if not path.is_file():
            return []
        return json.loads(path.read_text(encoding="utf-8"))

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

    def create_request(self, *, target=TARGET, title=TITLE, cause=CAUSE, hours="4", now=NOW, extra=()):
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
            cause,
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
            *extra,
            env=self.env(),
        )

    def request(self, request_id="jane.doe-R1", sprint=SPRINT):
        metadata, _body = self.read_draft(sprint, DEVELOPER)
        for item in metadata.get("requests") or []:
            if item.get("id") == request_id:
                return item
        raise AssertionError(f"request {request_id} not found in the creator Draft")

    # ── Creation ────────────────────────────────────────────────────────────

    def test_request_contributes_nothing_to_the_creator_and_sends_one_dm(self):
        self.init_draft(DEVELOPER)
        self.add_task(DEVELOPER, title="Creator work", hours=5)
        self.seed_target(6)

        payload = self.create_request()

        self.assertIs(payload["ok"], True, payload)
        self.assertEqual(payload["data"]["request"]["id"], "jane.doe-R1")
        self.assertEqual(payload["data"]["request"]["state"], "pending_target")
        self.assertEqual(payload["data"]["request"]["deadline_at"], "2026-12-06T18:00:00+03:30")

        creator, _body = self.read_draft(SPRINT, DEVELOPER)
        self.assertEqual(creator["planned_hours"], 5)
        self.assertEqual(len(creator["tasks"]), 1)
        self.assertEqual([item["id"] for item in creator["requests"]], ["jane.doe-R1"])

        sent = self.sent()
        self.assertEqual(len(sent), 1)
        self.assertEqual(sent[0]["recipient"], TARGET)
        message = sent[0]["message"]
        self.assertIn(TITLE, message)
        self.assertIn("ساعت: 4h", message)
        self.assertIn("برنامه‌ریزی‌شده 10h / ظرفیت 72h", message)
        self.assertIn("بهره‌برداری 13.9%", message)
        self.assertIn("فاصله 0h", message)
        self.assertIn("مهلت: 2026-12-06", message)
        self.assertIn("request accept --request-id jane.doe-R1", message)
        self.assertIn("request counter --request-id jane.doe-R1", message)
        self.assertIn("request decline --request-id jane.doe-R1", message)
        self.assertIn("تسک نیست", message)

    def test_self_unknown_exempt_and_closed_sprints_are_refused(self):
        self.init_draft(DEVELOPER)
        self.seed_target(6)

        self.fail("REQUEST_SELF_TARGET", "request", "create", "--sprint", SPRINT,
                  "--developer", DEVELOPER, "--target", DEVELOPER, "--title", TITLE,
                  "--cause", CAUSE, "--proposed-solution", SOLUTION, "--criterion",
                  CRITERION, "--hours", "4", "--actor", DEVELOPER, env=self.env())
        self.fail("UNKNOWN_ASSIGNEE", "request", "create", "--sprint", SPRINT,
                  "--developer", DEVELOPER, "--target", "nobody.here", "--title", TITLE,
                  "--cause", CAUSE, "--proposed-solution", SOLUTION, "--criterion",
                  CRITERION, "--hours", "4", "--actor", DEVELOPER, env=self.env())

        self.fail("REQUEST_AFTER_SPRINT_END", "request", "create", "--sprint", SPRINT,
                  "--developer", DEVELOPER, "--target", TARGET, "--title", TITLE,
                  "--cause", CAUSE, "--proposed-solution", SOLUTION, "--criterion",
                  CRITERION, "--hours", "4", "--actor", DEVELOPER,
                  "--now", "2026-12-17T11:00:00+03:30", env=self.env())

        self.ok("review", "exempt", "--sprint", SPRINT, "--admin", ADMIN,
                "--developer", TARGET, "--reason", "on leave", env=self.env())
        self.fail("REQUEST_TARGET_EXEMPT", "request", "create", "--sprint", SPRINT,
                  "--developer", DEVELOPER, "--target", TARGET, "--title", TITLE,
                  "--cause", CAUSE, "--proposed-solution", SOLUTION, "--criterion",
                  CRITERION, "--hours", "4", "--actor", DEVELOPER, env=self.env())

        self.write_registry([
            {
                "number": 11,
                "name": "Sprint-11",
                "goal": "Closed",
                "start_date": "2026-12-01",
                "end_date": "2026-12-03",
                "status": "completed",
                "method": "scrum",
            }
        ])
        self.fail("REQUEST_AFTER_SPRINT_END", "request", "create", "--sprint", "Sprint-11",
                  "--developer", DEVELOPER, "--target", TARGET, "--title", TITLE,
                  "--cause", CAUSE, "--proposed-solution", SOLUTION, "--criterion",
                  CRITERION, "--hours", "4", "--actor", DEVELOPER, env=self.env())

    def test_a_draft_from_another_sprint_cannot_hold_the_request(self):
        self.init_draft(DEVELOPER)
        self.seed_target(6)
        metadata, _body = self.read_draft(SPRINT, DEVELOPER)
        metadata["sprint"] = "Sprint-13"
        self.write_draft(SPRINT, DEVELOPER, metadata)

        self.fail(
            "REQUEST_SPRINT_MISMATCH", "request", "create", "--sprint", SPRINT,
            "--developer", DEVELOPER, "--target", TARGET, "--title", TITLE,
            "--cause", CAUSE, "--proposed-solution", SOLUTION, "--criterion",
            CRITERION, "--hours", "4", "--actor", DEVELOPER, "--now", NOW,
            env=self.env(),
        )

    def test_request_content_is_validated_like_a_task(self):
        self.init_draft(DEVELOPER)
        self.seed_target(6)

        self.fail("INVALID_HOURS", "request", "create", "--sprint", SPRINT,
                  "--developer", DEVELOPER, "--target", TARGET, "--title", TITLE,
                  "--cause", CAUSE, "--proposed-solution", SOLUTION, "--criterion",
                  CRITERION, "--hours", "0", "--actor", DEVELOPER, env=self.env())
        self.fail("TASK_INCOMPLETE", "request", "create", "--sprint", SPRINT,
                  "--developer", DEVELOPER, "--target", TARGET, "--title", TITLE,
                  "--hours", "4", "--actor", DEVELOPER, env=self.env())

    def test_outside_the_window_the_request_is_scheduled_for_the_next_one(self):
        self.init_draft(DEVELOPER)
        self.seed_target(6)

        payload = self.create_request(now=OUTSIDE)

        self.assertEqual(payload["data"]["request"]["state"], "pending_target")
        self.assertEqual(payload["data"]["request"]["sent_at"], "2026-12-06T10:00:00+03:30")
        self.assertEqual(payload["data"]["request"]["deadline_at"], "2026-12-07T18:00:00+03:30")
        self.assertEqual(self.sent(), [])

    def test_deadline_skips_full_days_off_holidays_and_non_workdays(self):
        self.init_draft(DEVELOPER)
        self.seed_target(6)
        self.ok("capacity", "declare", "--sprint", SPRINT, "--developer", TARGET,
                "--date", "2026-12-06", "--kind", "full", "--actor", TARGET, env=self.env())

        payload = self.create_request()
        self.assertEqual(payload["data"]["request"]["deadline_at"], "2026-12-07T18:00:00+03:30")

        # The following Friday is not a working day: delivery rolls to Saturday.
        payload = self.create_request(
            title="Another peer widget", now="2026-12-11T10:00:00+03:30"
        )
        self.assertEqual(payload["data"]["request"]["sent_at"], "2026-12-12T10:00:00+03:30")
        self.assertEqual(payload["data"]["request"]["deadline_at"], "2026-12-13T18:00:00+03:30")

        self.write_yaml(
            "01_Sprints/Sprint-12/planning/calendar.yaml",
            {"schema_version": 1, "team_holidays": [{"date": "2026-12-13", "hours": 9}]},
        )
        payload = self.create_request(
            title="Third peer widget", now="2026-12-11T10:00:00+03:30"
        )
        self.assertEqual(payload["data"]["request"]["deadline_at"], "2026-12-14T18:00:00+03:30")

    def test_duplicate_requests_need_an_explicit_new_decision(self):
        self.init_draft(DEVELOPER)
        self.seed_target(6)

        first = self.create_request()
        self.assertIs(first["ok"], True, first)

        blocked = self.fail(
            "DEDUP_REQUIRED",
            "request",
            "create",
            "--sprint",
            SPRINT,
            "--developer",
            DEVELOPER,
            "--target",
            TARGET,
            "--title",
            TITLE,
            "--cause",
            CAUSE,
            "--proposed-solution",
            SOLUTION,
            "--criterion",
            CRITERION,
            "--hours",
            "4",
            "--actor",
            DEVELOPER,
            "--now",
            NOW,
            env=self.env(),
        )
        self.assertEqual(blocked["details"]["dedup"]["dedup_status"], "needs_clarification")
        self.assertEqual(blocked["details"]["dedup"]["candidates"][0]["source"], "request")
        metadata, _body = self.read_draft(SPRINT, DEVELOPER)
        self.assertEqual([item["id"] for item in metadata["requests"]], ["jane.doe-R1"])
        self.assertEqual(len(self.sent()), 1)

        second = self.create_request(extra=("--dedup", "new"))
        self.assertEqual(second["data"]["request"]["id"], "jane.doe-R2")
        self.assertEqual(second["data"]["request"]["dedup_resolution"], "new")

        log = self.vault / "01_Sprints" / SPRINT / "planning" / "dedup-log.md"
        self.assertTrue(log.is_file())
        self.assertIn("jane.doe-R2", log.read_text(encoding="utf-8"))

    # ── Accept ──────────────────────────────────────────────────────────────

    def test_accept_creates_a_ready_peer_task_and_is_idempotent(self):
        self.init_draft(DEVELOPER)
        self.seed_target(6)
        self.create_request()

        payload = self.ok(
            "request", "accept", "--sprint", SPRINT, "--request-id", "jane.doe-R1",
            "--actor", TARGET, "--now", "2026-12-05T12:00:00+03:30", env=self.env(),
        )
        self.assertIs(payload["ok"], True, payload)
        self.assertEqual(payload["data"]["task"]["id"], "john.smith-T2")
        self.assertEqual(payload["data"]["task"]["state"], "ready")

        target, _body = self.read_draft(SPRINT, TARGET)
        tasks = [task for task in target["tasks"] if task["id"] == "john.smith-T2"]
        self.assertEqual(len(tasks), 1)
        task = tasks[0]
        self.assertEqual(task["origin"], "peer-assigned")
        self.assertEqual(task["peer_request_id"], "jane.doe-R1")
        self.assertEqual(task["peer_accepted_by"], TARGET)
        self.assertEqual(task["hours_needed"], 4)
        self.assertEqual(task["phase"], "sprint-start")
        self.assertEqual(target["planned_hours"], 10)
        self.assertEqual(target["capacity_status"], "computed")

        creator, _body = self.read_draft(SPRINT, DEVELOPER)
        self.assertEqual(creator["planned_hours"], 0)
        self.assertEqual(creator["requests"][0]["state"], "target_accepted")
        self.assertEqual(creator["requests"][0]["task_id"], "john.smith-T2")

        again = self.ok(
            "request", "accept", "--sprint", SPRINT, "--request-id", "jane.doe-R1",
            "--actor", TARGET, "--now", "2026-12-05T12:05:00+03:30", env=self.env(),
        )
        self.assertEqual(again["data"]["task"]["id"], "john.smith-T2")
        target, _body = self.read_draft(SPRINT, TARGET)
        self.assertEqual(len([t for t in target["tasks"] if t["id"] == "john.smith-T2"]), 1)

    def test_accept_reconciles_a_crash_between_the_two_writes(self):
        self.init_draft(DEVELOPER)
        self.seed_target(6)
        self.create_request()

        metadata, _body = self.read_draft(SPRINT, TARGET)
        task = ready_task(
            TARGET,
            hours=4,
            number=1,
            title=TITLE,
            cause=CAUSE,
            proposed_solution=SOLUTION,
            acceptance_criteria=[CRITERION],
            origin="peer-assigned",
            peer_request_id="jane.doe-R1",
            peer_accepted_by=TARGET,
            peer_accepted_at="2026-12-05T12:00:00+03:30",
        )
        metadata["tasks"] = [task]
        metadata["planned_hours"] = 4
        metadata["state"] = "ready"
        metadata["capacity_status"] = "pending"
        metadata["capacity_hours"] = None
        metadata["utilization_pct"] = None
        self.write_draft(SPRINT, TARGET, metadata)

        payload = self.ok(
            "request", "accept", "--sprint", SPRINT, "--request-id", "jane.doe-R1",
            "--actor", TARGET, "--now", "2026-12-05T12:00:00+03:30", env=self.env(),
        )
        self.assertEqual(payload["data"]["task"]["id"], "john.smith-T1")

        target, _body = self.read_draft(SPRINT, TARGET)
        self.assertEqual(len([t for t in target["tasks"] if t["id"] == "john.smith-T1"]), 1)
        self.assertEqual(target["planned_hours"], 4)
        creator, _body = self.read_draft(SPRINT, DEVELOPER)
        self.assertEqual(creator["requests"][0]["state"], "target_accepted")

    def test_accept_keeps_the_task_outside_an_open_batch(self):
        self.init_draft(DEVELOPER)
        self.seed_target(6)
        metadata, _body = self.read_draft(SPRINT, TARGET)
        batch_task = metadata["tasks"][0]
        batch_task["state"] = "manager_review"
        batch_task["manager_consent"] = "pending"
        metadata["state"] = "manager_review"
        metadata["review"]["open_batch"] = [batch_task["id"]]
        self.write_draft(SPRINT, TARGET, metadata)
        self.create_request()

        payload = self.ok(
            "request", "accept", "--sprint", SPRINT, "--request-id", "jane.doe-R1",
            "--actor", TARGET, "--now", "2026-12-05T12:00:00+03:30", env=self.env(),
        )
        self.assertIs(payload["data"]["in_open_batch"], False, payload)

        target, _body = self.read_draft(SPRINT, TARGET)
        peer = next(task for task in target["tasks"] if task["id"] == "john.smith-T2")
        self.assertEqual(peer["state"], "ready")
        self.assertEqual(target["review"]["open_batch"], ["john.smith-T1"])

        edited = self.ok(
            "task", "edit", "--sprint", SPRINT, "--developer", TARGET,
            "--task-id", "john.smith-T2", "--field", "hours_needed", "--value", "5",
            "--actor", TARGET, env=self.env(),
        )
        self.assertIs(edited["ok"], True, edited)

    def test_acceptance_never_implies_overload_consent(self):
        self.init_draft(DEVELOPER)
        self.init_draft(TARGET)
        self.add_task(TARGET, title="A very large task", hours=70)
        self.ok("capacity", "compute", "--sprint", SPRINT, "--developer", TARGET,
                "--actor", TARGET, env=self.env())
        self.create_request(hours="6")

        payload = self.ok(
            "request", "accept", "--sprint", SPRINT, "--request-id", "jane.doe-R1",
            "--actor", TARGET, "--now", "2026-12-05T12:00:00+03:30", env=self.env(),
        )
        self.assertIs(payload["ok"], True, payload)

        target, _body = self.read_draft(SPRINT, TARGET)
        self.assertEqual(target["planned_hours"], 76)
        self.assertIs(target["overload_consent"]["consented"], False)
        self.assertIsNone(target["overload_consent"]["plan_version"])
        task = next(task for task in target["tasks"] if task["id"] == "john.smith-T2")
        self.assertEqual(task["state"], "ready")

        plan = self.ok("plan", "show", "--sprint", SPRINT, "--developer", TARGET,
                       "--actor", TARGET, env=self.env())
        self.assertIs(plan["data"]["overload_consent"]["valid"], False, plan)

    # ── Counter ─────────────────────────────────────────────────────────────

    def test_counter_once_and_the_creator_accepts_it(self):
        self.init_draft(DEVELOPER)
        self.seed_target(6)
        self.create_request()

        payload = self.ok(
            "request", "counter", "--sprint", SPRINT, "--request-id", "jane.doe-R1",
            "--hours", "6", "--scope-note", "Needs a day of pairing",
            "--actor", TARGET, "--now", "2026-12-05T12:00:00+03:30", env=self.env(),
        )
        self.assertIs(payload["ok"], True, payload)
        self.assertEqual(payload["data"]["request"]["state"], "target_countered")
        self.assertEqual(
            payload["data"]["request"]["counter"]["deadline_at"],
            "2026-12-06T17:00:00+03:30",
        )

        self.fail(
            "REQUEST_ALREADY_COUNTERED", "request", "counter", "--sprint", SPRINT,
            "--request-id", "jane.doe-R1", "--hours", "8", "--actor", TARGET,
            "--now", "2026-12-05T12:05:00+03:30", env=self.env(),
        )

        accepted = self.ok(
            "request", "accept-counter", "--sprint", SPRINT, "--request-id",
            "jane.doe-R1", "--actor", DEVELOPER,
            "--now", "2026-12-05T13:00:00+03:30", env=self.env(),
        )
        self.assertIs(accepted["ok"], True, accepted)
        self.assertEqual(accepted["data"]["task"]["hours_needed"], 6)

        target, _body = self.read_draft(SPRINT, TARGET)
        task = next(task for task in target["tasks"] if task["id"] == "john.smith-T2")
        self.assertEqual(task["hours_needed"], 6)
        self.assertIn("Needs a day of pairing", task["proposed_solution"])

        creator, _body = self.read_draft(SPRINT, DEVELOPER)
        request = creator["requests"][0]
        self.assertEqual(request["state"], "target_accepted")
        self.assertIsNotNone(request["counter"]["accepted_at"])

    def test_creator_counter_timeout_cancels_the_request(self):
        self.init_draft(DEVELOPER)
        self.seed_target(6)
        self.create_request()
        self.ok(
            "request", "counter", "--sprint", SPRINT, "--request-id", "jane.doe-R1",
            "--hours", "6", "--actor", TARGET,
            "--now", "2026-12-05T12:00:00+03:30", env=self.env(),
        )

        payload = self.ok(
            "request", "status", "--sprint", SPRINT, "--request-id", "jane.doe-R1",
            "--actor", DEVELOPER, "--now", "2026-12-07T09:00:00+03:30", env=self.env(),
        )
        self.assertEqual(payload["data"]["request"]["state"], "cancelled")
        self.assertEqual(
            payload["data"]["request"]["cancellation_reason"], "creator_no_response"
        )

    # ── Decline ─────────────────────────────────────────────────────────────

    def test_decline_is_terminal_banded_and_blocks_a_resend(self):
        self.init_draft(DEVELOPER)
        self.seed_target(6)
        self.create_request()

        declined = self.ok(
            "request", "decline", "--sprint", SPRINT, "--request-id", "jane.doe-R1",
            "--reason-code", "capacity", "--note", "Booked solid this sprint",
            "--actor", TARGET, "--now", "2026-12-05T12:00:00+03:30", env=self.env(),
        )
        self.assertEqual(declined["data"]["request"]["state"], "target_declined")
        self.assertEqual(declined["data"]["reason_band"], "not_now")
        self.assertIn("contest_deadline", declined["data"])
        creator_block = declined["data"]["request"]["decline"]
        self.assertEqual(creator_block["reason_band"], "not_now")
        self.assertIs(creator_block["appealable"], True)
        self.assertNotIn("reason_code", creator_block)

        # The exact code and note live only in the target's own Draft.
        target_metadata, _body = self.read_draft(SPRINT, TARGET)
        entry = target_metadata["peer_declines"][0]
        self.assertEqual(entry["request_id"], "jane.doe-R1")
        self.assertEqual(entry["reason_code"], "capacity")
        self.assertEqual(entry["note"], "Booked solid this sprint")

        status = self.ok(
            "request", "status", "--sprint", SPRINT, "--request-id", "jane.doe-R1",
            "--actor", DEVELOPER, "--now", "2026-12-05T12:05:00+03:30", env=self.env(),
        )
        self.assertEqual(status["data"]["request"]["state"], "target_declined")
        self.assertEqual(status["data"]["request"]["decline"]["reason_band"], "not_now")
        payload = json.dumps(status["data"])
        self.assertNotIn("reason_code", payload)
        self.assertNotIn("Booked solid", payload)
        self.assertNotIn('"capacity"', payload)

        # The creator DM carries the band and the deadline, never the note.
        creator_posts = [post["message"] for post in self.sent() if post.get("recipient") == DEVELOPER]
        self.assertTrue(creator_posts, self.sent())
        self.assertIn("not_now", creator_posts[-1])
        self.assertNotIn("Booked solid", creator_posts[-1])

        self.fail(
            "REQUEST_NOT_OPEN", "request", "accept", "--sprint", SPRINT,
            "--request-id", "jane.doe-R1", "--actor", TARGET,
            "--now", "2026-12-05T12:10:00+03:30", env=self.env(),
        )
        self.fail(
            "REQUEST_DECLINED_BEFORE", "request", "create", "--sprint", SPRINT,
            "--developer", DEVELOPER, "--target", TARGET, "--title", TITLE,
            "--cause", CAUSE, "--proposed-solution", SOLUTION, "--criterion",
            CRITERION, "--hours", "4", "--actor", DEVELOPER, "--now", NOW, env=self.env(),
        )

        # A materially revised ask is a new request and is allowed, and it
        # raises no dedup prompt against the declined one.
        other = self.create_request(
            title=TITLE,
            cause="Support still cannot explain retries; the policy needs a decision tree.",
        )
        self.assertEqual(other["data"]["request"]["state"], "pending_target")

    def test_decline_requires_a_catalogued_reason(self):
        self.init_draft(DEVELOPER)
        self.seed_target(6)
        self.create_request()

        missing = self.fail(
            "REQUEST_DECLINE_REASON_REQUIRED", "request", "decline", "--sprint", SPRINT,
            "--request-id", "jane.doe-R1", "--actor", TARGET,
            "--now", "2026-12-05T12:00:00+03:30", env=self.env(),
        )
        self.assertEqual(
            missing["details"]["accepted"],
            ["capacity", "conflict", "skills", "scope_unclear", "other"],
        )
        unknown = self.fail(
            "REQUEST_DECLINE_REASON_UNKNOWN", "request", "decline", "--sprint", SPRINT,
            "--request-id", "jane.doe-R1", "--reason-code", "too_busy",
            "--actor", TARGET, "--now", "2026-12-05T12:00:00+03:30", env=self.env(),
        )
        self.assertIn("too_busy", unknown["details"]["value"])

        request = self.request("jane.doe-R1")
        self.assertEqual(request["state"], "pending_target")
        target_metadata, _body = self.read_draft(SPRINT, TARGET)
        self.assertEqual(target_metadata.get("peer_declines"), [])

    def test_a_legacy_decline_reads_unspecified_and_is_never_rerendered(self):
        self.init_draft(DEVELOPER)
        self.seed_target(6)
        self.create_request()
        metadata, _body = self.read_draft(SPRINT, DEVELOPER)
        request = metadata["requests"][0]
        request["state"] = "target_declined"
        request["decline"] = {"at": "2026-12-05T12:00:00+03:30", "reason_code": "declined", "note": None}
        metadata.pop("peer_declines", None)
        self.write_draft(SPRINT, DEVELOPER, metadata)

        status = self.ok(
            "request", "status", "--sprint", SPRINT, "--request-id", "jane.doe-R1",
            "--actor", DEVELOPER, "--now", "2026-12-05T12:05:00+03:30", env=self.env(),
        )
        self.assertEqual(status["data"]["request"]["decline"]["reason_band"], "unspecified")
        self.assertIs(status["data"]["request"]["decline"]["appealable"], False)
        self.assertNotIn("reason_code", status["data"]["request"]["decline"])

        self.fail(
            "REQUEST_NOT_CONTESTABLE", "request", "contest", "--sprint", SPRINT,
            "--request-id", "jane.doe-R1", "--reason", "I disagree",
            "--actor", DEVELOPER, "--now", "2026-12-05T12:10:00+03:30", env=self.env(),
        )

        digest = self.ok(
            "metrics", "daily", "--sprint", SPRINT, "--actor", ADMIN,
            "--now", "2026-12-05T12:30:00+03:30", env=self.env(),
        )
        self.assertEqual(digest["data"]["declines"], [])

    def test_the_daily_digest_carries_band_and_deadline_only(self):
        self.init_draft(DEVELOPER)
        self.seed_target(6)
        self.create_request()
        self.ok(
            "request", "decline", "--sprint", SPRINT, "--request-id", "jane.doe-R1",
            "--reason-code", "skills", "--note", "Not my stack at all",
            "--actor", TARGET, "--now", "2026-12-05T12:00:00+03:30", env=self.env(),
        )

        digest = self.ok(
            "metrics", "daily", "--sprint", SPRINT, "--actor", ADMIN,
            "--now", self.request()["decline"]["at"], env=self.env(),
        )
        rows = digest["data"]["declines"]
        self.assertEqual(len(rows), 1, rows)
        self.assertEqual(rows[0]["request_id"], "jane.doe-R1")
        self.assertEqual(rows[0]["band"], "wrong_ask")
        self.assertNotIn("skills", rows[0]["line"])
        self.assertNotIn("Not my stack", rows[0]["line"])
        self.assertIn("wrong_ask", rows[0]["line"])
        self.assertIn("مهلت اعتراض", rows[0]["line"])

    # ── Withdraw ────────────────────────────────────────────────────────────

    def test_withdraw_before_acceptance_and_refuse_after_it(self):
        self.init_draft(DEVELOPER)
        self.seed_target(6)
        self.create_request()

        withdrawn = self.ok(
            "request", "withdraw", "--sprint", SPRINT, "--request-id", "jane.doe-R1",
            "--reason", "No longer needed", "--actor", DEVELOPER,
            "--now", "2026-12-05T12:00:00+03:30", env=self.env(),
        )
        self.assertEqual(withdrawn["data"]["request"]["state"], "cancelled")
        self.assertEqual(withdrawn["data"]["request"]["cancellation_reason"], "creator_withdrew")

        self.create_request(title="A second piece of work")
        self.ok(
            "request", "accept", "--sprint", SPRINT, "--request-id", "jane.doe-R2",
            "--actor", TARGET, "--now", "2026-12-05T12:10:00+03:30", env=self.env(),
        )
        self.fail(
            "REQUEST_ALREADY_ACCEPTED", "request", "withdraw", "--sprint", SPRINT,
            "--request-id", "jane.doe-R2", "--reason", "too late", "--actor", DEVELOPER,
            "--now", "2026-12-05T12:15:00+03:30", env=self.env(),
        )

    # ── Sprint state ────────────────────────────────────────────────────────

    def test_sprint_close_cancels_open_requests(self):
        self.init_draft(DEVELOPER)
        self.seed_target(6)
        self.create_request()

        self.write_registry([
            {
                "number": 12,
                "name": SPRINT,
                "goal": "Closed",
                "start_date": "2026-12-05",
                "end_date": "2026-12-16",
                "status": "completed",
                "method": "scrum",
            }
        ])
        payload = self.ok(
            "request", "status", "--sprint", SPRINT, "--request-id", "jane.doe-R1",
            "--actor", DEVELOPER, "--now", "2026-12-17T09:00:00+03:30", env=self.env(),
        )
        self.assertEqual(payload["data"]["request"]["state"], "cancelled")
        self.assertEqual(payload["data"]["request"]["cancellation_reason"], "sprint_closed")

    def close_sprint(self, status="completed"):
        self.write_registry([
            {
                "number": 12,
                "name": SPRINT,
                "goal": "Closed",
                "start_date": "2026-12-05",
                "end_date": "2026-12-16",
                "status": status,
                "method": "scrum",
            }
        ])

    def test_a_completed_sprint_refuses_accept_counter_and_decline(self):
        self.init_draft(DEVELOPER)
        self.seed_target(6)
        self.create_request()
        self.close_sprint()

        for args in (
            ("request", "accept", "--request-id", "jane.doe-R1", "--actor", TARGET),
            ("request", "counter", "--request-id", "jane.doe-R1", "--hours", "6", "--actor", TARGET),
            ("request", "decline", "--request-id", "jane.doe-R1", "--actor", TARGET),
        ):
            payload = self.fail(
                "SPRINT_CLOSED",
                *args,
                "--sprint",
                SPRINT,
                "--now",
                "2026-12-17T09:00:00+03:30",
                env=self.env(),
            )
            self.assertEqual(payload["details"]["status"], "completed")

        target, _body = self.read_draft(SPRINT, TARGET)
        self.assertEqual([task["id"] for task in target["tasks"]], ["john.smith-T1"])
        self.assertEqual(self.request()["state"], "pending_target")

    def test_a_completed_sprint_refuses_accept_counter(self):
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
            NOW,
            env=self.env(),
        )
        self.close_sprint()

        payload = self.fail(
            "SPRINT_CLOSED",
            "request",
            "accept-counter",
            "--sprint",
            SPRINT,
            "--request-id",
            "jane.doe-R1",
            "--actor",
            DEVELOPER,
            "--now",
            "2026-12-17T09:00:00+03:30",
            env=self.env(),
        )
        self.assertEqual(payload["details"]["status"], "completed")
        target, _body = self.read_draft(SPRINT, TARGET)
        self.assertEqual([task["id"] for task in target["tasks"]], ["john.smith-T1"])
        self.assertEqual(self.request()["state"], "target_countered")

    def test_kanban_sprints_are_refused_and_open_requests_cancelled(self):
        self.init_draft(DEVELOPER)
        self.seed_target(6)
        self.create_request()

        kanban = [
            {
                "number": 18,
                "name": "Sprint-18",
                "goal": "Kanban",
                "start_date": "2026-12-05",
                "end_date": "2026-12-19",
                "status": "planned",
                "method": "kanban",
            }
        ]
        self.write_registry(kanban)
        self.fail(
            "SPRINT_NOT_SCRUM", "request", "create", "--sprint", "Sprint-18",
            "--developer", DEVELOPER, "--target", TARGET, "--title", TITLE,
            "--cause", CAUSE, "--proposed-solution", SOLUTION, "--criterion",
            CRITERION, "--hours", "4", "--actor", DEVELOPER, env=self.env(),
        )

        self.write_registry([
            {
                "number": 12,
                "name": SPRINT,
                "goal": "Switched to Kanban",
                "start_date": "2026-12-05",
                "end_date": "2026-12-16",
                "status": "planned",
                "method": "kanban",
            }
        ])
        payload = self.ok(
            "request", "status", "--sprint", SPRINT, "--request-id", "jane.doe-R1",
            "--actor", DEVELOPER, "--now", NOW, env=self.env(),
        )
        self.assertEqual(payload["data"]["request"]["state"], "cancelled")
        self.assertEqual(payload["data"]["request"]["cancellation_reason"], "kanban")

    # ── Guards and visibility ───────────────────────────────────────────────

    def test_only_the_target_may_respond_and_only_the_creator_may_withdraw(self):
        self.init_draft(DEVELOPER)
        self.seed_target(6)
        self.create_request()

        self.fail(
            "REQUEST_NOT_TARGET", "request", "accept", "--sprint", SPRINT,
            "--request-id", "jane.doe-R1", "--actor", DEVELOPER,
            "--now", "2026-12-05T12:00:00+03:30", env=self.env(),
        )
        self.fail(
            "REQUEST_NOT_TARGET", "request", "decline", "--sprint", SPRINT,
            "--request-id", "jane.doe-R1", "--actor", DEVELOPER,
            "--now", "2026-12-05T12:00:00+03:30", env=self.env(),
        )
        self.fail(
            "REQUEST_NOT_CREATOR", "request", "withdraw", "--sprint", SPRINT,
            "--request-id", "jane.doe-R1", "--reason", "nope", "--actor", TARGET,
            "--now", "2026-12-05T12:00:00+03:30", env=self.env(),
        )
        self.fail(
            "REQUEST_NOT_FOUND", "request", "status", "--sprint", SPRINT,
            "--request-id", "jane.doe-R9", "--actor", DEVELOPER, env=self.env(),
        )

    def test_the_creator_never_sees_the_target_capacity(self):
        self.init_draft(DEVELOPER)
        self.seed_target(6)
        self.create_request()

        creator_view = self.ok(
            "request", "status", "--sprint", SPRINT, "--request-id", "jane.doe-R1",
            "--actor", DEVELOPER, env=self.env(),
        )
        self.assertNotIn("capacity", creator_view["data"])
        self.assertNotIn("capacity_preview", json.dumps(creator_view))

        target_view = self.ok(
            "request", "status", "--sprint", SPRINT, "--request-id", "jane.doe-R1",
            "--actor", TARGET, env=self.env(),
        )
        self.assertEqual(
            target_view["data"]["request"]["capacity_preview"]["capacity_hours"], 72
        )
        self.assertEqual(
            target_view["data"]["request"]["capacity_preview"]["planned_hours"], 10
        )

    def test_dry_run_creates_nothing_and_sends_nothing(self):
        self.init_draft(DEVELOPER)
        self.seed_target(6)

        payload = self.ok(
            "request",
            "create",
            "--sprint",
            SPRINT,
            "--developer",
            DEVELOPER,
            "--target",
            TARGET,
            "--title",
            TITLE,
            "--cause",
            CAUSE,
            "--proposed-solution",
            SOLUTION,
            "--criterion",
            CRITERION,
            "--hours",
            "4",
            "--actor",
            DEVELOPER,
            "--now",
            NOW,
            "--dry-run",
            env=self.env(),
        )
        self.assertIs(payload["dry_run"], True)
        self.assertEqual(payload["code"], "DRY_RUN")
        creator, _body = self.read_draft(SPRINT, DEVELOPER)
        self.assertEqual(creator["requests"], [])
        self.assertEqual(self.sent(), [])
