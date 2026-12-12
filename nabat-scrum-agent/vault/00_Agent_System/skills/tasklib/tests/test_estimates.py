"""Estimate units: one day/half-day converter and hours-only artifacts.

Day and half-day are input units only. These tests prove three things:

* one deterministic parser turns every accepted phrase into hours on the 0.5
  step and refuses an off-step day fraction while naming the accepted forms;
* every renderer and every stored artifact stays hours-only;
* the capacity day keeps its own half-day (4.5h) for leave and says why.
"""

from __future__ import annotations

import re
import sys
import unittest
from pathlib import Path
from typing import Any

import json
import yaml

from .support import CliTestCase

SKILLS_DIR = Path(__file__).resolve().parents[2]
if str(SKILLS_DIR) not in sys.path:
    sys.path.insert(0, str(SKILLS_DIR))

from tasklib import capacity, carry, intake, model, writer  # noqa: E402

DEVELOPER = "jane.doe"
SPRINT = "Sprint-12"

ACCEPTED_FORMS = (
    "8",
    "8h",
    "8 hours",
    "8 ساعت",
    "۸",
    "4.5",
    "روز",
    "1 روز",
    "۱ روز",
    "day",
    "1 day",
    "2d",
    "2 d",
    "نیم‌روز",
    "نیم روز",
    "نیمروز",
    "half day",
    "half a day",
    "quarter day",
    "ربع روز",
    "1.5 روز",
    "۱.۵ روز",
    "یک روز و نیم",
    "2 روز و نیم",
    "۴ ساعت",
)


class ParseEstimateTest(unittest.TestCase):
    """The accepted table, one row per phrase a developer may type."""

    def test_the_accepted_table(self):
        expected = {
            "8": 8,
            "8h": 8,
            "8 hours": 8,
            "8 ساعت": 8,
            "۸": 8,
            "4.5": 4.5,
            "روز": 8,
            "1 روز": 8,
            "۱ روز": 8,
            "day": 8,
            "1 day": 8,
            "2d": 16,
            "2 d": 16,
            "نیم‌روز": 4,
            "نیم روز": 4,
            "نیمروز": 4,
            "half day": 4,
            "half a day": 4,
            "quarter day": 2,
            "ربع روز": 2,
            "1.5 روز": 12,
            "۱.۵ روز": 12,
            "یک روز و نیم": 12,
            "2 روز و نیم": 20,
            "۴ ساعت": 4,
        }
        self.assertEqual(set(expected), set(ACCEPTED_FORMS))
        for phrase, hours in expected.items():
            with self.subTest(phrase=phrase):
                estimate = intake.parse_estimate(phrase)
                self.assertEqual(estimate.hours, hours)
                self.assertEqual(estimate.value, hours)

    def test_a_bare_number_is_hours_and_a_number_with_a_unit_is_a_day(self):
        self.assertEqual(intake.parse_estimate("4").hours, 4)
        self.assertEqual(intake.parse_estimate("4 روز").hours, 32)

    def test_persian_and_arabic_indic_digits_are_normalised_first(self):
        self.assertEqual(intake.parse_estimate("۲ روز").hours, 16)
        self.assertEqual(intake.parse_estimate("٢ روز").hours, 16)
        self.assertEqual(intake.parse_estimate("۱٫۵ روز").hours, 12)

    def test_the_estimate_day_is_configurable_within_the_step(self):
        self.assertEqual(intake.parse_estimate("1 روز", hours_per_day=10).hours, 10)
        self.assertEqual(intake.parse_estimate("نیم‌روز", hours_per_day=10).hours, 5)

    def test_a_day_fraction_off_the_half_hour_step_is_rejected_with_the_forms(self):
        with self.assertRaises(intake.FieldValueError) as caught:
            intake.parse_field("hours_needed", "0.1 روز")
        error = caught.exception
        self.assertEqual(error.code, "INVALID_HOURS")
        self.assertIn("۰.۸", error.what_failed)
        self.assertIn("0.5", error.what_failed)
        self.assertIn("نیم‌روز", error.accepted)
        self.assertIn("۱.۵ روز", error.accepted)
        self.assertIn("یک روز و نیم", error.accepted)

    def test_every_rejection_names_the_accepted_forms(self):
        for phrase in ("0.1 روز", "3.3", "abc", "0", "-2", "0.3 روز"):
            with self.subTest(phrase=phrase):
                with self.assertRaises(intake.FieldValueError) as caught:
                    intake.parse_field("hours_needed", phrase)
                self.assertEqual(caught.exception.code, "INVALID_HOURS")
                accepted = caught.exception.accepted
                self.assertIn("نیم‌روز", accepted)
                self.assertIn("۱.۵ روز", accepted)
                self.assertIn("عدد ساعت", accepted)

    def test_only_a_day_phrase_gets_an_echo(self):
        self.assertIsNone(intake.estimate_confirmation("4.5", 4.5))
        self.assertEqual(
            intake.estimate_confirmation("نیم‌روز", 4),
            "نیم‌روز ≈ ۴ ساعت ثبت شد",
        )
        self.assertEqual(
            intake.estimate_confirmation("۱.۵ روز", 12),
            "۱.۵ روز ≈ ۱۲ ساعت ثبت شد",
        )

    def test_the_echo_keeps_the_phrase_and_renders_hours_only(self):
        echo = intake.estimate_confirmation("1.5 روز", 12)
        self.assertTrue(echo.startswith("1.5 روز ≈ "))
        self.assertIn("۱۲ ساعت ثبت شد", echo)
        self.assertNotIn("روز ≈ ۱۲ روز", echo)


