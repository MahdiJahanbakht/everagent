"""Capacity commands observed through the CLI and the Draft on disk.

The pure shape table lives in ``test_capacity_model.py``. Here every assertion
is about the JSON envelope, the exit code, or the files in the temp vault:
persistence, audit, revision, declarations, and the Draft view.
"""

from __future__ import annotations

import json

import yaml

from .support import CliTestCase

DEVELOPER = "jane.doe"

SPRINTS = [
    {
        "number": 11,
        "name": "Sprint-11",
        "goal": "Live seven-day shape",
        "start_date": "2026-12-01",
        "end_date": "2026-12-07",
        "status": "completed",
        "method": "scrum",
    },
    {
        "number": 12,
        "name": "Sprint-12",
        "goal": "Standard shape",
        "start_date": "2026-12-05",
        "end_date": "2026-12-19",
        "status": "planned",
        "method": "scrum",
    },
    {
        "number": 13,
        "name": "Sprint-13",
        "goal": "Sat to Fri",
        "start_date": "2026-12-05",
        "end_date": "2026-12-11",
        "status": "planned",
        "method": "scrum",
    },
    {
        "number": 14,
        "name": "Sprint-14",
        "goal": "Ten calendar days",
        "start_date": "2026-12-05",
        "end_date": "2026-12-15",
        "status": "planned",
        "method": "scrum",
    },
    {
        "number": 15,
        "name": "Sprint-15",
        "goal": "Twenty-one calendar days",
        "start_date": "2026-12-05",
        "end_date": "2026-12-26",
        "status": "planned",
        "method": "scrum",
    },
    {
        "number": 16,
        "name": "Sprint-16",
        "goal": "Zero workdays",
        "start_date": "2026-12-03",
        "end_date": "2026-12-05",
        "status": "planned",
        "method": "scrum",
    },
    {
        "number": 17,
        "name": "Sprint-17",
        "goal": "One workday",
        "start_date": "2026-12-05",
        "end_date": "2026-12-06",
        "status": "planned",
        "method": "scrum",
    },
    {
        "number": 18,
        "name": "Sprint-18",
        "goal": "Kanban sprint",
        "start_date": "2026-12-05",
        "end_date": "2026-12-19",
        "status": "planned",
        "method": "kanban",
    },
]

SHAPES = [
    ("Sprint-12", 81, 10),
    ("Sprint-11", 27, 4),
    ("Sprint-13", 36, 5),
    ("Sprint-14", 63, 8),
    ("Sprint-15", 126, 15),
    ("Sprint-16", 0, 0),
    ("Sprint-17", 0, 1),
]


def ready_task(hours: float = 6, **overrides):
    """A canonical, valid task the Draft validator accepts."""
    value = {
        "id": f"{DEVELOPER}-T1",
        "title": "Ship the capacity engine",
        "creator": DEVELOPER,
        "assignee": DEVELOPER,
        "cause": "A short sprint must not be planned like a long one.",
        "proposed_solution": "Derive capacity from the real window.",
        "acceptance_criteria": ["The shape table matches the spec."],
        "hours_needed": hours,
        "origin": "sprint-plan",
        "phase": "sprint-start",
        "state": "ready",
        "dedup_status": "clear",
        "dedup_reason": None,
        "dedup_candidates": [],
        "dedup_resolution": None,
        "dedup_resolution_key": None,
        "dedup_override": False,
        "dedup_resolved_by": None,
        "dedup_resolved_at": None,
        "dedup_log_ref": None,
        "manager_consent": "not_requested",
        "manager_consent_by": None,
        "manager_consent_at": None,
        "manager_consent_round": 1,
        "consent_source": "review",
        "self_consented": False,
        "assignee_confirmation": {"state": "not_required", "at": None, "note": None},
        "peer_request_id": None,
        "peer_accepted_by": None,
        "peer_accepted_at": None,
        "peer_override": False,
        "override_by": None,
        "override_at": None,
        "override_reason": None,
        "jira": {
            "key": None,
            "sprint_id": None,
            "issue_type": "Task",
            "reporter": None,
            "reporter_source": None,
            "write_status": "pending",
            "pending_action": None,
            "gate_reason": None,
            "cancel_mode": None,
            "written_at": None,
            "last_error": None,
            "attempts": 0,
        },
        "carry": {
            "from_sprint": None,
            "original_hours": None,
            "last_known_remaining": None,
            "proposed_remaining": None,
            "kind": None,
            "progress_note": None,
            "blocked_reason": None,
            "scope_note": None,
            "source": None,
            "supplied_by": None,
            "proposal_id": None,
            "proposal_version": None,
            "replied_at": None,
            "status": None,
            "reviewed_by": None,
            "reviewed_at": None,
            "apply_status": "none",
            "applied_at": None,
            "last_error": None,
        },
        "created_at": "2026-12-05T10:00:00+03:30",
        "updated_at": "2026-12-05T10:00:00+03:30",
        "updated_by": DEVELOPER,
    }
    value.update(overrides)
    return value


