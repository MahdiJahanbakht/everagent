"""Carry-over review opening, candidate detection, and developer proposals.

Every test drives ``tasklib/cli.py`` as a subprocess against a throwaway vault.
Jira is the JSON fixture selected by ``TASK_JIRA_FIXTURE`` and Mattermost is the
fixture selected by ``TASK_MATTERMOST_FIXTURE``; the assertions are the JSON
envelope, the ``planning/carry-over-review.md`` record, the Drafts (which this
ticket never writes), and the messages the fake transports recorded.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import frontmatter
import yaml

from .support import CliTestCase, ready_task

SKILLS_DIR = Path(__file__).resolve().parents[2]
if str(SKILLS_DIR) not in sys.path:
    sys.path.insert(0, str(SKILLS_DIR))

from tasklib import notify  # noqa: E402

DEVELOPER = "jane.doe"
OTHER = "john.smith"
ADMIN = "alice.admin"
SPRINT = "Sprint-11"
MANAGEMENT_CHANNEL = "channel-management"

# Sat–Wed workweek, Asia/Tehran. ``end_date`` is inclusive (the last day).
TEN_START, TEN_END = "2026-11-21", "2026-12-03"
TEN_OPEN = "2026-12-01T09:00:00+03:30"
TEN_REPLY_DEADLINE = "2026-12-02T17:00:00+03:30"
TEN_DECISION_OPEN = "2026-12-02T09:00:00+03:30"
TEN_CLOSE_TICK = "2026-12-04T00:05:00+03:30"

SEVEN_START, SEVEN_END = "2026-11-21", "2026-11-27"
SEVEN_OPEN = "2026-11-24T09:00:00+03:30"
SEVEN_REPLY_DEADLINE = "2026-11-25T17:00:00+03:30"

ONE_START, ONE_END = "2026-11-21", "2026-11-21"


class CarryHarness(CliTestCase):
    def setUp(self):
        super().setUp()
        self.write_team_mapping()
        self.write_registry(self.registry())
        self.write_root_config()
        self.make_live()
        self.mattermost_path = self.root / "mattermost-fixture.json"
        self.jira_path = self.root / "jira-fixture.json"
        self.mattermost()
        self.jira()

    # ── Fixtures ────────────────────────────────────────────────────────────

    def write_root_config(self):
        data = {"config_version": 2, "nabat": {"sprint": {"timezone": "Asia/Tehran"}}}
        (self.root / "config.yaml").write_text(
            yaml.safe_dump(data, sort_keys=False), encoding="utf-8"
        )

    def registry(self, *, start=TEN_START, end=TEN_END, name=SPRINT, number=11):
        return [
            {
                "number": number,
                "name": name,
                "goal": "Close the sprint",
                "start_date": start,
                "end_date": end,
                "status": "active",
                "method": "scrum",
                "jira_sprint_id": "7",
            }
        ]

    def mattermost(self, **overrides):
        document = {
            "unavailable": False,
            "channel_id": MANAGEMENT_CHANNEL,
            "channel_name": "management",
            "post_id": "carry-report-1",
            "permalink": "https://mattermost.example/pl/carry-report-1",
            "dm_channel_prefix": "dm-",
            "dm_posts": [],
        }
        document.update(overrides)
        self.mattermost_path.write_text(json.dumps(document), encoding="utf-8")
        return self.mattermost_path

    def jira(self, issues=None, **overrides):
        document = {"issues": list(issues or []), "calls": [], "searches": []}
        document.update(overrides)
        self.jira_path.write_text(json.dumps(document), encoding="utf-8")
        return self.jira_path

    def env(self, **overrides):
        values = {
            "TASK_MATTERMOST_FIXTURE": str(self.mattermost_path),
            "TASK_JIRA_FIXTURE": str(self.jira_path),
            "MM_ADMIN_USERS": ADMIN,
        }
        values.update(overrides)
        return values

    # ── Seeds ───────────────────────────────────────────────────────────────

    def written_task(
        self,
        developer=DEVELOPER,
        number=1,
        key="PROJ-101",
        *,
        hours=6,
        remaining=None,
        title=None,
        state="written",
    ):
        task = ready_task(developer=developer, number=number, hours=hours)
        task["state"] = state
        task["title"] = title or f"Ship part {number}"
        task["jira"].update(
            {
                "key": key,
                "write_status": "written" if state == "written" else "pending",
                "written_at": "2026-11-20T10:00:00+03:30" if state == "written" else None,
            }
        )
        if remaining is not None:
            task["carry"]["last_known_remaining"] = remaining
        return task

    def seed(self, developer=DEVELOPER, tasks=(), sprint=SPRINT):
        """Write a Draft straight to disk; carry detection only reads it."""
        metadata = {
            "schema_version": 1,
            "template_version": 1,
            "sprint": sprint,
            "sprint_number": 11,
            "sprint_registered": True,
            "developer": developer,
            "display_name": developer,
            "state": "written",
            "state_reason": "all tasks are written",
            "capacity_hours": 81,
            "capacity_status": "computed",
            "planned_hours": sum(
                float(task.get("hours_needed") or 0)
                for task in tasks
                if task.get("state") != "cancelled"
            ),
            "tasks": list(tasks),
            "created_at": "2026-11-20T10:00:00+03:30",
            "updated_at": "2026-11-20T10:00:00+03:30",
            "updated_by": developer,
            "revision": 1,
        }
        self.write_draft(sprint, developer, metadata)
        return metadata

    # ── Jira issue shape ────────────────────────────────────────────────────

    def issue(
        self,
        key="PROJ-101",
        summary="Ship part 1",
        *,
        category="indeterminate",
        status=None,
        sprint_id="7",
        sprint_name=SPRINT,
    ):
        names = {"new": "To Do", "indeterminate": "In Progress", "done": "Done"}
        fields = {
            "summary": summary,
            "status": {
                "name": status or names[category],
                "statusCategory": {"key": category, "name": names[category]},
            },
        }
        if sprint_id is not None:
            fields["sprint"] = {"id": str(sprint_id), "name": sprint_name}
        return {"key": key, "fields": fields}

    # ── Invocations ─────────────────────────────────────────────────────────

    def open(self, now, *extra, env=None):
        return self.vault_cli(
            "carry",
            "open",
            "--sprint",
            SPRINT,
            "--actor",
            ADMIN,
            "--now",
            now,
            *extra,
            env=env or self.env(),
        )

    def open_ok(self, now, *extra, env=None):
        payload = self.payload(self.open(now, *extra, env=env), 0)
        self.assertIs(payload["ok"], True, payload)
        return payload

    def collect(self, developer, reply, *extra, env=None, now="2026-12-01T10:00:00+03:30"):
        return self.vault_cli(
            "carry",
            "collect",
            "--sprint",
            SPRINT,
            "--developer",
            developer,
            "--reply",
            reply,
            "--actor",
            developer,
            "--now",
            now,
            *extra,
            env=env or self.env(),
        )

    def collect_ok(self, developer, reply, *extra, env=None, now="2026-12-01T10:00:00+03:30"):
        payload = self.payload(self.collect(developer, reply, *extra, env=env, now=now), 0)
        self.assertIs(payload["ok"], True, payload)
        return payload

    def propose(self, *args, env=None, now="2026-12-01T11:00:00+03:30"):
        return self.payload(
            self.vault_cli(
                "carry",
                "propose",
                "--sprint",
                SPRINT,
                "--admin",
                ADMIN,
                "--now",
                now,
                *args,
                env=env or self.env(),
            ),
            0,
        )

    def status(self, *extra, env=None, now=None):
        args = ["carry", "status", "--sprint", SPRINT, "--actor", ADMIN]
        if now:
            args += ["--now", now]
        args += list(extra)
        return self.payload(self.vault_cli(*args, env=env or self.env()), 0)

    def sweep(self, now, *extra, env=None):
        return self.vault_cli(
            "scheduler", "sweep", "--now", now, *extra, env=env or self.env()
        )

    def sweep_ok(self, now, *extra, env=None):
        payload = self.payload(self.sweep(now, *extra, env=env), 0)
        self.assertIs(payload["ok"], True, payload)
        return payload

    def ledger(self):
        path = self.sprint_root / SPRINT / "planning" / "notifications.yaml"
        return yaml.safe_load(path.read_text(encoding="utf-8"))

    def ledger_entries(self, kind=None):
        entries = (self.ledger() or {}).get("entries") or []
        if kind is None:
            return entries
        return [entry for entry in entries if entry.get("kind") == kind]

    # ── Reads ───────────────────────────────────────────────────────────────

    def record_path(self, sprint=SPRINT) -> Path:
        return self.sprint_root / sprint / "planning" / "carry-over-review.md"

    def record(self, sprint=SPRINT) -> dict:
        document = frontmatter.loads(self.record_path(sprint).read_text(encoding="utf-8"))
        return dict(document.metadata)

    def sent(self) -> list[dict]:
        path = self.mattermost_path.with_suffix(".sent.json")
        if not path.is_file():
            return []
        return json.loads(path.read_text(encoding="utf-8"))

    def dms(self) -> list[dict]:
        return [
            entry
            for entry in self.sent()
            if entry.get("channel_id", "").startswith("dm-")
            and entry.get("recipient") != ADMIN
        ]

    def admin_dms(self) -> list[dict]:
        return [
            entry
            for entry in self.sent()
            if entry.get("channel_id", "").startswith("dm-")
            and entry.get("recipient") == ADMIN
        ]

    def reports(self) -> list[dict]:
        return [
            entry
            for entry in self.sent()
            if entry.get("channel_id") == MANAGEMENT_CHANNEL
        ]


class CarryOpenTest(CarryHarness):
    def test_carry_reminder_kinds_are_catalogued(self):
        for kind, due, audience in (
            ("carry_open", "09:00 در دومین روز کاری مانده به پایان", "developer"),
            ("carry_reply", "09:00 در آخرین روز کاری", "developer"),
            ("carry_decision_open", "09:00 در آخرین روز کاری", "admin"),
        ):
            self.assertIn(kind, notify.CATALOGUE)
            self.assertEqual(notify.CATALOGUE[kind]["flow"], "carry")
            self.assertEqual(notify.CATALOGUE[kind]["due"], due)
            self.assertEqual(notify.CATALOGUE[kind]["audience"], audience)
        self.assertIn("carry_open", notify.CARRY_KINDS)

    def test_ten_working_day_open_schedule(self):
        self.seed(tasks=[self.written_task(number=1)])
        self.jira([self.issue("PROJ-101")])

        payload = self.open_ok(TEN_OPEN)

        self.assertEqual(payload["data"]["status"], "opened")
        self.assertEqual(payload["data"]["open_at"], TEN_OPEN)
        self.assertEqual(payload["data"]["reply_deadline"], TEN_REPLY_DEADLINE)
        self.assertEqual(payload["data"]["decision_open_at"], TEN_DECISION_OPEN)
        self.assertEqual(payload["data"]["close_tick"], TEN_CLOSE_TICK)

        record = self.record()
        self.assertEqual(record["opened_at"], TEN_OPEN)
        self.assertEqual(record["close_tick"], TEN_CLOSE_TICK)
        self.assertEqual(record["sprint"], SPRINT)
        self.assertEqual(record["sprint_number"], 11)

    def test_seven_day_open_schedule(self):
        self.write_registry(self.registry(start=SEVEN_START, end=SEVEN_END))
        self.seed(tasks=[self.written_task(number=1)])
        self.jira([self.issue("PROJ-101")])

        payload = self.open_ok(SEVEN_OPEN)

        self.assertEqual(payload["data"]["open_at"], SEVEN_OPEN)
        self.assertEqual(payload["data"]["reply_deadline"], SEVEN_REPLY_DEADLINE)
        self.assertEqual(payload["data"]["close_tick"], "2026-11-28T00:05:00+03:30")

    def test_one_working_day_sprint_compresses(self):
        self.write_registry(self.registry(start=ONE_START, end=ONE_END))
        self.seed(tasks=[self.written_task(number=1)])
        self.jira([self.issue("PROJ-101")])

        payload = self.open_ok("2026-11-21T09:00:00+03:30")

        self.assertEqual(payload["data"]["status"], "opened")
        self.assertEqual(payload["data"]["open_at"], "2026-11-21T09:00:00+03:30")
        self.assertEqual(
            payload["data"]["reply_deadline"], "2026-11-21T17:00:00+03:30"
        )
        self.assertEqual(payload["data"]["close_tick"], "2026-11-22T00:05:00+03:30")
        self.assertEqual(len(self.reports()), 1)

    def test_zero_working_day_sprint_records_zero_workdays_and_opens_nothing(self):
        self.write_registry(self.registry(start="2026-11-21", end="2026-11-23"))
        self.write_yaml(
            f"01_Sprints/{SPRINT}/planning/calendar.yaml",
            {"schema_version": 1, "workdays": ["thu"]},
        )
        self.seed(tasks=[self.written_task(number=1)])
        self.jira([self.issue("PROJ-101")])

        payload = self.open_ok("2026-11-21T09:00:00+03:30")

        self.assertEqual(payload["data"]["status"], "zero_workdays")
        self.assertEqual(self.reports(), [])
        self.assertEqual(self.dms(), [])
        record = self.record()
        self.assertEqual(record["candidates"], [])
        self.assertEqual(record["report_log"], [])
        self.assertEqual(record["audit"][0]["action"], "carry.review_skipped")
        self.assertIn("zero_workdays", record["audit"][0]["detail"])

    def test_open_before_the_scheduled_moment_writes_nothing(self):
        self.seed(tasks=[self.written_task(number=1)])
        self.jira([self.issue("PROJ-101")])

        payload = self.open_ok("2026-11-30T09:00:00+03:30")

        self.assertEqual(payload["data"]["status"], "scheduled")
        self.assertEqual(payload["data"]["open_at"], TEN_OPEN)
        self.assertFalse(self.record_path().exists())
        self.assertEqual(self.reports(), [])

    def test_open_is_idempotent_and_posts_the_report_once(self):
        self.seed(tasks=[self.written_task(number=1)])
        self.jira([self.issue("PROJ-101")])

        self.open_ok(TEN_OPEN)
        second = self.open_ok(TEN_OPEN)

        self.assertEqual(second["data"]["status"], "already_open")
        self.assertEqual(len(self.reports()), 1)
        record = self.record()
        self.assertEqual(len(record["report_log"]), 1)
        self.assertEqual(
            [entry["seq"] for entry in record["audit"]],
            list(range(1, len(record["audit"]) + 1)),
        )

    def test_dry_run_writes_and_sends_nothing(self):
        self.seed(tasks=[self.written_task(number=1)])
        self.jira([self.issue("PROJ-101")])

        payload = self.payload(self.open(TEN_OPEN, "--dry-run"), 0)

        self.assertEqual(payload["code"], "DRY_RUN")
        self.assertTrue(payload["dry_run"])
        self.assertFalse(self.record_path().exists())
        self.assertEqual(self.sent(), [])

    def test_jira_unavailable_writes_nothing(self):
        self.seed(tasks=[self.written_task(number=1)])
        self.jira([self.issue("PROJ-101")], unavailable=True)

        payload = self.payload(self.open(TEN_OPEN), 2)

        self.assertEqual(payload["code"], "CARRY_JIRA_UNAVAILABLE")
        self.assertFalse(self.record_path().exists())
        self.assertEqual(self.sent(), [])


class CarryCandidateTest(CarryHarness):
    def test_candidate_join_and_unmatched_flags(self):
        self.seed(DEVELOPER, [self.written_task(number=1, key="PROJ-101")])
        self.seed("sam.ghost", [self.written_task("sam.ghost", 1, "PROJ-102")])
        self.jira(
            [
                self.issue("PROJ-101", "Ship part 1"),
                self.issue("PROJ-102", "Ghost work"),
                self.issue("PROJ-103", "Unlinked work"),
            ]
        )

        payload = self.open_ok(TEN_OPEN)

        candidates = payload["data"]["candidates"]
        self.assertEqual([item["jira_key"] for item in candidates], ["PROJ-101"])
        self.assertEqual(candidates[0]["assignee"], DEVELOPER)
        self.assertEqual(candidates[0]["original_hours"], 6)
        self.assertEqual(candidates[0]["last_known_remaining"], 6)
        self.assertEqual(candidates[0]["jira_status_category"], "In Progress")

        unmatched = {item["jira_key"]: item["reason"] for item in payload["data"]["unmatched"]}
        self.assertEqual(unmatched["PROJ-102"], "needs_assignee")
        self.assertEqual(unmatched["PROJ-103"], "needs_vault_link")
        self.assertEqual(self.record()["proposals"], [])
        # Neither unmatched item counts or gets a DM.
        self.assertEqual([entry["recipient"] for entry in self.dms()], [DEVELOPER])

    def test_never_written_and_cancelled_tasks_are_excluded(self):
        never = self.written_task(number=1, key="PROJ-201", state="ready")
        cancelled = self.written_task(number=2, key="PROJ-202", state="cancelled")
        self.seed(DEVELOPER, [never, cancelled])
        self.jira([self.issue("PROJ-201"), self.issue("PROJ-202")])

        payload = self.open_ok(TEN_OPEN)

        self.assertEqual(payload["data"]["candidates"], [])
        self.assertEqual(payload["data"]["unmatched"], [])
        self.assertEqual(self.dms(), [])

    def test_closed_issue_is_dropped_with_a_reason(self):
        self.seed(tasks=[self.written_task(number=1, key="PROJ-101")])
        self.jira(
            [
                self.issue("PROJ-101"),
                self.issue("PROJ-301", "Closed before open", category="done"),
            ]
        )

        payload = self.open_ok(TEN_OPEN)

        reasons = {item["jira_key"]: item["reason"] for item in payload["data"]["unmatched"]}
        self.assertEqual(reasons["PROJ-301"], "closed")

    def test_last_known_remaining_prefers_carry_then_original_then_hours(self):
        carried = self.written_task(number=1, key="PROJ-101", hours=6, remaining=4)
        carried["carry"]["original_hours"] = 5
        plain = self.written_task(number=2, key="PROJ-102", hours=8)
        carried_original = self.written_task(number=3, key="PROJ-103", hours=6)
        carried_original["carry"]["original_hours"] = 7
        self.seed(DEVELOPER, [carried, plain, carried_original])
        self.jira(
            [
                self.issue("PROJ-101"),
                self.issue("PROJ-102"),
                self.issue("PROJ-103"),
            ]
        )

        payload = self.open_ok(TEN_OPEN)

        by_key = {item["jira_key"]: item for item in payload["data"]["candidates"]}
        self.assertEqual(by_key["PROJ-101"]["last_known_remaining"], 4)
        self.assertEqual(by_key["PROJ-101"]["original_hours"], 5)
        self.assertEqual(by_key["PROJ-102"]["last_known_remaining"], 8)
        self.assertEqual(by_key["PROJ-103"]["last_known_remaining"], 7)
        self.assertEqual(by_key["PROJ-103"]["original_hours"], 7)

    def test_search_paginates_at_fifty(self):
        self.seed(tasks=[self.written_task(number=1, key="PROJ-101")])
        issues = [self.issue(f"PROJ-{400 + index}", f"Extra {index}") for index in range(54)]
        # The joined issue sits past the first 50-result page.
        issues.append(self.issue("PROJ-101"))
        self.jira(issues)

        payload = self.open_ok(TEN_OPEN)

        self.assertEqual(len(payload["data"]["unmatched"]), 54)
        self.assertEqual(
            [item["jira_key"] for item in payload["data"]["candidates"]], ["PROJ-101"]
        )

    def test_one_dm_per_developer_lists_tasks_sorted_by_id(self):
        self.seed(
            DEVELOPER,
            [
                self.written_task(number=3, key="PROJ-103"),
                self.written_task(number=1, key="PROJ-101"),
            ],
        )
        self.seed(
            OTHER,
            [
                self.written_task(OTHER, 2, "PROJ-202"),
                self.written_task(OTHER, 1, "PROJ-201"),
            ],
        )
        self.jira(
            [
                self.issue("PROJ-103"),
                self.issue("PROJ-101"),
                self.issue("PROJ-202"),
                self.issue("PROJ-201"),
            ]
        )

        self.open_ok(TEN_OPEN)

        dms = self.dms()
        self.assertEqual(sorted(entry["recipient"] for entry in dms), [DEVELOPER, OTHER])
        for entry in dms:
            self.assertIn("remain <hours> <valid|reduced|extend>", entry["message"])
            self.assertIn("آخرین مقدار", entry["message"])
        jane_dm = next(entry for entry in dms if entry["recipient"] == DEVELOPER)
        self.assertLess(
            jane_dm["message"].index("jane.doe-T1"),
            jane_dm["message"].index("jane.doe-T3"),
        )


class CarryProposalTest(CarryHarness):
    def setUp(self):
        super().setUp()
        self.seed(
            DEVELOPER,
            [
                self.written_task(number=1, key="PROJ-101", hours=6),
                self.written_task(number=2, key="PROJ-102", hours=4),
            ],
        )
        self.jira([self.issue("PROJ-101"), self.issue("PROJ-102")])
        self.open_ok(TEN_OPEN)

    def proposal(self, task_id, record=None):
        record = record or self.record()
        matches = [item for item in record["proposals"] if item["task_id"] == task_id]
        self.assertEqual(len(matches), 1, matches)
        return matches[0]

    def test_valid_reduced_extend_blocked_and_scope_kinds(self):
        self.seed(
            DEVELOPER,
            [
                self.written_task(number=1, key="PROJ-101", hours=6),
                self.written_task(number=2, key="PROJ-102", hours=4),
                self.written_task(number=3, key="PROJ-103", hours=6),
                self.written_task(number=4, key="PROJ-104", hours=5),
                self.written_task(number=5, key="PROJ-105", hours=5),
            ],
        )
        self.jira(
            [
                self.issue("PROJ-101"),
                self.issue("PROJ-102"),
                self.issue("PROJ-103"),
                self.issue("PROJ-104"),
                self.issue("PROJ-105"),
            ]
        )
        self.record_path().unlink()
        self.open_ok(TEN_OPEN)

        self.collect_ok(DEVELOPER, "jane.doe-T1: remain 6 valid; done tests written")
        self.collect_ok(DEVELOPER, "jane.doe-T2: remain 3 reduced", "--confirm")
        self.collect_ok(DEVELOPER, "jane.doe-T3: remain 9 extend", "--confirm")
        self.collect_ok(DEVELOPER, "jane.doe-T4: blocked vendor sandbox access")
        self.collect_ok(DEVELOPER, "jane.doe-T5: scope add the CSV export")

        record = self.record()
        self.assertEqual(self.proposal("jane.doe-T1", record)["kind"], "valid")
        self.assertEqual(self.proposal("jane.doe-T1", record)["proposed_remaining"], 6)
        self.assertEqual(self.proposal("jane.doe-T1", record)["progress_note"], "tests written")
        self.assertEqual(self.proposal("jane.doe-T2", record)["kind"], "reduced")
        self.assertEqual(self.proposal("jane.doe-T2", record)["proposed_remaining"], 3)
        self.assertEqual(self.proposal("jane.doe-T3", record)["kind"], "extend")
        self.assertEqual(self.proposal("jane.doe-T3", record)["proposed_remaining"], 9)
        self.assertEqual(self.proposal("jane.doe-T4", record)["kind"], "blocked")
        self.assertEqual(
            self.proposal("jane.doe-T4", record)["blocked_reason"],
            "vendor sandbox access",
        )
        self.assertEqual(self.proposal("jane.doe-T4", record)["proposed_remaining"], 5)
        self.assertEqual(self.proposal("jane.doe-T5", record)["kind"], "scope_changed")
        self.assertEqual(
            self.proposal("jane.doe-T5", record)["scope_note"], "add the CSV export"
        )

    def test_free_text_confirmation_is_required_before_recording_a_reduction(self):
        first = self.collect_ok(DEVELOPER, "jane.doe-T1: remain 3 reduced")

        self.assertEqual(first["data"]["status"], "confirmation_required")
        self.assertEqual(first["data"]["parsed"][0]["kind"], "reduced")
        self.assertEqual(first["data"]["parsed"][0]["proposed_remaining"], 3)
        self.assertEqual(self.record()["proposals"], [])

        confirmed = self.collect_ok(
            DEVELOPER, "jane.doe-T1: remain 3 reduced", "--confirm"
        )

        self.assertEqual(confirmed["data"]["status"], "recorded")
        proposal = self.proposal("jane.doe-T1")
        self.assertEqual(proposal["verbatim_reply"], "jane.doe-T1: remain 3 reduced")
        self.assertEqual(proposal["source"], "developer")
        self.assertEqual(proposal["replied_at"], "2026-12-01T10:00:00+03:30")
        self.assertTrue(str(proposal["proposal_version"]).startswith("sha256:"))
        self.assertEqual(
            self.record()["audit"][-1]["action"], "carry.clarification_received"
        )

    def test_ambiguity_and_invalid_values_are_refused(self):
        payload = self.payload(self.collect(DEVELOPER, "remain 3 reduced"), 2)
        self.assertEqual(payload["code"], "CARRY_REPLY_INVALID")
        self.assertIn("تسک", " ".join(payload["details"].get("errors") or []))

        no_task = self.payload(
            self.collect(DEVELOPER, "jane.doe-T9: remain 3 reduced"), 2
        )
        self.assertEqual(no_task["code"], "CARRY_AMBIGUOUS")

        wrong_direction = self.payload(
            self.collect(DEVELOPER, "jane.doe-T1: remain 9 reduced"), 2
        )
        self.assertEqual(wrong_direction["code"], "CARRY_REPLY_INVALID")

    def test_partial_reply_leaves_the_rest_unclarified(self):
        self.collect_ok(DEVELOPER, "jane.doe-T1: remain 6 valid")

        payload = self.status(now="2026-12-02T18:00:00+03:30")

        self.assertEqual(payload["data"]["unclarified"], ["jane.doe-T2"])
        self.assertEqual(
            [item["kind"] for item in payload["data"]["proposals"]], ["valid"]
        )

    def test_no_reply_by_the_deadline_keeps_the_last_known_and_writes_nothing(self):
        before,_ = self.read_draft(SPRINT, DEVELOPER)
        self.open_ok("2026-12-02T18:00:00+03:30")  # idempotent refresh

        around,_ = self.read_draft(SPRINT, DEVELOPER)
        self.assertEqual(
            [task["carry"] for task in before["tasks"]],
            [task["carry"] for task in around["tasks"]],
        )
        record = self.record()
        self.assertEqual(record["proposals"], [])
        unclarified = [
            entry for entry in record["audit"] if entry["action"] == "carry.unclarified"
        ]
        self.assertEqual(len(unclarified), 2)

        status = self.status(now="2026-12-02T18:00:00+03:30")
        self.assertEqual(status["data"]["unclarified"], ["jane.doe-T1", "jane.doe-T2"])

        # A second refresh is idempotent: no duplicate audit entries.
        self.open_ok("2026-12-02T19:00:00+03:30")
        record = self.record()
        unclarified = [
            entry for entry in record["audit"] if entry["action"] == "carry.unclarified"
        ]
        self.assertEqual(len(unclarified), 2)

    def test_correction_before_a_decision_replaces_the_proposal_and_bumps_the_version(self):
        self.collect_ok(DEVELOPER, "jane.doe-T1: remain 3 reduced", "--confirm")
        first = self.proposal("jane.doe-T1")

        self.collect_ok(DEVELOPER, "jane.doe-T1: remain 7 extend", "--confirm")
        second = self.proposal("jane.doe-T1")

        self.assertEqual(second["kind"], "extend")
        self.assertEqual(second["proposed_remaining"], 7)
        self.assertNotEqual(first["proposal_version"], second["proposal_version"])
        kinds = [
            entry["detail"]
            for entry in self.record()["audit"]
            if entry["action"] == "carry.clarification_received"
        ]
        self.assertEqual(len(kinds), 2)

    def test_restart_resumes_from_the_record(self):
        self.collect_ok(DEVELOPER, "jane.doe-T1: remain 6 valid")

        # Every call is a fresh process; status proves the read path resumes.
        payload = self.status(now="2026-12-01T12:00:00+03:30")

        self.assertEqual(payload["data"]["sprint"], SPRINT)
        self.assertEqual(payload["data"]["proposals"][0]["task_id"], "jane.doe-T1")

    def test_admin_supplied_proposal_is_audited_and_only_admins_can_propose(self):
        payload = self.propose(
            "--developer",
            DEVELOPER,
            "--task-id",
            "jane.doe-T1",
            "--kind",
            "reduced",
            "--hours",
            "2",
            "--note",
            "developer is absent",
        )

        self.assertEqual(payload["data"]["status"], "recorded")
        proposal = self.proposal("jane.doe-T1")
        self.assertEqual(proposal["source"], "admin")
        self.assertEqual(proposal["supplied_by"], ADMIN)
        self.assertEqual(proposal["proposed_remaining"], 2)
        self.assertEqual(
            self.record()["audit"][-1]["action"], "carry.proposal_supplied"
        )

        refused = self.payload(
            self.vault_cli(
                "carry",
                "propose",
                "--sprint",
                SPRINT,
                "--admin",
                DEVELOPER,
                "--developer",
                DEVELOPER,
                "--task-id",
                "jane.doe-T2",
                "--kind",
                "reduced",
                "--hours",
                "2",
                env=self.env(),
            ),
            2,
        )
        self.assertEqual(refused["code"], "UNAUTHORIZED")

    def test_dry_run_collect_writes_nothing(self):
        payload = self.payload(
            self.collect(
                DEVELOPER, "jane.doe-T1: remain 6 valid", "--dry-run"
            ),
            0,
        )
        self.assertEqual(payload["code"], "DRY_RUN")
        self.assertEqual(self.record()["proposals"], [])


class CarryReportTest(CarryHarness):
    def test_report_goes_to_management_and_never_to_a_team_channel(self):
        self.seed(tasks=[self.written_task(number=1, key="PROJ-101")])
        self.jira(
            [
                self.issue("PROJ-101"),
                self.issue("PROJ-103", "Unlinked work"),
            ]
        )

        payload = self.open_ok(TEN_OPEN)

        reports = self.reports()
        self.assertEqual(len(reports), 1)
        self.assertEqual(reports[0]["channel_id"], MANAGEMENT_CHANNEL)
        for entry in self.sent():
            self.assertTrue(
                entry["channel_id"] == MANAGEMENT_CHANNEL
                or entry["channel_id"].startswith("dm-"),
                entry,
            )
        self.assertIn("PROJ-103", reports[0]["message"])
        self.assertIn("نیاز به پیوند با vault", reports[0]["message"])

        record = self.record()
        self.assertEqual(record["report"]["message_id"], "carry-report-1")
        self.assertEqual(
            record["report"]["permalink"],
            "https://mattermost.example/pl/carry-report-1",
        )
        self.assertEqual(record["report"]["opened_sha256"], record["report_log"][0]["sha256"])
        self.assertEqual(record["report_log"][0]["text"], reports[0]["message"])
        self.assertEqual(
            payload["data"]["report"]["message_id"], "carry-report-1"
        )

    def test_report_records_the_deadlines(self):
        self.seed(tasks=[self.written_task(number=1, key="PROJ-101")])
        self.jira([self.issue("PROJ-101")])

        self.open_ok(TEN_OPEN)

        record = self.record()
        self.assertEqual(record["report"]["decision_open_at"], TEN_DECISION_OPEN)
        status = self.status(now="2026-12-01T10:00:00+03:30")
        self.assertEqual(status["data"]["reply_deadline"], TEN_REPLY_DEADLINE)

    def test_feature_off_blocks_the_open(self):
        self.write_feature("schema_version: 1\nmode: off\n")
        self.seed(tasks=[self.written_task(number=1, key="PROJ-101")])
        self.jira([self.issue("PROJ-101")])

        payload = self.payload(self.open(TEN_OPEN), 2)

        self.assertEqual(payload["code"], "FEATURE_DISABLED")
        self.assertFalse(self.record_path().exists())


class CarrySweepTest(CarryHarness):
    def test_the_ten_working_day_sweep_opens_the_review_at_0900_once(self):
        self.seed(tasks=[self.written_task(number=1)])
        self.jira([self.issue("PROJ-101")])

        self.sweep_ok("2026-11-30T09:00:00+03:30")
        self.assertFalse(self.record_path().exists())

        opened = self.sweep_ok(TEN_OPEN)
        carry_open = opened["data"]["sprints"][0]["carry_open"]
        self.assertEqual(carry_open["status"], "opened")
        self.assertEqual(len(self.reports()), 1)
        developer_dms = self.dms()
        self.assertEqual(len(developer_dms), 1)
        self.assertIn("بازبینی انتقال", developer_dms[0]["message"])
        self.assertIn(f"ref: nabat-reminder/{SPRINT}:{DEVELOPER}:carry_open:", developer_dms[0]["message"])
        self.assertEqual(len(self.admin_dms()), 1)
        entries = self.ledger_entries("carry_open")
        self.assertEqual(len(entries), 2)
        self.assertEqual({entry["state"] for entry in entries}, {"sent"})

        # A second sweep at the same moment resumes; the ledger prevents a resend.
        self.sweep_ok(TEN_OPEN)
        self.assertEqual(len(self.reports()), 1)
        self.assertEqual(len(self.dms()), 1)
        self.assertEqual(len(self.ledger_entries("carry_open")), 2)

    def test_the_seven_day_sweep_sends_the_last_working_day_reply_reminder(self):
        self.write_registry(self.registry(start=SEVEN_START, end=SEVEN_END))
        self.seed(tasks=[self.written_task(number=1)])
        self.jira([self.issue("PROJ-101")])
        self.sweep_ok(SEVEN_OPEN)

        self.sweep_ok("2026-11-25T09:00:00+03:30")

        reminders = self.ledger_entries("carry_reply")
        self.assertEqual(len(reminders), 1)
        self.assertEqual(reminders[0]["recipient"], DEVELOPER)
        self.assertEqual(reminders[0]["state"], "sent")
        reply_dms = [
            item
            for item in self.dms()
            if ":carry_reply:" in item["message"]
        ]
        self.assertEqual(len(reply_dms), 1)
        self.assertIn(f"{DEVELOPER}-T1", reply_dms[0]["message"])

    def test_the_ten_working_day_sweep_sends_the_decision_open_reminder(self):
        self.seed(tasks=[self.written_task(number=1)])
        self.jira([self.issue("PROJ-101")])
        self.sweep_ok(TEN_OPEN)
        self.collect_ok(
            DEVELOPER,
            f"{DEVELOPER}-T1: remain 6 valid",
            now="2026-12-01T10:00:00+03:30",
        )

        self.sweep_ok(TEN_DECISION_OPEN)

        reminders = self.ledger_entries("carry_decision_open")
        self.assertEqual(len(reminders), 1)
        self.assertEqual(reminders[0]["recipient"], ADMIN)
        self.assertEqual(reminders[0]["state"], "sent")
        self.assertEqual(self.ledger_entries("carry_reply"), [])
        admin_messages = [item["message"] for item in self.admin_dms()]
        self.assertTrue(
            any(":carry_decision_open:" in message for message in admin_messages),
            admin_messages,
        )

    def test_a_deferred_window_writes_a_pending_row_and_sends_no_dm_yet(self):
        self.write_team_mapping(
            [
                {
                    "name": "Jane Doe",
                    "jira_username": "jane.doe",
                    "gitlab_username": "jdoe",
                    "mattermost_username": DEVELOPER,
                    "preferred_dm_hours": "10:00-18:00",
                    "role": "developer",
                },
                {
                    "name": "Alice Admin",
                    "jira_username": "alice.admin",
                    "gitlab_username": "aalice",
                    "mattermost_username": ADMIN,
                    "preferred_dm_hours": "08:00-19:00",
                    "role": "admin",
                },
            ]
        )
        self.seed(tasks=[self.written_task(number=1)])
        self.jira([self.issue("PROJ-101")])

        self.sweep_ok(TEN_OPEN)

        self.assertEqual(self.dms(), [])
        admin_entries = [
            entry
            for entry in self.ledger_entries("carry_open")
            if entry["recipient"] == ADMIN
        ]
        self.assertEqual(len(admin_entries), 1)
        self.assertEqual(admin_entries[0]["state"], "sent")
        developer_entries = [
            entry
            for entry in self.ledger_entries("carry_open")
            if entry["recipient"] == DEVELOPER
        ]
        self.assertEqual(len(developer_entries), 1)
        self.assertEqual(developer_entries[0]["state"], "pending")
        self.assertTrue(developer_entries[0]["body"])
        self.assertTrue(developer_entries[0]["due_at"])

        self.sweep_ok("2026-12-01T10:00:00+03:30")
        developer_dms = self.dms()
        self.assertEqual(len(developer_dms), 1)
        self.assertTrue(
            any(
                entry["recipient"] == DEVELOPER and entry["state"] == "sent"
                for entry in self.ledger_entries("carry_open")
            )
        )

    def test_a_failed_carry_open_dm_is_retried_on_the_next_sweep(self):
        self.seed(tasks=[self.written_task(number=1)])
        self.jira([self.issue("PROJ-101")])
        self.mattermost(fail_dm_users=[DEVELOPER])

        self.sweep_ok(TEN_OPEN)
        failed = [
            entry
            for entry in self.ledger_entries("carry_open")
            if entry["recipient"] == DEVELOPER
        ]
        self.assertEqual(len(failed), 1)
        self.assertEqual(failed[0]["state"], "failed")
        self.assertEqual(self.dms(), [])

        self.mattermost()  # the DM path is healthy again
        self.sweep_ok("2026-12-01T10:00:00+03:30")
        sent = [
            entry
            for entry in self.ledger_entries("carry_open")
            if entry["recipient"] == DEVELOPER
        ]
        self.assertEqual(len(sent), 1)
        self.assertEqual(sent[0]["state"], "sent")
        self.assertEqual(len(self.dms()), 1)

    def test_a_crash_between_the_carry_dm_and_ledger_write_is_recovered(self):
        self.seed(tasks=[self.written_task(number=1)])
        self.jira([self.issue("PROJ-101")])
        self.mattermost(crash_after_dm=True)

        crashed = self.sweep(TEN_OPEN)
        self.assertNotEqual(crashed.returncode, 0)
        delivery = [
            entry
            for entry in self.ledger_entries("carry_open")
            if entry["recipient"] == DEVELOPER
        ]
        self.assertEqual(len(delivery), 1)
        self.assertEqual(delivery[0]["state"], "sending")
        posts = self.dms()
        self.assertEqual(len(posts), 1)
        self.assertIn(f"ref: {delivery[0]['ref']}", posts[0]["message"])

        self.mattermost()  # healthy again
        self.sweep_ok("2026-12-01T09:11:00+03:30")

        adopted = [
            entry
            for entry in self.ledger_entries("carry_open")
            if entry["recipient"] == DEVELOPER
        ]
        self.assertEqual(len(adopted), 1)
        self.assertEqual(adopted[0]["state"], "sent")
        self.assertEqual(adopted[0]["message_id"], posts[0]["id"])
        self.assertEqual(len(self.dms()), 1)

    def test_no_backfill_after_the_reply_deadline(self):
        self.seed(tasks=[self.written_task(number=1)])
        self.jira([self.issue("PROJ-101")])

        self.sweep_ok("2026-12-02T18:00:00+03:30")

        self.assertFalse(self.record_path().exists())
        self.assertEqual(self.ledger_entries("carry_open"), [])
