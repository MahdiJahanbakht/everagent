"""Manager review through the public CLI: gate, report, batches, and consent.

Every test drives ``tasklib/cli.py`` as a subprocess against a throwaway vault
with a fake Mattermost transport selected by ``TASK_MATTERMOST_FIXTURE``.
Assertions are the JSON envelope, the exit code, and the Draft and
manager-review files on disk.
"""

from __future__ import annotations

import json
import re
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
START = "2026-12-05"
FALLBACK = "2026-12-02T12:00:00+03:30"


class ReviewHarness(CliTestCase):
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

    def fixture(
        self,
        *,
        unavailable: bool = False,
        post_id: str = "post-abc",
        permalink: str = "https://mattermost.example/nabat/pl/post-abc",
        channel_id: str = "channel-management",
    ):
        document = {
            "unavailable": unavailable,
            "post_id": post_id,
            "permalink": permalink,
            "channel_id": channel_id,
            "channel_name": "management",
        }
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
        payload = self.ok(
            "draft",
            "init",
            "--sprint",
            SPRINT,
            "--actor",
            developer,
            env=self.env(),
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
        return payload

    def seed_no_tasks(self, developer: str):
        return self.ok(
            "draft",
            "init",
            "--sprint",
            SPRINT,
            "--actor",
            developer,
            env=self.env(),
        )

    def task(self, developer: str, number: int = 1, hours: float = 6, **overrides):
        return ready_task(developer=developer, number=number, hours=hours, **overrides)

    def review_open(self, *extra, env=None):
        args = (
            "review",
            "open",
            "--sprint",
            SPRINT,
            "--actor",
            ADMIN,
            *extra,
        )
        return self.vault_cli(*args, env=env or self.env())

    def open_ok(self, *extra, now=FALLBACK, **kwargs):
        payload = self.payload(
            self.review_open("--now", now, *extra, **kwargs), 0
        )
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

    def accept_all(self, *extra, env=None):
        return self.vault_cli(
            "review",
            "accept-all",
            "--sprint",
            SPRINT,
            "--admin",
            ADMIN,
            *extra,
            env=env or self.env(),
        )

    def exempt(self, developer, reason="on leave", *extra, env=None):
        return self.vault_cli(
            "review",
            "exempt",
            "--sprint",
            SPRINT,
            "--admin",
            ADMIN,
            "--developer",
            developer,
            "--reason",
            reason,
            *extra,
            env=env or self.env(),
        )

    # ── Reading the record ──────────────────────────────────────────────────

    def review_path(self) -> Path:
        return self.sprint_root / SPRINT / "planning" / "manager-review.md"

    def review_record(self) -> dict:
        document = frontmatter.loads(self.review_path().read_text(encoding="utf-8"))
        return dict(document.metadata)

    def report_text(self, kind: str = "primary_report") -> str:
        record = self.review_record()
        for entry in record.get("report_log") or []:
            if entry.get("kind") == kind:
                return str(entry.get("text") or "")
        self.fail(f"no {kind} report log entry")  # pragma: no cover

    def batch(self, developer: str) -> dict:
        for entry in self.review_record().get("batches") or []:
            if entry.get("developer") == developer:
                return entry
        self.fail(f"no batch for {developer}")  # pragma: no cover


class ActiveSetAndReadinessTest(ReviewHarness):
    def test_no_tasks_developer_is_ready_without_a_decision_row(self):
        self.seed_no_tasks(DEVELOPER)

        payload = self.open_ok()

        developers = [item["developer"] for item in payload["data"]["developers"]]
        self.assertIn(DEVELOPER, developers)
        self.assertEqual(payload["data"]["batches"], [])
        text = self.report_text()
        self.assertIn("آماده — بدون تسک", text)
        self.assertNotIn("تصمیم: `accept jane.doe`", text)
        self.assertEqual(self.review_record().get("batches"), [])

    def test_not_ready_developer_is_an_exception_and_ready_subset_sends_at_fallback(self):
        self.seed(DEVELOPER, [self.task(DEVELOPER)])
        self.seed(OTHER, [self.task(OTHER, state="drafting")])

        payload = self.open_ok(now=FALLBACK)

        batches = self.review_record()["batches"]
        self.assertEqual([item["developer"] for item in batches], [DEVELOPER])
        exceptions = self.review_record()["primary_report"]["exceptions"]
        self.assertEqual(exceptions[0]["developer"], OTHER)
        self.assertEqual(exceptions[0]["kind"], "not_ready")
        self.assertIn(OTHER, self.report_text())

    def test_capacity_pending_developer_is_an_exception(self):
        self.seed_no_tasks(OTHER)
        # Remove capacity computation: a drafting task with pending capacity.
        self.ok("draft", "init", "--sprint", SPRINT, "--actor", DEVELOPER, env=self.env())
        metadata, _body = self.read_draft(SPRINT, DEVELOPER)
        metadata["tasks"] = [self.task(DEVELOPER, state="drafting")]
        metadata["planned_hours"] = 6
        metadata["state"], metadata["state_reason"] = model.derive_state(metadata["tasks"])
        self.write_draft(SPRINT, DEVELOPER, metadata)

        payload = self.open_ok(now=FALLBACK)

        kinds = {
            item["developer"]: item["kind"]
            for item in self.review_record()["primary_report"]["exceptions"]
        }
        self.assertEqual(kinds[DEVELOPER], "capacity_pending")
        self.assertEqual(payload["data"]["batches"], [])

    def test_dedup_escalation_is_an_exception(self):
        task = self.task(
            DEVELOPER,
            state="drafting",
            dedup_status="escalated",
            dedup_reason="hard_collision",
        )
        self.seed(DEVELOPER, [task])

        self.open_ok(now=FALLBACK)

        exceptions = self.review_record()["primary_report"]["exceptions"]
        self.assertEqual(exceptions[0]["kind"], "dedup_escalation")

    def test_overload_without_consent_is_an_exception(self):
        self.seed(DEVELOPER, [self.task(DEVELOPER, hours=200)])

        self.open_ok(now=FALLBACK)

        exceptions = self.review_record()["primary_report"]["exceptions"]
        self.assertEqual(exceptions[0]["kind"], "overload_missing")


class SendMomentTest(ReviewHarness):
    def test_send_is_immediate_inside_hours(self):
        self.seed(DEVELOPER, [self.task(DEVELOPER)])

        payload = self.open_ok(now="2026-12-02T10:00:00+03:30")

        self.assertEqual(payload["data"]["send_mode"], "immediate")
        self.assertEqual(payload["data"]["send_at"], "2026-12-02T10:00:00+03:30")
        self.assertTrue(payload["data"]["sent"])
        self.assertEqual(payload["data"]["message_id"], "post-abc")

    def test_the_primary_report_dms_each_admin_a_short_nudge(self):
        self.seed(DEVELOPER, [self.task(DEVELOPER)])

        self.open_ok(now="2026-12-02T10:00:00+03:30")

        history = json.loads(
            self.fixture_path.with_suffix(".sent.json").read_text(encoding="utf-8")
        )
        management = [
            item for item in history if item.get("channel_id") == "channel-management"
        ]
        self.assertEqual(len(management), 1)
        admin_dms = [item for item in history if item.get("recipient") == ADMIN]
        self.assertEqual(len(admin_dms), 1)
        message = admin_dms[0]["message"]
        self.assertIn("گزارش اصلی", message)
        self.assertIn("accept <developer>", message)
        self.assertNotIn("##", message)
        self.assertIn(
            f"ref: nabat-reminder/{SPRINT}:{ADMIN}:report_nudge:", message
        )
        ledger = yaml.safe_load(
            (
                self.sprint_root / SPRINT / "planning" / "notifications.yaml"
            ).read_text(encoding="utf-8")
        )
        entries = [item for item in ledger["entries"] if item["kind"] == "report_nudge"]
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0]["state"], "sent")

    def test_send_is_scheduled_next_day_outside_hours(self):
        self.seed(DEVELOPER, [self.task(DEVELOPER)])

        payload = self.open_ok(now="2026-12-02T20:00:00+03:30")

        self.assertEqual(payload["data"]["status"], "scheduled")
        self.assertFalse(payload["data"]["sent"])
        self.assertEqual(payload["data"]["send_at"], "2026-12-03T09:00:00+03:30")
        self.assertFalse(self.review_path().exists())

    def test_fallback_sends_the_ready_subset(self):
        self.seed(DEVELOPER, [self.task(DEVELOPER)])
        self.seed(OTHER, [self.task(OTHER, state="drafting")])

        payload = self.open_ok(now="2026-12-02T13:00:00+03:30")

        self.assertEqual(payload["data"]["send_mode"], "fallback")
        self.assertTrue(payload["data"]["sent"])
        self.assertEqual(len(payload["data"]["exceptions"]), 1)