class CapacityTestCase(CliTestCase):
    def setUp(self):
        super().setUp()
        self.write_team_mapping()
        self.write_registry(SPRINTS)
        self.make_live()

    def init(self, sprint="Sprint-12", developer=DEVELOPER) -> dict:
        return self.ok(
            "draft", "init", "--sprint", sprint, "--actor", developer,
        )

    def compute(self, sprint="Sprint-12", developer=DEVELOPER, *extra):
        return self.ok(
            "capacity", "compute",
            "--sprint", sprint,
            "--developer", developer,
            *extra,
        )

    def declare(self, sprint="Sprint-12", developer=DEVELOPER, *extra):
        return self.ok(
            "capacity", "declare",
            "--sprint", sprint,
            "--developer", developer,
            *extra,
        )

    def remove(self, sprint="Sprint-12", developer=DEVELOPER, *extra):
        return self.ok(
            "capacity", "remove",
            "--sprint", sprint,
            "--developer", developer,
            *extra,
        )

    def metadata(self, sprint="Sprint-12", developer=DEVELOPER) -> dict:
        metadata, _body = self.read_draft(sprint, developer)
        return metadata

    def add_task(self, sprint="Sprint-12", developer=DEVELOPER, task=None):
        metadata, body = self.read_draft(sprint, developer)
        task = task or ready_task()
        metadata["tasks"] = [task]
        metadata["planned_hours"] = task["hours_needed"]
        metadata["state"] = "ready"
        metadata["state_reason"] = "1 task(s) ready for review"
        self.write_draft(sprint, developer, metadata, body)


class ShapeTableCliTest(CapacityTestCase):
    def test_the_shape_table_through_the_cli(self):
        for sprint, expected, workdays in SHAPES:
            with self.subTest(sprint=sprint):
                self.init(sprint)
                payload = self.compute(sprint)
                counts = payload["data"]["snapshot"]["counts"]
                self.assertEqual(counts["capacity_hours"], expected)
                self.assertEqual(counts["workdays"], workdays)
                self.assertEqual(payload["data"]["capacity_status"], "computed")

    def test_compute_resolves_a_sprint_by_number(self):
        self.init("Sprint-12")
        payload = self.compute("12")
        self.assertEqual(payload["data"]["sprint"], "Sprint-12")
        self.assertEqual(payload["data"]["snapshot"]["counts"]["capacity_hours"], 81)

    def test_one_workday_reports_the_ceremony_warning(self):
        self.init("Sprint-17")
        payload = self.compute("Sprint-17")
        self.assertTrue(
            any("روز مراسم" in warning for warning in payload["warnings"]),
            payload["warnings"],
        )


