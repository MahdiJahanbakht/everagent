"""Ad-hoc (mid-sprint) work and the ad-hoc review, through the public CLI.

Every test drives ``tasklib/cli.py`` as a subprocess against a throwaway vault.
Mattermost and Jira are the JSON fixtures selected by ``TASK_MATTERMOST_FIXTURE``
and ``TASK_JIRA_FIXTURE``; assertions are the JSON envelope, the Draft, and
``manager-review.md`` on disk.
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

from tasklib import model, plan as plan_engine  # noqa: E402

DEVELOPER = "jane.doe"
OTHER = "john.smith"
ADMIN = "alice.admin"
SPRINT = "Sprint-12"
START = "2026-12-01"
END = "2026-12-10"
BEFORE_START = "2026-11-30T12:00:00+03:30"
DAY_ONE_LAST_SECOND = "2026-12-01T23:59:59+03:30"
FIRST_ADHOC_MOMENT = "2026-12-02T00:00:01+03:30"
MID_SPRINT = "2026-12-02T10:00:00+03:30"
END_TICK = "2026-12-10T00:05:00+03:30"


class AdhocHarness(CliTestCase):
    def setUp(self):
        super().setUp()
        self.write_team_mapping()
        self.registry()
        self.write_root_config()
        self.make_live()
        self.mattermost_fixture = self.root / "mattermost-fixture.json"
        self.mattermost()
        self.jira_fixture = self.root / "jira-fixture.json"
        self.jira()

    # ── Fixtures ────────────────────────────────────────────────────────────

    def sprint(self, **overrides):
        value = {
            "number": 12,
            "name": SPRINT,
            "goal": "Ship the draft artifact",
            "start_date": START,
            "end_date": END,
            "status": "planned",
            "method": "scrum",
        }
        value.update(overrides)
        return value

    def registry(self, **overrides):
        return self.write_registry([self.sprint(**overrides)])

    def write_root_config(self, project_keys=("PROJ",), service="nabat-service", board="42"):
        jira = {"project_keys": list(project_keys), "base_url": "https://jira.example"}
        if service is not None:
            jira["service_username"] = service
        if board is not None:
            jira["board_id"] = board
        (self.root / "config.yaml").write_text(
            yaml.safe_dump(
                {"sprint": {"timezone": "Asia/Tehran"}, "jira": jira}, sort_keys=False
            ),
            encoding="utf-8",
        )

    def mattermost(self, *, unavailable=False):
        self.mattermost_fixture.write_text(
            json.dumps(
                {
                    "unavailable": unavailable,
                    "post_id": "post-adhoc",
                    "permalink": "https://mattermost.example/nabat/pl/post-adhoc",
                    "channel_id": "channel-management",
                    "channel_name": "management",
                }
            ),
            encoding="utf-8",
        )

    def jira(self, issues=None, sprints=None, **overrides):
        document = {
            "issues": list(issues or []),
            "sprints": sprints
            if sprints is not None
            else [{"id": "7", "name": SPRINT, "state": "active"}],
            "next_key": 201,
            "calls": [],
        }
        document.update(overrides)
        self.jira_fixture.write_text(json.dumps(document), encoding="utf-8")

    def calls(self, tool=None):
        document = json.loads(self.jira_fixture.read_text(encoding="utf-8"))
        calls = document.get("calls") or []
        if tool is None:
            return calls
        return [call for call in calls if call.get("tool") == tool]

    def env(self, **overrides):
        values = {
            "TASK_MATTERMOST_FIXTURE": str(self.mattermost_fixture),
            "TASK_JIRA_FIXTURE": str(self.jira_fixture),
            "MM_ADMIN_USERS": ADMIN,
        }
        values.update(overrides)
        return values

    # ── Invocations ─────────────────────────────────────────────────────────

    def adhoc(self, *extra, developer=DEVELOPER, actor=None, now=MID_SPRINT, env=None):
        return self.vault_cli(
            "adhoc",
            "request",
            "--sprint",
            SPRINT,
            "--developer",
            developer,
            "--actor",
            actor or developer,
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
            *extra,
            env=env or self.env(),
        )

    def adhoc_ok(self, *extra, **kwargs):
        payload = self.payload(self.adhoc(*extra, **kwargs), 0)
        self.assertIs(payload["ok"], True, payload)
        return payload

    def review_open(self, *extra, now=MID_SPRINT, env=None):
        return self.vault_cli(
            "review",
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

    def open_ok(self, *extra, now=MID_SPRINT):
        payload = self.payload(self.review_open(*extra, now=now), 0)
        self.assertIs(payload["ok"], True, payload)
        return payload

    def accept(self, developer=DEVELOPER, *extra, env=None):
        return self.vault_cli(
            "review",
            "accept",
            "--sprint",
            SPRINT,
            "--admin",
            ADMIN,
            "--developer",
            developer,
            *extra,
            env=env or self.env(),
        )

    def send_back(self, developer=DEVELOPER, note="Please refine.", *extra, env=None):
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

    def expire(self, *extra, env=None):
        return self.vault_cli(
            "review",
            "expire",
            "--sprint",
            SPRINT,
            *extra,
            env=env or self.env(),
        )

    # ── Seeding and reading ─────────────────────────────────────────────────

    def seed_primary(self, tasks=None, *, before=BEFORE_START):  # returns metadata
        tasks = tasks or [ready_task(DEVELOPER, hours=4)]
        self.ok("draft", "init", "--sprint", SPRINT, "--actor", DEVELOPER, env=self.env())
        metadata, _body = self.read_draft(SPRINT, DEVELOPER)
        metadata["tasks"] = list(tasks)
        metadata["planned_hours"] = sum(
            float(task.get("hours_needed") or 0)
            for task in tasks
            if task.get("state") != "cancelled"
        )
        metadata["state"], metadata["state_reason"] = model.derive_state(tasks)
        self.write_draft(SPRINT, DEVELOPER, metadata)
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
        self.open_ok("--no-send", now=before)
        return metadata

    def draft(self, developer=DEVELOPER):
        return self.read_draft(SPRINT, developer)[0]

    def task(self, task_id, developer=DEVELOPER):
        return next(
            task for task in self.draft(developer)["tasks"] if str(task["id"]) == task_id
        )

    def review_path(self) -> Path:
        return self.sprint_root / SPRINT / "planning" / "manager-review.md"

    def record(self) -> dict:
        document = frontmatter.loads(self.review_path().read_text(encoding="utf-8"))
        return dict(document.metadata)

    def batches(self, developer=DEVELOPER):
        return [
            batch
            for batch in self.record().get("batches") or []
            if batch.get("developer") == developer
        ]

    def batch(self, developer=DEVELOPER, kind=None):
        found = [
            batch
            for batch in self.batches(developer)
            if kind is None or batch.get("kind") == kind
        ]
        self.assertTrue(found, f"no {kind or ''} batch for {developer}")
        return found[-1]


class ClassificationTest(AdhocHarness):
    def test_the_last_second_of_day_one_is_not_adhoc(self):
        payload = self.payload(self.adhoc(now=DAY_ONE_LAST_SECOND), 2)

        self.assertEqual(payload["code"], "ADHOC_NOT_OPEN")
        self.assertEqual(payload["details"]["reason"], "before_deadline")
        self.assertFalse(self.draft_path(SPRINT, DEVELOPER).exists())

    def test_a_completed_sprint_refuses_adhoc(self):
        self.registry(status="completed")

        payload = self.payload(self.adhoc(), 2)

        self.assertEqual(payload["code"], "ADHOC_NOT_OPEN")
        self.assertEqual(payload["details"]["reason"], "sprint_completed")
        self.assertFalse(self.draft_path(SPRINT, DEVELOPER).exists())

    def test_creation_after_day_one_is_adhoc(self):
        self.adhoc_ok("--no-send", now=FIRST_ADHOC_MOMENT)

        task = self.task(f"{DEVELOPER}-T1")
        self.assertEqual(task["origin"], "ad-hoc")
        self.assertEqual(task["phase"], "mid-sprint")
        self.assertEqual(task["state"], "manager_review")
        self.assertEqual(task["creator"], DEVELOPER)

        batch = self.batch(kind="adhoc")
        self.assertEqual(batch["kind"], "adhoc")
        self.assertEqual(batch["round"], 1)
        self.assertEqual(batch["tasks"][0]["id"], f"{DEVELOPER}-T1")
        self.assertIsNotNone(batch["plan_version"])
        self.assertIsNotNone(batch["capacity_snapshot_hash"])

    def test_a_sprint_start_task_is_never_reclassified_by_a_later_review(self):
        self.seed_primary()
        accepted = self.payload(self.accept(), 0)
        self.assertIs(accepted["ok"], True, accepted)

        task = self.task(f"{DEVELOPER}-T1")
        self.assertEqual(task["origin"], "sprint-plan")
        self.assertEqual(task["phase"], "sprint-start")

    def test_adhoc_requires_the_self_author(self):
        payload = self.payload(
            self.adhoc(actor=ADMIN), 2
        )

        self.assertEqual(payload["code"], "UNAUTHORIZED")
        self.assertFalse(self.draft_path(SPRINT, DEVELOPER).exists())

    def test_adhoc_requires_complete_valid_content(self):
        payload = self.payload(
            self.adhoc("--title", "", "--hours", "0"), 2
        )

        self.assertIn(payload["code"], ("INVALID_TITLE", "INVALID_HOURS"))
        self.assertFalse(self.draft_path(SPRINT, DEVELOPER).exists())

    def test_adhoc_dry_run_writes_and_sends_nothing(self):
        payload = self.payload(self.adhoc("--dry-run"), 0)

        self.assertEqual(payload["code"], "DRY_RUN")
        self.assertTrue(payload["dry_run"])
        self.assertFalse(self.draft_path(SPRINT, DEVELOPER).exists())
        self.assertFalse(self.review_path().exists())
        self.assertFalse(self.mattermost_fixture.with_suffix(".sent.json").exists())


class AdhocBatchTest(AdhocHarness):
    def test_adhoc_batch_has_its_own_bundle_and_keeps_the_earlier_consent(self):
        self.seed_primary()
        self.payload(self.accept(), 0)
        primary = self.batch(kind="primary")
        primary_consent = dict(primary["consent"])

        self.adhoc_ok("--no-send")

        record = self.record()
        self.assertEqual(
            [batch["kind"] for batch in self.batches()], ["primary", "adhoc"]
        )
        adhoc = self.batch(kind="adhoc")
        self.assertNotEqual(adhoc["plan_version"], primary["plan_version"])
        self.assertIsNotNone(adhoc["capacity_snapshot_hash"])
        self.assertEqual(
            [item["id"] for item in adhoc["tasks"]], [f"{DEVELOPER}-T2"]
        )

        metadata = self.draft()
        tasks = [task for task in metadata["tasks"] if task["id"] == f"{DEVELOPER}-T1"]
        bundle = plan_engine.consent_bundle(metadata, tasks)
        self.assertEqual(primary_consent["plan_version"], bundle["plan_version"])
        self.assertEqual(
            primary_consent["capacity_snapshot_hash"], bundle["capacity_hash"]
        )
        self.assertEqual(
            primary_consent["task_hashes"], {item["id"]: item["hash"] for item in bundle["tasks"]}
        )
        self.assertEqual(primary["decision"], "accepted")
        self.assertEqual(
            self.batch(kind="primary")["consent"]["plan_version"],
            bundle["plan_version"],
        )

    def test_adhoc_is_refused_while_an_earlier_batch_is_open(self):
        self.adhoc_ok("--no-send")

        payload = self.payload(self.adhoc("--no-send"), 2)

        self.assertEqual(payload["code"], "ALREADY_REPORTED")
        self.assertEqual(payload["details"]["reason"], "developer_already_in_batch")
        ids = [task["id"] for task in self.draft()["tasks"]]
        self.assertEqual(ids, [f"{DEVELOPER}-T1"])

    def test_an_adhoc_review_dms_each_admin_and_never_posts_to_management(self):
        payload = self.adhoc_ok()

        history = json.loads(
            self.mattermost_fixture.with_suffix(".sent.json").read_text(encoding="utf-8")
        )
        self.assertEqual(
            [item for item in history if item.get("channel_id") == "channel-management"],
            [],
        )
        admin_dms = [
            item for item in history if item.get("recipient") == ADMIN
        ]
        self.assertEqual(len(admin_dms), 1)
        self.assertIn("بازبینی موردی", admin_dms[0]["message"])
        self.assertIn(f"ref: nabat-reminder/{SPRINT}:{ADMIN}:adhoc_consent:", admin_dms[0]["message"])

        ledger = yaml.safe_load(
            (
                self.sprint_root / SPRINT / "planning" / "notifications.yaml"
            ).read_text(encoding="utf-8")
        )
        entries = [entry for entry in ledger["entries"] if entry["kind"] == "adhoc_consent"]
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0]["state"], "sent")
        self.assertTrue(entries[0]["message_id"])
        self.assertEqual(payload["data"]["transport_status"], "sent")
        self.assertEqual(payload["data"]["sent"], True)

    def test_two_adhoc_batches_do_not_collide(self):
        self.adhoc_ok("--no-send")
        first = self.batch(kind="adhoc")
        self.payload(self.accept(), 0)

        self.adhoc_ok("--no-send")

        adhoc_batches = [batch for batch in self.batches() if batch["kind"] == "adhoc"]
        self.assertEqual(len(adhoc_batches), 2)
        self.assertNotEqual(
            adhoc_batches[0]["review_id"], adhoc_batches[1]["review_id"]
        )
        self.assertEqual(adhoc_batches[1]["round"], first["round"] + 1)

    def test_review_open_kind_adhoc_opens_only_that_developer(self):
        self.ok("draft", "init", "--sprint", SPRINT, "--actor", DEVELOPER, env=self.env())
        metadata = self.draft()
        metadata["tasks"] = [
            ready_task(DEVELOPER, hours=4, origin="ad-hoc", phase="mid-sprint")
        ]
        metadata["planned_hours"] = 4
        metadata["state"], metadata["state_reason"] = model.derive_state(metadata["tasks"])
        self.write_draft(SPRINT, DEVELOPER, metadata)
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

        payload = self.open_ok("--kind", "adhoc", "--developer", DEVELOPER, "--no-send")

        self.assertEqual(payload["data"]["kind"], "adhoc")
        batch = self.batch(kind="adhoc")
        self.assertEqual(batch["round"], 1)
        self.assertTrue(batch["plan_version"])

    def test_review_open_kind_adhoc_needs_a_developer(self):
        payload = self.payload(self.review_open("--kind", "adhoc"), 4)
        self.assertEqual(payload["code"], "USAGE_ERROR")


class ImmediateWriteTest(AdhocHarness):
    def test_active_sprint_writes_and_attaches_on_adhoc_consent(self):
        self.registry(status="active", jira_sprint_id="7")
        self.adhoc_ok("--no-send")

        payload = self.payload(self.accept(), 0)

        self.assertIs(payload["ok"], True, payload)
        self.assertEqual(payload["data"]["write"]["status"], "written")
        self.assertEqual(payload["data"]["write"]["counts"]["written"], 1)
        tools = [call.get("tool") for call in self.calls()]
        self.assertIn("jira_create_issue", tools)
        self.assertIn("jira_add_issues_to_sprint", tools)

        task = self.task(f"{DEVELOPER}-T1")
        self.assertEqual(task["state"], "written")
        self.assertTrue(task["jira"]["key"])
        self.assertEqual(task["jira"]["sprint_id"], "7")
        self.assertEqual(task["origin"], "ad-hoc")
        self.assertEqual(task["phase"], "mid-sprint")

    def test_accept_all_writes_an_adhoc_batch_too(self):
        self.registry(status="active", jira_sprint_id="7")
        self.adhoc_ok("--no-send")

        payload = self.payload(
            self.vault_cli(
                "review",
                "accept-all",
                "--sprint",
                SPRINT,
                "--admin",
                ADMIN,
                env=self.env(),
            ),
            0,
        )

        self.assertIs(payload["ok"], True, payload)
        self.assertEqual(payload["data"]["results"][0]["write"]["status"], "written")
        self.assertIn("jira_create_issue", [call.get("tool") for call in self.calls()])
        self.assertEqual(self.task(f"{DEVELOPER}-T1")["state"], "written")

    def test_missing_jira_sprint_gates_the_write(self):
        self.registry(status="active")

        self.adhoc_ok("--no-send")
        payload = self.payload(self.accept(), 0)

        self.assertIs(payload["ok"], True, payload)
        self.assertEqual(payload["data"]["write"]["status"], "gated")
        self.assertEqual(payload["data"]["write"]["results"][0]["gate_reason"], "sprint_id_missing")
        self.assertEqual(self.calls(), [])
        task = self.task(f"{DEVELOPER}-T1")
        self.assertEqual(task["state"], "approved")
        self.assertEqual(task["jira"]["gate_reason"], "sprint_id_missing")
        self.assertIsNone(task["jira"]["key"])

    def test_inactive_sprint_records_consent_and_gates(self):
        self.registry(status="planned")

        self.adhoc_ok("--no-send")
        payload = self.payload(self.accept(), 0)

        self.assertIs(payload["ok"], True, payload)
        self.assertEqual(payload["data"]["write"]["status"], "gated")
        self.assertEqual(payload["data"]["write"]["results"][0]["gate_reason"], "sprint_not_active")
        self.assertEqual(self.calls(), [])
        task = self.task(f"{DEVELOPER}-T1")
        self.assertEqual(task["state"], "approved")
        self.assertEqual(task["manager_consent"], "approved")


class RefinementTest(AdhocHarness):
    def _refine(self):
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
            f"Refined title {self.draft()['revision']}",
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

    def test_round_three_escalates_and_a_fourth_open_is_rejected(self):
        self.seed_primary()

        for number in (1, 2):
            payload = self.payload(self.send_back(note=f"Round {number} notes"), 0)
            self.assertIs(payload["ok"], True, payload)
            self.assertFalse(payload["data"]["escalated"])
            self.assertEqual(payload["data"]["refinement_rounds"], number)
            self.assertEqual(self.draft()["review"]["refinement_rounds"], number)
            self._refine()
            self.payload(self.review_open("--no-send", now=MID_SPRINT), 0)

        payload = self.payload(self.send_back(note="Round 3 notes"), 2)

        self.assertEqual(payload["code"], "REFINEMENT_CAP_REACHED")
        review = self.draft()["review"]
        self.assertTrue(review["escalated"])
        self.assertEqual(review["escalation_reason"], "round_cap")
        self.assertEqual(review["refinement_rounds"], 3)
        self.assertEqual(review["round"], 3)
        self.assertEqual(self.task(f"{DEVELOPER}-T1")["state"], "needs_refinement")
        batch = self.batches()[-1]
        self.assertEqual(batch["round"], 3)
        self.assertEqual(batch["escalation"]["reason"], "round_cap")

        reopened = self.payload(
            self.review_open("--developer", DEVELOPER, "--no-send", now=MID_SPRINT), 2
        )
        self.assertEqual(reopened["code"], "ROUND_CAP_REACHED")

        reopened = self.payload(
            self.review_open("--developer", DEVELOPER, now=MID_SPRINT), 2
        )
        self.assertEqual(reopened["code"], "ROUND_CAP_REACHED")

    def test_an_adhoc_approval_increments_round_but_not_refinement_rounds(self):
        self.adhoc_ok("--no-send")
        batch = self.batch(kind="adhoc")

        self.payload(self.accept(), 0)

        review = self.draft()["review"]
        self.assertEqual(review["round"], batch["round"] + 1)
        self.assertEqual(review["refinement_rounds"], 0)

    def test_an_adhoc_send_back_increments_refinement_rounds(self):
        self.adhoc_ok("--no-send")

        payload = self.payload(self.send_back(note="Trim the scope."), 0)

        self.assertEqual(payload["data"]["refinement_rounds"], 1)
        self.assertEqual(self.draft()["review"]["refinement_rounds"], 1)
        self.assertEqual(self.task(f"{DEVELOPER}-T1")["state"], "needs_refinement")


class ExpireTest(AdhocHarness):
    def test_undecided_adhoc_task_expires_at_close(self):
        self.adhoc_ok("--no-send")

        payload = self.payload(self.expire("--now", END_TICK), 0)

        self.assertIs(payload["ok"], True, payload)
        self.assertEqual(payload["data"]["expired"], [self.batch(kind="adhoc")["review_id"]])
        task = self.task(f"{DEVELOPER}-T1")
        self.assertEqual(task["state"], "cancelled")
        self.assertIsNone(task["jira"]["key"])
        self.assertEqual(task["jira"]["pending_action"], None)
        self.assertEqual(task["carry"]["apply_status"], "none")
        self.assertEqual(self.batch(kind="adhoc")["decision"], "expired")
        self.assertEqual(self.batch(kind="adhoc")["notes"], "consent expired at sprint close")
        self.assertEqual(self.calls(), [])
        self.assertEqual(
            [entry["action"] for entry in self.draft()["audit"] if entry["task_id"] == f"{DEVELOPER}-T1"][-1],
            "review.expired",
        )