class BatchTest(ReviewHarness):
    def test_primary_report_opens_batch_and_freezes_tasks(self):
        self.seed(DEVELOPER, [self.task(DEVELOPER, 1), self.task(DEVELOPER, 2)])

        self.open_ok()

        record = self.review_record()
        batch = record["batches"][0]
        self.assertEqual(batch["kind"], "primary")
        self.assertEqual(batch["round"], 1)
        self.assertEqual(len(batch["tasks"]), 2)
        self.assertEqual(batch["decision"], None)
        self.assertIsNotNone(batch["capacity_snapshot"])
        self.assertIsNotNone(batch["plan_version"])

        metadata, _body = self.read_draft(SPRINT, DEVELOPER)
        self.assertEqual(metadata["review"]["open_batch"], [f"{DEVELOPER}-T1", f"{DEVELOPER}-T2"])
        for task in metadata["tasks"]:
            self.assertEqual(task["state"], "manager_review")
            self.assertEqual(task["manager_consent"], "pending")
            self.assertEqual(task["manager_consent_round"], 1)

    def test_second_primary_report_is_refused(self):
        self.seed(DEVELOPER, [self.task(DEVELOPER)])
        self.open_ok()

        payload = self.payload(self.review_open("--now", FALLBACK), 2)

        self.assertEqual(payload["code"], "ALREADY_REPORTED")

    def test_supplemental_batch_for_a_later_ready_developer(self):
        self.seed(DEVELOPER, [self.task(DEVELOPER)])
        self.seed(OTHER, [self.task(OTHER, state="drafting")])
        self.open_ok()

        # John finishes his task and submits later.
        metadata, _body = self.read_draft(SPRINT, OTHER)
        metadata["tasks"][0]["state"] = "ready"
        metadata["state"], metadata["state_reason"] = model.derive_state(metadata["tasks"])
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

        payload = self.open_ok(now="2026-12-03T10:00:00+03:30")

        record = self.review_record()
        self.assertEqual([item["kind"] for item in record["batches"]], ["primary", "supplemental"])
        self.assertEqual(record["batches"][1]["developer"], OTHER)
        self.assertEqual(
            record["primary_report"]["message_id"], "post-abc"
        )
        self.assertIn("بازبینی تکمیلی", self.report_text("supplemental_report"))

    def test_freeze_only_the_batch_tasks(self):
        self.seed(DEVELOPER, [self.task(DEVELOPER, 1)])
        self.open_ok()

        # Add a second ready task after the batch opened.
        self.ok(
            "task",
            "add",
            "--sprint",
            SPRINT,
            "--developer",
            DEVELOPER,
            "--actor",
            DEVELOPER,
            "--title",
            "Late addition",
            "--cause",
            "A new need.",
            "--proposed-solution",
            "Do the new work.",
            "--criterion",
            "It works.",
            "--hours",
            "3",
            env=self.env(),
        )
        metadata, _body = self.read_draft(SPRINT, DEVELOPER)
        new_id = [task["id"] for task in metadata["tasks"] if task["id"] != f"{DEVELOPER}-T1"][0]
        metadata_task = next(task for task in metadata["tasks"] if task["id"] == new_id)
        metadata_task["state"] = "ready"
        metadata["state"], metadata["state_reason"] = model.derive_state(metadata["tasks"])
        self.write_draft(SPRINT, DEVELOPER, metadata)

        # The frozen batch task rejects a developer edit; the new task is editable.
        frozen = self.payload(
            self.vault_cli(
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
                "Changed",
                env=self.env(),
            ),
            2,
        )
        self.assertEqual(frozen["code"], "DRAFT_FROZEN")

        editable = self.ok(
            "task",
            "edit",
            "--sprint",
            SPRINT,
            "--developer",
            DEVELOPER,
            "--actor",
            DEVELOPER,
            "--task-id",
            new_id,
            "--field",
            "title",
            "--value",
            "Late addition renamed",
            env=self.env(),
        )
        self.assertIs(editable["ok"], True)