class PersistenceTest(CapacityTestCase):
    def test_compute_persists_the_snapshot_and_bumps_revision(self):
        self.init()
        before = self.metadata()
        payload = self.compute()

        self.assertEqual(before["revision"], 1)
        metadata = self.metadata()
        self.assertEqual(metadata["revision"], 2)
        self.assertEqual(metadata["updated_by"], DEVELOPER)
        self.assertEqual(metadata["capacity_hours"], 81)
        self.assertEqual(metadata["capacity_status"], "computed")
        self.assertEqual(metadata["planned_hours"], 0)
        self.assertEqual(metadata["utilization_pct"], 0.0)
        basis = metadata["capacity_basis"]
        self.assertEqual(basis["workdays"], 10)
        self.assertEqual(basis["ceremony_days"], 1)
        self.assertEqual(basis["hours_per_day"], 9)
        self.assertEqual(basis["snapshot"]["counts"]["capacity_hours"], 81)
        self.assertEqual(metadata["audit"][-1]["seq"], 2)
        self.assertEqual(metadata["audit"][-1]["action"], "capacity.computed")
        self.assertEqual(metadata["audit"][-1]["by"], DEVELOPER)
        self.assertEqual(metadata["audit"][-1]["role"], "developer")
        self.assertEqual(payload["data"]["revision"], 2)
        self.assert_no_temp_files(self.draft_path("Sprint-12", DEVELOPER).parent)

        path = self.draft_path("Sprint-12", DEVELOPER)
        body = path.read_text(encoding="utf-8").split("---", 2)[2]
        self.assertIn("| وضعیت ظرفیت | computed |", body)
        self.assertIn("| 10 | 1 |", body)

    def test_draft_show_renders_the_capacity_view(self):
        self.init()
        self.assertIsNone(self.ok("draft", "show", "--sprint", "Sprint-12", "--actor", DEVELOPER)["data"]["capacity"])
        self.compute()
        view = self.ok("draft", "show", "--sprint", "Sprint-12", "--actor", DEVELOPER)["data"]["capacity"]
        self.assertEqual(view["status"], "computed")
        self.assertEqual(view["capacity_hours"], 81)
        self.assertEqual(view["planned_hours"], 0)
        self.assertEqual(view["utilization_pct"], 0.0)
        self.assertEqual(view["headroom_hours"], 81)
        self.assertIs(view["overload"], False)

    def test_dry_run_writes_nothing(self):
        self.init()
        path = self.draft_path("Sprint-12", DEVELOPER)
        before = path.read_bytes()
        payload = self.payload(
            self.vault_cli(
                "capacity", "compute",
                "--sprint", "Sprint-12",
                "--developer", DEVELOPER,
                "--dry-run",
            ),
            0,
        )
        self.assertEqual(payload["code"], "DRY_RUN")
        self.assertIs(payload["dry_run"], True)
        self.assertEqual(path.read_bytes(), before)
        self.assertEqual(self.metadata()["revision"], 1)

    def test_a_stale_base_revision_is_rejected(self):
        self.init()
        payload = self.fail(
            "STALE_REVISION",
            "capacity", "compute",
            "--sprint", "Sprint-12",
            "--developer", DEVELOPER,
            "--base-revision", "7",
        )
        self.assertEqual(payload["details"]["current_revision"], 1)
        self.assertEqual(self.metadata()["revision"], 1)

    def test_an_admin_computes_another_developers_capacity(self):
        self.init()
        payload = self.ok(
            "capacity", "compute",
            "--sprint", "Sprint-12",
            "--developer", DEVELOPER,
            "--actor", "alice.admin",
            env=self.admin_env("alice.admin"),
        )
        self.assertEqual(payload["data"]["capacity_status"], "computed")
        self.assertEqual(self.metadata()["audit"][-1]["role"], "manager")


