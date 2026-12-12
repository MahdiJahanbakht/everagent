"""Metrics log, self-view, admin view, and sync through the public CLI.

Every test drives ``tasklib/cli.py`` as a subprocess against a throwaway vault
and asserts the JSON envelope and the YAML inside
``02_Daily_Reports/team-metrics``. No private helper is called.
"""

from __future__ import annotations

import json
from pathlib import Path

import yaml

from .support import CliTestCase

DEVELOPER = "jane.doe"
OTHER = "john.smith"
ADMIN = "alice.admin"
SPRINT = "Sprint-12"
FALLBACK = "2026-12-02T12:00:00+03:30"
PEER_NOW = "2026-12-05T11:00:00+03:30"
METRICS_RELATIVE = "02_Daily_Reports/team-metrics"
EVENT_FIELDS = [
    "schema_version",
    "event_id",
    "event",
    "at",
    "sprint",
    "sprint_number",
    "subject",
    "actor",
    "actor_role",
    "task_id",
    "pair_id",
    "payload",
]


class MetricsHarness(CliTestCase):
    def setUp(self):
        super().setUp()
        self.write_team_mapping()
        self.write_registry()
        self.write_root_config()
        self.make_live()
        self.fixture_path = self.root / "mattermost-fixture.json"
        self.fixture_path.write_text(
            json.dumps(
                {
                    "unavailable": False,
                    "post_id": "post-abc",
                    "permalink": "https://mattermost.example/nabat/pl/post-abc",
                    "channel_id": "channel-management",
                    "channel_name": "management",
                }
            ),
            encoding="utf-8",
        )
        self.jira_path = self.root / "jira-fixture.json"
        self.jira_path.write_text(
            json.dumps({"issues": [], "total": 0, "unavailable": False}),
            encoding="utf-8",
        )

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

    def env(self, **overrides):
        values = {
            "MM_ADMIN_USERS": ADMIN,
            "TASK_MATTERMOST_FIXTURE": str(self.fixture_path),
            "TASK_JIRA_FIXTURE": str(self.jira_path),
        }
        values.update(overrides)
        return values

    def init_draft(self, developer=DEVELOPER):
        return self.ok(
            "draft", "init", "--sprint", SPRINT, "--actor", developer, env=self.env()
        )

    def add_task(self, developer=DEVELOPER, hours=6, number=1):
        return self.ok(
            "task",
            "add",
            "--sprint",
            SPRINT,
            "--developer",
            developer,
            "--title",
            f"Ship part {number}",
            "--cause",
            "The plan must show real work.",
            "--proposed-solution",
            "Do the work carefully.",
            "--criterion",
            "It works.",
            "--hours",
            str(hours),
            "--actor",
            developer,
            env=self.env(),
        )

    def compute(self, developer=DEVELOPER):
        return self.ok(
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

    def submit(self, developer=DEVELOPER):
        return self.ok(
            "submit",
            "--sprint",
            SPRINT,
            "--developer",
            developer,
            "--actor",
            developer,
            env=self.env(),
        )

    def seed_ready(self, developer=DEVELOPER, number=1, hours=6):
        self.init_draft(developer)
        self.add_task(developer, hours=hours, number=number)
        metadata, _body = self.read_draft(SPRINT, developer)
        self.assertEqual([task["state"] for task in metadata.get("tasks") or []], ["ready"])
        self.compute(developer)

    def open_review(self):
        return self.ok(
            "review",
            "open",
            "--sprint",
            SPRINT,
            "--actor",
            ADMIN,
            "--now",
            FALLBACK,
            env=self.env(),
        )

    def accept_review(self, developer=DEVELOPER):
        return self.ok(
            "review",
            "accept",
            "--sprint",
            SPRINT,
            "--admin",
            ADMIN,
            "--developer",
            developer,
            env=self.env(),
        )

    def create_peer_request(self):
        self.seed_ready(DEVELOPER)
        self.seed_ready(OTHER, number=1)
        return self.ok(
            "request",
            "create",
            "--sprint",
            SPRINT,
            "--developer",
            DEVELOPER,
            "--target",
            OTHER,
            "--title",
            "Hand the widget over",
            "--cause",
            "A peer can carry this without changing the creator's plan.",
            "--proposed-solution",
            "Propose it in the creator's Draft.",
            "--criterion",
            "The request never counts against the creator.",
            "--hours",
            "4",
            "--actor",
            DEVELOPER,
            "--now",
            PEER_NOW,
            env=self.env(),
        )

    def accept_peer_request(self):
        return self.ok(
            "request",
            "accept",
            "--sprint",
            SPRINT,
            "--request-id",
            f"{DEVELOPER}-R1",
            "--actor",
            OTHER,
            "--now",
            "2026-12-05T12:00:00+03:30",
            env=self.env(),
        )

    # ── Log helpers ─────────────────────────────────────────────────────────

    def log_path(self, developer=DEVELOPER) -> Path:
        return self.vault / METRICS_RELATIVE / f"{developer}.yaml"

    def read_log(self, developer=DEVELOPER) -> dict:
        path = self.log_path(developer)
        self.assertTrue(path.is_file(), f"no metrics log at {path}")
        document = yaml.safe_load(path.read_text(encoding="utf-8"))
        self.assertIsInstance(document, dict)
        return document

    def events(self, developer=DEVELOPER, name=None) -> list[dict]:
        document = self.read_log(developer)
        events = document.get("events") or []
        if name is None:
            return list(events)
        return [event for event in events if event.get("event") == name]

    # ── Sync idempotency and failure recovery ──────────────────────────────

    def test_metrics_failure_keeps_the_transition_and_sync_replays_once(self):
        self.init_draft()
        self.log_path().unlink()
        self.log_path().mkdir(parents=True)

        payload = self.compute()
        self.assertIs(payload["ok"], True, payload)

        metadata, _body = self.read_draft(SPRINT, DEVELOPER)
        self.assertEqual(metadata["capacity_status"], "computed")
        self.assertTrue(metadata["capacity_hours"] > 0)

        queue = self.vault / METRICS_RELATIVE / ".sync-queue" / f"{DEVELOPER}.json"
        self.assertTrue(queue.is_file(), "the failed append left no replay marker")

        self.log_path().rmdir()
        first = self.sync()
        self.assertGreaterEqual(first["data"]["recovered"].get(DEVELOPER, 0), 1)
        self.assertFalse(queue.exists(), "a recovered queue must be cleared")

        self.assertEqual(len(self.events(name="intake.capacity_computed")), 1)
        self.assertEqual(
            len([item for item in self.events() if item["event"] == "system.metrics_sync_failed"]),
            1,
        )
        self.assertEqual(
            len([item for item in self.events() if item["event"] == "system.metrics_sync_recovered"]),
            1,
        )

        second = self.sync()
        self.assertEqual(second["data"]["appended"].get(DEVELOPER, 0), 0)
        self.assertEqual(len(self.events(name="intake.capacity_computed")), 1)
        self.assertEqual(
            len([item for item in self.events() if item["event"] == "system.metrics_sync_recovered"]),
            1,
        )


    def sync(self, *extra, env=None):
        return self.ok(
            "metrics",
            "sync",
            "--actor",
            "scheduler",
            *extra,
            env=env or self.env(),
        )

    def test_sync_replays_once_and_dry_run_writes_nothing(self):
        self.init_draft()
        self.compute()
        before = self.events()
        self.assertEqual(len([item for item in before if item["event"] == "intake.capacity_computed"]), 1)

        self.log_path().unlink()
        dry = self.ok(
            "metrics",
            "sync",
            "--actor",
            "scheduler",
            "--dry-run",
            env=self.env(),
        )
        self.assertIs(dry["dry_run"], True)
        self.assertEqual(dry["code"], "DRY_RUN")
        self.assertFalse(self.log_path().exists(), "dry run must not create the log")
        self.assertEqual(dry["details"]["planned"].get(DEVELOPER), len(before))

        first = self.sync()
        self.assertEqual(first["data"]["appended"].get(DEVELOPER), len(before))
        self.assertEqual(len(self.events()), len(before))
        self.assertEqual(len(self.events(name="intake.capacity_computed")), 1)

        second = self.sync()
        self.assertEqual(second["data"]["appended"].get(DEVELOPER, 0), 0)
        self.assertEqual(len(self.events()), len(before))

    def test_direct_transition_then_sync_does_not_duplicate(self):
        self.init_draft()
        self.compute()
        self.sync()
        events = self.events()
        self.assertEqual(
            len([item for item in events if item["event"] == "intake.capacity_computed"]),
            1,
        )


    # ── One event per transition ────────────────────────────────────────────

    def test_capacity_compute_appends_exactly_one_event(self):
        self.init_draft()
        self.compute()
        events = self.events(name="intake.capacity_computed")
        self.assertEqual(len(events), 1, self.read_log())
        event = events[0]

        self.assertEqual(list(event), EVENT_FIELDS)
        self.assertEqual(event["schema_version"], 1)
        self.assertEqual(event["event"], "intake.capacity_computed")
        self.assertEqual(event["sprint"], SPRINT)
        self.assertEqual(event["sprint_number"], 12)
        self.assertEqual(event["subject"], DEVELOPER)
        self.assertEqual(event["actor"], DEVELOPER)
        self.assertEqual(event["actor_role"], "developer")
        self.assertIsNone(event["task_id"])
        self.assertIsNone(event["pair_id"])
        self.assertEqual(
            event["event_id"],
            f"{SPRINT}:{DEVELOPER}:intake.capacity_computed:{event['event_id'].rsplit(':', 1)[-1]}",
        )

    # ── Peer acceptance, manager decisions, no free text ───────────────────

    def test_peer_acceptance_writes_two_events_with_one_pair_id(self):
        self.create_peer_request()
        self.accept_peer_request()

        creator_events = self.events(DEVELOPER, "peer.accepted")
        target_events = self.events(OTHER, "peer.accepted")
        self.assertEqual(len(creator_events), 1, self.read_log(DEVELOPER))
        self.assertEqual(len(target_events), 1, self.read_log(OTHER))

        creator = creator_events[0]
        target = target_events[0]
        self.assertIsNotNone(creator["pair_id"])
        self.assertEqual(creator["pair_id"], target["pair_id"])
        self.assertEqual(creator["subject"], DEVELOPER)
        self.assertEqual(target["subject"], OTHER)
        self.assertEqual(creator["actor"], OTHER)
        self.assertEqual(target["actor"], OTHER)
        self.assertEqual(creator["payload"].get("countered"), False)
        self.assertEqual(target["payload"].get("countered"), False)

    def test_manager_decision_is_filed_to_the_developer_with_manager_actor(self):
        self.seed_ready()
        self.open_review()
        self.accept_review()

        events = self.events(DEVELOPER, "review.accepted")
        self.assertEqual(len(events), 1, self.read_log(DEVELOPER))
        event = events[0]
        self.assertEqual(event["subject"], DEVELOPER)
        self.assertEqual(event["actor"], ADMIN)
        self.assertEqual(event["actor_role"], "manager")
        self.assertEqual(event["payload"].get("decision"), "accepted")

        self.sync()
        self.assertEqual(len(self.events(DEVELOPER, "review.accepted")), 1)
        self.assertEqual(len(self.events(DEVELOPER, "review.opened")), 1)

    def test_no_title_note_or_free_text_enters_the_log(self):
        self.seed_ready()
        self.open_review()
        self.ok(
            "review",
            "send-back",
            "--sprint",
            SPRINT,
            "--admin",
            ADMIN,
            "--developer",
            DEVELOPER,
            "--note",
            "Please rewrite the widget title and add a note",
            env=self.env(),
        )

        raw = self.log_path().read_text(encoding="utf-8")
        for forbidden in (
            "Ship part 1",
            "Please rewrite the widget",
            "The plan must show real work",
            "detail:",
        ):
            self.assertNotIn(forbidden, raw)
        for event in self.events():
            self.assertNotIn("detail", event)
            for key in (event.get("payload") or {}):
                self.assertNotIn(key, {"detail", "note", "title", "error", "message"})
            for value in (event.get("payload") or {}).values():
                if isinstance(value, str):
                    self.assertNotIn(" ", value)

    # ── Self-view, admin view, and faults ──────────────────────────────────

    def test_my_metrics_is_self_only_and_never_lists_another_developer(self):
        self.seed_ready(DEVELOPER)
        self.seed_ready(OTHER, number=1)

        payload = self.ok(
            "my",
            "metrics",
            "--actor",
            DEVELOPER,
            "--json",
            env=self.env(),
        )
        data = payload["data"]
        self.assertEqual(data["developer"], DEVELOPER)
        self.assertEqual(data["current"]["sprint"], SPRINT)
        self.assertGreaterEqual(data["current"]["counters"].get("task.added", 0), 1)
        self.assertEqual(data["team_channel_posts"], 0)
        self.assertTrue(all(event["subject"] == DEVELOPER for event in data["events"]))
        self.assertNotIn(OTHER, json.dumps(data.get("current") or {}))
        self.assertLessEqual(len(data["history"]), 3)

        refused = self.fail(
            "NOT_AUTHORIZED",
            "my",
            "metrics",
            "--actor",
            DEVELOPER,
            "--developer",
            OTHER,
            env=self.env(),
        )
        self.assertEqual(refused["code"], "NOT_AUTHORIZED")

    def test_metrics_show_is_admin_only_and_resolves_an_alias(self):
        self.seed_ready()
        self.fail(
            "NOT_AUTHORIZED",
            "metrics",
            "show",
            "--user",
            DEVELOPER,
            "--actor",
            DEVELOPER,
            env=self.env(),
        )
        shown = self.ok(
            "metrics",
            "show",
            "--user",
            DEVELOPER,
            "--actor",
            ADMIN,
            "--last",
            "3",
            env=self.env(),
        )
        self.assertEqual(shown["data"]["developer"], DEVELOPER)
        self.assertEqual(shown["data"]["sprints"][0]["sprint"], SPRINT)

        document = self.read_log()
        document["aliases"] = ["jane.old"]
        self.write_yaml(f"{METRICS_RELATIVE}/{DEVELOPER}.yaml", document)
        alias = self.ok(
            "metrics",
            "show",
            "--user",
            "jane.old",
            "--actor",
            ADMIN,
            env=self.env(),
        )
        self.assertEqual(alias["data"]["developer"], DEVELOPER)

    def test_my_metrics_shows_recorded_faults_only_with_the_correction_path(self):
        log = {
            "schema_version": 1,
            "template_version": 1,
            "developer": DEVELOPER,
            "display_name": "Jane Doe",
            "aliases": [],
            "created_at": "2026-12-01T00:07:12+03:30",
            "updated_at": "2026-12-08T00:07:12+03:30",
            "events": [
                {
                    "schema_version": 1,
                    "event_id": f"{SPRINT}:{DEVELOPER}:fault.proposed:1",
                    "event": "fault.proposed",
                    "at": "2026-12-02T12:00:00+03:30",
                    "sprint": SPRINT,
                    "sprint_number": 12,
                    "subject": DEVELOPER,
                    "actor": "agent",
                    "actor_role": "agent",
                    "task_id": None,
                    "pair_id": None,
                    "payload": {"fault_type": "commitment_pattern"},
                },
                {
                    "schema_version": 1,
                    "event_id": f"{SPRINT}:{DEVELOPER}:fault.dismissed:1",
                    "event": "fault.dismissed",
                    "at": "2026-12-02T13:00:00+03:30",
                    "sprint": SPRINT,
                    "sprint_number": 12,
                    "subject": DEVELOPER,
                    "actor": ADMIN,
                    "actor_role": "manager",
                    "task_id": None,
                    "pair_id": None,
                    "payload": {"fault_type": "commitment_pattern"},
                },
                {
                    "schema_version": 1,
                    "event_id": f"{SPRINT}:{DEVELOPER}:fault.recorded:1",
                    "event": "fault.recorded",
                    "at": "2026-12-02T14:00:00+03:30",
                    "sprint": SPRINT,
                    "sprint_number": 12,
                    "subject": DEVELOPER,
                    "actor": "agent",
                    "actor_role": "agent",
                    "task_id": None,
                    "pair_id": None,
                    "payload": {"fault_type": "commitment_pattern", "severity": "low"},
                },
            ],
        }
        self.write_yaml(f"{METRICS_RELATIVE}/{DEVELOPER}.yaml", log)

        payload = self.ok(
            "my",
            "metrics",
            "--actor",
            DEVELOPER,
            "--json",
            env=self.env(),
        )
        faults = payload["data"]["faults"]
        self.assertEqual(len(faults), 1, faults)
        fault = faults[0]
        self.assertEqual(fault["fault_type"], "commitment_pattern")
        self.assertEqual(fault["severity"], "low")
        self.assertFalse(fault["corrected"])
        self.assertTrue(fault["correction_path"])
        self.assertNotIn("dismissed", json.dumps(payload["data"]).lower())
        self.assertNotIn("proposed", json.dumps(payload["data"]).lower())

        log["events"].append(
            {
                "schema_version": 1,
                "event_id": f"{SPRINT}:{DEVELOPER}:fault.corrected:1",
                "event": "fault.corrected",
                "at": "2026-12-03T09:00:00+03:30",
                "sprint": SPRINT,
                "sprint_number": 12,
                "subject": DEVELOPER,
                "actor": ADMIN,
                "actor_role": "manager",
                "task_id": None,
                "pair_id": None,
                "payload": {
                    "severity": "medium",
                    "corrects_event_id": f"{SPRINT}:{DEVELOPER}:fault.recorded:1",
                },
            }
        )
        self.write_yaml(f"{METRICS_RELATIVE}/{DEVELOPER}.yaml", log)
        corrected = self.ok(
            "my", "metrics", "--actor", DEVELOPER, "--json", env=self.env()
        )["data"]["faults"]
        self.assertEqual(len(corrected), 1)
        self.assertTrue(corrected[0]["corrected"])
        self.assertEqual(corrected[0]["severity"], "medium")

    def test_log_survives_restart_and_rejects_free_text_payloads(self):
        self.init_draft()
        self.compute()
        first = self.events()
        self.sync()
        self.assertEqual(len(self.events()), len(first))
        again = self.ok("my", "metrics", "--actor", DEVELOPER, env=self.env())
        self.assertEqual(again["data"]["developer"], DEVELOPER)

        # A hand-written free-text payload is rejected on append; sync reports
        # the failure instead of writing it.
        metadata, _body = self.read_draft(SPRINT, DEVELOPER)
        metadata.setdefault("audit", []).append(
            {
                "seq": len(metadata["audit"]) + 1,
                "at": "2026-12-05T12:00:00+03:30",
                "by": DEVELOPER,
                "role": "developer",
                "action": "task.edited",
                "task_id": f"{DEVELOPER}-T1",
                "detail": "title: free text",
            }
        )
        self.write_draft(SPRINT, DEVELOPER, metadata)
        # The audit itself is the replay source; the event payload stays empty
        # and the title never enters the log.
        self.sync()
        self.assertNotIn("free text", self.log_path().read_text(encoding="utf-8"))

    # ── Record replay: carry and notification ledgers ─────────────────────

    def test_sync_replays_a_catalogue_named_audit_action_from_a_parallel_flow(self):
        self.init_draft()
        metadata, _body = self.read_draft(SPRINT, DEVELOPER)
        metadata.setdefault("audit", []).append(
            {
                "seq": len(metadata["audit"]) + 1,
                "at": "2026-12-06T12:00:00+03:30",
                "by": "scheduler",
                "role": "scheduler",
                "action": "task.done",
                "task_id": f"{DEVELOPER}-T1",
                "detail": "done",
            }
        )
        metadata["audit"].append(
            {
                "seq": len(metadata["audit"]) + 1,
                "at": "2026-12-06T12:05:00+03:30",
                "by": DEVELOPER,
                "role": "developer",
                "action": "task.approved",
                "task_id": f"{DEVELOPER}-T1",
                "detail": "assignee confirmation completed the manager's self-consent",
            }
        )
        self.write_draft(SPRINT, DEVELOPER, metadata)

        self.sync()
        events = self.events(DEVELOPER, "task.done")
        self.assertEqual(len(events), 1, self.read_log(DEVELOPER))
        self.assertEqual(events[0]["task_id"], f"{DEVELOPER}-T1")
        self.assertEqual(events[0]["actor_role"], "scheduler")
        approved = self.events(DEVELOPER, "task.approved")
        self.assertEqual(len(approved), 1, self.read_log(DEVELOPER))
        self.assertEqual(approved[0]["actor"], DEVELOPER)
    def write_frontmatter(self, relative, metadata, body=""):
        text = (
            "---\n"
            + yaml.safe_dump(metadata, sort_keys=False, allow_unicode=True)
            + "---\n"
            + body
        )
        return self.write_text(relative, text)

    def test_sync_replays_carry_and_notification_records(self):
        self.init_draft()
        self.write_frontmatter(
            f"01_Sprints/{SPRINT}/planning/carry-over-review.md",
            {
                "schema_version": 1,
                "template_version": 1,
                "sprint": SPRINT,
                "sprint_number": 12,
                "timezone": "Asia/Tehran",
                "candidates": [
                    {
                        "task_id": f"{DEVELOPER}-T1",
                        "jira_key": "NAB-1",
                        "assignee": DEVELOPER,
                        "original_hours": 6,
                        "last_known_remaining": 6,
                    }
                ],
                "proposals": [],
                "unmatched": [],
                "imports": [],
                "report_log": [],
                "audit": [
                    {
                        "seq": 1,
                        "at": "2026-12-02T12:00:00+03:30",
                        "by": ADMIN,
                        "role": "manager",
                        "action": "carry.decided",
                        "task_id": f"{DEVELOPER}-T1",
                        "detail": "decision=approve; remaining=4h; reason=free text",
                    }
                ],
            },
        )
        self.write_text(
            f"01_Sprints/{SPRINT}/planning/notifications.yaml",
            yaml.safe_dump(
                {
                    "schema_version": 1,
                    "sprint": SPRINT,
                    "entries": [
                        {
                            "key": f"{SPRINT}:{OTHER}:awaiting_consent:2026-12-05:1",
                            "flow": "review",
                            "kind": "awaiting_consent",
                            "recipient": OTHER,
                            "due_at": "2026-12-05T09:00:00+03:30",
                            "window": "window",
                            "state": "sent",
                            "attempts": 1,
                            "first_attempt_at": "2026-12-05T09:00:00+03:30",
                            "last_attempt_at": "2026-12-05T09:00:00+03:30",
                            "sent_at": "2026-12-05T09:00:00+03:30",
                            "message_id": "post-1",
                            "channel_id": "channel",
                            "ref": "nabat-reminder/x",
                            "skip_reason": None,
                            "last_error": "some raw transport error",
                        }
                    ],
                },
                sort_keys=False,
            ),
        )

        self.sync()

        decided = self.events(DEVELOPER, "carry.decided")
        self.assertEqual(len(decided), 1, self.read_log(DEVELOPER))
        self.assertEqual(decided[0]["actor"], ADMIN)
        self.assertEqual(decided[0]["actor_role"], "manager")
        self.assertEqual(decided[0]["payload"].get("decision"), "approve")
        self.assertNotIn("free text", self.log_path(DEVELOPER).read_text(encoding="utf-8"))

        sent = self.events(OTHER, "notify.sent")
        self.assertEqual(len(sent), 1, self.read_log(OTHER))
        self.assertEqual(sent[0]["actor"], "scheduler")
        self.assertEqual(sent[0]["actor_role"], "scheduler")
        self.assertNotIn("raw transport", self.log_path(OTHER).read_text(encoding="utf-8"))