class AcceptTest(ReviewHarness):
    def test_open_does_not_auto_approve(self):
        self.seed(DEVELOPER, [self.task(DEVELOPER)])
        self.open_ok()

        metadata, _body = self.read_draft(SPRINT, DEVELOPER)
        self.assertEqual(metadata["tasks"][0]["state"], "manager_review")
        self.assertEqual(metadata["tasks"][0]["manager_consent"], "pending")
        self.assertIsNone(self.review_record()["batches"][0]["decision"])

    def test_accept_records_the_consent_bundle_and_approves_the_batch(self):
        self.seed(DEVELOPER, [self.task(DEVELOPER, 1), self.task(DEVELOPER, 2)])
        self.open_ok()
        batch = self.batch(DEVELOPER)

        payload = self.payload(self.accept(), 0)
        self.assertIs(payload["ok"], True, payload)

        record = self.review_record()
        decided = record["batches"][0]
        self.assertEqual(decided["decision"], "accepted")
        self.assertEqual(decided["decided_by"], ADMIN)
        self.assertEqual(decided["consent"]["plan_version"], decided["plan_version"])
        self.assertEqual(
            decided["consent"]["capacity_snapshot_hash"], decided["capacity_snapshot_hash"]
        )
        self.assertEqual(
            sorted(decided["consent"]["task_hashes"]),
            [f"{DEVELOPER}-T1", f"{DEVELOPER}-T2"],
        )

        metadata, _body = self.read_draft(SPRINT, DEVELOPER)
        self.assertEqual(metadata["review"]["open_batch"], [])
        self.assertEqual(metadata["review"]["last_decision"], "accepted")
        self.assertEqual(metadata["review"]["last_reviewed_by"], ADMIN)
        for task in metadata["tasks"]:
            self.assertEqual(task["state"], "approved")
            self.assertEqual(task["manager_consent"], "approved")
            self.assertEqual(task["manager_consent_by"], ADMIN)

    def test_accept_all_approves_every_open_batch(self):
        self.seed(DEVELOPER, [self.task(DEVELOPER)])
        self.seed(OTHER, [self.task(OTHER)])
        self.open_ok()

        payload = self.payload(self.accept_all(), 0)
        self.assertIs(payload["ok"], True, payload)
        self.assertEqual(len(payload["data"]["results"]), 2)

        record = self.review_record()
        self.assertEqual([item["decision"] for item in record["batches"]], ["accepted", "accepted"])
        for developer in (DEVELOPER, OTHER):
            metadata, _body = self.read_draft(SPRINT, developer)
            self.assertEqual(metadata["tasks"][0]["state"], "approved")

    def test_stale_plan_blocks_accept(self):
        self.seed(DEVELOPER, [self.task(DEVELOPER)])
        self.open_ok()

        metadata, _body = self.read_draft(SPRINT, DEVELOPER)
        metadata["tasks"][0]["title"] = "A different plan"
        metadata["revision"] = int(metadata["revision"]) + 1
        self.write_draft(SPRINT, DEVELOPER, metadata, body="")

        payload = self.payload(self.accept(), 2)
        self.assertEqual(payload["code"], "STALE_PLAN")
        record = self.review_record()
        self.assertIsNone(record["batches"][0]["decision"])
        metadata, _body = self.read_draft(SPRINT, DEVELOPER)
        self.assertEqual(metadata["tasks"][0]["state"], "manager_review")

    def test_accept_is_admin_only(self):
        self.seed(DEVELOPER, [self.task(DEVELOPER)])
        self.open_ok()

        payload = self.payload(
            self.vault_cli(
                "review",
                "accept",
                "--sprint",
                SPRINT,
                "--admin",
                DEVELOPER,
                "--developer",
                DEVELOPER,
                env=self.env(),
            ),
            2,
        )
        self.assertEqual(payload["code"], "UNAUTHORIZED")