class DeclarationCliTest(CapacityTestCase):
    def test_full_and_partial_declarations_reduce_capacity_and_mark_it_stale(self):
        self.init()
        self.compute()
        payload = self.declare("Sprint-12", DEVELOPER, "--date", "2026-12-06", "--hours", "9")
        self.assertEqual(payload["data"]["capacity_status"], "stale")
        self.assertEqual(self.metadata()["declared_days_off"][0]["hours"], 9)
        self.assertEqual(self.metadata()["declared_days_off"][0]["kind"], "full")
        self.assertEqual(self.metadata()["declared_days_off"][0]["source"], "self")
        self.assertEqual(self.metadata()["audit"][-1]["action"], "capacity.declared")

        self.compute()
        self.assertEqual(self.metadata()["capacity_hours"], 72)

        self.declare("Sprint-12", DEVELOPER, "--date", "2026-12-07", "--hours", "4.5")
        self.compute()
        self.assertEqual(self.metadata()["capacity_hours"], 67.5)

    def test_declare_replaces_a_same_date_declaration(self):
        self.init()
        self.declare("Sprint-12", DEVELOPER, "--date", "2026-12-06", "--hours", "4.5")
        self.declare("Sprint-12", DEVELOPER, "--date", "2026-12-06", "--hours", "9")
        declarations = self.metadata()["declared_days_off"]
        self.assertEqual(len(declarations), 1)
        self.assertEqual(declarations[0]["hours"], 9)

    def test_a_half_day_number_also_explains_the_capacity_day(self):
        self.init()
        payload = self.declare("Sprint-12", DEVELOPER, "--date", "2026-12-06", "--hours", "4.5")
        self.assertTrue(
            any("۴.۵ ساعت" in warning and "۴ ساعت" in warning for warning in payload["warnings"]),
            payload["warnings"],
        )

    def test_remove_deletes_the_declaration_and_marks_stale(self):
        self.init()
        self.compute()
        self.declare("Sprint-12", DEVELOPER, "--date", "2026-12-06", "--hours", "9")
        payload = self.remove("Sprint-12", DEVELOPER, "--date", "2026-12-06")
        self.assertEqual(payload["data"]["capacity_status"], "stale")
        self.assertEqual(self.metadata()["declared_days_off"], [])
        self.assertEqual(self.metadata()["audit"][-1]["action"], "capacity.undeclared")

    def test_remove_of_a_missing_declaration_writes_nothing(self):
        self.init()
        before = self.metadata()["revision"]
        payload = self.remove("Sprint-12", DEVELOPER, "--date", "2026-12-06")
        self.assertEqual(payload["data"]["revision"], before)
        self.assertTrue(any("تغییر نکرد" in warning for warning in payload["warnings"]))

    def test_a_declaration_outside_the_window_is_ignored_with_a_warning(self):
        self.init()
        self.compute()
        payload = self.declare("Sprint-12", DEVELOPER, "--date", "2026-12-20", "--hours", "9")
        self.assertTrue(any("بیرون از بازه" in warning for warning in payload["warnings"]))
        self.compute()
        self.assertEqual(self.metadata()["capacity_hours"], 81)

    def test_a_declaration_on_a_non_working_day_is_ignored_with_a_warning(self):
        self.init()
        self.compute()
        payload = self.declare("Sprint-12", DEVELOPER, "--date", "2026-12-10", "--hours", "9")
        self.assertTrue(any("روز کاری نیست" in warning for warning in payload["warnings"]))
        self.compute()
        self.assertEqual(self.metadata()["capacity_hours"], 81)

    def test_declare_is_dry_runnable(self):
        self.init()
        before = self.metadata()["revision"]
        payload = self.payload(
            self.vault_cli(
                "capacity", "declare",
                "--sprint", "Sprint-12",
                "--developer", DEVELOPER,
                "--date", "2026-12-06",
                "--dry-run",
            ),
            0,
        )
        self.assertEqual(payload["code"], "DRY_RUN")
        self.assertEqual(self.metadata()["revision"], before)
        self.assertEqual(self.metadata()["declared_days_off"], [])