class EstimateDayConfigTest(CliTestCase):
    """``nabat.capacity.estimate_hours_per_day`` validation through the CLI."""

    def write_config(self, document) -> Path:
        path = self.root / "config.yaml"
        path.write_text(yaml.safe_dump(document, sort_keys=False), encoding="utf-8")
        return path

    def values(self, *extra) -> dict[str, dict[str, Any]]:
        payload = self.ok("config", "check", "--json", *extra)
        return {row["key"]: row for row in payload["data"]["values"]}

    def test_the_shipped_default_is_eight(self):
        self.write_config({"config_version": 2, "nabat": {}})
        values = self.values()
        self.assertEqual(values["capacity.estimate_hours_per_day"]["value"], 8)
        self.assertEqual(values["capacity.estimate_hours_per_day"]["default"], 8)
        self.assertEqual(values["capacity.estimate_hours_per_day"]["reload"], "next sprint")

    def test_eight_is_accepted_and_ten_is_refused_above_the_capacity_day(self):
        self.write_config({"config_version": 2,
                           "nabat": {"capacity": {"estimate_hours_per_day": 8}}})
        self.assertEqual(self.values()["capacity.estimate_hours_per_day"]["value"], 8)

        self.write_config({"config_version": 2,
                           "nabat": {"capacity": {"estimate_hours_per_day": 10}}})
        payload = self.fail("INVALID_ESTIMATE_HOURS_PER_DAY", "config", "check")
        self.assertEqual(payload["details"]["key"], "capacity.estimate_hours_per_day")
        self.assertIn("hours_per_day", payload["message"])

    def test_the_upper_bound_follows_a_short_capacity_day(self):
        self.write_config({"config_version": 2,
                           "nabat": {"capacity": {"hours_per_day": 8,
                                                  "estimate_hours_per_day": 8}}})
        self.assertEqual(self.values()["capacity.estimate_hours_per_day"]["value"], 8)

    def test_zero_negative_and_off_step_values_are_refused(self):
        for bad in (0, -1, -0.5, 1.3, 2.2):
            with self.subTest(value=bad):
                self.write_config({"config_version": 2,
                                   "nabat": {"capacity": {"estimate_hours_per_day": bad}}})
                payload = self.fail("INVALID_ESTIMATE_HOURS_PER_DAY", "config", "check")
                self.assertEqual(
                    payload["details"]["key"], "capacity.estimate_hours_per_day"
                )

    def test_a_non_number_is_refused(self):
        self.write_config({"config_version": 2,
                           "nabat": {"capacity": {"estimate_hours_per_day": "day"}}})
        payload = self.fail("INVALID_ESTIMATE_HOURS_PER_DAY", "config", "check")
        self.assertEqual(payload["details"]["key"], "capacity.estimate_hours_per_day")


