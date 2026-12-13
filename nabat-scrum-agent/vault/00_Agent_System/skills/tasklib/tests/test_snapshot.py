"""Sprint snapshot, manager queries, and the metrics report surfaces (#39).

Every test drives ``tasklib/cli.py`` as a subprocess against a throwaway vault
and asserts the JSON envelope and the vault files. The close-tick cases reuse
the lifecycle harness so the snapshot is observed at the real seam: the 00:05
``scheduler tick``.
"""

from __future__ import annotations

import json
from pathlib import Path

import frontmatter
import yaml

from .test_tick import ADMIN, DEVELOPER, NEW, OLD, OTHER, TICK, TickHarness

SNAPSHOT_RELATIVE = "01_Sprints/{sprint}/planning/metrics-snapshot.yaml"
METRICS_RELATIVE = "02_Daily_Reports/team-metrics"


class SnapshotCase(TickHarness):
    def snapshot_path(self, sprint=OLD) -> Path:
        return self.sprint_root / sprint / "planning" / "metrics-snapshot.yaml"

    def read_snapshot(self, sprint=OLD) -> dict:
        path = self.snapshot_path(sprint)
        document = yaml.safe_load(path.read_text(encoding="utf-8"))
        self.assertIsInstance(document, dict)
        return document

    def done_issue(self, key="PROJ-101", sprint_id="7", sprint_name=OLD):
        issue = self.jira_issue(key=key, sprint_id=sprint_id, sprint_name=sprint_name)
        issue["fields"]["status"] = {
            "name": "Done",
            "statusCategory": {"key": "done", "name": "Done"},
        }
        return issue

    def seed_close_events(self, *, done: bool = False, developer=DEVELOPER):
        self.write_registry(self.adjacent_registry())
        task = self.written_task(developer=developer) if done else self.task(developer=developer)
        self.seed_draft(OLD, developer, [task])
        if done:
            document = self.fixture_document()
            document["issues"] = [self.done_issue()]
            self.jira_path.write_text(json.dumps(document), encoding="utf-8")

    def metrics_events(self, developer=DEVELOPER) -> list[dict]:
        path = self.vault / METRICS_RELATIVE / f"{developer}.yaml"
        if not path.is_file():
            return []
        document = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        return list(document.get("events") or [])


