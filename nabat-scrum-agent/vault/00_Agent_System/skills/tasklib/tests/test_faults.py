"""Fault proposals, consent, correction, and retention (#40).

Every test drives ``tasklib/cli.py`` as a subprocess against a throwaway vault
and asserts the JSON envelope and the vault files: the manager-only ledger, the
developer's metrics log, the immutable sprint snapshot, and the fixture DMs.
"""

from __future__ import annotations

import json
from pathlib import Path

import yaml

from .support import CliTestCase, ready_task

DEVELOPER = "jane.doe"
OTHER = "john.smith"
ADMIN = "alice.admin"
ADMIN2 = "bob.admin"
TEAM_CHANNEL = "channel-team"
MANAGEMENT_CHANNEL = "channel-management"
NOW = "2026-12-08T12:00:00+03:30"
LATER = "2026-12-20T12:00:00+03:30"
METRICS_RELATIVE = "02_Daily_Reports/team-metrics"
LEDGER_RELATIVE = "02_Daily_Reports/team-metrics/fault-proposals.yaml"
SPRINTS = [
    ("Sprint-11", 11, "2026-11-21", "2026-12-03", "completed"),
    ("Sprint-12", 12, "2026-12-03", "2026-12-14", "completed"),
    ("Sprint-13", 13, "2026-12-14", "2026-12-25", "active"),
]


def event(
    *,
    event_id: str,
    name: str,
    at: str = NOW,
    sprint: str,
    sprint_number: int,
    subject: str,
    actor: str = "agent",
    actor_role: str = "agent",
    task_id: str | None = None,
    pair_id: str | None = None,
    payload: dict | None = None,
) -> dict:
    return {
        "schema_version": 1,
        "event_id": event_id,
        "event": name,
        "at": at,
        "sprint": sprint,
        "sprint_number": sprint_number,
        "subject": subject,
        "actor": actor,
        "actor_role": actor_role,
        "task_id": task_id,
        "pair_id": pair_id,
        "payload": dict(payload or {}),
    }