class CalendarCliTest(CapacityTestCase):
    def write_calendar(self, sprint, data):
        return self.write_yaml(f"01_Sprints/{sprint}/planning/calendar.yaml", data)

    def test_a_team_holiday_moves_the_ceremony_and_blocks_a_second_day(self):
        self.init()
        self.write_calendar("Sprint-12", {"schema_version": 1, "team_holidays": [{"date": "2026-12-05", "hours": 9}]})
        payload = self.compute()
        snapshot = payload["data"]["snapshot"]
        self.assertEqual(snapshot["calendar"]["ceremony_dates"], ["2026-12-06"])
        self.assertEqual(snapshot["counts"]["capacity_hours"], 72)
        self.assertEqual(snapshot["calendar"]["source"], "planning/calendar.yaml")

    def test_a_team_holiday_and_a_personal_partial_cap_at_nine(self):
        self.init()
        self.write_calendar("Sprint-12", {"schema_version": 1, "team_holidays": [{"date": "2026-12-07", "hours": 9}]})
        self.declare("Sprint-12", DEVELOPER, "--date", "2026-12-07", "--hours", "4.5")
        self.compute()
        self.assertEqual(self.metadata()["capacity_hours"], 72)

    def test_a_per_sprint_workweek_override_changes_the_count(self):
        self.init()
        self.write_calendar("Sprint-12", {"schema_version": 1, "workdays": ["sun", "mon", "tue", "wed", "thu"]})
        payload = self.compute()
        snapshot = payload["data"]["snapshot"]
        self.assertEqual(snapshot["counts"]["workdays"], 10)
        self.assertEqual(snapshot["calendar"]["workdays"], ["sun", "mon", "tue", "wed", "thu"])

    def test_a_malformed_calendar_is_a_hard_error(self):
        self.init()
        self.write_calendar("Sprint-12", {"schema_version": 1, "team_holidays": [{"date": "not-a-date", "hours": 9}]})
        self.fail("INVALID_CALENDAR", "capacity", "compute", "--sprint", "Sprint-12", "--developer", DEVELOPER)


class ConfigCliTest(CapacityTestCase):
    def write_capacity_config(self, block):
        path = self.root / "config.yaml"
        path.write_text(
            yaml.safe_dump(
                {"config_version": 2, "nabat": {"capacity": block}}, sort_keys=False
            ),
            encoding="utf-8",
        )
        return path

    def test_an_invalid_workweek_is_rejected(self):
        self.init()
        self.write_capacity_config({"workdays": ["sat", "funday"]})
        self.fail("INVALID_WORKWEEK", "capacity", "compute", "--sprint", "Sprint-12", "--developer", DEVELOPER)

    def test_an_out_of_range_hours_per_day_is_rejected(self):
        self.init()
        self.write_capacity_config({"hours_per_day": 25})
        self.fail("INVALID_HOURS_PER_DAY", "capacity", "compute", "--sprint", "Sprint-12", "--developer", DEVELOPER)

    def test_a_short_capacity_day_is_accepted(self):
        self.init()
        self.write_capacity_config({"hours_per_day": 8})
        payload = self.compute()
        self.assertEqual(payload["data"]["snapshot"]["counts"]["capacity_hours"], 72)

    def test_an_absent_capacity_block_uses_the_defaults(self):
        self.init()
        (self.root / "config.yaml").write_text(
            yaml.safe_dump(
                {"config_version": 2, "nabat": {"sprint": {"timezone": "Asia/Tehran"}}},
                sort_keys=False,
            ),
            encoding="utf-8",
        )
        payload = self.compute()
        self.assertEqual(payload["data"]["snapshot"]["counts"]["capacity_hours"], 81)

    def test_an_unexpanded_timezone_placeholder_falls_back_to_the_environment(self):
        self.init()
        path = self.root / "config.yaml"
        path.write_text(
            yaml.safe_dump(
                {"config_version": 2,
                 "nabat": {"sprint": {"timezone": "${SPRINT_TIMEZONE}"}}},
                sort_keys=False,
            ),
            encoding="utf-8",
        )
        payload = self.ok(
            "capacity", "compute",
            "--sprint", "Sprint-12",
            "--developer", DEVELOPER,
            env={"SPRINT_TIMEZONE": "Asia/Tehran"},
        )
        self.assertEqual(payload["data"]["snapshot"]["sprint"]["timezone"], "Asia/Tehran")


