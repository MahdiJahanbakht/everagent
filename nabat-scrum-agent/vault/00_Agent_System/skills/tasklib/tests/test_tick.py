"""The 00:05 lifecycle tick and its catch-up, through the public CLI.

Every test drives ``tasklib/cli.py`` as a subprocess against a throwaway vault.
Jira and Mattermost are the JSON fixtures selected by ``TASK_JIRA_FIXTURE`` and
``TASK_MATTERMOST_FIXTURE``. The assertions are the JSON envelope, the sprint
registry, the Drafts, the carry/review records, the fixture call order, the
scheduler state file, and the vault's Git history.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import frontmatter
import yaml

from .support import VAULT_DIR, CliTestCase, ready_task

DEVELOPER = "jane.doe"
OTHER = "john.smith"
ADMIN = "alice.admin"
MANAGEMENT_CHANNEL = "channel-management"
TEAM_CHANNEL = "channel-team"

OLD = "Sprint-11"
NEW = "Sprint-12"
OLD_START, OLD_END = "2026-11-21", "2026-12-02"
NEW_START, NEW_END = "2026-12-03", "2026-12-14"
TICK = "2026-12-03T00:05:00+03:30"


class TickHarness(CliTestCase):
    def setUp(self):
        super().setUp()
        self.write_team_mapping()
        self.write_root_config()
        self.make_live()
        self.mattermost_path = self.root / "mattermost-fixture.json"
        self.jira_path = self.root / "jira-fixture.json"
        self.mattermost()
        self.jira()

    # ── Configuration ───────────────────────────────────────────────────────

    def write_root_config(self):
        data = {
            "config_version": 2,
            "nabat": {
                "sprint": {"timezone": "Asia/Tehran"},
                "jira": {
                    "project_keys": ["PROJ"],
                    "service_username": "nabat-service",
                    "board_id": "42",
                },
            },
        }
        (self.root / "config.yaml").write_text(
            yaml.safe_dump(data, sort_keys=False), encoding="utf-8"
        )

    # ── Fixtures ────────────────────────────────────────────────────────────

    def mattermost(self, **overrides):
        document = {
            "unavailable": False,
            "fail_channel": False,
            "channel_id": MANAGEMENT_CHANNEL,
            "channel_name": "management",
            "team_channel_id": TEAM_CHANNEL,
            "post_id": "post-tick",
            "permalink": "https://mattermost.example/nabat/pl/post-tick",
            "dm_channel_prefix": "dm-",
            "fail_dm": False,
            "dm_posts": [],
        }
        document.update(overrides)
        self.mattermost_path.write_text(json.dumps(document), encoding="utf-8")
        return self.mattermost_path

    def jira(self, issues=None, sprints=None, boards=None, **overrides):
        document = {
            "issues": list(issues or []),
            "sprints": list(
                sprints
                if sprints is not None
                else [{"id": "7", "name": OLD, "state": "active"}]
            ),
            "boards": list(
                boards
                if boards is not None
                else [{"id": "42", "name": "Nabat", "type": "scrum"}]
            ),
            "next_key": 201,
            "next_sprint": 8,
            "calls": [],
            "searches": [],
        }
        document.update(overrides)
        self.jira_path.write_text(json.dumps(document), encoding="utf-8")
        return self.jira_path

    def env(self, **overrides):
        values = {
            "TASK_JIRA_FIXTURE": str(self.jira_path),
            "TASK_MATTERMOST_FIXTURE": str(self.mattermost_path),
            "MM_ADMIN_USERS": ADMIN,
            "MM_TEAM_CHANNEL": "team",
            "MM_MANAGEMENT_CHANNEL": "management",
        }
        values.update(overrides)
        return values

    # ── Seeds ───────────────────────────────────────────────────────────────

    def sprint(
        self,
        number,
        name,
        start,
        end,
        *,
        status="planned",
        method="scrum",
        jira_sprint_id=None,
        goal="Ship it",
    ):
        entry = {
            "number": number,
            "name": name,
            "goal": goal,
            "start_date": start,
            "end_date": end,
            "status": status,
            "method": method,
            "created_by": "admin",
            "created_at": "2026-11-20T10:00:00+00:00",
            "updated_by": "admin",
            "updated_at": "2026-11-20T10:00:00+00:00",
            "started_at": "2026-11-21T00:05:00+00:00" if status == "active" else None,
            "ended_at": None,
            "announcements": {"start": status == "active", "end": False},
        }
        if jira_sprint_id:
            entry["jira_sprint_id"] = str(jira_sprint_id)
        return entry

    def adjacent_registry(self, *, old_status="active", new_status="planned"):
        return [
            self.sprint(
                11,
                OLD,
                OLD_START,
                OLD_END,
                status=old_status,
                jira_sprint_id="7",
            ),
            self.sprint(12, NEW, NEW_START, NEW_END, status=new_status),
        ]

    def task(self, developer=DEVELOPER, number=1, hours=6, **overrides):
        return ready_task(developer=developer, number=number, hours=hours, **overrides)

    def seed_draft(self, sprint, developer, tasks, *, extra=None):
        self.ok(
            "draft", "init", "--sprint", sprint, "--actor", developer, env=self.env()
        )
        metadata, _body = self.read_draft(sprint, developer)
        metadata["tasks"] = list(tasks)
        metadata["planned_hours"] = sum(
            float(task.get("hours_needed") or 0)
            for task in tasks
            if task.get("state") != "cancelled"
        )
        if extra:
            metadata.update(extra)
        self.write_draft(sprint, developer, metadata)
        if tasks:
            self.ok(
                "capacity",
                "compute",
                "--sprint",
                sprint,
                "--developer",
                developer,
                "--actor",
                developer,
                "--today",
                NEW_START,
                env=self.env(),
            )
        return metadata

    def approve(self, sprint, developer=DEVELOPER, now="2026-12-02T12:00:00+03:30"):
        self.vault_cli(
            "review",
            "open",
            "--sprint",
            sprint,
            "--actor",
            ADMIN,
            "--now",
            now,
            "--no-send",
            env=self.env(),
        )
        self.ok(
            "review",
            "accept",
            "--sprint",
            sprint,
            "--admin",
            ADMIN,
            "--developer",
            developer,
            env=self.env(),
        )

    def seed_approved(self, sprint, tasks=None, developer=DEVELOPER):
        tasks = tasks or [self.task(developer=developer)]
        self.seed_draft(sprint, developer, tasks)
        self.approve(sprint, developer=developer)
        return tasks

    # ── Invocations ─────────────────────────────────────────────────────────

    def tick(self, now=TICK, *extra, env=None):
        return self.vault_cli("scheduler", "tick", "--now", now, *extra, env=env or self.env())

    def tick_ok(self, now=TICK, *extra, env=None):
        payload = self.payload(self.tick(now, *extra, env=env), 0)
        self.assertIs(payload["ok"], True, payload)
        return payload

    def catch_up(self, now=TICK, *extra, env=None):
        return self.vault_cli(
            "scheduler", "catch-up", "--now", now, *extra, env=env or self.env()
        )

    def catch_up_ok(self, now=TICK, *extra, env=None):
        payload = self.payload(self.catch_up(now, *extra, env=env), 0)
        self.assertIs(payload["ok"], True, payload)
        return payload

    # ── Reading the fixtures and the vault ──────────────────────────────────

    def fixture_document(self):
        return json.loads(self.jira_path.read_text(encoding="utf-8"))

    def calls(self, tool=None):
        calls = self.fixture_document().get("calls") or []
        if tool is None:
            return calls
        return [call for call in calls if call.get("tool") == tool]

    def tool_order(self):
        return [call.get("tool") for call in self.calls()]

    def history(self):
        path = self.mattermost_path.with_suffix(".sent.json")
        if not path.exists():
            return []
        return json.loads(path.read_text(encoding="utf-8"))

    def team_posts(self):
        return [
            record
            for record in self.history()
            if record.get("channel_id") == TEAM_CHANNEL
        ]

    def management_posts(self):
        return [
            record
            for record in self.history()
            if record.get("channel_id") == MANAGEMENT_CHANNEL
        ]

    def dms(self, recipient=None):
        return [
            record
            for record in self.history()
            if record.get("recipient")
            and (recipient is None or record.get("recipient") == recipient)
        ]

    def registry(self):
        return yaml.safe_load(
            (self.sprint_root / "sprint-registry.yaml").read_text(encoding="utf-8")
        )

    def registry_sprint(self, name):
        return next(
            sprint
            for sprint in self.registry()["sprints"]
            if sprint.get("name") == name
        )

    def state_path(self):
        return self.sprint_root / ".scheduler-state.yaml"

    def state(self):
        return yaml.safe_load(self.state_path().read_text(encoding="utf-8"))

    def draft_task(self, sprint, developer=DEVELOPER, task_id=None):
        metadata, _body = self.read_draft(sprint, developer)
        for task in metadata.get("tasks") or []:
            if task_id is None or task.get("id") == task_id:
                return metadata, task
        return metadata, None

    def jira_sprint(self, sprint_id):
        return next(
            (
                sprint
                for sprint in self.fixture_document().get("sprints") or []
                if str(sprint.get("id")) == str(sprint_id)
            ),
            None,
        )

    def written_task(self, developer=DEVELOPER, number=1, key="PROJ-101", hours=6):
        task = self.task(developer=developer, number=number, hours=hours)
        task["state"] = "written"
        task["jira"].update(
            {
                "key": key,
                "write_status": "written",
                "written_at": "2026-11-20T10:00:00+03:30",
            }
        )
        return task

    def jira_issue(self, key="PROJ-101", summary="Ship part 1", *, sprint_id="7", sprint_name=OLD):
        return {
            "key": key,
            "fields": {
                "summary": summary,
                "status": {
                    "name": "In Progress",
                    "statusCategory": {"key": "indeterminate", "name": "In Progress"},
                },
                "sprint": {"id": str(sprint_id), "name": sprint_name},
            },
        }

    def open_carry(self, sprint=OLD, now="2026-12-01T09:00:00+03:30"):
        return self.payload(
            self.vault_cli(
                "carry",
                "open",
                "--sprint",
                sprint,
                "--actor",
                ADMIN,
                "--now",
                now,
                "--no-send",
                env=self.env(),
            ),
            0,
        )

    def carry_record(self, sprint=OLD):
        path = self.sprint_root / sprint / "planning" / "carry-over-review.md"
        return dict(frontmatter.loads(path.read_text(encoding="utf-8")).metadata)

    # ── Git ─────────────────────────────────────────────────────────────────

    def make_git_repo(self):
        def run(*args):
            return subprocess.run(
                ["git", "-C", str(self.vault), *args],
                capture_output=True,
                text=True,
                check=True,
            )

        subprocess.run(["git", "init", str(self.vault)], capture_output=True, check=True)
        run("config", "user.email", "test@example.com")
        run("config", "user.name", "Test")
        run("add", "-A")
        run("commit", "-m", "seed")
        return run

    def commits(self):
        result = subprocess.run(
            ["git", "-C", str(self.vault), "log", "--format=%s"],
            capture_output=True,
            text=True,
        )
        return [line for line in result.stdout.splitlines() if line.strip()]


class AdjacentTickTest(TickHarness):
    def test_one_tick_completes_starts_migrates_writes_and_announces(self):
        self.write_registry(self.adjacent_registry())
        self.seed_approved(NEW)

        payload = self.tick_ok()

        # Registry: one tick closes the old sprint and starts the successor.
        self.assertEqual(self.registry_sprint(OLD)["status"], "completed")
        self.assertEqual(self.registry_sprint(NEW)["status"], "active")
        self.assertEqual(payload["data"]["registry"]["transitions"][0]["to"], "completed")

        # Migration happened before the writer; the Jira sprint is attached.
        self.assertEqual(self.registry_sprint(NEW)["jira_sprint_id"], "8")
        order = self.tool_order()
        self.assertIn("jira_create_sprint", order)
        self.assertIn("jira_create_issue", order)
        self.assertLess(order.index("jira_create_sprint"), order.index("jira_create_issue"))
        self.assertEqual(self.jira_sprint("7")["state"], "closed")
        self.assertEqual(self.jira_sprint("8")["state"], "active")
        self.assertEqual(self.registry_sprint(NEW)["jira_sprint_id"], "8")

        # The writer wrote the approved task into the new sprint.
        _metadata, task = self.draft_task(NEW)
        self.assertEqual(task["state"], "written")
        self.assertEqual(task["jira"]["write_status"], "written")
        self.assertTrue(task["jira"]["key"])

        # Start/end announcements went to the team channel exactly once.
        messages = [post["message"] for post in self.team_posts()]
        self.assertEqual(len(messages), 2, self.history())
        self.assertTrue(any(OLD in message and "پایان یافت" in message for message in messages))
        start_message = next(
            message for message in messages if NEW in message and "فعال شد" in message
        )
        self.assertIn("1 تأییدشده/نوشته‌شده", start_message)
        self.assertIn("6h", start_message)
        self.assertTrue(self.registry_sprint(OLD)["announcements"]["end"])
        self.assertTrue(self.registry_sprint(NEW)["announcements"]["start"])

        # One state file records the tick.
        state = self.state()
        self.assertEqual(state["last_tick_at"], TICK)
        self.assertEqual(state["last_tick_result"], "ok")
        self.assertIn("last_sweep_at", state)
        self.assertIn("late_tick_minutes", state)

    def test_a_second_tick_writes_nothing_new(self):
        self.write_registry(self.adjacent_registry())
        self.seed_approved(NEW)

        self.tick_ok()
        writes_before = [
            call
            for call in self.calls()
            if call["tool"]
            in (
                "jira_create_sprint",
                "jira_create_issue",
                "jira_update_sprint",
                "jira_add_issues_to_sprint",
            )
        ]
        history_before = len(self.history())

        self.tick_ok("2026-12-03T00:35:00+03:30")

        writes_after = [
            call
            for call in self.calls()
            if call["tool"]
            in (
                "jira_create_sprint",
                "jira_create_issue",
                "jira_update_sprint",
                "jira_add_issues_to_sprint",
            )
        ]
        self.assertEqual(writes_after, writes_before)
        self.assertEqual(len(self.history()), history_before)
        self.assertEqual(self.state()["last_tick_at"], "2026-12-03T00:35:00+03:30")


class LatePrimaryConsentTest(TickHarness):
    def test_a_late_primary_accept_writes_immediately_through_the_one_writer(self):
        self.write_registry(
            [
                self.sprint(
                    11,
                    OLD,
                    OLD_START,
                    OLD_END,
                    status="active",
                    jira_sprint_id="7",
                )
            ]
        )
        self.seed_draft(OLD, DEVELOPER, [self.task()])
        self.payload(
            self.vault_cli(
                "review",
                "open",
                "--sprint",
                OLD,
                "--actor",
                ADMIN,
                "--now",
                "2026-12-02T12:00:00+03:30",
                "--no-send",
                env=self.env(),
            ),
            0,
        )

        payload = self.payload(
            self.vault_cli(
                "review",
                "accept",
                "--sprint",
                OLD,
                "--admin",
                ADMIN,
                "--developer",
                DEVELOPER,
                "--now",
                "2026-12-03T10:00:00+03:30",
                env=self.env(),
            ),
            0,
        )

        self.assertTrue(payload["data"]["late"])
        self.assertEqual(payload["data"]["write"]["mode"], "immediate")
        self.assertEqual(payload["data"]["write"]["counts"]["written"], 1)
        _metadata, task = self.draft_task(OLD)
        self.assertEqual(task["state"], "written")
        self.assertEqual(task["jira"]["write_status"], "written")
        self.assertEqual(len(self.calls("jira_create_issue")), 1)

    def test_a_batch_before_the_start_is_not_written_by_the_accept(self):
        self.write_registry(
            [
                self.sprint(
                    11,
                    OLD,
                    OLD_START,
                    OLD_END,
                    status="active",
                    jira_sprint_id="7",
                )
            ]
        )
        self.seed_draft(OLD, DEVELOPER, [self.task()])
        self.payload(
            self.vault_cli(
                "review",
                "open",
                "--sprint",
                OLD,
                "--actor",
                ADMIN,
                "--now",
                "2026-12-02T12:00:00+03:30",
                "--no-send",
                env=self.env(),
            ),
            0,
        )

        payload = self.payload(
            self.vault_cli(
                "review",
                "accept",
                "--sprint",
                OLD,
                "--admin",
                ADMIN,
                "--developer",
                DEVELOPER,
                "--now",
                "2026-11-20T10:00:00+03:30",
                env=self.env(),
            ),
            0,
        )

        self.assertFalse(payload["data"]["late"])
        self.assertIsNone(payload["data"].get("write"))
        self.assertEqual(self.calls("jira_create_issue"), [])


class ManagerAssignedExpiryTickTest(TickHarness):
    def test_the_close_tick_expires_an_unconfirmed_manager_assignment(self):
        self.write_registry(
            [
                self.sprint(
                    11,
                    OLD,
                    "2026-12-01",
                    "2026-12-20",
                    status="active",
                    jira_sprint_id="7",
                )
            ]
        )
        self.ok(
            "task",
            "assign",
            "--sprint",
            OLD,
            "--admin",
            ADMIN,
            "--assignee",
            DEVELOPER,
            "--title",
            "Wire the webhook",
            "--cause",
            "Payments are not reconciled.",
            "--proposed-solution",
            "Parse and reconcile.",
            "--criterion",
            "It reconciles.",
            "--hours",
            "6",
            "--now",
            "2026-12-03T10:00:00+03:30",
            "--no-send",
            env=self.env(),
        )
        self.write_registry(
            [
                self.sprint(
                    11,
                    OLD,
                    "2026-12-01",
                    "2026-12-20",
                    status="completed",
                    jira_sprint_id="7",
                )
            ]
        )

        payload = self.tick_ok("2026-12-21T00:05:00+03:30")

        self.assertIn(f"{DEVELOPER}-T1", payload["data"]["review_expire"][0]["tasks"])
        _metadata, task = self.draft_task(OLD)
        self.assertEqual(task["state"], "cancelled")
        self.assertEqual(task["origin"], "manager-assigned")
        self.assertIn("consent_expired", _metadata["audit"][-1]["detail"])


class AwaitingConsentTickTest(TickHarness):
    def test_the_0005_tick_sends_the_awaiting_consent_nudge(self):
        self.write_registry(
            [
                self.sprint(
                    11,
                    OLD,
                    "2026-12-01",
                    "2026-12-20",
                    status="active",
                    jira_sprint_id="7",
                )
            ]
        )
        self.seed_draft(OLD, DEVELOPER, [self.task()])
        self.payload(
            self.vault_cli(
                "review",
                "open",
                "--sprint",
                OLD,
                "--actor",
                ADMIN,
                "--now",
                "2026-12-02T12:00:00+03:30",
                "--no-send",
                env=self.env(),
            ),
            0,
        )

        payload = self.tick_ok("2026-12-05T00:05:00+03:30")

        admins = self.dms(ADMIN)
        self.assertEqual(len(admins), 1, self.history())
        self.assertIn("در انتظار بازبینی", admins[0]["message"])
        self.assertEqual(
            [item["action"] for item in payload["data"]["awaiting_consent"]], ["sent"]
        )
        ledger = yaml.safe_load(
            (self.sprint_root / OLD / "planning" / "notifications.yaml").read_text(
                encoding="utf-8"
            )
        )
        entries = {entry["key"]: entry for entry in ledger["entries"]}
        entry = entries[f"{OLD}:{ADMIN}:awaiting_consent:2026-12-05:0005"]
        self.assertEqual(entry["state"], "sent")
        self.assertEqual(entry["window"], "outside")

        self.tick_ok("2026-12-05T00:35:00+03:30")
        self.assertEqual(len(self.dms(ADMIN)), 1, self.history())


class CutoverTickTest(TickHarness):
    def active_below_cutover(self):
        self.write_registry(
            [
                self.sprint(
                    11,
                    OLD,
                    "2026-12-01",
                    "2026-12-20",
                    status="planned",
                )
            ]
        )
        self.seed_draft(OLD, DEVELOPER, [self.task()])
        self.payload(
            self.vault_cli(
                "review",
                "open",
                "--sprint",
                OLD,
                "--actor",
                ADMIN,
                "--now",
                "2026-12-02T12:00:00+03:30",
                "--no-send",
                env=self.env(),
            ),
            0,
        )
        self.ok(
            "review",
            "accept",
            "--sprint",
            OLD,
            "--admin",
            ADMIN,
            "--developer",
            DEVELOPER,
            "--now",
            "2026-12-02T13:00:00+03:30",
            env=self.env(),
        )
        self.write_registry(
            [
                self.sprint(
                    11,
                    OLD,
                    "2026-12-01",
                    "2026-12-20",
                    status="active",
                    jira_sprint_id="7",
                )
            ]
        )

    def test_the_tick_skips_a_writer_below_the_cutover(self):
        self.active_below_cutover()
        self.feature_mode("live", cutover=12)

        payload = self.tick_ok()

        self.assertEqual(self.calls("jira_create_issue"), [])
        self.assertEqual(payload["data"]["writer"][0]["skipped"]["reason"], "below_cutover")
        self.assertEqual(payload["data"]["counts"]["written"], 0)

    def test_the_tick_writes_at_the_cutover(self):
        self.active_below_cutover()
        self.feature_mode("live", cutover=11)

        payload = self.tick_ok()

        self.assertEqual(payload["data"]["counts"]["written"], 1)
        self.assertEqual(len(self.calls("jira_create_issue")), 1)


class MigrationFailureTest(TickHarness):
    def test_a_failed_migration_skips_the_writer_and_retries_next_tick(self):
        self.write_registry(self.adjacent_registry())
        self.seed_approved(NEW)
        document = self.fixture_document()
        document["failures"] = [
            {"tool": "jira_create_sprint", "class": "transient", "times": 1}
        ]
        self.jira_path.write_text(json.dumps(document), encoding="utf-8")

        payload = self.tick_ok()

        self.assertEqual(self.registry_sprint(NEW)["status"], "active")
        self.assertIsNone(self.registry_sprint(NEW)["jira_sprint_id"])
        self.assertEqual(payload["data"]["migration"][0]["status"], "failed")
        # Tasks stay approved; the writer never ran for this sprint.
        _metadata, task = self.draft_task(NEW)
        self.assertEqual(task["state"], "approved")
        self.assertEqual(task["jira"]["write_status"], "pending")
        self.assertEqual(self.calls("jira_create_issue"), [])
        # The failure is a management anomaly, not a team post.
        self.assertEqual(len(self.team_posts()), 1)  # the end announcement only
        anomalies = [
            post
            for post in self.management_posts()
            if "jira_migration_failed" in post["message"]
        ]
        self.assertEqual(len(anomalies), 1, self.management_posts())

        # The next tick retries the migration and then writes the task.
        self.tick_ok("2026-12-03T00:35:00+03:30")
        self.assertEqual(self.registry_sprint(NEW)["jira_sprint_id"], "8")
        _metadata, task = self.draft_task(NEW)
        self.assertEqual(task["state"], "written")
        self.assertTrue(self.calls("jira_create_issue"))


class WriterFailureTest(TickHarness):
    def test_a_writer_failure_does_not_block_carry_import(self):
        self.write_registry(self.adjacent_registry())
        self.seed_draft(OLD, DEVELOPER, [self.written_task()])
        document = self.fixture_document()
        document["issues"] = [self.jira_issue()]
        self.jira_path.write_text(json.dumps(document), encoding="utf-8")
        self.open_carry()
        self.seed_approved(
            NEW,
            tasks=[
                self.task(DEVELOPER, number=1),
                self.task(DEVELOPER, number=2),
            ],
        )
        document = self.fixture_document()
        document["failures"] = [
            {"tool": "jira_create_issue", "class": "transient", "times": 2}
        ]
        self.jira_path.write_text(json.dumps(document), encoding="utf-8")

        payload = self.tick_ok()

        counts = payload["data"]["writer"][0]["counts"]
        self.assertGreaterEqual(counts["failed"], 1)
        self.assertGreaterEqual(counts["written"], 1)
        # The failed task is retried next tick, the written one is not.
        metadata, _task = self.draft_task(NEW, DEVELOPER)
        failed = [
            task
            for task in metadata.get("tasks") or []
            if (task.get("jira") or {}).get("write_status") == "failed"
        ]
        self.assertEqual(len(failed), 1, metadata.get("tasks"))
        self.assertEqual(failed[0]["state"], "approved")
        # Carry import still ran: the successor Draft now holds the issue.
        carried = [
            task
            for task in metadata.get("tasks") or []
            if (task.get("carry") or {}).get("from_sprint") == OLD
        ]
        self.assertEqual(len(carried), 1, metadata.get("tasks"))

        # The next tick retries only the failed task; the written one is kept.
        document = self.fixture_document()
        document["failures"] = []
        self.jira_path.write_text(json.dumps(document), encoding="utf-8")
        created_before = len(self.calls("jira_create_issue"))
        self.tick_ok("2026-12-03T00:35:00+03:30")
        metadata, _task = self.draft_task(NEW, DEVELOPER)
        planned = [
            task
            for task in metadata.get("tasks") or []
            if task.get("origin") == "sprint-plan"
        ]
        self.assertEqual({task["state"] for task in planned}, {"written"})
        self.assertEqual(len(self.calls("jira_create_issue")), created_before + 1)


class AnnouncementRetryTest(TickHarness):
    def test_a_failed_start_announcement_stays_unmarked_and_retries(self):
        self.write_registry(self.adjacent_registry())
        self.seed_approved(NEW)
        self.mattermost(fail_team=True)

        first = self.tick_ok()
        self.assertEqual(
            self.registry_sprint(NEW)["announcements"]["start"], False
        )
        self.assertFalse(
            any(
                item.get("event") == "start" and item.get("status") == "sent"
                for item in first["data"]["announcements"]
            )
        )

        self.mattermost()
        self.tick_ok("2026-12-03T00:35:00+03:30")

        self.assertEqual(self.registry_sprint(NEW)["announcements"]["start"], True)
        starts = [
            post
            for post in self.team_posts()
            if NEW in post["message"] and "فعال شد" in post["message"]
        ]
        self.assertEqual(len(starts), 1, self.history())


class CarryCloseAndImportTest(TickHarness):
    def test_close_marks_unanswered_and_imports_into_the_successor(self):
        self.write_registry(self.adjacent_registry())
        self.seed_draft(OLD, DEVELOPER, [self.written_task()])
        document = self.fixture_document()
        document["issues"] = [self.jira_issue()]
        self.jira_path.write_text(json.dumps(document), encoding="utf-8")
        self.open_carry()

        # An undecided manager-review batch in the closing sprint expires.
        self.seed_draft(OLD, OTHER, [self.task(OTHER, state="ready")])
        self.payload(
            self.vault_cli(
                "review",
                "open",
                "--sprint",
                OLD,
                "--actor",
                ADMIN,
                "--now",
                "2026-12-01T12:00:00+03:30",
                "--no-send",
                env=self.env(),
            ),
            0,
        )

        payload = self.tick_ok()

        record = self.carry_record(OLD)
        self.assertEqual(record["closed_at"], TICK)
        self.assertTrue(
            any(entry["action"] == "carry.unclarified" for entry in record["audit"])
        )
        self.assertEqual(len(payload["data"]["review_expire"][0]["expired"]), 1)

        successor, _body = self.read_draft(NEW, DEVELOPER)
        carried = [
            task
            for task in successor.get("tasks") or []
            if (task.get("carry") or {}).get("from_sprint") == OLD
        ]
        self.assertEqual(len(carried), 1, successor.get("tasks"))
        self.assertEqual(carried[0]["origin"], "carried")
        self.assertEqual(carried[0]["state"], "written")

        start_message = next(
            post["message"]
            for post in self.team_posts()
            if NEW in post["message"] and "فعال شد" in post["message"]
        )
        self.assertIn("منتقل‌شده", start_message)
        self.assertIn("1 منتقل‌شده", start_message)

        # The expired task is cancelled and never carried.
        expired_metadata, expired_task = self.draft_task(OLD, OTHER)
        self.assertEqual(expired_task["state"], "cancelled")
        self.assertNotEqual(expired_task["manager_consent"], "approved")


class ClosedSprintGateTest(TickHarness):
    def test_an_approved_task_in_a_completed_sprint_is_never_written(self):
        self.write_registry(
            [
                self.sprint(
                    11, OLD, OLD_START, OLD_END, status="completed", jira_sprint_id="7"
                )
            ]
        )
        self.seed_draft(
            OLD,
            DEVELOPER,
            [self.task(DEVELOPER, state="approved", manager_consent="approved")],
        )

        self.tick_ok()

        _metadata, task = self.draft_task(OLD)
        self.assertEqual(task["state"], "approved")
        self.assertEqual(self.calls("jira_create_issue"), [])
        self.assertEqual(self.team_posts(), [])
        # No open sprint is an anomaly, posted to management.
        self.assertTrue(
            any("no_open_sprint" in post["message"] for post in self.management_posts())
        )


class ZeroTaskTest(TickHarness):
    def test_a_zero_task_sprint_writes_nothing_and_dms_nobody(self):
        self.write_registry(self.adjacent_registry())
        self.ok("draft", "init", "--sprint", NEW, "--actor", DEVELOPER, env=self.env())

        self.tick_ok()

        self.assertEqual(self.calls("jira_create_issue"), [])
        self.assertEqual(self.dms(), [])
        self.assertEqual(len(self.team_posts()), 2)


class KanbanAndProvisionalTest(TickHarness):
    def test_a_kanban_iteration_migrates_and_writes_nothing(self):
        self.write_registry(
            [
                self.sprint(
                    11,
                    OLD,
                    OLD_START,
                    OLD_END,
                    status="completed",
                    jira_sprint_id="7",
                ),
                self.sprint(
                    12, NEW, NEW_START, NEW_END, status="planned", method="kanban"
                ),
            ]
        )

        payload = self.tick_ok()

        sprint = self.registry_sprint(NEW)
        self.assertEqual(sprint["status"], "active")
        self.assertIsNone(sprint["jira_sprint_id"])
        self.assertEqual(self.calls("jira_create_sprint"), [])
        self.assertEqual(self.calls("jira_create_issue"), [])
        self.assertEqual(payload["data"]["migration"], [])

    def test_a_provisional_draft_only_produces_an_anomaly(self):
        self.write_registry(
            [
                self.sprint(
                    11,
                    OLD,
                    OLD_START,
                    OLD_END,
                    status="completed",
                    jira_sprint_id="7",
                )
            ]
        )
        self.ok(
            "draft",
            "init",
            "--sprint",
            "Sprint-99",
            "--actor",
            DEVELOPER,
            "--provisional",
            env=self.env(),
        )

        self.tick_ok()

        self.assertEqual(self.team_posts(), [])
        self.assertEqual(self.calls("jira_create_issue"), [])
        self.assertTrue(
            any("no_open_sprint" in post["message"] for post in self.management_posts())
        )
        self.assertTrue((self.sprint_root / "Sprint-99" / "drafts" / f"{DEVELOPER}.md").is_file())


class OverlapConflictTest(TickHarness):
    def test_overlapping_active_sprints_write_nothing_and_ask_admins(self):
        self.write_registry(
            [
                self.sprint(
                    11,
                    OLD,
                    "2026-11-21",
                    "2026-12-10",
                    status="active",
                    jira_sprint_id="7",
                ),
                self.sprint(
                    12,
                    NEW,
                    "2026-11-28",
                    "2026-12-08",
                    status="active",
                    jira_sprint_id="8",
                ),
            ]
        )
        self.seed_draft(OLD, DEVELOPER, [self.task(DEVELOPER)])

        payload = self.tick_ok()

        self.assertEqual(self.calls("jira_create_issue"), [])
        self.assertEqual(self.team_posts(), [])
        self.assertEqual(payload["data"]["writer"], [])
        self.assertTrue(
            any(
                item.get("type") == "active_conflict"
                for item in payload["data"]["anomalies"]
            )
        )
        self.assertTrue(
            any(
                "active_conflict" in post["message"]
                for post in self.management_posts()
            )
        )


class DryRunTest(TickHarness):
    def test_a_dry_run_changes_nothing_anywhere(self):
        self.write_registry(self.adjacent_registry())
        self.seed_approved(NEW)
        # Seeding runs a real accept, which may already have delivered its D7
        # notice if the wall clock is inside the recipient's window. The dry
        # run's contract is that it adds nothing, so compare against the
        # history as it stands, not against an empty one.
        before = self.history()

        payload = self.tick_ok(TICK, "--dry-run")

        self.assertEqual(payload["code"], "DRY_RUN")
        self.assertIs(payload["dry_run"], True)
        self.assertEqual(self.registry_sprint(OLD)["status"], "active")
        self.assertEqual(self.registry_sprint(NEW)["status"], "planned")
        self.assertIsNone(self.registry_sprint(NEW).get("jira_sprint_id"))
        self.assertEqual(self.calls("jira_create_sprint"), [])
        self.assertEqual(self.calls("jira_create_issue"), [])
        self.assertEqual(self.calls("jira_update_sprint"), [])
        self.assertEqual(self.history(), before)
        self.assertFalse(self.state_path().exists())
        self.assertFalse((self.sprint_root / ".locks" / "scheduler.lock").exists())
        _metadata, task = self.draft_task(NEW)
        self.assertEqual(task["state"], "approved")


class CatchUpTest(TickHarness):
    def _seed_stale_state(self, last_tick_at="2026-12-01T20:00:00+03:30"):
        self.write_yaml(
            "01_Sprints/.scheduler-state.yaml",
            {
                "schema_version": 1,
                "last_tick_at": last_tick_at,
                "last_tick_result": "ok",
                "last_sweep_at": None,
                "last_sweep_result": None,
                "late_tick_minutes": 0,
            },
        )

    def test_catch_up_runs_once_when_the_last_tick_is_over_25_hours_old(self):
        self.write_registry(self.adjacent_registry())
        self.seed_approved(NEW)
        self._seed_stale_state()

        first = self.catch_up_ok()
        self.assertTrue(first["data"]["ran"])
        self.assertEqual(self.registry_sprint(NEW)["status"], "active")

        before = len(self.team_posts())
        second = self.catch_up_ok("2026-12-03T01:05:00+03:30")

        self.assertFalse(second["data"]["ran"])
        self.assertEqual(second["data"]["catch_up_decision"]["reason"], "fresh")
        self.assertEqual(len(self.team_posts()), before)

    def test_a_missing_state_file_catches_up_on_startup(self):
        self.write_registry(self.adjacent_registry())
        self.seed_approved(NEW)

        payload = self.catch_up_ok()

        self.assertTrue(payload["data"]["ran"])
        self.assertEqual(
            payload["data"]["catch_up_decision"]["reason"], "missing_last_tick"
        )
        self.assertTrue(self.state_path().exists())

    def test_a_fresh_tick_is_not_caught_up_again(self):
        self.write_registry(self.adjacent_registry())
        self.seed_approved(NEW)
        self.tick_ok("2026-12-03T00:05:00+03:30")

        payload = self.catch_up_ok("2026-12-03T09:00:00+03:30")

        self.assertFalse(payload["data"]["ran"])


class CommitTest(TickHarness):
    def test_one_tick_makes_one_vault_commit(self):
        self.write_registry(self.adjacent_registry())
        self.seed_approved(NEW)
        self.make_git_repo()

        payload = self.tick_ok()

        commit = payload["data"]["commit"]
        self.assertEqual(commit["status"], "committed", commit)
        self.assertEqual(commit["push"], "no_upstream")
        self.assertEqual(len(self.commits()), 2)
        self.assertTrue(self.commits()[0].startswith("چرخه اسپرینت: تیک · 2026-12-03"))

    def test_the_tick_commit_never_stages_runtime_state_or_temp_files(self):
        self.write_registry(self.adjacent_registry())
        self.seed_approved(NEW)
        (self.vault / ".gitignore").write_text(
            (VAULT_DIR / ".gitignore").read_text(encoding="utf-8"),
            encoding="utf-8",
        )
        self.make_git_repo()
        (self.sprint_root / ".scheduler-state.yaml").write_text(
            "schema_version: 1\n", encoding="utf-8"
        )
        (self.sprint_root / ".jane.doe.md.1234.tmp").write_text(
            "half-written\n", encoding="utf-8"
        )

        self.tick_ok()

        result = subprocess.run(
            ["git", "-C", str(self.vault), "show", "--name-only", "--format="],
            capture_output=True,
            text=True,
        )
        committed = [line for line in result.stdout.splitlines() if line.strip()]
        self.assertNotIn("01_Sprints/.scheduler-state.yaml", committed)
        self.assertFalse(
            [name for name in committed if name.endswith(".tmp")], committed
        )


class StatusTest(TickHarness):
    def test_status_reports_the_last_tick(self):
        self.write_registry(self.adjacent_registry())
        self.seed_approved(NEW)
        self.tick_ok()

        payload = self.ok("scheduler", "status", env=self.env())

        self.assertEqual(payload["data"]["tick"]["last_tick_at"], TICK)
        self.assertEqual(payload["data"]["tick"]["last_tick_result"], "ok")
        self.assertIsInstance(payload["data"]["stale"], bool)


class SweepCatchUpTest(TickHarness):
    def test_the_0900_sweep_catches_up_a_due_planned_sprint(self):
        self.write_registry(self.adjacent_registry())
        self.seed_approved(NEW)
        self.write_yaml(
            "01_Sprints/.scheduler-state.yaml",
            {
                "schema_version": 1,
                "last_tick_at": "2026-12-01T20:00:00+03:30",
                "last_tick_result": "ok",
                "last_sweep_at": None,
                "last_sweep_result": None,
                "late_tick_minutes": 0,
            },
        )

        payload = self.payload(
            self.vault_cli(
                "scheduler",
                "sweep",
                "--now",
                "2026-12-03T09:00:00+03:30",
                env=self.env(),
            ),
            0,
        )

        self.assertTrue(payload["data"]["catch_up"]["ran"])
        self.assertEqual(self.registry_sprint(NEW)["status"], "active")
        self.assertTrue(
            any(NEW in post["message"] and "فعال شد" in post["message"] for post in self.team_posts())
        )
        state = self.state()
        self.assertEqual(state["last_tick_at"], "2026-12-03T09:00:00+03:30")
        self.assertEqual(state["last_sweep_at"], "2026-12-03T09:00:00+03:30")

    def test_a_sweep_without_tick_state_does_not_invent_one(self):
        self.write_registry(self.adjacent_registry())
        self.seed_approved(NEW)

        payload = self.payload(
            self.vault_cli(
                "scheduler",
                "sweep",
                "--now",
                "2026-12-03T09:00:00+03:30",
                env=self.env(),
            ),
            0,
        )

        self.assertFalse(payload["data"]["catch_up"]["ran"])
        self.assertEqual(
            payload["data"]["catch_up"]["catch_up_decision"]["reason"], "no_tick_state"
        )
        self.assertEqual(self.registry_sprint(NEW)["status"], "planned")
        self.assertEqual(self.state()["last_sweep_at"], "2026-12-03T09:00:00+03:30")


class SkillEntryPointTest(TickHarness):
    def test_the_sprint_lifecycle_entry_point_runs_a_dry_tick(self):
        script = (
            Path(__file__).resolve().parents[2]
            / "sprint-lifecycle"
            / "tick.py"
        )
        self.write_registry(self.adjacent_registry())

        result = subprocess.run(
            [
                sys.executable,
                str(script),
                "tick",
                "--vault",
                str(self.vault),
                "--now",
                TICK,
                "--dry-run",
            ],
            capture_output=True,
            text=True,
            env=self.environment(self.env()),
        )

        self.assertEqual(result.returncode, 0, result.stderr)
        payload = json.loads(result.stdout)
        self.assertEqual(payload["code"], "DRY_RUN")
        self.assertEqual(payload["data"]["ran"], True)


class TickLockTest(TickHarness):
    def test_a_held_global_lock_exits_without_writing(self):
        from tasklib import locking

        self.write_registry(self.adjacent_registry())
        self.seed_approved(NEW)
        held = locking.lock_for(self.sprint_root / ".locks" / "scheduler", timeout=0)
        held.acquire()
        try:
            payload = self.tick_ok()
        finally:
            held.release()

        self.assertEqual(payload["data"]["locked"], True)
        self.assertFalse(payload["data"]["ran"])
        self.assertEqual(self.registry_sprint(NEW)["status"], "planned")
        self.assertEqual(self.calls("jira_create_issue"), [])
        self.assertFalse(self.state_path().exists())


class RolloverTickTest(TickHarness):
    def test_no_successor_creates_a_14_day_rollover_and_announces_it(self):
        self.write_registry(
            [
                self.sprint(
                    11, OLD, OLD_START, OLD_END, status="active", jira_sprint_id="7"
                )
            ]
        )

        payload = self.tick_ok()

        rollover = payload["data"]["registry"]["rollovers"][0]
        self.assertEqual(rollover["new"]["origin"], "auto-rollover")
        # The successor starts the day after the last day and runs 14 days.
        self.assertEqual(rollover["new"]["start_date"], "2026-12-03")
        self.assertEqual(rollover["new"]["end_date"], "2026-12-16")
        self.assertEqual(rollover["new"]["status"], "active")
        new = self.registry_sprint(rollover["new"]["name"])
        self.assertEqual(new["status"], "active")
        self.assertEqual(new["origin"], "auto-rollover")
        self.assertTrue(new["jira_sprint_id"])

        messages = [post["message"] for post in self.team_posts()]
        self.assertEqual(len(messages), 1, self.history())
        self.assertIn("انتقال اسپرینت", messages[0])
        self.assertIn(OLD, messages[0])
        self.assertEqual(len(self.dms(ADMIN)), 1)
        self.assertEqual(self.registry_sprint(OLD)["announcements"]["end"], True)
        self.assertTrue(new["announcements"]["start"])


class TeamChannelFailureTest(TickHarness):
    def test_a_missing_team_channel_is_loud_and_never_replaced(self):
        self.write_registry(self.adjacent_registry())
        self.mattermost(team_channel_id=None)

        payload = self.tick_ok()

        # Nothing team-addressed reaches the management channel.
        self.assertEqual(self.team_posts(), [])
        self.assertFalse(
            any(
                "اسپرینت" in str(post.get("message")) and "پایان یافت" in str(post.get("message"))
                for post in self.management_posts()
            )
        )
        failed = [
            item
            for item in payload["data"]["announcements"]
            if item.get("status") == "failed"
        ]
        self.assertTrue(failed, payload["data"]["announcements"])
        self.assertIn("MM_TEAM_CHANNEL", failed[0]["error"])
        self.assertTrue(self.dms(ADMIN), self.history())
        self.assertIn("MM_TEAM_CHANNEL", self.dms(ADMIN)[0]["message"])

    def test_a_startup_join_failure_surfaces_in_the_tick_and_the_admins_dm(self):
        self.write_registry(self.adjacent_registry())
        state = self.root / "mattermost_scope.json"
        state.write_text(
            json.dumps(
                {
                    "join_failures": [
                        {"channel": "team", "error": "could not join channel"}
                    ]
                }
            ),
            encoding="utf-8",
        )
        payload = self.tick_ok(env=self.env(NABAT_SCOPE_STATE_PATH=str(state)))

        anomalies = payload["data"]["anomalies"]
        self.assertTrue(
            any(item.get("type") == "team_channel_unavailable" for item in anomalies),
            anomalies,
        )
        self.assertTrue(
            any(
                "team_channel_unavailable" in str(post.get("message"))
                for post in self.management_posts()
            ),
            self.history(),
        )
        self.assertTrue(self.dms(ADMIN), self.history())