class ReportContentTest(ReviewHarness):
    def test_report_contains_counts_flags_and_the_six_commands(self):
        overloaded = self.task(
            DEVELOPER,
            1,
            hours=200,
            origin="carried",
            self_consented=True,
            dedup_status="clear",
            dedup_resolution="update_existing",
            dedup_resolution_key="PROJ-9",
        )
        self.seed(DEVELOPER, [overloaded])
        # Consent to the gap after the snapshot exists so the plan version binds.
        self.ok(
            "consent",
            "overload",
            "--sprint",
            SPRINT,
            "--developer",
            DEVELOPER,
            "--actor",
            DEVELOPER,
            env=self.env(),
        )

        self.open_ok()

        text = self.report_text()
        self.assertIn(f"اسپرینت: {SPRINT}", text)
        self.assertIn("توسعه‌دهنده‌ها 1", text)
        self.assertIn("اضافه‌بار: 1", text)
        self.assertIn("overload", text)
        self.assertIn("carried", text)
        self.assertIn("self_consented", text)
        self.assertIn("update_existing PROJ-9", text)
        for command in (
            "`accept <developer>`",
            "`accept all`",
            "`edit <task-id> <field> <value>`",
            "`send-back <developer> <note>`",
            "`cancel <task-id> <reason>`",
            "`status`",
        ):
            self.assertIn(command, text)
        self.assertIn("تأیید خودکار وجود ندارد.", text)