class EstimateIntakeCase(CliTestCase):
    """A temp vault driven through the same CLI turns the skill uses."""

    def setUp(self):
        super().setUp()
        self.write_team_mapping()
        self.write_registry()
        self.make_live()

    def add(self, *extra):
        return self.vault_cli(
            "task", "add", "--sprint", SPRINT, "--developer", DEVELOPER,
            "--actor", DEVELOPER, *extra,
        )

    def answer(self, value=None, *, confirm=False):
        args = [
            "pending", "answer", "--sprint", SPRINT, "--developer", DEVELOPER,
            "--actor", DEVELOPER,
        ]
        if value is not None:
            args += ["--value", value]
        if confirm:
            args += ["--confirm"]
        return self.vault_cli(*args)

    def metadata(self) -> dict:
        return self.read_draft(SPRINT, DEVELOPER)[0]

    def test_a_day_phrase_is_stored_as_hours_and_echoed_once(self):
        payload = self.payload(
            self.add(
                "--title", "Ship the SSO callback",
                "--cause", "The callback is replayable.",
                "--proposed-solution", "Validate state and nonce.",
                "--criterion", "State is validated.",
                "--hours", "۱.۵ روز",
            ),
            0,
        )
        self.assertIs(payload["ok"], True, payload)
        self.assertEqual(payload["message"].count("≈"), 1, payload["message"])
        self.assertIn("۱.۵ روز ≈ ۱۲ ساعت ثبت شد", payload["message"])
        task = self.metadata()["tasks"][0]
        self.assertEqual(task["hours_needed"], 12)
        self.assertIsInstance(task["hours_needed"], int)
        body = self.read_draft(SPRINT, DEVELOPER)[1]
        self.assertIn("12h", body)
        for line in body.splitlines():
            if "ساعت" in line and "|" in line and "12" in line:
                self.assertNotIn("روز", line)

    def test_a_bare_number_still_means_hours(self):
        payload = self.payload(
            self.add("--title", "Bare hours", "--hours", "8"), 0
        )
        self.assertIs(payload["ok"], True, payload)
        self.assertEqual(self.metadata()["tasks"][0]["hours_needed"], 8)

    def complete_except_hours(self) -> None:
        self.payload(
            self.add(
                "--title", "Only hours missing",
                "--cause", "A cause.",
                "--proposed-solution", "A solution.",
                "--criterion", "A criterion.",
            ),
            0,
        )

    def test_a_pending_answer_echoes_the_phrase_once(self):
        self.complete_except_hours()
        payload = self.payload(self.answer("نیم‌روز", confirm=True), 0)
        self.assertIs(payload["ok"], True, payload)
        self.assertIn("نیم‌روز ≈ ۴ ساعت ثبت شد", payload["message"])
        self.assertEqual(payload["message"].count("≈"), 1)
        self.assertEqual(
            next(
                task for task in self.metadata()["tasks"] if task["id"] == "jane.doe-T1"
            )["hours_needed"],
            4,
        )

    def test_an_off_step_day_answer_names_the_forms_in_the_rejection(self):
        self.complete_except_hours()
        payload = self.payload(self.answer("0.1 روز", confirm=True), 2)
        self.assertIs(payload["ok"], False, payload)
        self.assertEqual(payload["code"], "INVALID_HOURS")
        self.assertIn("پذیرفته‌شده:", payload["message"])
        self.assertIn("نیم‌روز", payload["message"])

    def test_the_configured_estimate_day_is_used(self):
        (self.root / "config.yaml").write_text(
            yaml.safe_dump(
                {
                    "config_version": 2,
                    "nabat": {
                        "capacity": {
                            "hours_per_day": 10,
                            "estimate_hours_per_day": 10,
                        }
                    },
                },
                sort_keys=False,
            ),
            encoding="utf-8",
        )
        payload = self.payload(
            self.add("--title", "Ten hour day", "--hours", "1 روز"), 0
        )
        self.assertIs(payload["ok"], True, payload)
        self.assertEqual(self.metadata()["tasks"][0]["hours_needed"], 10)