class ZeroCapacityTest(CapacityTestCase):
    def test_zero_capacity_with_tasks_is_blocked_and_reported(self):
        self.init("Sprint-16")
        self.add_task("Sprint-16")
        payload = self.compute("Sprint-16")
        planned = payload["data"]["snapshot"]["planned"]
        self.assertEqual(payload["data"]["snapshot"]["counts"]["capacity_hours"], 0)
        self.assertIsNone(planned["utilization_pct"])
        self.assertIs(planned["overload"], True)
        self.assertEqual(planned["gap_hours"], 6)
        self.assertTrue(any("ظرفیت اسپرینت پس از تعطیلی‌ها" in warning for warning in payload["warnings"]), payload["warnings"])
        self.assertTrue(any("ظرفیت صفر است" in warning for warning in payload["warnings"]))
        view = self.ok("draft", "show", "--sprint", "Sprint-16", "--actor", DEVELOPER)["data"]["capacity"]
        self.assertEqual(view["capacity_hours"], 0)
        self.assertEqual(view["planned_hours"], 6)
        self.assertIs(view["overload"], True)
        self.assertIsNone(view["utilization_pct"])


class StatusTransitionTest(CapacityTestCase):
    def test_pending_computed_and_stale(self):
        self.init()
        self.assertEqual(self.metadata()["capacity_status"], "pending")
        self.compute()
        self.assertEqual(self.metadata()["capacity_status"], "computed")
        self.declare("Sprint-12", DEVELOPER, "--date", "2026-12-06", "--hours", "9")
        self.assertEqual(self.metadata()["capacity_status"], "stale")
        self.compute()
        self.assertEqual(self.metadata()["capacity_status"], "computed")
        self.remove("Sprint-12", DEVELOPER, "--date", "2026-12-06")
        self.assertEqual(self.metadata()["capacity_status"], "stale")


class SprintResolutionTest(CapacityTestCase):
    def test_an_unregistered_sprint_is_rejected(self):
        self.init("Sprint-12")
        self.fail("SPRINT_NOT_REGISTERED", "capacity", "compute", "--sprint", "Sprint-99", "--developer", DEVELOPER)

    def test_a_kanban_sprint_is_rejected(self):
        self.init("Sprint-18")
        self.fail("SPRINT_NOT_SCRUM", "capacity", "compute", "--sprint", "Sprint-18", "--developer", DEVELOPER)


class InvalidDeclarationTest(CapacityTestCase):
    def test_a_hand_edited_declaration_is_rejected(self):
        self.init()
        metadata = self.metadata()
        metadata["declared_days_off"] = [{"date": "2026-12-06", "hours": 12, "kind": "full"}]
        self.write_draft("Sprint-12", DEVELOPER, metadata)
        self.fail("INVALID_DECLARATION", "capacity", "compute", "--sprint", "Sprint-12", "--developer", DEVELOPER)

    def test_declare_rejects_out_of_range_hours(self):
        self.init()
        self.fail(
            "INVALID_DECLARATION",
            "capacity", "declare",
            "--sprint", "Sprint-12",
            "--developer", DEVELOPER,
            "--date", "2026-12-06",
            "--hours", "10",
        )


class PayloadCliTest(CapacityTestCase):
    def test_the_envelope_returns_the_snapshot_and_the_plan_payload(self):
        self.init()
        payload = self.compute()
        data = payload["data"]
        self.assertEqual(
            set(data["snapshot"]),
            {
                "schema_version",
                "sprint",
                "calendar",
                "personal_days_off",
                "counts",
                "planned",
                "overload_consent",
                "computed_at",
                "computed_by",
                "per_day",
            },
        )
        self.assertIn("plan_version_payload", data)
        self.assertEqual(data["plan_version_payload"]["capacity"]["capacity_hours"], 81)
        self.assertEqual(data["plan_version_payload"]["planned_hours"], 0)
        json.dumps(payload)


if __name__ == "__main__":
    import unittest

    unittest.main()