class ExemptAndDryRunTest(ReviewHarness):
    def test_exempt_developer_is_excluded_from_the_report(self):
        self.seed(DEVELOPER, [self.task(DEVELOPER)])
        self.seed(OTHER, [self.task(OTHER)])

        payload = self.payload(self.exempt(OTHER), 0)
        self.assertIs(payload["ok"], True, payload)

        self.open_ok()

        record = self.review_record()
        self.assertEqual([item["developer"] for item in record["batches"]], [DEVELOPER])
        exemptions = yaml.safe_load(
            (self.sprint_root / SPRINT / "planning" / "exemptions.yaml").read_text(
                encoding="utf-8"
            )
        )
        self.assertEqual(exemptions["exemptions"][0]["developer"], OTHER)
        self.assertEqual(exemptions["exemptions"][0]["reason"], "on leave")

    def test_dry_run_writes_nothing_and_sends_nothing(self):
        self.seed(DEVELOPER, [self.task(DEVELOPER)])

        payload = self.payload(self.review_open("--now", FALLBACK, "--dry-run"), 0)

        self.assertEqual(payload["code"], "DRY_RUN")
        self.assertTrue(payload["dry_run"])
        self.assertIn("would_post", json.dumps(payload["details"]))
        self.assertFalse(self.review_path().exists())
        self.assertFalse(self.fixture_path.with_suffix(".sent.json").exists())
        metadata, _body = self.read_draft(SPRINT, DEVELOPER)
        self.assertEqual(metadata["tasks"][0]["state"], "ready")