class NoDayRendererTest(unittest.TestCase):
    """Artifacts and builders that never invent a day unit for an estimate."""

    DAY_UNIT = re.compile(r"(نیم[\s\u200c]*روز|روز|\bday\b|\bd\b)", re.IGNORECASE)

    def test_the_jira_markers_hold_hours_and_never_a_day(self):
        task = {
            "id": "jane.doe-T1",
            "hours_needed": 12,
            "cause": "cause",
            "proposed_solution": "solution",
            "acceptance_criteria": ["criterion"],
        }
        block = writer.managed_block(task)
        self.assertIn("12h", block)
        self.assertIsNone(self.DAY_UNIT.search(block))

    def test_the_capacity_table_holds_hours_and_never_a_day(self):
        metadata = {
            "capacity_status": "computed",
            "capacity_hours": 36,
            "planned_hours": 12,
            "utilization_pct": 33.3,
        }
        view = capacity.draft_view(metadata)
        self.assertEqual(view["planned_hours"], 12)
        self.assertIsNone(self.DAY_UNIT.search(str(view)))

    def test_no_stored_estimate_field_is_a_day_string(self):
        # The Draft and the peer request store numeric hours; a string that
        # names a day unit in a stored estimate is the regression this guards.
        self.assertEqual(model.CAPACITY_BASIS_KEYS.count("estimate_hours_per_day"), 1)
        self.assertEqual(intake.parse_field("hours_needed", "1.5 روز"), 12)
        self.assertIsInstance(intake.parse_field("hours_needed", "1.5 روز"), int)