class HolidayCommandTest(CapacityTestCase):
    """`capacity holiday add`: guards, one write, no double-deduct, announcements."""

    ADMIN = "alice.admin"

    def setUp(self):
        super().setUp()
        self.fixture = self.root / "mattermost-fixture.json"
        self.fixture.write_text(
            json.dumps(
                {
                    "unavailable": False,
                    "channel_id": "channel-management",
                    "channel_name": "management",
                    "team_channel_id": "channel-team",
                    "post_id": "post-holiday",
                    "permalink": "https://mattermost.example/nabat/pl/post-holiday",
                }
            ),
            encoding="utf-8",
        )

    def env(self, **overrides):
        values = {
            "TASK_MATTERMOST_FIXTURE": str(self.fixture),
            "MM_ADMIN_USERS": self.ADMIN,
            "MM_TEAM_CHANNEL": "team",
            "MM_MANAGEMENT_CHANNEL": "management",
        }
        values.update(overrides)
        return values

    def holiday(
        self,
        *extra,
        date="2026-12-06",
        hours="4.5",
        reason="پروژه بسته است",
        today="2026-12-05",
        actor=None,
        env=None,
    ):
        return self.vault_cli(
            "capacity",
            "holiday",
            "add",
            "--sprint",
            "Sprint-12",
            "--actor",
            actor or self.ADMIN,
            "--date",
            date,
            "--hours",
            hours,
            "--reason",
            reason,
            "--today",
            today,
            *extra,
            env=env or self.env(),
        )

    def holiday_ok(self, *extra, **kwargs):
        payload = self.payload(self.holiday(*extra, **kwargs), 0)
        self.assertIs(payload["ok"], True, payload)
        return payload

    def calendar(self) -> dict:
        path = self.vault / "01_Sprints/Sprint-12/planning/calendar.yaml"
        return yaml.safe_load(path.read_text(encoding="utf-8"))

    def sent(self) -> list[dict]:
        path = self.fixture.with_suffix(".sent.json")
        if not path.is_file():
            return []
        return json.loads(path.read_text(encoding="utf-8"))

    def team_posts(self) -> list[dict]:
        return [post for post in self.sent() if post.get("channel_id") == "channel-team"]

    def management_posts(self) -> list[dict]:
        return [
            post
            for post in self.sent()
            if post.get("channel_id") == "channel-management"
        ]

    def test_a_valid_team_off_day_is_recorded_and_announced(self):
        payload = self.holiday_ok()

        entry = self.calendar()["team_holidays"][0]
        self.assertEqual(entry["date"], "2026-12-06")
        self.assertEqual(entry["hours"], 4.5)
        self.assertEqual(entry["reason"], "پروژه بسته است")
        self.assertEqual(entry["declared_by"], self.ADMIN)
        self.assertTrue(entry["declared_at"])
        self.assertEqual(payload["data"]["declared"]["date"], "2026-12-06")
        self.assertEqual(payload["data"]["team_off"]["hours"], 4.5)
        posts = self.team_posts()
        self.assertEqual(len(posts), 1, self.sent())
        self.assertIn("تعطیلی تیمی", posts[0]["message"])
        self.assertIn("2026-12-06", posts[0]["message"])
        self.assertNotIn(DEVELOPER, posts[0]["message"])
        self.assertEqual(self.management_posts(), [])

    def test_a_past_date_is_refused_before_anything_is_written(self):
        payload = self.payload(
            self.holiday(date="2026-12-05", today="2026-12-06"), 2
        )
        self.assertEqual(payload["code"], "INVALID_HOLIDAY")
        self.assertEqual(payload["reader"], "person")
        self.assertIn("گذشته", payload["message"])
        self.assertFalse(
            (self.vault / "01_Sprints/Sprint-12/planning/calendar.yaml").exists()
        )
        self.assertEqual(self.sent(), [])

    def test_a_date_outside_the_sprint_or_on_a_non_working_day_is_refused(self):
        for date_value in ("2026-12-19", "2026-12-11"):
            with self.subTest(date=date_value):
                payload = self.payload(self.holiday(date=date_value), 2)
                self.assertEqual(payload["code"], "INVALID_HOLIDAY")
                self.assertEqual(payload["reader"], "person")
                self.assertIn("؛", payload["message"])

    def test_bad_hours_are_refused(self):
        for hours in ("10", "0", "4.25"):
            with self.subTest(hours=hours):
                payload = self.payload(self.holiday(hours=hours), 2)
                self.assertEqual(payload["code"], "INVALID_HOLIDAY")
                self.assertEqual(payload["reader"], "person")

    def test_a_missing_reason_is_refused(self):
        payload = self.payload(self.holiday(reason="   "), 2)
        self.assertEqual(payload["code"], "INVALID_HOLIDAY")
        self.assertIn("دلیل", payload["message"])

    def test_a_duplicate_date_is_a_warning_and_never_double_deducts(self):
        first = self.holiday_ok()
        second = self.holiday_ok()
        self.assertEqual(len(self.calendar()["team_holidays"]), 1)
        self.assertEqual(first["data"]["team_off"], second["data"]["team_off"])
        self.assertTrue(
            any("از قبل" in warning for warning in second["warnings"]),
            second["warnings"],
        )
        self.assertEqual(len(self.team_posts()), 1)
        self.assertIsNone(second["data"]["declared"])

    def test_capacity_recomputes_and_the_task_estimate_is_untouched(self):
        self.init()
        self.add_task()
        self.assertEqual(self.compute()["data"]["snapshot"]["counts"]["capacity_hours"], 81)

        self.holiday_ok(date="2026-12-06", hours="9")

        payload = self.compute()
        self.assertEqual(payload["data"]["snapshot"]["counts"]["capacity_hours"], 72)
        task = self.metadata()["tasks"][0]
        self.assertEqual(task["hours_needed"], 6)
        self.assertEqual(payload["data"]["snapshot"]["planned"]["hours"], 6)

    def test_more_than_two_declared_days_call_out_management(self):
        for date_value in ("2026-12-05", "2026-12-06", "2026-12-07"):
            self.holiday_ok(date=date_value, hours="9")

        posts = self.management_posts()
        self.assertEqual(len(posts), 1, self.sent())
        message = posts[0]["message"]
        self.assertIn("دو روز", message)
        self.assertIn("27", message)
        for developer in (DEVELOPER, self.ADMIN):
            self.assertNotIn(developer, message)
        self.assertEqual(len(self.team_posts()), 3)

    def test_a_delivery_failure_is_a_warning_and_the_declaration_stands(self):
        self.fixture.write_text(
            json.dumps(
                {
                    "unavailable": True,
                    "team_channel_id": "channel-team",
                    "channel_id": "channel-management",
                }
            ),
            encoding="utf-8",
        )
        payload = self.holiday_ok()
        self.assertEqual(payload["data"]["announcement"]["team"], "failed")
        self.assertTrue(
            any("فرستاده نشد" in warning for warning in payload["warnings"]),
            payload["warnings"],
        )
        self.assertEqual(len(self.calendar()["team_holidays"]), 1)

    def test_only_an_admin_may_declare(self):
        payload = self.payload(
            self.holiday(actor=DEVELOPER, env=self.env(MM_ADMIN_USERS="admin")), 2
        )
        self.assertEqual(payload["code"], "UNAUTHORIZED")
        self.assertEqual(payload["reader"], "person")
        self.assertFalse(
            (self.vault / "01_Sprints/Sprint-12/planning/calendar.yaml").exists()
        )

    def test_a_dry_run_writes_and_sends_nothing(self):
        payload = self.payload(self.holiday("--dry-run"), 0)
        self.assertEqual(payload["code"], "DRY_RUN")
        self.assertFalse(
            (self.vault / "01_Sprints/Sprint-12/planning/calendar.yaml").exists()
        )
        self.assertEqual(self.sent(), [])