class TransportFailureTest(ReviewHarness):
    def test_transport_failure_keeps_the_report_and_the_batch(self):
        self.seed(DEVELOPER, [self.task(DEVELOPER)])
        self.fixture(unavailable=True)

        payload = self.open_ok()

        self.assertEqual(payload["data"]["transport_status"], "partial")
        self.assertTrue(payload["warnings"])
        record = self.review_record()
        self.assertEqual(len(record["batches"]), 1)
        self.assertIsNone(record["primary_report"]["message_id"])
        self.assertIn("بازبینی مدیر", self.report_text())
        metadata, _body = self.read_draft(SPRINT, DEVELOPER)
        self.assertEqual(metadata["tasks"][0]["state"], "manager_review")


class ReadOnlyTest(ReviewHarness):
    def test_show_and_status_do_not_write(self):
        self.seed(DEVELOPER, [self.task(DEVELOPER)])
        self.open_ok()
        before = self.review_path().read_text(encoding="utf-8")

        show = self.ok("review", "show", "--sprint", SPRINT, env=self.env())
        self.assertEqual(show["data"]["sprint"], SPRINT)
        status = self.ok("review", "status", "--sprint", SPRINT, env=self.env())
        self.assertEqual(status["data"]["open_batches"], 1)

        self.assertEqual(self.review_path().read_text(encoding="utf-8"), before)


class ConsentBundleModelTest(ReviewHarness):
    def test_batch_consent_matches_the_plan_engine_bundle(self):
        self.seed(DEVELOPER, [self.task(DEVELOPER, 1), self.task(DEVELOPER, 2)])
        self.open_ok()
        metadata, _body = self.read_draft(SPRINT, DEVELOPER)
        tasks = [task for task in metadata["tasks"] if task["id"] in metadata["review"]["open_batch"]]

        batch = self.batch(DEVELOPER)
        expected = plan_engine.consent_bundle(metadata, tasks)
        self.assertEqual(batch["plan_version"], expected["plan_version"])
        self.assertEqual(batch["capacity_snapshot_hash"], expected["capacity_hash"])
        self.assertEqual(
            {item["id"]: item["task_hash"] for item in batch["tasks"]},
            {item["id"]: item["hash"] for item in expected["tasks"]},
        )


class ReviewLanguageTest(ReviewHarness):
    """Person speech is Persian; agent diagnostics stay English (S15)."""

    PERSIAN = re.compile(r"[\u0600-\u06FF]")

    def test_a_person_failure_speaks_persian_and_keeps_its_reader(self):
        payload = self.fail(
            "REVIEW_NOT_FOUND", "review", "show", "--sprint", SPRINT, env=self.env()
        )
        self.assertEqual(payload["reader"], "person")
        self.assertTrue(self.PERSIAN.search(payload["message"]), payload["message"])
        self.assertNotIn("there is no manager review", payload["message"])
        self.assertIn("؛", payload["message"])

    def test_an_unreadable_stored_record_is_an_operator_repair(self):
        path = self.review_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("---\n: not a mapping\n---\n", encoding="utf-8")
        payload = self.fail(
            "REVIEW_NOT_FOUND", "review", "show", "--sprint", SPRINT, env=self.env()
        )
        self.assertEqual(payload["reader"], "operator")
        self.assertIn("cannot be parsed", payload["message"])
        self.assertTrue(self.PERSIAN.search(payload["message"]), payload["message"])

    def test_an_agent_usage_error_stays_english_and_unframed(self):
        payload = self.payload(self.review_open("--kind", "bogus"), 4)
        self.assertEqual(payload["code"], "USAGE_ERROR")
        self.assertEqual(payload["reader"], "agent")
        self.assertEqual(payload["message"], "--kind must be primary or adhoc")
        self.assertFalse(self.PERSIAN.search(payload["message"]))
