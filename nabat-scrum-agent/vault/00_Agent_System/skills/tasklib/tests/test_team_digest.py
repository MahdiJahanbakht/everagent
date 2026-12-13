"""Town-square totals, the leadership table, and the series beyond retention.

S12/S13 of the collaboration v2 backlog. Two audiences come from one read:
``render_team_digest(totals)`` is never handed the rows, and
``render_lead_digest(totals, rows)`` is the admin-only table. The digest is
posted to ``MM_TEAM_CHANNEL`` only, loudly on failure, with no silent fallback.
The per-person series is written at close and survives ``prune``.
"""

from __future__ import annotations

import inspect
import json
import sys
from pathlib import Path

import yaml

from .support import CliTestCase, ready_task

DEVELOPER = "jane.doe"
OTHER = "john.smith"
THIRD = "sam.lee"
FOURTH = "kim.park"
ADMIN = "alice.admin"
SPRINT = "Sprint-12"
METRICS_RELATIVE = "02_Daily_Reports/team-metrics"
DIGEST_RELATIVE = f"01_Sprints/{SPRINT}/planning/team-digest.yaml"
SNAPSHOT_RELATIVE = f"01_Sprints/{SPRINT}/planning/metrics-snapshot.yaml"
AT = "2026-12-05T10:00:00+03:30"
# 2026-12-05 is a Saturday; 2026-12-07 a Monday; 2026-12-11 a Friday.
SATURDAY = "2026-12-05T12:00:00+03:30"
MONDAY = "2026-12-07T12:00:00+03:30"
TUESDAY = "2026-12-08T12:00:00+03:30"
FRIDAY = "2026-12-11T12:00:00+03:30"

SKILLS_DIR = Path(__file__).resolve().parents[2]
if str(SKILLS_DIR) not in sys.path:
    sys.path.insert(0, str(SKILLS_DIR))

from tasklib import metrics as metrics_engine  # noqa: E402