class FaultHarness(CliTestCase):
    def setUp(self):
        super().setUp()
        self.write_team_mapping()
        self.write_registry(
            [
                {
                    "number": number,
                    "name": name,
                    "goal": "Ship the fault model",
                    "start_date": start,
                    "end_date": end,
                    "status": status,
                    "method": "scrum",
                }
                for name, number, start, end, status in SPRINTS
            ]
        )
        self.write_root_config()
        self.make_live()
        self.fixture_path = self.root / "mattermost-fixture.json"
        self.fixture_path.write_text(
            json.dumps(
                {
                    "unavailable": False,
                    "channel_id": MANAGEMENT_CHANNEL,
                    "team_channel_id": TEAM_CHANNEL,
                    "channel_name": "management",
                    "dm_channel_prefix": "dm-",
                    "post_id": "post-abc",
                    "permalink": "https://mattermost.example/nabat/pl/post-abc",
                    "dm_posts": [],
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
                "jira": {"project_keys": ["PROJ"]},
                "metrics": {"retention_sprints": 12},
                "faults": {
                    "decision_working_days": 2,
                    "reproposal_cooldown_sprints": 2,
                    "types": {
                        "commitment_pattern": {"min_consecutive_sprints": 2},
                        "responsiveness_pattern": {"min_sprints": 2},
                        "peer_pattern": {"min_expired": 2, "min_sprints": 2},
                    },
                    "severity": {
                        "medium_at_consecutive_sprints": 3,
                        "high_at_consecutive_sprints": 4,
                    },
                },
            },
        }
        (self.root / "config.yaml").write_text(
            yaml.safe_dump(data, sort_keys=False), encoding="utf-8"
        )

    def env(self, *, admins=(ADMIN, ADMIN2), **overrides):
        values = {
            "MM_ADMIN_USERS": ",".join(admins),
            "MM_MANAGEMENT_CHANNEL": "management",
            "MM_TEAM_CHANNEL": "team",
            "TASK_MATTERMOST_FIXTURE": str(self.fixture_path),
            "TASK_JIRA_FIXTURE": str(self.jira_path),
        }
        values.update(overrides)
        return values

    def log_path(self, developer=DEVELOPER) -> Path:
        return self.vault / METRICS_RELATIVE / f"{developer}.yaml"

    def ledger_path(self) -> Path:
        return self.vault / LEDGER_RELATIVE

    def read_ledger(self) -> dict:
        self.assertTrue(self.ledger_path().is_file(), "the fault ledger was not written")
        return yaml.safe_load(self.ledger_path().read_text(encoding="utf-8"))

    def write_log(self, events, developer=DEVELOPER):
        self.write_yaml(
            f"{METRICS_RELATIVE}/{developer}.yaml",
            {
                "schema_version": 1,
                "template_version": 1,
                "developer": developer,
                "display_name": developer,
                "aliases": [],
                "created_at": "2026-11-20T00:00:00+03:30",
                "updated_at": LATER,
                "events": list(events),
            },
        )

    def add_events(self, events, developer=DEVELOPER):
        existing = []
        if self.log_path(developer).is_file():
            existing = list(self.read_log(developer).get("events") or [])
        self.write_log(existing + list(events), developer)

    def read_log(self, developer=DEVELOPER) -> dict:
        self.assertTrue(self.log_path(developer).is_file(), "no metrics log was written")
        return yaml.safe_load(self.log_path(developer).read_text(encoding="utf-8"))

    def event_names(self, developer=DEVELOPER) -> list[str]:
        if not self.log_path(developer).is_file():
            return []
        return [str(item.get("event")) for item in self.read_log(developer)["events"]]

    def write_snapshot(self, sprint, *, jira_read="ok", number=None):
        number = number or next(
            item[1] for item in SPRINTS if item[0] == sprint
        )
        self.write_yaml(
            f"01_Sprints/{sprint}/planning/metrics-snapshot.yaml",
            {
                "schema_version": 1,
                "template_version": 1,
                "sprint": sprint,
                "sprint_number": number,
                "start_date": "2026-11-21",
                "end_date": "2026-12-03",
                "method": "scrum",
                "timezone": "Asia/Tehran",
                "generated_at": NOW,
                "generated_by": "nabat-scrum-agent",
                "event_count": 1,
                "jira_read": jira_read,
                "team": {"developers": 1, "tasks_done_from_jira": 0},
                "developers": [],
            },
        )

    def write_draft_tasks(self, sprint, tasks, developer=DEVELOPER, number=None):
        number = number or next(item[1] for item in SPRINTS if item[0] == sprint)
        self.write_draft(
            sprint,
            developer,
            {
                "schema_version": 1,
                "template_version": 1,
                "sprint": sprint,
                "sprint_number": number,
                "developer": developer,
                "display_name": developer,
                "tasks": list(tasks),
                "audit": [],
            },
        )

    def task(self, number=1, *, developer=DEVELOPER, state="written", **overrides):
        task = ready_task(developer=developer, number=number)
        task["state"] = state
        if state == "written":
            task["jira"]["key"] = f"PROJ-{100 + number}"
            task["jira"]["write_status"] = "written"
        task.update(overrides)
        return task

    def seed_commitment(self, sprint, *, done=False, task_number=1):
        task_id = f"{DEVELOPER}-T{task_number}"
        self.write_draft_tasks(sprint, [self.task(task_number)])
        events = [
            event(
                event_id=f"{sprint}:{DEVELOPER}:jira.write.succeeded:{task_id}",
                name="jira.write.succeeded",
                sprint=sprint,
                sprint_number=next(item[1] for item in SPRINTS if item[0] == sprint),
                subject=DEVELOPER,
                task_id=task_id,
            )
        ]
        if done:
            events.append(
                event(
                    event_id=f"{sprint}:{DEVELOPER}:task.done:{task_id}",
                    name="task.done",
                    sprint=sprint,
                    sprint_number=next(item[1] for item in SPRINTS if item[0] == sprint),
                    subject=DEVELOPER,
                    task_id=task_id,
                )
            )
        self.add_events(events)
        self.write_snapshot(sprint)
        return task_id

    def seed_peer(self, sprint, request_id):
        number = next(item[1] for item in SPRINTS if item[0] == sprint)
        self.add_events(
            [
                event(
                    event_id=f"{sprint}:{DEVELOPER}:peer.expired:{request_id}",
                    name="peer.expired",
                    sprint=sprint,
                    sprint_number=number,
                    subject=DEVELOPER,
                    task_id=request_id,
                )
            ]
        )

    def seed_notifications(self, sprint, *, responded=False, required=True):
        number = next(item[1] for item in SPRINTS if item[0] == sprint)
        entries = [
            {
                "key": f"{sprint}:{ADMIN}:escalation:2026-11-22:1",
                "flow": "escalation",
                "kind": "escalation",
                "recipient": ADMIN,
                "due_at": "2026-11-22T09:00:00+03:30",
                "window": "09:00-17:00",
                "state": "sent",
                "attempts": 1,
                "first_attempt_at": "2026-11-22T09:00:00+03:30",
                "last_attempt_at": "2026-11-22T09:00:00+03:30",
                "sent_at": "2026-11-22T09:00:00+03:30",
                "message_id": "post-escalation",
                "channel_id": "dm-alice.admin",
                "ref": "nabat-reminder/escalation",
                "skip_reason": None,
                "last_error": None,
            }
        ]
        if required:
            entries.append(
                {
                    "key": f"{sprint}:{DEVELOPER}:intake_reminder:2026-11-21:1",
                    "flow": "intake",
                    "kind": "intake_reminder",
                    "recipient": DEVELOPER,
                    "due_at": "2026-11-21T09:00:00+03:30",
                    "window": "09:00-17:00",
                    "state": "sent",
                    "attempts": 1,
                    "first_attempt_at": "2026-11-21T09:00:00+03:30",
                    "last_attempt_at": "2026-11-21T09:00:00+03:30",
                    "sent_at": "2026-11-21T09:00:00+03:30",
                    "message_id": "post-intake",
                    "channel_id": "dm-jane.doe",
                    "ref": "nabat-reminder/intake",
                    "skip_reason": None,
                    "last_error": None,
                }
            )
        self.write_yaml(
            f"01_Sprints/{sprint}/planning/notifications.yaml",
            {"schema_version": 1, "sprint": sprint, "entries": entries},
        )
        events = []
        if responded:
            events.append(
                event(
                    event_id=f"{sprint}:{DEVELOPER}:intake.submitted:1",
                    name="intake.submitted",
                    sprint=sprint,
                    sprint_number=number,
                    subject=DEVELOPER,
                    payload={"late": False},
                )
            )
        self.add_events(events)

    # ── Commands ────────────────────────────────────────────────────────────

    def propose(self, sprint="Sprint-13", *, now=NOW, actor="agent", extra=(), env=None):
        return self.ok(
            "faults",
            "propose",
            "--sprint",
            sprint,
            "--actor",
            actor,
            "--now",
            now,
            *extra,
            env=env or self.env(),
        )

    def decide(
        self,
        proposal,
        decision,
        *,
        severity=None,
        reason_code=None,
        actor=ADMIN,
        now=NOW,
        env=None,
        expect=0,
        dry_run=False,
    ):
        args = [
            "faults",
            "decide",
            "--proposal",
            proposal,
            "--decision",
            decision,
            "--actor",
            actor,
            "--now",
            now,
        ]
        if severity:
            args += ["--severity", severity]
        if reason_code:
            args += ["--reason-code", reason_code]
        if dry_run:
            args.append("--dry-run")
        if expect:
            return self.payload(self.vault_cli(*args, env=env or self.env()), expect)
        return self.ok(*args, env=env or self.env())

    def correct(
        self,
        proposal,
        *,
        severity=None,
        retract=False,
        actor=ADMIN,
        now=NOW,
        env=None,
        expect=0,
        dry_run=False,
    ):
        args = ["faults", "correct", "--proposal", proposal, "--actor", actor, "--now", now]
        if retract:
            args.append("--retract")
        if severity:
            args += ["--severity", severity]
        if dry_run:
            args.append("--dry-run")
        if expect:
            return self.payload(self.vault_cli(*args, env=env or self.env()), expect)
        return self.ok(*args, env=env or self.env())

    # ── Fixture readers ─────────────────────────────────────────────────────

    def history(self) -> list[dict]:
        return self.fixture_path.with_suffix(".sent.json").exists() and json.loads(
            self.fixture_path.with_suffix(".sent.json").read_text(encoding="utf-8")
        ) or []

    def dms(self, recipient=None) -> list[dict]:
        records = [item for item in self.history() if item.get("recipient")]
        if recipient is None:
            return records
        return [item for item in records if item["recipient"] == recipient]

    def team_posts(self) -> list[dict]:
        return [item for item in self.history() if item.get("channel_id") == TEAM_CHANNEL]

    def proposals(self) -> list[dict]:
        return list(self.read_ledger().get("proposals") or [])


class CommitmentDetectionTest(FaultHarness):
    def test_two_consecutive_sprints_produce_one_commitment_proposal(self):
        first = self.seed_commitment("Sprint-11", task_number=1)
        second = self.seed_commitment("Sprint-12", task_number=2)

        payload = self.propose()

        proposals = self.proposals()
        self.assertEqual(len(proposals), 1, payload)
        proposal = proposals[0]
        self.assertEqual(proposal["proposal_id"], f"Sprint-13:{DEVELOPER}:commitment_pattern")
        self.assertEqual(proposal["subject"], DEVELOPER)
        self.assertEqual(proposal["type"], "commitment_pattern")
        self.assertEqual(proposal["current_state"], "proposed")
        self.assertEqual(proposal["current_severity"], "low")
        self.assertEqual(proposal["evidence"]["consecutive_sprints"], 2)
        self.assertEqual(
            proposal["evidence"]["sprint_ids"], ["Sprint-11", "Sprint-12"]
        )
        self.assertEqual(
            sorted(proposal["evidence"]["task_ids"]), sorted([first, second])
        )
        self.assertEqual(proposal["evidence"]["occurrence_count"], 2)
        self.assertEqual(proposal["history"][0]["state"], "proposed")
        self.assertEqual(proposal["history"][0]["by"], "agent")

    def test_a_single_event_does_not_propose(self):
        self.seed_commitment("Sprint-12")
        payload = self.propose()
        self.assertEqual(payload["data"]["proposals"], [])
        self.assertFalse(self.ledger_path().exists())

    def test_a_done_task_does_not_count(self):
        self.seed_commitment("Sprint-11", done=True)
        self.seed_commitment("Sprint-12", done=True)
        self.propose()
        self.assertFalse(self.ledger_path().exists())

    def test_clarified_blocked_cancelled_and_never_written_tasks_never_count(self):
        events = []
        for sprint in ("Sprint-11", "Sprint-12"):
            number = next(item[1] for item in SPRINTS if item[0] == sprint)
            blocked = self.task(1)
            blocked["carry"] = dict(blocked["carry"])
            blocked["carry"]["proposal_id"] = f"{sprint}:{DEVELOPER}-T1"
            blocked["carry"]["kind"] = "blocked"
            cancelled = self.task(2, state="cancelled")
            never = self.task(3, state="ready")
            never["jira"]["key"] = None
            never["jira"]["write_status"] = "pending"
            self.write_draft_tasks(sprint, [blocked, cancelled, never])
            events.append(
                event(
                    event_id=f"{sprint}:{DEVELOPER}:jira.write.succeeded:{DEVELOPER}-T1",
                    name="jira.write.succeeded",
                    sprint=sprint,
                    sprint_number=number,
                    subject=DEVELOPER,
                    task_id=f"{DEVELOPER}-T1",
                )
            )
            self.write_snapshot(sprint)
            self.write_yaml(
                f"01_Sprints/{sprint}/planning/carry-over-review.md",
                {
                    "schema_version": 1,
                    "sprint": sprint,
                    "sprint_number": number,
                    "proposals": [
                        {"task_id": f"{DEVELOPER}-T1", "kind": "blocked", "decision": "approved"}
                    ],
                    "audit": [
                        {
                            "seq": 1,
                            "at": NOW,
                            "by": DEVELOPER,
                            "role": "developer",
                            "action": "carry.clarification_received",
                            "task_id": f"{DEVELOPER}-T1",
                            "detail": "kind=blocked",
                        }
                    ],
                },
            )
        self.write_log(events)
        self.propose()
        self.assertFalse(self.ledger_path().exists())

    def test_jira_unavailable_at_close_never_proposes_from_missing_done_data(self):
        events = []
        for sprint in ("Sprint-11", "Sprint-12"):
            number = next(item[1] for item in SPRINTS if item[0] == sprint)
            self.write_draft_tasks(sprint, [self.task(1)])
            events.append(
                event(
                    event_id=f"{sprint}:{DEVELOPER}:jira.write.succeeded:{DEVELOPER}-T1",
                    name="jira.write.succeeded",
                    sprint=sprint,
                    sprint_number=number,
                    subject=DEVELOPER,
                    task_id=f"{DEVELOPER}-T1",
                )
            )
            self.write_snapshot(sprint, jira_read="failed")
        self.write_log(events)
        self.propose()
        self.assertFalse(self.ledger_path().exists())

    def test_three_consecutive_sprints_raise_the_default_severity_to_medium(self):
        self.write_registry(
            [
                {
                    "number": number,
                    "name": f"Sprint-{number}",
                    "goal": "Ship the fault model",
                    "start_date": "2026-11-21",
                    "end_date": "2026-12-03",
                    "status": "completed" if number < 13 else "active",
                    "method": "scrum",
                }
                for number in (10, 11, 12, 13)
            ]
        )
        for number in (10, 11, 12):
            sprint = f"Sprint-{number}"
            self.write_draft_tasks(sprint, [self.task(1)], number=number)
            self.write_snapshot(sprint, number=number)
        self.write_log(
            [
                event(
                    event_id=f"Sprint-{number}:{DEVELOPER}:jira.write.succeeded:{DEVELOPER}-T1",
                    name="jira.write.succeeded",
                    sprint=f"Sprint-{number}",
                    sprint_number=number,
                    subject=DEVELOPER,
                    task_id=f"{DEVELOPER}-T1",
                )
                for number in (10, 11, 12)
            ]
        )
        self.propose()
        proposal = self.proposals()[0]
        self.assertEqual(proposal["current_severity"], "medium")
        self.assertEqual(proposal["evidence"]["consecutive_sprints"], 3)


class PeerAndResponsivenessTest(FaultHarness):
    def test_two_expired_peer_requests_across_two_sprints_propose(self):
        self.seed_peer("Sprint-11", f"{DEVELOPER}-R1")
        self.seed_peer("Sprint-12", f"{DEVELOPER}-R2")
        self.propose()
        proposal = self.proposals()[0]
        self.assertEqual(proposal["type"], "peer_pattern")
        self.assertEqual(
            sorted(proposal["evidence"]["peer_request_ids"]),
            [f"{DEVELOPER}-R1", f"{DEVELOPER}-R2"],
        )
        self.assertEqual(proposal["evidence"]["occurrence_count"], 2)

    def test_one_expired_peer_request_does_not_propose(self):
        self.seed_peer("Sprint-11", f"{DEVELOPER}-R1")
        self.propose()
        self.assertFalse(self.ledger_path().exists())

    def test_a_declined_peer_request_never_counts(self):
        self.write_log(
            [
                event(
                    event_id=f"Sprint-11:{DEVELOPER}:peer.expired:{DEVELOPER}-R1",
                    name="peer.expired",
                    sprint="Sprint-11",
                    sprint_number=11,
                    subject=DEVELOPER,
                    task_id=f"{DEVELOPER}-R1",
                ),
                event(
                    event_id=f"Sprint-11:{DEVELOPER}:peer.declined:{DEVELOPER}-R2",
                    name="peer.declined",
                    sprint="Sprint-11",
                    sprint_number=11,
                    subject=DEVELOPER,
                    task_id=f"{DEVELOPER}-R2",
                ),
                event(
                    event_id=f"Sprint-12:{DEVELOPER}:peer.declined:{DEVELOPER}-R3",
                    name="peer.declined",
                    sprint="Sprint-12",
                    sprint_number=12,
                    subject=DEVELOPER,
                    task_id=f"{DEVELOPER}-R3",
                ),
            ]
        )
        self.propose()
        self.assertFalse(self.ledger_path().exists())

    def test_two_sprints_of_an_unanswered_required_dm_propose(self):
        self.seed_notifications("Sprint-11")
        self.seed_notifications("Sprint-12")
        self.propose()
        proposal = self.proposals()[0]
        self.assertEqual(proposal["type"], "responsiveness_pattern")
        self.assertEqual(proposal["evidence"]["consecutive_sprints"], 2)
        self.assertEqual(len(proposal["evidence"]["reminder_keys"]), 2)

    def test_an_answered_required_dm_does_not_count(self):
        self.seed_notifications("Sprint-11", responded=True)
        self.seed_notifications("Sprint-12", responded=True)
        self.propose()
        self.assertFalse(self.ledger_path().exists())


class ConsentTest(FaultHarness):
    def proposal_id(self) -> str:
        self.seed_commitment("Sprint-11")
        self.seed_commitment("Sprint-12")
        self.propose()
        return self.proposals()[0]["proposal_id"]

    def test_the_proposal_dm_goes_to_every_admin_except_the_subject(self):
        self.seed_commitment("Sprint-11")
        self.seed_commitment("Sprint-12")
        env = self.env(admins=(ADMIN, ADMIN2, DEVELOPER))
        self.propose(env=env)

        self.assertEqual([item["recipient"] for item in self.dms(ADMIN)], [ADMIN])
        self.assertEqual([item["recipient"] for item in self.dms(ADMIN2)], [ADMIN2])
        self.assertEqual(self.dms(DEVELOPER), [])
        self.assertEqual(self.team_posts(), [])
        message = self.dms(ADMIN)[0]["message"]
        self.assertIn("commitment_pattern", message)
        self.assertIn("Sprint-13", message)
        self.assertNotIn("fault.proposed", self.event_names())

    def test_the_sole_admin_subject_lets_the_proposal_expire(self):
        self.seed_commitment("Sprint-11")
        self.seed_commitment("Sprint-12")
        env = self.env(admins=(DEVELOPER,))
        self.propose(env=env)

        proposal = self.proposals()[0]
        self.assertEqual(proposal["current_state"], "expired")
        self.assertEqual([item["state"] for item in proposal["history"]], ["proposed", "expired"])
        self.assertEqual(self.dms(), [])

    def test_silence_past_the_deadline_expires_and_records_nothing(self):
        proposal_id = self.proposal_id()
        payload = self.propose(now=LATER)

        proposal = next(item for item in self.proposals() if item["proposal_id"] == proposal_id)
        self.assertEqual(proposal["current_state"], "expired")
        self.assertNotIn("fault.recorded", self.event_names())
        self.assertEqual(self.dms(DEVELOPER), [])
        self.assertEqual(payload["data"]["proposals"], [])

    def test_deciding_an_expired_proposal_is_refused(self):
        proposal_id = self.proposal_id()
        self.propose(now=LATER)
        payload = self.decide(proposal_id, "record", now=LATER, expect=2)
        self.assertEqual(payload["code"], "FAULT_PROPOSAL_EXPIRED")

    def test_a_dismissal_writes_only_the_ledger_and_starts_a_two_sprint_cooldown(self):
        proposal_id = self.proposal_id()
        self.decide(proposal_id, "dismiss", reason_code="not_a_fault")

        proposal = self.proposals()[0]
        self.assertEqual(proposal["current_state"], "dismissed")
        self.assertEqual(proposal["current_severity"], None)
        self.assertEqual(proposal["cooldown_until_sprint"], "Sprint-15")
        self.assertEqual(proposal["history"][-1]["reason_code"], "not_a_fault")
        self.assertNotIn("fault.dismissed", self.event_names())
        self.assertNotIn("fault.recorded", self.event_names())
        self.assertEqual(self.dms(DEVELOPER), [])

        self.propose(sprint="Sprint-14")
        self.assertEqual(len(self.proposals()), 1, "a dismissed type is on cooldown")

        self.propose(sprint="Sprint-15")
        self.assertEqual(len(self.proposals()), 1, "the second cooldown sprint is still blocked")

        self.propose(sprint="Sprint-16")
        self.assertEqual(len(self.proposals()), 2, "the third sprint may propose again")

    def test_dismissal_requires_a_known_reason_code(self):
        proposal_id = self.proposal_id()
        payload = self.decide(proposal_id, "dismiss", reason_code="because", expect=2)
        self.assertEqual(payload["code"], "FAULT_INVALID_REASON_CODE")

    def test_the_subject_cannot_decide_and_the_subject_is_excluded(self):
        proposal_id = self.proposal_id()
        payload = self.decide(
            proposal_id,
            "record",
            actor=DEVELOPER,
            env=self.env(admins=(DEVELOPER, ADMIN)),
            expect=2,
        )
        self.assertEqual(payload["code"], "FAULT_SELF_DECISION")
        self.assertIn("خودتان", payload["message"])
        self.assertEqual(self.proposals()[0]["current_state"], "proposed")

    def test_record_writes_the_log_and_sends_one_neutral_developer_dm(self):
        proposal_id = self.proposal_id()
        before = len(self.dms(DEVELOPER))
        self.decide(proposal_id, "record", severity="high")

        records = [item for item in self.read_log()["events"] if item["event"] == "fault.recorded"]
        self.assertEqual(len(records), 1)
        record = records[0]
        self.assertEqual(record["subject"], DEVELOPER)
        self.assertEqual(record["actor"], ADMIN)
        self.assertEqual(record["actor_role"], "manager")
        self.assertEqual(record["payload"]["fault_type"], "commitment_pattern")
        self.assertEqual(record["payload"]["severity"], "high")
        self.assertEqual(record["payload"]["proposal_id"], proposal_id)

        proposal = self.proposals()[0]
        self.assertEqual(proposal["current_state"], "recorded")
        self.assertEqual(proposal["current_severity"], "high")

        sent = self.dms(DEVELOPER)
        self.assertEqual(len(sent), before + 1)
        message = sent[-1]["message"]
        self.assertIn("commitment_pattern", message)
        self.assertIn("high", message)
        self.assertIn("اصلاح", message)
        self.assertIn("خصوصی", message)

    def test_first_deciding_admin_wins(self):
        proposal_id = self.proposal_id()
        self.decide(proposal_id, "record", actor=ADMIN)
        payload = self.decide(proposal_id, "dismiss", actor=ADMIN2, expect=2)
        self.assertEqual(payload["code"], "FAULT_ALREADY_DECIDED")
        self.assertIn("قبلاً", payload["message"])
        self.assertEqual(self.proposals()[0]["current_state"], "recorded")

    def test_one_open_proposal_per_subject_and_type(self):
        self.seed_commitment("Sprint-11")
        self.seed_commitment("Sprint-12")
        self.propose()
        second = self.propose()
        self.assertEqual(len(self.proposals()), 1)
        self.assertEqual(second["data"]["proposals"], [])

    def test_pending_lists_the_evidence_and_deadline(self):
        self.proposal_id()
        payload = self.ok(
            "faults", "pending", "--actor", ADMIN, "--now", NOW, env=self.env()
        )
        items = payload["data"]["items"]
        self.assertEqual(len(items), 1)
        item = items[0]
        self.assertEqual(item["type"], "commitment_pattern")
        self.assertEqual(item["severity"], "low")
        self.assertEqual(item["evidence_count"], 2)
        self.assertTrue(item["deadline_at"])


class CorrectionTest(FaultHarness):
    def recorded(self) -> str:
        self.seed_commitment("Sprint-11")
        self.seed_commitment("Sprint-12")
        self.propose()
        proposal_id = self.proposals()[0]["proposal_id"]
        self.decide(proposal_id, "record")
        return proposal_id

    def test_a_correction_is_a_new_event_and_the_latest_state_wins(self):
        proposal_id = self.recorded()
        recorded_event = next(
            item for item in self.read_log()["events"] if item["event"] == "fault.recorded"
        )
        self.correct(proposal_id, severity="medium")

        corrected = [
            item for item in self.read_log()["events"] if item["event"] == "fault.corrected"
        ]
        self.assertEqual(len(corrected), 1)
        self.assertEqual(
            corrected[0]["payload"]["corrects_event_id"], recorded_event["event_id"]
        )
        proposal = self.proposals()[0]
        self.assertEqual(proposal["current_state"], "corrected")
        self.assertEqual(proposal["current_severity"], "medium")
        self.assertEqual(len(proposal["history"]), 3)
        self.assertNotIn("fault.retracted", self.event_names())

        view = self.ok("my", "metrics", "--actor", DEVELOPER, env=self.env())
        fault = view["data"]["faults"][0]
        self.assertTrue(fault["corrected"])
        self.assertEqual(fault["severity"], "medium")

    def test_a_retraction_leaves_the_snapshot_untouched_and_excludes_the_fault(self):
        self.seed_commitment("Sprint-11")
        self.seed_commitment("Sprint-12")
        snapshot_path = self.vault / "01_Sprints/Sprint-12/planning/metrics-snapshot.yaml"
        before = snapshot_path.read_bytes()

        self.propose()
        proposal_id = self.proposals()[0]["proposal_id"]
        self.decide(proposal_id, "record")
        self.correct(proposal_id, retract=True)

        self.assertEqual(snapshot_path.read_bytes(), before)
        proposal = self.proposals()[0]
        self.assertEqual(proposal["current_state"], "retracted")
        self.assertEqual(len(proposal["history"]), 3)

        view = self.ok("my", "metrics", "--actor", DEVELOPER, env=self.env())
        self.assertEqual(view["data"]["faults"], [])

        team = self.ok(
            "metrics", "team", "--sprint", "Sprint-13", "--actor", ADMIN, env=self.env()
        )
        row = next(
            item
            for item in team["data"]["developers"]
            if item["developer"] == DEVELOPER
        )
        self.assertEqual(row["faults_recorded"], 0, "a retracted fault stops counting")

    def test_correcting_a_proposal_that_was_never_recorded_is_refused(self):
        self.seed_commitment("Sprint-11")
        self.seed_commitment("Sprint-12")
        self.propose()
        proposal_id = self.proposals()[0]["proposal_id"]
        payload = self.correct(proposal_id, severity="high", expect=2)
        self.assertEqual(payload["code"], "FAULT_CORRECTION_INVALID")


class AuthorizationAndPrivacyTest(FaultHarness):
    def test_developers_cannot_read_or_decide_faults(self):
        self.seed_commitment("Sprint-11")
        self.seed_commitment("Sprint-12")
        self.propose()
        proposal_id = self.proposals()[0]["proposal_id"]

        for args in (
            ("faults", "pending", "--actor", DEVELOPER),
            ("faults", "decide", "--proposal", proposal_id, "--decision", "record", "--actor", DEVELOPER),
            ("faults", "correct", "--proposal", proposal_id, "--severity", "high", "--actor", DEVELOPER),
        ):
            payload = self.payload(self.vault_cli(*args, env=self.env()), 2)
            self.assertEqual(payload["code"], "NOT_AUTHORIZED", payload)

    def test_scheduler_may_propose_but_not_decide(self):
        self.seed_commitment("Sprint-11")
        self.seed_commitment("Sprint-12")
        self.propose(actor="scheduler")
        proposal_id = self.proposals()[0]["proposal_id"]
        payload = self.decide(proposal_id, "record", actor="scheduler", expect=2)
        self.assertEqual(payload["code"], "NOT_AUTHORIZED")

    def test_proposal_and_decision_never_post_to_a_team_channel(self):
        self.seed_commitment("Sprint-11")
        self.seed_commitment("Sprint-12")
        self.propose()
        self.decide(self.proposals()[0]["proposal_id"], "record")
        self.assertEqual(self.team_posts(), [])

    def test_dry_run_writes_no_ledger_no_log_and_no_dm(self):
        self.seed_commitment("Sprint-11")
        self.seed_commitment("Sprint-12")
        payload = self.propose(extra=("--dry-run",))
        self.assertEqual(payload["code"], "DRY_RUN")
        self.assertIs(payload["dry_run"], True)
        self.assertFalse(self.ledger_path().exists())
        self.assertEqual(self.dms(), [])
        self.assertEqual(self.event_names(), ["jira.write.succeeded", "jira.write.succeeded"])

    def test_decide_and_correct_dry_runs_write_nothing(self):
        self.seed_commitment("Sprint-11")
        self.seed_commitment("Sprint-12")
        self.propose()
        proposal_id = self.proposals()[0]["proposal_id"]

        dry = self.decide(proposal_id, "record", dry_run=True)
        self.assertEqual(dry["code"], "DRY_RUN")
        self.assertIs(dry["dry_run"], True)
        self.assertEqual(self.proposals()[0]["current_state"], "proposed")
        self.assertNotIn("fault.recorded", self.event_names())
        self.assertEqual(self.dms(DEVELOPER), [])

        self.decide(proposal_id, "record")
        before = len(self.read_log()["events"])
        corrected = self.correct(proposal_id, severity="high", dry_run=True)
        self.assertEqual(corrected["code"], "DRY_RUN")
        self.assertEqual(self.proposals()[0]["current_state"], "recorded")
        self.assertEqual(len(self.read_log()["events"]), before)


class RetentionTest(FaultHarness):
    def test_prune_keeps_the_current_and_last_twelve_closed_sprints(self):
        names = [f"Sprint-{number}" for number in range(1, 17)]
        self.write_registry(
            [
                {
                    "number": number,
                    "name": f"Sprint-{number}",
                    "goal": "retention",
                    "start_date": "2026-01-01",
                    "end_date": "2026-01-10",
                    "status": "active" if number == 16 else "completed",
                    "method": "scrum",
                }
                for number in range(1, 17)
            ]
        )
        events = [
            event(
                event_id=f"Sprint-{number}:{DEVELOPER}:task.added:1",
                name="task.added",
                sprint=f"Sprint-{number}",
                sprint_number=number,
                subject=DEVELOPER,
            )
            for number in range(1, 17)
        ]
        self.write_log(events)
        snapshot = self.write_yaml(
            "01_Sprints/Sprint-15/planning/metrics-snapshot.yaml",
            {"schema_version": 1, "sprint": "Sprint-15", "sprint_number": 15},
        )
        ledger = self.write_yaml(
            LEDGER_RELATIVE,
            {
                "schema_version": 1,
                "template_version": 1,
                "proposals": [{"proposal_id": "Sprint-1:jane.doe:peer_pattern", "subject": DEVELOPER}],
            },
        )
        snapshot_before = snapshot.read_bytes()
        ledger_before = ledger.read_bytes()

        payload = self.ok(
            "metrics",
            "prune",
            "--apply",
            "--actor",
            "scheduler",
            "--now",
            LATER,
            env=self.env(),
        )
        self.assertTrue(payload["data"]["removed"])
        kept = {
            item["sprint"]
            for item in self.read_log()["events"]
            if item["event"] == "task.added"
        }
        self.assertEqual(kept, set(names[3:]), names)
        self.assertEqual(snapshot.read_bytes(), snapshot_before)
        self.assertEqual(ledger.read_bytes(), ledger_before)

        again = self.ok(
            "metrics",
            "prune",
            "--apply",
            "--actor",
            "scheduler",
            "--now",
            LATER,
            env=self.env(),
        )
        self.assertEqual(again["data"]["removed"], {})

    def test_prune_without_apply_is_a_dry_run(self):
        self.write_log(
            [
                event(
                    event_id=f"Sprint-{number}:{DEVELOPER}:task.added:1",
                    name="task.added",
                    sprint=f"Sprint-{number}",
                    sprint_number=number,
                    subject=DEVELOPER,
                )
                for number in range(1, 17)
            ]
        )
        payload = self.payload(
            self.vault_cli(
                "metrics",
                "prune",
                "--actor",
                "scheduler",
                "--now",
                LATER,
                env=self.env(),
            ),
            0,
        )
        self.assertEqual(payload["code"], "DRY_RUN")
        self.assertEqual(len(self.read_log()["events"]), 16)