class CloseSnapshotTest(SnapshotCase):
    def test_close_tick_writes_one_immutable_snapshot(self):
        self.seed_close_events(done=True)

        payload = self.tick_ok()
        path = self.snapshot_path()
        self.assertTrue(path.is_file(), payload)
        first = path.read_bytes()
        snapshot = self.read_snapshot()

        self.assertEqual(snapshot["sprint"], OLD)
        self.assertEqual(snapshot["sprint_number"], 11)
        self.assertEqual(snapshot["jira_read"], "ok")
        self.assertEqual(snapshot["generated_by"], "nabat-scrum-agent")
        self.assertGreater(snapshot["event_count"], 0)
        self.assertEqual(snapshot["team"]["tasks_done_from_jira"], 1)
        row = next(item for item in snapshot["developers"] if item["developer"] == DEVELOPER)
        self.assertEqual(row["tasks_done_from_jira"], 1)
        self.assertEqual(row["source_events"]["count"], snapshot["event_count"])
        self.assertTrue(row["source_events"]["first_event_id"])
        self.assertTrue(row["source_events"]["last_event_id"])
        self.assertTrue(
            any(event["event"] == "task.done" for event in self.metrics_events())
        )

        refused = self.fail(
            "SNAPSHOT_ALREADY_WRITTEN",
            "metrics",
            "snapshot",
            "--sprint",
            OLD,
            "--actor",
            "scheduler",
            "--now",
            TICK,
            env=self.env(),
        )
        self.assertIn("already", refused["message"])

        self.tick_ok("2026-12-03T00:35:00+03:30")
        self.assertEqual(path.read_bytes(), first, "a closed snapshot is immutable")
        self.assertEqual(
            len([event for event in self.metrics_events() if event["event"] == "task.done"]),
            1,
            "a retried tick must not duplicate task.done",
        )

    def test_zero_event_sprint_writes_no_snapshot(self):
        self.write_registry(
            [
                self.sprint(
                    11, OLD, "2026-11-21", "2026-12-03", status="active", jira_sprint_id="7"
                )
            ]
        )
        payload = self.tick_ok()
        self.assertFalse(self.snapshot_path().exists())
        zero = [
            item
            for item in payload["data"]["metrics_snapshot"]
            if item.get("sprint") == OLD and item.get("reason") == "zero_events"
        ]
        self.assertEqual(len(zero), 1, payload["data"].get("metrics_snapshot"))

    def test_jira_unavailable_still_writes_the_snapshot(self):
        self.seed_close_events()
        document = self.fixture_document()
        document["unavailable"] = True
        self.jira_path.write_text(json.dumps(document), encoding="utf-8")

        self.tick_ok()
        snapshot = self.read_snapshot()
        self.assertEqual(snapshot["jira_read"], "failed")
        self.assertIsNone(snapshot["team"]["tasks_done_from_jira"])
        self.assertIsNone(snapshot["developers"][0]["tasks_done_from_jira"])
        self.assertFalse(
            any(event["event"] == "task.done" for event in self.metrics_events())
        )
        self.assertGreater(snapshot["event_count"], 0)

    def test_snapshot_stores_counts_and_sums_but_never_ratios(self):
        self.seed_close_events()
        self.tick_ok()
        snapshot = self.read_snapshot()
        raw = self.snapshot_path().read_text(encoding="utf-8")

        for field in (
            "capacity_hours",
            "planned_hours",
            "tasks_planned",
            "tasks_written",
            "tasks_carried_in",
            "tasks_carried_out",
            "tasks_done_from_jira",
            "review_rounds",
            "peer_created",
            "adhoc_created",
            "carry_candidates",
            "write_succeeded",
            "faults_recorded",
            "system",
        ):
            self.assertIn(field, snapshot["team"], field)
        self.assertIn("source_events", snapshot["developers"][0])
        for forbidden in ("utilization", "utilization_pct", "headroom", "average", "ratio"):
            self.assertNotIn(forbidden, raw)
        self.assertEqual(snapshot["team"]["developers"], len(snapshot["developers"]))

    def test_snapshot_dry_run_writes_nothing_then_writes_once(self):
        self.write_registry(
            [
                self.sprint(
                    11, OLD, "2026-11-21", "2026-12-03", status="completed", jira_sprint_id="7"
                )
            ]
        )
        self.seed_draft(OLD, DEVELOPER, [self.task()])
        before = len(self.metrics_events())

        dry = self.payload(
            self.vault_cli(
                "metrics",
                "snapshot",
                "--sprint",
                OLD,
                "--actor",
                "scheduler",
                "--now",
                TICK,
                "--dry-run",
                env=self.env(),
            ),
            0,
        )
        self.assertEqual(dry["code"], "DRY_RUN")
        self.assertIs(dry["dry_run"], True)
        self.assertFalse(self.snapshot_path().exists())
        self.assertEqual(len(self.metrics_events()), before)

        written = self.ok(
            "metrics",
            "snapshot",
            "--sprint",
            OLD,
            "--actor",
            "scheduler",
            "--now",
            TICK,
            env=self.env(),
        )
        self.assertIs(written["data"]["written"], True)
        self.assertTrue(self.snapshot_path().is_file())


class ManagerQueryTest(SnapshotCase):
    def close_snapshot(self):
        self.seed_close_events(done=True)
        self.tick_ok()

    def test_non_managers_are_refused_everywhere(self):
        self.close_snapshot()
        self.fail(
            "NOT_AUTHORIZED",
            "metrics",
            "user",
            "--user",
            DEVELOPER,
            "--actor",
            DEVELOPER,
            "--sprint",
            OLD,
            env=self.env(),
        )
        self.fail(
            "NOT_AUTHORIZED",
            "metrics",
            "sprint",
            "--sprint",
            OLD,
            "--actor",
            DEVELOPER,
            env=self.env(),
        )
        self.fail(
            "NOT_AUTHORIZED",
            "metrics",
            "team",
            "--sprint",
            OLD,
            "--actor",
            DEVELOPER,
            env=self.env(),
        )
        self.fail(
            "NOT_AUTHORIZED",
            "metrics",
            "daily",
            "--sprint",
            OLD,
            "--actor",
            OTHER,
            "--now",
            TICK,
            env=self.env(),
        )

    def test_manager_queries_render_snapshot_counters_and_ratios(self):
        self.close_snapshot()

        user = self.ok(
            "metrics",
            "user",
            "--user",
            DEVELOPER,
            "--actor",
            ADMIN,
            "--sprint",
            OLD,
            env=self.env(),
        )
        entry = user["data"]["sprints"][0]
        self.assertEqual(entry["sprint"], OLD)
        self.assertEqual(entry["source"], "snapshot")
        self.assertEqual(entry["counters"]["tasks_done_from_jira"], 1)
        self.assertIsNotNone(entry["ratios"]["utilization_pct"])
        self.assertEqual(user["data"]["pending_proposals"]["items"], [])

        alias = self.ok(
            "metrics",
            "show",
            "--user",
            DEVELOPER,
            "--actor",
            ADMIN,
            "--sprint",
            OLD,
            env=self.env(),
        )
        self.assertEqual(alias["data"]["developer"], DEVELOPER)

        sprint = self.ok(
            "metrics", "sprint", "--sprint", OLD, "--actor", ADMIN, env=self.env()
        )
        self.assertEqual(sprint["data"]["source"], "snapshot")
        self.assertIsNotNone(sprint["data"]["team_ratios"]["utilization_pct"])
        self.assertEqual(sprint["data"]["team"]["tasks_done_from_jira"], 1)

        team = self.ok(
            "metrics", "team", "--sprint", OLD, "--actor", ADMIN, env=self.env()
        )
        self.assertEqual(len(team["data"]["developers"]), 1)
        self.assertFalse(team["data"]["pending_proposals"]["available"])
        self.assertEqual(team["data"]["pending_proposals"]["items"], [])

    def test_queries_never_post_to_a_team_channel(self):
        self.close_snapshot()
        team_before = list(self.team_posts())
        self.ok("metrics", "team", "--sprint", OLD, "--actor", ADMIN, env=self.env())
        self.ok("metrics", "daily", "--sprint", OLD, "--actor", ADMIN, "--now", TICK, env=self.env())
        after = self.team_posts()
        self.assertEqual(after, team_before)
        self.assertFalse(
            any(
                "متریک‌های فرایند" in str(post.get("message"))
                or "ظرفیت / برنامه‌ریزی‌شده" in str(post.get("message"))
                for post in after
            )
        )
        # The team renderer is never handed the snapshot's per-person rows; the
        # aggregate whitelist refuses them before any formatting happens.
        from tasklib import metrics as metrics_engine

        with self.assertRaises(metrics_engine.MetricsError):
            metrics_engine.render_team_digest(
                {
                    "sprint": OLD,
                    "sprint_number": 11,
                    "day": 1,
                    "days": 1,
                    "days_remaining": 0,
                    "active_developers": 3,
                    "committed_tasks": 1,
                    "done_tasks": 1,
                    "committed_hours": 1,
                    "delivered_hours": 1,
                    "remaining_hours": 0,
                    "added_tasks": 1,
                    "carried_tasks": 0,
                    "focus": "",
                    "developers": self.read_snapshot().get("developers"),
                }
            )