class DigestHarness(CliTestCase):
    def setUp(self):
        super().setUp()
        self.write_team_mapping()
        self.write_registry(
            [
                {
                    "number": 12,
                    "name": SPRINT,
                    "goal": "Ship the draft artifact",
                    "start_date": "2026-12-05",
                    "end_date": "2026-12-16",
                    "status": "active",
                    "method": "scrum",
                }
            ]
        )
        self.write_root_config()
        self.make_live()
        self.fixture_path = self.root / "mattermost-fixture.json"
        self.mattermost()
        self.jira_path = self.root / "jira-fixture.json"
        self.jira_path.write_text(
            json.dumps({"issues": [], "total": 0, "unavailable": False}),
            encoding="utf-8",
        )

    # ── Fixtures ────────────────────────────────────────────────────────────

    def write_root_config(self, digest_hour=12):
        data = {
            "config_version": 2,
            "nabat": {
                "sprint": {"timezone": "Asia/Tehran"},
                "jira": {"project_keys": ["PROJ"]},
                "metrics": {"digest_hour": digest_hour},
            },
        }
        (self.root / "config.yaml").write_text(
            yaml.safe_dump(data, sort_keys=False), encoding="utf-8"
        )

    def mattermost(self, **overrides):
        document = {
            "unavailable": False,
            "fail_channel": False,
            "fail_team": False,
            "channel_id": "channel-management",
            "channel_name": "management",
            "team_channel_id": "channel-team",
            "post_id": "post-team",
            "permalink": "https://mattermost.example/nabat/pl/post-team",
            "dm_channel_prefix": "dm-",
            "fail_dm": False,
            "dm_posts": [],
        }
        document.update(overrides)
        self.fixture_path.write_text(json.dumps(document), encoding="utf-8")
        return self.fixture_path

    def env(self, **overrides):
        values = {
            "MM_ADMIN_USERS": ADMIN,
            "MM_TEAM_CHANNEL": "team",
            "MM_MANAGEMENT_CHANNEL": "management",
            "TASK_MATTERMOST_FIXTURE": str(self.fixture_path),
            "TASK_JIRA_FIXTURE": str(self.jira_path),
        }
        values.update(overrides)
        return values

    def sent(self) -> list[dict]:
        path = self.fixture_path.with_suffix(".sent.json")
        if not path.is_file():
            return []
        return json.loads(path.read_text(encoding="utf-8"))

    def team_posts(self) -> list[dict]:
        return [post for post in self.sent() if post.get("channel_id") == "channel-team"]

    def management_posts(self) -> list[dict]:
        return [
            post for post in self.sent() if post.get("channel_id") == "channel-management"
        ]

    def dms(self) -> list[dict]:
        return [post for post in self.sent() if str(post.get("channel_id", "")).startswith("dm-")]

    # ── Seeding ─────────────────────────────────────────────────────────────

    def event(self, name: str, *, developer: str, key: str, payload=None, at=AT) -> dict:
        return {
            "schema_version": 1,
            "event_id": f"{SPRINT}:{developer}:{name}:{key}",
            "event": name,
            "at": at,
            "sprint": SPRINT,
            "sprint_number": 12,
            "subject": developer,
            "actor": developer,
            "actor_role": "developer",
            "task_id": None,
            "pair_id": None,
            "payload": payload or {},
        }

    def seed_developer(
        self,
        developer: str,
        *,
        tasks: int = 3,
        hours: float = 6,
        done: int = 0,
        audit=None,
        at: str = AT,
    ) -> None:
        task_rows = [
            ready_task(developer, hours=hours, number=index + 1, updated_at=at)
            for index in range(tasks)
        ]
        issues = []
        for index in range(done):
            key = f"{developer.upper().replace('.', '')}-{index + 1}"
            task_rows[index]["state"] = "written"
            task_rows[index]["jira"]["write_status"] = "written"
            task_rows[index]["jira"]["key"] = key
            issues.append(
                {
                    "key": key,
                    "fields": {
                        "summary": "done",
                        "status": {
                            "name": "Done",
                            "statusCategory": {"key": "done", "name": "Done"},
                        },
                        "sprint": {"id": "8", "name": SPRINT},
                    },
                }
            )
        metadata = {
            "developer": developer,
            "display_name": developer,
            "capacity_hours": 63,
            "planned_hours": tasks * hours,
            "tasks": task_rows,
            "requests": [],
            "audit": list(audit or []),
        }
        self.write_draft(SPRINT, developer, metadata)
        events = [self.event("task.ready", developer=developer, key="seed1", at=at)]
        for index in range(done):
            events.append(
                self.event(
                    "task.done",
                    developer=developer,
                    key=f"{developer}-T{index + 1}",
                    payload={"jira_key": issues[index]["key"]},
                    at=at,
                )
            )
        self.write_yaml(
            f"{METRICS_RELATIVE}/{developer}.yaml",
            {
                "schema_version": 1,
                "template_version": 1,
                "developer": developer,
                "display_name": developer,
                "aliases": [],
                "created_at": AT,
                "updated_at": AT,
                "events": events,
                "series": [],
            },
        )
        self.jira_path.write_text(
            json.dumps(
                {"issues": issues, "total": len(issues), "unavailable": False},
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )

    def seed(self, developers=(DEVELOPER, OTHER, THIRD, FOURTH), **kwargs):
        self.jira_path.write_text(
            json.dumps({"issues": [], "total": 0, "unavailable": False}),
            encoding="utf-8",
        )
        for developer in developers:
            existing = json.loads(self.jira_path.read_text(encoding="utf-8"))
            known = {issue["key"] for issue in existing.get("issues") or []}
            self.seed_developer(developer, **kwargs)
            fresh = json.loads(self.jira_path.read_text(encoding="utf-8"))
            merged = list(existing.get("issues") or []) + [
                issue
                for issue in fresh.get("issues") or []
                if issue["key"] not in known
            ]
            self.jira_path.write_text(
                json.dumps(
                    {"issues": merged, "total": len(merged), "unavailable": False},
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )

    # ── Invocation ──────────────────────────────────────────────────────────

    def digest(self, now=SATURDAY, *, exit_code=0, **env):
        return self.payload(
            self.vault_cli(
                "metrics",
                "digest",
                "--sprint",
                SPRINT,
                "--actor",
                "scheduler",
                "--now",
                now,
                env=self.env(**env),
            ),
            exit_code,
        )

    def daily(self, now=MONDAY):
        return self.ok(
            "metrics", "daily", "--sprint", SPRINT, "--actor", ADMIN, "--now", now,
            env=self.env(),
        )

    # ── Documents ───────────────────────────────────────────────────────────

    def digest_record(self) -> dict:
        return yaml.safe_load((self.vault / DIGEST_RELATIVE).read_text(encoding="utf-8"))

    def log(self, developer: str = DEVELOPER) -> dict:
        return yaml.safe_load(
            (self.vault / METRICS_RELATIVE / f"{developer}.yaml").read_text(encoding="utf-8")
        )


class TeamRendererContractTest(DigestHarness):
    def test_the_team_renderer_takes_totals_alone(self):
        parameters = list(inspect.signature(metrics_engine.render_team_digest).parameters)
        self.assertEqual(parameters, ["totals"])

    def test_a_person_shaped_key_is_refused_before_rendering(self):
        totals = {
            "sprint": SPRINT,
            "sprint_number": 12,
            "day": 3,
            "days": 14,
            "days_remaining": 11,
            "active_developers": 4,
            "committed_tasks": 10,
            "done_tasks": 3,
            "committed_hours": 60,
            "delivered_hours": 18,
            "remaining_hours": 42,
            "added_tasks": 7,
            "carried_tasks": 3,
            "focus": "",
        }
        for leak in (
            {"rows": []},
            {"developer": DEVELOPER},
            {"developers": [{"developer": DEVELOPER}]},
            {"average": 3},
            {"ranking": ["jane.doe"]},
        ):
            with self.assertRaises(metrics_engine.MetricsError) as caught:
                metrics_engine.render_team_digest({**totals, **leak})
            self.assertEqual(caught.exception.code, "METRICS_INVALID", leak)

    def test_an_unknown_key_is_refused_not_formatted(self):
        with self.assertRaises(metrics_engine.MetricsError):
            metrics_engine.render_team_digest(
                {
                    "sprint": SPRINT,
                    "sprint_number": 12,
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
                    "display_name": DEVELOPER,
                }
            )

    def test_the_rendered_digest_is_the_fixed_template(self):
        text = metrics_engine.render_team_digest(
            {
                "sprint": SPRINT,
                "sprint_number": 12,
                "day": 3,
                "days": 14,
                "days_remaining": 11,
                "active_developers": 4,
                "committed_tasks": 10,
                "done_tasks": 3,
                "committed_hours": 60,
                "delivered_hours": 18,
                "remaining_hours": 42,
                "added_tasks": 7,
                "carried_tasks": 3,
                "focus": "close_soon",
            }
        )
        self.assertEqual(
            text,
            "🌱 **Sprint-12 · روز 3 از 14 · 11 روز باقی‌مانده**\n"
            "تعهد: 10 تسک · انجام‌شده: 3 تسک\n"
            "ساعت تعهد: 60 ساعت · ساعت تحویل‌شده: 18 ساعت · ساعت باقی‌مانده: 42 ساعت\n"
            "افزوده‌شده: 7 · منتقل‌شده: 3\n"
            "جمع تیمی برای 4 توسعه‌دهنده فعال؛ هیچ عدد فردی در این کانال منتشر نمی‌شود.\n"
            "کمتر از دو روز کاری تا پایان اسپرینت مانده است.",
        )

    def test_a_vault_reference_cannot_be_rendered(self):
        with self.assertRaises(metrics_engine.MetricsError):
            metrics_engine.render_team_digest(
                {
                    "sprint": "01_Sprints/Sprint-12",
                    "sprint_number": 12,
                    "day": 3,
                    "days": 14,
                    "days_remaining": 11,
                    "active_developers": 4,
                    "committed_tasks": 10,
                    "done_tasks": 3,
                    "committed_hours": 60,
                    "delivered_hours": 18,
                    "remaining_hours": 42,
                    "added_tasks": 7,
                    "carried_tasks": 3,
                    "focus": "",
                }
            )


class TeamDigestDeliveryTest(DigestHarness):
    def test_a_town_square_post_carries_totals_and_no_username(self):
        self.seed()
        payload = self.digest()
        self.assertEqual(payload["data"]["status"], "sent")
        posts = self.team_posts()
        self.assertEqual(len(posts), 1, self.sent())
        message = posts[0]["message"]
        self.assertIn(SPRINT, message)
        self.assertIn("روز 1 از 12", message)
        self.assertIn("تعهد:", message)
        self.assertIn("ساعت تعهد:", message)
        for developer in (DEVELOPER, OTHER, THIRD, FOURTH):
            self.assertNotIn(developer, message)
        self.assertNotIn("01_Sprints/", message)
        self.assertNotIn("-T", message)
        self.assertNotIn(":R", message)
        self.assertEqual(self.management_posts(), [])

    def test_two_developers_are_below_the_floor(self):
        self.seed((DEVELOPER, OTHER))
        payload = self.digest()
        self.assertEqual(payload["data"]["status"], "skipped")
        self.assertEqual(payload["data"]["reason"], "below_floor")
        self.assertEqual(self.team_posts(), [])
        self.assertFalse((self.vault / DIGEST_RELATIVE).exists())

    def test_three_developers_clear_the_floor(self):
        self.seed((DEVELOPER, OTHER, THIRD))
        payload = self.digest()
        self.assertEqual(payload["data"]["status"], "sent")
        self.assertEqual(len(self.team_posts()), 1)

    def test_the_floor_counts_activity_today_not_the_sprint_roster(self):
        # Four developers are in the sprint, but only yesterday's activity is
        # stored: nobody is active today, so no team figure may be published.
        self.seed(
            (DEVELOPER, OTHER, THIRD, FOURTH),
            at="2026-12-04T10:00:00+03:30",
        )
        yesterday = self.digest(SATURDAY)
        self.assertEqual(yesterday["data"]["status"], "skipped")
        self.assertEqual(yesterday["data"]["reason"], "below_floor")
        self.assertEqual(self.team_posts(), [])

        # Three of the same four are active today; the fourth stays in the
        # roster but not in the day count.
        self.seed((DEVELOPER, OTHER, THIRD))
        payload = self.digest(SATURDAY)
        self.assertEqual(payload["data"]["status"], "sent")
        self.assertEqual(len(self.team_posts()), 1)
        self.assertIn("3 توسعه‌دهنده فعال", self.team_posts()[0]["message"])

    def test_the_digest_waits_for_the_configured_hour(self):
        self.seed()
        before = self.digest("2026-12-05T11:00:00+03:30")
        self.assertEqual(before["data"]["status"], "skipped")
        self.assertEqual(before["data"]["reason"], "before_hour")
        self.assertEqual(self.team_posts(), [])

        after = self.digest("2026-12-05T12:00:00+03:30")
        self.assertEqual(after["data"]["status"], "sent")
        self.assertEqual(len(self.team_posts()), 1)

    def test_a_custom_digest_hour_moves_the_gate(self):
        self.write_root_config(digest_hour=15)
        self.seed()
        before = self.digest("2026-12-05T14:00:00+03:30")
        self.assertEqual(before["data"]["reason"], "before_hour")
        after = self.digest("2026-12-05T15:00:00+03:30")
        self.assertEqual(after["data"]["status"], "sent")

    def test_an_out_of_range_digest_hour_is_refused(self):
        self.write_root_config(digest_hour=24)
        payload = self.payload(
            self.vault_cli("config", "check", env=self.env()), 2
        )
        self.assertEqual(payload["code"], "INVALID_CONFIG")
        self.assertEqual(payload["reader"], "operator")
        self.assertEqual(payload["details"]["key"], "metrics.digest_hour")

    def test_rendering_below_the_floor_is_the_operator_guard_code(self):
        with self.assertRaises(metrics_engine.MetricsError) as caught:
            metrics_engine.render_team_digest(
                {
                    "sprint": SPRINT,
                    "sprint_number": 12,
                    "day": 1,
                    "days": 12,
                    "days_remaining": 11,
                    "active_developers": 2,
                    "committed_tasks": 1,
                    "done_tasks": 0,
                    "committed_hours": 6,
                    "delivered_hours": 0,
                    "remaining_hours": 6,
                    "added_tasks": 1,
                    "carried_tasks": 0,
                    "focus": "",
                }
            )
        self.assertEqual(caught.exception.code, "TEAM_DIGEST_BELOW_FLOOR")
        self.assertEqual(caught.exception.reader, "operator")

    def test_a_non_working_day_is_skipped(self):
        self.seed()
        payload = self.digest(FRIDAY)
        self.assertEqual(payload["data"]["status"], "skipped")
        self.assertEqual(payload["data"]["reason"], "non_working_day")
        self.assertEqual(self.team_posts(), [])

    def test_an_empty_sprint_is_skipped(self):
        payload = self.digest()
        self.assertEqual(payload["data"]["status"], "skipped")
        self.assertEqual(payload["data"]["reason"], "empty")
        self.assertEqual(self.team_posts(), [])

    def test_the_second_run_the_same_day_never_double_posts(self):
        self.seed()
        first = self.digest()
        self.assertEqual(first["data"]["status"], "sent")
        second = self.digest()
        self.assertEqual(second["data"]["status"], "already_sent")
        self.assertEqual(len(self.team_posts()), 1)

    def test_nothing_changed_since_the_last_digest_is_skipped(self):
        self.seed()
        self.assertEqual(self.digest(SATURDAY)["data"]["status"], "sent")
        # Tuesday activity keeps the developers day-active; the totals signature
        # is unchanged, so the second digest is a no_change skip.
        for developer in (DEVELOPER, OTHER, THIRD, FOURTH):
            document = self.log(developer)
            document["events"].append(
                self.event(
                    "task.ready",
                    developer=developer,
                    key="tuesday",
                    at="2026-12-08T10:00:00+03:30",
                )
            )
            self.write_yaml(f"{METRICS_RELATIVE}/{developer}.yaml", document)
        second = self.digest(TUESDAY)
        self.assertEqual(second["data"]["status"], "skipped")
        self.assertEqual(second["data"]["reason"], "no_change")
        self.assertEqual(len(self.team_posts()), 1)

    def test_a_missing_team_channel_is_loud_and_never_substituted(self):
        self.seed()
        self.mattermost(team_channel_id=None)
        payload = self.digest(exit_code=2)
        self.assertEqual(payload["code"], "TEAM_CHANNEL_UNAVAILABLE")
        self.assertEqual(self.team_posts(), [])
        self.assertEqual(self.management_posts(), [])
        record = self.digest_record()
        entry = record["deliveries"][0]
        self.assertEqual(entry["state"], "failed")
        self.assertEqual(entry["attempts"], 1)
        self.assertIn("MM_TEAM_CHANNEL", entry["last_error"])
        self.assertTrue(entry["fix"])
        dms = self.dms()
        self.assertEqual([dm["recipient"] for dm in dms], [ADMIN])
        self.assertIn("MM_TEAM_CHANNEL", dms[0]["message"])
        self.assertIn("عضویت ربات", dms[0]["message"])

    def test_a_failed_post_is_retried_within_the_day_and_adopts(self):
        self.seed()
        self.mattermost(fail_team=True)
        failed = self.digest(SATURDAY, exit_code=2)
        self.assertEqual(failed["code"], "TEAM_CHANNEL_UNAVAILABLE")
        self.mattermost()
        retried = self.digest(SATURDAY)
        self.assertEqual(retried["data"]["status"], "sent")
        self.assertEqual(len(self.team_posts()), 1)
        entry = self.digest_record()["deliveries"][0]
        self.assertEqual(entry["attempts"], 2)
        self.assertEqual(entry["state"], "sent")
        # A stored post id means a third run adopts rather than duplicates.
        third = self.digest(SATURDAY)
        self.assertEqual(third["data"]["status"], "already_sent")
        self.assertEqual(len(self.team_posts()), 1)

    def test_a_dry_run_renders_but_sends_nothing(self):
        self.seed()
        self.ok(
            "feature", "mode", "--mode", "dry_run", "--actor", ADMIN, env=self.admin_env(ADMIN)
        )
        payload = self.payload(
            self.vault_cli(
                "metrics",
                "digest",
                "--sprint",
                SPRINT,
                "--actor",
                "scheduler",
                "--now",
                SATURDAY,
                env=self.env(),
            ),
            0,
        )
        self.assertEqual(payload["code"], "DRY_RUN")
        self.assertEqual(self.team_posts(), [])
        self.assertFalse((self.vault / DIGEST_RELATIVE).exists())

    def test_the_transport_refuses_a_missing_team_channel(self):
        from tasklib.transports import mattermost

        transport = mattermost.MattermostTransport(
            url="https://mattermost.example",
            token="token",
            team="nabat",
            env={"MM_MANAGEMENT_CHANNEL": "management"},
        )
        with self.assertRaises(mattermost.MattermostUnavailable):
            transport.resolve_team_channel()
        fixture = mattermost.FixtureTransport(self.mattermost(team_channel_id=None))
        with self.assertRaises(mattermost.MattermostUnavailable):
            fixture.resolve_team_channel()


class LeadershipDigestTest(DigestHarness):
    def test_the_row_lists_every_developer_in_username_order(self):
        self.seed((DEVELOPER, OTHER, THIRD), done=2)
        section = self.daily()["data"]["section"]
        self.assertIn("| نام کاربری | برنامه‌ریزی‌شده | انجام‌شده | ساعت تعهد | ساعت تحویل | MR ادغام‌شده |", section)
        positions = [section.index(f"| {name} |") for name in (DEVELOPER, OTHER, THIRD)]
        self.assertEqual(positions, sorted(positions))
        table = [
            line
            for line in section.split("## متریک‌های تیم (مدیریتی)")[1]
            .split("### استثناهای عبورکرده")[0]
            .splitlines()
            if line.startswith("|")
        ]
        for line in table:
            self.assertNotIn("Δ", line)
            self.assertNotIn("بهبود", line)

    def test_the_series_supplies_the_leadership_row(self):
        self.seed((DEVELOPER, OTHER, THIRD))
        self.ok("metrics", "snapshot", "--sprint", SPRINT, "--now", MONDAY, env=self.env())
        document = self.log(DEVELOPER)
        self.assertEqual(len(document["series"]), 1)
        document["series"][0]["delivered_hours"] = 99
        self.write_yaml(f"{METRICS_RELATIVE}/{DEVELOPER}.yaml", document)
        section = self.daily()["data"]["section"]
        row = next(line for line in section.splitlines() if line.startswith(f"| {DEVELOPER} |"))
        self.assertIn("99h", row)

    def test_declared_team_off_past_two_days_appears_in_the_digest(self):
        self.seed((DEVELOPER, OTHER, THIRD))
        self.write_yaml(
            f"01_Sprints/{SPRINT}/planning/calendar.yaml",
            {
                "schema_version": 1,
                "team_holidays": [
                    {"date": "2026-12-05", "hours": 9, "reason": "closed"},
                    {"date": "2026-12-06", "hours": 9, "reason": "closed"},
                    {"date": "2026-12-07", "hours": 9, "reason": "closed"},
                ],
            },
        )
        section = self.daily()["data"]["section"]
        self.assertIn("تعطیلی تیمی اعلام‌شده: 3 روز (27 ساعت)", section)

    def test_self_consent_and_refusal_appear_as_counts_only(self):
        self.seed(
            (DEVELOPER, OTHER, THIRD),
            audit=[
                {
                    "action": "review.self_consented",
                    "by": DEVELOPER,
                    "at": "2026-12-07T09:00:00+03:30",
                    "task_id": f"{DEVELOPER}-T1",
                }
            ],
        )
        path = self.vault / METRICS_RELATIVE / f"{DEVELOPER}.yaml"
        document = yaml.safe_load(path.read_text(encoding="utf-8"))
        document["events"].append(
            self.event("peer.declined", developer=DEVELOPER, key="declined1")
        )
        self.write_yaml(f"{METRICS_RELATIVE}/{DEVELOPER}.yaml", document)
        self.ok("metrics", "snapshot", "--sprint", SPRINT, "--now", MONDAY, env=self.env())
        section = self.daily()["data"]["section"]
        self.assertIn("خط رد درخواست: 1", section)
        self.assertIn("تصمیم شخصی: 1", section)
        # Counts only: no reason code, note, or fault content in the digest.
        for forbidden in ("capacity", "conflict", "not_now", "wrong_ask", "reason_code"):
            self.assertNotIn(forbidden, section)


class SeriesRetentionTest(DigestHarness):
    def test_a_point_is_written_at_close_with_a_deterministic_id(self):
        self.seed((DEVELOPER, OTHER, THIRD), done=2)
        self.ok("metrics", "snapshot", "--sprint", SPRINT, "--now", MONDAY, env=self.env())
        document = self.log(DEVELOPER)
        self.assertEqual(len(document["series"]), 1)
        point = document["series"][0]
        self.assertEqual(point["point_id"], f"{SPRINT}:{DEVELOPER}:12")
        self.assertEqual(point["tasks_planned"], 3)
        self.assertEqual(point["tasks_done"], 2)
        self.assertEqual(point["committed_hours"], 18)
        self.assertEqual(point["delivered_hours"], 12)
        # A re-run is a no-op: the immutable snapshot refuses a second write and
        # the idempotent series write keeps exactly one point with the same id.
        self.fail(
            "SNAPSHOT_ALREADY_WRITTEN",
            "metrics",
            "snapshot",
            "--sprint",
            SPRINT,
            "--now",
            MONDAY,
            env=self.env(),
        )
        document = self.log(DEVELOPER)
        self.assertEqual([item["point_id"] for item in document["series"]], [point["point_id"]])

    def test_the_point_stores_counts_and_sums_only(self):
        self.seed((DEVELOPER, OTHER, THIRD), done=1)
        self.ok("metrics", "snapshot", "--sprint", SPRINT, "--now", MONDAY, env=self.env())
        point = self.log(DEVELOPER)["series"][0]
        self.assertEqual(set(point), set(metrics_engine.SERIES_FIELDS))
        for key in point:
            self.assertNotRegex(str(key), r"(pct|percent|ratio|average|avg|utilization|rate|trend)$")
        with self.assertRaises(metrics_engine.MetricsError) as caught:
            metrics_engine.validate_series_point({**point, "utilization_pct": 42})
        self.assertEqual(caught.exception.code, "METRICS_INVALID")

    def test_prune_drops_events_but_not_the_series(self):
        self.seed((DEVELOPER, OTHER, THIRD), done=1)
        self.ok("metrics", "snapshot", "--sprint", SPRINT, "--now", MONDAY, env=self.env())
        before = self.log(DEVELOPER)
        self.assertTrue(before["events"])
        self.write_registry(
            [
                {
                    "number": 12,
                    "name": SPRINT,
                    "goal": "Ship the draft artifact",
                    "start_date": "2026-12-05",
                    "end_date": "2026-12-16",
                    "status": "completed",
                    "method": "scrum",
                },
                {
                    "number": 13,
                    "name": "Sprint-13",
                    "goal": "Next",
                    "start_date": "2026-12-17",
                    "end_date": "2026-12-28",
                    "status": "active",
                    "method": "scrum",
                },
            ]
        )
        pruned = self.ok(
            "metrics",
            "prune",
            "--apply",
            "--retention",
            "0",
            "--actor",
            "scheduler",
            "--now",
            "2026-12-17T00:05:00+03:30",
            env=self.env(),
        )
        self.assertGreater(sum(pruned["data"]["removed"].values()), 0)
        after = self.log(DEVELOPER)
        self.assertEqual(
            [item["event"] for item in after["events"]], ["metrics.pruned"]
        )
        self.assertEqual([item["point_id"] for item in after["series"]], [f"{SPRINT}:{DEVELOPER}:12"])
        self.assertEqual(after["series"], before["series"])

    def test_an_old_log_reads_with_an_empty_series(self):
        path = self.vault / METRICS_RELATIVE / f"{DEVELOPER}.yaml"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            yaml.safe_dump(
                {
                    "schema_version": 1,
                    "template_version": 1,
                    "developer": DEVELOPER,
                    "display_name": DEVELOPER,
                    "aliases": [],
                    "created_at": AT,
                    "updated_at": AT,
                    "events": [],
                }
            ),
            encoding="utf-8",
        )
        self.assertEqual(metrics_engine.load_log(path)["series"], [])


class _FakeGitLab:
    """The close read's seam: one project, a fixed list of merged MRs."""

    def __init__(self, projects):
        self.projects = projects
        self.calls: list[tuple[str, str]] = []

    def merged_after(self, project, *, updated_after):
        self.calls.append((project, updated_after))
        if isinstance(self.projects, Exception):
            raise self.projects
        return list(self.projects.get(project, []))


def _mr(login: str, merged_at: str) -> dict:
    return {"author": {"username": login}, "merged_at": merged_at, "state": "merged"}


class GitLabCloseReadTest(DigestHarness):
    def test_in_window_mrs_are_counted_per_author_and_recorded(self):
        self.seed((DEVELOPER, OTHER, THIRD))
        transport = _FakeGitLab(
            {
                "group/repo": [
                    _mr("jdoe", "2026-12-06T10:00:00Z"),   # inside
                    _mr("jdoe", "2026-12-16T10:00:00Z"),   # end date is exclusive
                    _mr("jdoe", "2026-12-04T10:00:00Z"),   # before the window
                    _mr("jsmith", "2026-12-08T10:00:00Z"),  # inside
                    _mr("stranger", "2026-12-08T10:00:00Z"),  # unmapped author
                ]
            }
        )
        result = metrics_engine.write_snapshot(
            self.vault,
            sprint=SPRINT,
            now=MONDAY,
            gitlab_transport=transport,
            gitlab_projects=("group/repo",),
        )

        self.assertTrue(result["written"], result)
        self.assertEqual(result["gitlab_read"], "ok")
        self.assertEqual(
            transport.calls, [("group/repo", "2026-12-05T00:00:00")]
        )
        self.assertEqual(self.log(DEVELOPER)["series"][0]["merged_mrs"], 1)
        self.assertEqual(self.log(OTHER)["series"][0]["merged_mrs"], 1)
        self.assertEqual(self.log(THIRD)["series"][0]["merged_mrs"], 0)
        snapshot = yaml.safe_load(
            (self.vault / SNAPSHOT_RELATIVE).read_text(encoding="utf-8")
        )
        self.assertEqual(snapshot["gitlab_read"], "ok")

    def test_two_projects_sum_into_one_count(self):
        self.seed((DEVELOPER,))
        transport = _FakeGitLab(
            {
                "one": [_mr("jdoe", "2026-12-06T10:00:00Z")],
                "two": [_mr("jdoe", "2026-12-07T10:00:00Z")],
            }
        )
        metrics_engine.write_snapshot(
            self.vault,
            sprint=SPRINT,
            now=MONDAY,
            gitlab_transport=transport,
            gitlab_projects=("one", "two"),
        )
        self.assertEqual(self.log(DEVELOPER)["series"][0]["merged_mrs"], 2)

    def test_no_configured_scope_skips_the_read_and_keeps_the_count_unknown(self):
        self.seed((DEVELOPER,))
        transport = _FakeGitLab({})
        result = metrics_engine.write_snapshot(
            self.vault,
            sprint=SPRINT,
            now=MONDAY,
            gitlab_transport=transport,
        )
        self.assertEqual(result["gitlab_read"], "skipped")
        self.assertEqual(transport.calls, [])
        self.assertIsNone(self.log(DEVELOPER)["series"][0]["merged_mrs"])

    def test_an_unavailable_gitlab_never_blocks_the_close(self):
        self.seed((DEVELOPER,))
        transport = _FakeGitLab(RuntimeError("connection refused"))
        result = metrics_engine.write_snapshot(
            self.vault,
            sprint=SPRINT,
            now=MONDAY,
            gitlab_transport=transport,
            gitlab_projects=("group/repo",),
        )
        self.assertTrue(result["written"], result)
        self.assertEqual(result["gitlab_read"], "failed")
        self.assertTrue(result["warnings"], result)
        self.assertIn("connection refused", result["warnings"][0])
        self.assertIsNone(self.log(DEVELOPER)["series"][0]["merged_mrs"])


class MergedMrCarryTest(DigestHarness):
    def test_a_close_time_merged_mr_read_reaches_the_series_and_the_row(self):
        # The close seam accepts the GitLab read when one runs; with no read the
        # field is null and the row renders an em dash (see LeadershipDigestTest).
        self.seed((DEVELOPER, OTHER, THIRD))
        result = metrics_engine.write_snapshot(
            self.vault,
            sprint=SPRINT,
            now=MONDAY,
            merged_mrs={DEVELOPER: 3, OTHER: 0, THIRD: 1},
        )
        self.assertTrue(result["written"], result)
        point = self.log(DEVELOPER)["series"][0]
        self.assertEqual(point["merged_mrs"], 3)
        section = self.daily()["data"]["section"]
        row = next(line for line in section.splitlines() if line.startswith(f"| {DEVELOPER} |"))
        self.assertTrue(row.rstrip().endswith("| 3 |"), row)