class HoursRenderSurfaceTest(CliTestCase):
    """Every surface that renders hours is driven through the CLI, never a helper."""

    DEVELOPER = DEVELOPER
    DAY_FIGURE = re.compile(r"\d+(?:\.\d+)?\s*(?:روز|day)\b", re.IGNORECASE)
    AT = "2026-12-06T10:00:00+03:30"
    SATURDAY = "2026-12-05T12:00:00+03:30"

    def setUp(self):
        super().setUp()
        self.write_team_mapping()
        self.write_registry()
        (self.root / "config.yaml").write_text(
            yaml.safe_dump(
                {
                    "config_version": 2,
                    "nabat": {
                        "sprint": {"timezone": "Asia/Tehran"},
                        "jira": {"project_keys": ["PROJ"]},
                    },
                },
                sort_keys=False,
            ),
            encoding="utf-8",
        )
        self.make_live()
        self.fixture = self.root / "mattermost-fixture.json"
        self.fixture.write_text(
            json.dumps(
                {
                    "unavailable": False,
                    "channel_id": "channel-management",
                    "team_channel_id": "channel-team",
                    "post_id": "post-hours",
                    "permalink": "https://mattermost.example/pl/post-hours",
                    "dm_channel_prefix": "dm-",
                }
            ),
            encoding="utf-8",
        )
        self.jira = self.root / "jira-fixture.json"
        self.jira.write_text(
            json.dumps(
                {
                    "issues": [],
                    "total": 0,
                    "unavailable": True,
                    "sprints": [{"id": "7", "name": SPRINT, "state": "active"}],
                }
            ),
            encoding="utf-8",
        )

    def env(self):
        return {
            "TASK_MATTERMOST_FIXTURE": str(self.fixture),
            "TASK_JIRA_FIXTURE": str(self.jira),
            "MM_ADMIN_USERS": "alice.admin",
            "MM_TEAM_CHANNEL": "team",
            "MM_MANAGEMENT_CHANNEL": "management",
        }

    def assert_no_day_figure(self, text):
        self.assertIsNone(self.DAY_FIGURE.search(text), text)

    def add_task(self, hours):
        return self.payload(
            self.vault_cli(
                "task",
                "add",
                "--sprint",
                SPRINT,
                "--developer",
                DEVELOPER,
                "--actor",
                DEVELOPER,
                "--title",
                "Ship the SSO callback",
                "--cause",
                "The callback is replayable.",
                "--proposed-solution",
                "Validate state and nonce.",
                "--criterion",
                "State is validated.",
                "--hours",
                hours,
                env=self.env(),
            ),
            0,
        )

    def test_intake_and_draft_show_render_hours_only(self):
        payload = self.add_task("1.5 روز")
        self.assertIn("≈ ۱۲ ساعت ثبت شد", payload["message"])
        body = self.read_draft(SPRINT, DEVELOPER)[1]
        self.assertIn("12h", body)
        self.assert_no_day_figure(body)

        shown = self.ok(
            "draft", "show", "--sprint", SPRINT, "--actor", DEVELOPER, env=self.env()
        )
        self.assertEqual(shown["data"]["tasks"][0]["hours_needed"], 12)
        self.assertNotIsInstance(shown["data"]["tasks"][0]["hours_needed"], str)

    def test_capacity_compute_renders_hours_only(self):
        self.add_task("4")
        payload = self.ok(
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
        self.assertIn("h", payload["message"])
        self.assert_no_day_figure(payload["message"])
        self.assertEqual(payload["data"]["snapshot"]["planned"]["hours"], 4)

    def seed_carry(self):
        record = {
            "schema_version": 1,
            "sprint": SPRINT,
            "sprint_number": 12,
            "timezone": "Asia/Tehran",
            "opened_at": self.AT,
            "closed_at": None,
            "close_tick": "2026-12-16T00:05:00+03:30",
            "report": {"message_id": None},
            "candidates": [
                {
                    "assignee": DEVELOPER,
                    "task_id": "jane.doe-T1",
                    "title": "Ship the SSO callback",
                    "jira_key": "PROJ-1",
                    "original_hours": 8,
                    "last_known_remaining": 8,
                    "jira_status_category": "indeterminate",
                }
            ],
            "proposals": [],
            "unmatched": [],
            "imports": [],
            "report_log": [],
            "audit": [],
            "created_at": self.AT,
            "updated_at": self.AT,
        }
        self.write_text(
            f"01_Sprints/{SPRINT}/planning/carry-over-review.md",
            "---\n"
            + yaml.safe_dump(record, sort_keys=False, allow_unicode=True)
            + "---\n",
        )

    def test_carry_review_renders_hours_only(self):
        self.seed_carry()
        payload = self.ok(
            "carry",
            "collect",
            "--sprint",
            SPRINT,
            "--developer",
            DEVELOPER,
            "--reply",
            "jane.doe-T1: remain 4 reduced",
            "--actor",
            DEVELOPER,
            "--now",
            self.AT,
            env=self.env(),
        )
        text = payload["data"]["confirmation_text"]
        self.assertIn("4h", text)
        self.assert_no_day_figure(text)

    def seed_review(self):
        self.add_task("8")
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
        self.ok(
            "review",
            "open",
            "--sprint",
            SPRINT,
            "--actor",
            "alice.admin",
            "--admin",
            "alice.admin",
            "--no-send",
            "--now",
            self.AT,
            env=self.env(),
        )

    def test_review_decision_dm_renders_hours_only(self):
        self.seed_review()
        self.ok(
            "review",
            "accept",
            "--sprint",
            SPRINT,
            "--admin",
            "alice.admin",
            "--developer",
            DEVELOPER,
            "--now",
            "2026-12-06T11:00:00+03:30",
            env=self.env(),
        )
        history = json.loads(self.fixture.with_suffix(".sent.json").read_text(encoding="utf-8"))
        dms = [post for post in history if post.get("recipient") == DEVELOPER]
        self.assertTrue(dms, history)
        message = dms[-1]["message"]
        self.assertIn("8 ساعت", message)
        self.assert_no_day_figure(message)

    def test_metrics_digest_renders_hours_only(self):
        for developer in ("jane.doe", "john.smith", "sam.lee"):
            self.write_yaml(
                f"02_Daily_Reports/team-metrics/{developer}.yaml",
                {
                    "schema_version": 1,
                    "template_version": 1,
                    "developer": developer,
                    "display_name": developer,
                    "aliases": [],
                    "created_at": self.SATURDAY,
                    "updated_at": self.SATURDAY,
                    "events": [
                        {
                            "schema_version": 1,
                            "event_id": f"{SPRINT}:{developer}:task.ready:seed",
                            "event": "task.ready",
                            "at": self.SATURDAY,
                            "sprint": SPRINT,
                            "sprint_number": 12,
                            "subject": developer,
                            "actor": developer,
                            "actor_role": "developer",
                            "task_id": None,
                            "pair_id": None,
                            "payload": {},
                        }
                    ],
                    "series": [],
                },
            )
        self.ok(
            "metrics",
            "digest",
            "--sprint",
            SPRINT,
            "--actor",
            "scheduler",
            "--now",
            self.SATURDAY,
            env=self.env(),
        )
        history = json.loads(self.fixture.with_suffix(".sent.json").read_text(encoding="utf-8"))
        posts = [post for post in history if post.get("channel_id") == "channel-team"]
        self.assertTrue(posts, history)
        hours_line = next(
            line for line in posts[0]["message"].splitlines() if line.startswith("ساعت تعهد:")
        )
        self.assertIn("0 ساعت", hours_line)
        self.assert_no_day_figure(hours_line)


class CarryBoundaryTest(unittest.TestCase):
    """A day phrase in a carry reply converts at the boundary, once."""

    def candidate(self) -> dict[str, Any]:
        return {
            "task_id": "jane.doe-T1",
            "jira_key": "PROJ-1",
            "last_known_remaining": 6,
        }

    def test_a_day_phrase_becomes_hours_without_touching_the_original(self):
        candidate = self.candidate()
        result = carry.parse_reply("remain نیم‌روز reduced", [candidate])
        self.assertEqual(result.errors, [])
        entry = result.entries[0]
        self.assertEqual(entry.proposed_remaining, 4)
        self.assertEqual(entry.last_known_remaining, 6)
        self.assertEqual(candidate["last_known_remaining"], 6)

    def test_the_second_clause_form_accepts_a_day_phrase(self):
        result = carry.parse_reply("extend to 1.5 روز", [self.candidate()])
        self.assertEqual(result.errors, [])
        self.assertEqual(result.entries[0].proposed_remaining, 12)

    def test_an_off_step_day_reply_names_the_accepted_forms(self):
        result = carry.parse_reply("remain 0.1 روز reduced", [self.candidate()])
        self.assertEqual(result.entries, [])
        self.assertTrue(result.errors)
        self.assertIn("نیم‌روز", result.errors[0])


class LeaveHalfDayTest(CliTestCase):
    """Leave stays hours off the capacity day; a half-day off is 4.5h."""

    def setUp(self):
        super().setUp()
        self.write_team_mapping()
        self.write_registry()
        self.make_live()
        self.ok("draft", "init", "--sprint", SPRINT, "--actor", DEVELOPER)

    def declare(self, *extra) -> dict:
        return self.ok(
            "capacity", "declare", "--sprint", SPRINT, "--developer", DEVELOPER, *extra
        )

    def test_a_half_day_of_leave_is_four_and_a_half_hours_with_a_hint(self):
        payload = self.declare("--date", "2026-12-06", "--hours", "نیم‌روز")
        entry = payload["data"]["declared_days_off"][0]
        self.assertEqual(entry["hours"], 4.5)
        hint = " ".join(payload["warnings"])
        self.assertIn("۴.۵", hint)
        self.assertIn("مرخصی", hint)
        self.assertIn("۴ ساعت", hint)

    def test_a_full_day_of_leave_is_the_capacity_day(self):
        payload = self.declare("--date", "2026-12-06", "--hours", "۱ روز")
        entry = payload["data"]["declared_days_off"][0]
        self.assertEqual(entry["hours"], 9)
        self.assertEqual(entry["kind"], "full")

    def test_a_numeric_leave_amount_that_is_not_a_half_gets_no_hint(self):
        payload = self.declare("--date", "2026-12-06", "--hours", "3")
        self.assertEqual(payload["data"]["declared_days_off"][0]["hours"], 3)
        self.assertFalse(any("مرخصی" in warning for warning in payload["warnings"]))

    def test_a_quarter_day_of_leave_is_refused_off_the_half_step(self):
        payload = self.payload(
            self.vault_cli(
                "capacity", "declare", "--sprint", SPRINT,
                "--developer", DEVELOPER, "--date", "2026-12-06",
                "--hours", "ربع روز",
            ),
            2,
        )
        self.assertEqual(payload["code"], "INVALID_DECLARATION")
        self.assertIn("0.5", payload["message"])


if __name__ == "__main__":
    unittest.main()