class MetricsReportTest(SnapshotCase):
    def seed_ready_for_report(self):
        self.write_registry(self.adjacent_registry(old_status="completed"))
        self.seed_draft(NEW, DEVELOPER, [self.task()])

    def test_primary_report_has_the_counter_table_and_pending_section(self):
        self.seed_ready_for_report()
        self.ok(
            "review",
            "open",
            "--sprint",
            NEW,
            "--actor",
            ADMIN,
            "--now",
            "2026-12-02T12:00:00+03:30",
            "--no-send",
            env=self.env(),
        )
        record = dict(
            frontmatter.loads(
                (self.sprint_root / NEW / "planning" / "manager-review.md").read_text(
                    encoding="utf-8"
                )
            ).metadata
        )
        text = "\n".join(entry["text"] for entry in record["report_log"])
        self.assertIn("## متریک‌های فرایند (مدیریتی)", text)
        self.assertIn("ظرفیت / برنامه‌ریزی‌شده / بهره‌برداری", text)
        self.assertIn("تسک‌ها برنامه‌ریزی‌شده / نوشته‌شده / منتقل‌شده / انجام‌شده", text)
        self.assertIn("نوشتن‌ها: موفق / ناموفق / ناقص / گیرکرده / دروازه‌شده", text)
        self.assertIn("## پیشنهادهای ایراد در انتظار", text)
        self.assertIn("_فقط ادمین._", text)
        self.assertIn("—", text)

    def test_daily_report_lists_the_full_developer_table_and_crossed_signals(self):
        snapshot = {
            "schema_version": 1,
            "template_version": 1,
            "sprint": OLD,
            "sprint_number": 11,
            "start_date": "2026-11-21",
            "end_date": "2026-12-03",
            "method": "scrum",
            "timezone": "Asia/Tehran",
            "generated_at": TICK,
            "generated_by": "nabat-scrum-agent",
            "event_count": 12,
            "jira_read": "ok",
            "team": {
                "developers": 2,
                "capacity_hours": 126,
                "planned_hours": 100,
                "tasks_planned": 10,
                "tasks_written": 8,
                "tasks_carried_out": 2,
                "tasks_done_from_jira": 5,
                "intake_late": 1,
                "intake_deadline_missed": 1,
                "intake_reminders": 2,
                "review_rounds": 3,
                "review_send_backs": 2,
                "review_edits": 1,
                "review_escalations": 1,
                "peer_created": 1,
                "peer_accepted": 1,
                "peer_countered": 0,
                "peer_declined": 0,
                "peer_expired": 1,
                "adhoc_created": 0,
                "adhoc_approved": 0,
                "adhoc_sent_back": 0,
                "adhoc_cancelled": 0,
                "carry_candidates": 2,
                "carry_unclarified": 1,
                "carry_changes_approved": 1,
                "write_succeeded": 8,
                "write_failed": 0,
                "write_partial": 0,
                "write_stuck": 1,
                "write_gated": 0,
                "faults_recorded": 1,
                "system": {},
            },
            "developers": [
                {
                    "developer": DEVELOPER,
                    "display_name": "Jane Doe",
                    "capacity_hours": 63,
                    "planned_hours": 50,
                    "tasks_planned": 5,
                    "tasks_written": 5,
                    "tasks_carried_out": 0,
                    "tasks_done_from_jira": 5,
                    "intake_late": False,
                    "intake_deadline_missed": False,
                    "intake_reminders": 0,
                    "review_rounds": 1,
                    "review_send_backs": 0,
                    "review_edits": 0,
                    "review_escalations": 0,
                    "peer_created": 0,
                    "peer_accepted": 0,
                    "peer_countered": 0,
                    "peer_declined": 0,
                    "peer_expired": 0,
                    "adhoc_created": 0,
                    "adhoc_approved": 0,
                    "adhoc_sent_back": 0,
                    "adhoc_cancelled": 0,
                    "carry_candidates": 0,
                    "carry_unclarified": 0,
                    "carry_changes_approved": 0,
                    "write_succeeded": 5,
                    "write_failed": 0,
                    "write_partial": 0,
                    "write_stuck": 0,
                    "write_gated": 0,
                    "faults_recorded": 0,
                    "source_events": {"count": 6, "first_event_id": "a", "last_event_id": "b"},
                },
                {
                    "developer": OTHER,
                    "display_name": "John Smith",
                    "capacity_hours": 63,
                    "planned_hours": 50,
                    "tasks_planned": 5,
                    "tasks_written": 3,
                    "tasks_carried_out": 2,
                    "tasks_done_from_jira": 0,
                    "intake_late": True,
                    "intake_deadline_missed": True,
                    "intake_reminders": 2,
                    "review_rounds": 2,
                    "review_send_backs": 2,
                    "review_edits": 1,
                    "review_escalations": 1,
                    "peer_created": 1,
                    "peer_accepted": 1,
                    "peer_countered": 0,
                    "peer_declined": 0,
                    "peer_expired": 1,
                    "adhoc_created": 0,
                    "adhoc_approved": 0,
                    "adhoc_sent_back": 0,
                    "adhoc_cancelled": 0,
                    "carry_candidates": 2,
                    "carry_unclarified": 1,
                    "carry_changes_approved": 1,
                    "write_succeeded": 3,
                    "write_failed": 0,
                    "write_partial": 0,
                    "write_stuck": 1,
                    "write_gated": 0,
                    "faults_recorded": 1,
                    "source_events": {"count": 6, "first_event_id": "c", "last_event_id": "d"},
                },
            ],
        }
        self.write_yaml(SNAPSHOT_RELATIVE.format(sprint=OLD), snapshot)

        payload = self.ok(
            "metrics",
            "daily",
            "--sprint",
            OLD,
            "--actor",
            ADMIN,
            "--now",
            TICK,
            env=self.env(),
        )
        data = payload["data"]
        section = data["section"]
        self.assertEqual(data["sprint"], OLD)
        self.assertIn("## متریک‌های فرایند (مدیریتی)", section)
        self.assertIn("حرکت 48 ساعت گذشته", section)
        self.assertIn("| متریک | جمع تیم | Δ48h |", section)
        # The leadership digest carries the full per-developer table, ordered by
        # username, with no delta, no ranking and no "who improved" line.
        self.assertIn("## متریک‌های تیم (مدیریتی)", section)
        self.assertIn("| نام کاربری | برنامه‌ریزی‌شده | انجام‌شده | ساعت تعهد | ساعت تحویل | MR ادغام‌شده |", section)
        self.assertLess(
            section.index(f"| {DEVELOPER} |"), section.index(f"| {OTHER} |")
        )
        self.assertNotIn("Δ" + f"| {DEVELOPER}", section)
        self.assertNotIn("بهبود", section)
        tables = [line for line in section.splitlines() if line.startswith("| " + DEVELOPER + " |")]
        self.assertEqual(len(tables), 1, tables)
        # Crossed signals stay as a compact advisory list, still unranked.
        self.assertEqual([row["developer"] for row in data["exceptions"]], [OTHER])
        self.assertIn(OTHER, section)
        for signal in (
            "مهلت دریافت از دست رفته",
            "بازبینی ارجاع شده",
            "بازگشت برای اصلاح ≥ 2",
            "درخواست همتا منقضی",
            "انتقال در انتظار شفاف‌سازی",
            "نوشتن گیرکرده",
            "ایراد ثبت‌شده",
        ):
            self.assertIn(signal, section)
        self.assertNotIn("ranking:", section.lower())
