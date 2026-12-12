"""Pure capacity engine: the shape table, the per-date rule, and the snapshot.

These tests pin the calculator itself, without a vault or a subprocess. The CLI
suite covers persistence, audit, and the Draft view.
"""

from __future__ import annotations

import sys
import unittest
from datetime import date
from pathlib import Path

SKILLS_DIR = Path(__file__).resolve().parents[2]
if str(SKILLS_DIR) not in sys.path:
    sys.path.insert(0, str(SKILLS_DIR))

from tasklib import capacity  # noqa: E402


def window(start: str, end: str, *, name: str = "Sprint-12", number=12, method="scrum"):
    return capacity.SprintWindow(
        name=name,
        number=number,
        start_date=date.fromisoformat(start),
        end_date=date.fromisoformat(end),
        timezone="Asia/Tehran",
        method=method,
    )


def compute(start, end, **overrides):
    options = {
        "sprint": window(start, end),
        "config": capacity.CapacityConfig(),
        "calendar": capacity.CalendarInput(),
        "declarations": [],
        "tasks": [],
        "computed_at": "2026-12-07T10:00:00+03:30",
        "computed_by": "jane.doe",
    }
    options.update(overrides)
    return capacity.compute_capacity(**options)


class ShapeTableTest(unittest.TestCase):
    """The worked examples from the capacity ticket, one test per row."""

    def assertCapacity(self, result, expected, workdays):
        counts = result.snapshot["counts"]
        self.assertEqual(counts["workdays"], workdays)
        self.assertEqual(counts["capacity_hours"], expected)
        self.assertEqual(counts["gross_hours"], workdays * 9)
        self.assertEqual(counts["blocked_hours"], workdays * 9 - expected)

    def test_standard_ten_working_days_yields_81(self):
        result = compute("2026-12-05", "2026-12-19")
        self.assertCapacity(result, 81, 10)
        self.assertEqual(result.snapshot["calendar"]["ceremony_dates"], ["2026-12-05"])
        self.assertEqual(result.status, "computed")
        self.assertEqual(result.errors, [])

    def test_live_seven_day_sprint_yields_27(self):
        result = compute("2026-12-01", "2026-12-07")
        self.assertCapacity(result, 27, 4)

    def test_seven_day_sat_to_fri_yields_36(self):
        result = compute("2026-12-05", "2026-12-11")
        self.assertCapacity(result, 36, 5)

    def test_ten_calendar_days_yields_63(self):
        result = compute("2026-12-05", "2026-12-15")
        self.assertCapacity(result, 63, 8)

    def test_twenty_one_calendar_days_yields_126(self):
        result = compute("2026-12-05", "2026-12-26")
        self.assertCapacity(result, 126, 15)

    def test_zero_workdays_yields_zero_with_a_warning(self):
        result = compute("2026-12-03", "2026-12-05")
        self.assertCapacity(result, 0, 0)
        self.assertIn("zero_capacity", result.warnings)

    def test_one_workday_is_consumed_by_the_ceremony(self):
        result = compute("2026-12-05", "2026-12-06")
        self.assertCapacity(result, 0, 1)
        self.assertIn("ceremony_exceeds_workdays", result.warnings)
        self.assertEqual(result.snapshot["counts"]["ceremony_days_used"], 1)


class RoundingTest(unittest.TestCase):
    def test_capacity_and_planned_are_rounded_to_half_hours(self):
        tasks = [{"state": "ready", "hours_needed": 4.5}]
        result = compute("2026-12-05", "2026-12-19", tasks=tasks)
        self.assertEqual(result.snapshot["planned"]["hours"], 4.5)
        self.assertEqual(result.snapshot["counts"]["capacity_hours"], 81)

    def test_utilization_is_one_decimal(self):
        tasks = [{"state": "ready", "hours_needed": 54}]
        calendar = capacity.CalendarInput(
            workdays=None,
            ceremony_days=None,
            team_holidays=[
                {"date": "2026-12-07", "hours": 9},
                {"date": "2026-12-08", "hours": 9},
                {"date": "2026-12-09", "hours": 9},
            ],
        )
        result = compute("2026-12-05", "2026-12-19", calendar=calendar, tasks=tasks)
        self.assertEqual(result.snapshot["counts"]["capacity_hours"], 54)
        self.assertEqual(result.snapshot["planned"]["utilization_pct"], 100.0)

    def test_utilization_is_null_when_capacity_is_zero(self):
        result = compute("2026-12-03", "2026-12-05")
        self.assertIsNone(result.snapshot["planned"]["utilization_pct"])


class PerDateRuleTest(unittest.TestCase):
    def test_full_and_partial_declarations(self):
        declarations = [
            {"date": "2026-12-06", "hours": 9, "kind": "full"},
            {"date": "2026-12-07", "hours": 4.5, "kind": "partial"},
        ]
        result = compute("2026-12-05", "2026-12-19", declarations=declarations)
        self.assertEqual(result.snapshot["counts"]["capacity_hours"], 67.5)
        self.assertEqual(result.snapshot["counts"]["full_off_days"], 1)
        self.assertEqual(result.snapshot["counts"]["partial_off_hours"], 4.5)

    def test_team_holiday_and_personal_off_cap_at_nine_hours(self):
        declarations = [{"date": "2026-12-06", "hours": 9, "kind": "full"}]
        calendar = capacity.CalendarInput(team_holidays=[{"date": "2026-12-06", "hours": 9}])
        result = compute("2026-12-05", "2026-12-19", calendar=calendar, declarations=declarations)
        self.assertEqual(result.snapshot["counts"]["capacity_hours"], 72)
        self.assertEqual(result.snapshot["counts"]["full_off_days"], 1)

    def test_a_partial_holiday_and_partial_declaration_sum(self):
        declarations = [{"date": "2026-12-06", "hours": 3}]
        calendar = capacity.CalendarInput(team_holidays=[{"date": "2026-12-06", "hours": 4.5}])
        result = compute("2026-12-05", "2026-12-19", calendar=calendar, declarations=declarations)
        self.assertEqual(result.snapshot["counts"]["capacity_hours"], 73.5)

    def test_a_ceremony_on_a_personal_off_day_is_subtracted_once(self):
        declarations = [{"date": "2026-12-05", "hours": 9, "kind": "full"}]
        result = compute("2026-12-05", "2026-12-19", declarations=declarations)
        self.assertEqual(result.snapshot["counts"]["capacity_hours"], 81)
        self.assertEqual(result.snapshot["counts"]["full_off_days"], 1)

    def test_ceremony_skips_a_team_holiday(self):
        calendar = capacity.CalendarInput(team_holidays=[{"date": "2026-12-05", "hours": 9}])
        result = compute("2026-12-05", "2026-12-19", calendar=calendar)
        self.assertEqual(result.snapshot["calendar"]["ceremony_dates"], ["2026-12-06"])
        self.assertEqual(result.snapshot["counts"]["capacity_hours"], 72)


class DeclarationValidationTest(unittest.TestCase):
    def test_a_declaration_outside_the_window_is_ignored_with_a_warning(self):
        result = compute(
            "2026-12-05",
            "2026-12-19",
            declarations=[{"date": "2026-12-20", "hours": 9}],
        )
        self.assertEqual(result.snapshot["counts"]["capacity_hours"], 81)
        self.assertIn("declared_day_outside_window", result.warnings)
        self.assertEqual(result.snapshot["personal_days_off"], [])

    def test_a_declaration_on_a_non_working_day_is_ignored_with_a_warning(self):
        result = compute(
            "2026-12-05",
            "2026-12-19",
            declarations=[{"date": "2026-12-10", "hours": 9}],
        )
        self.assertEqual(result.snapshot["counts"]["capacity_hours"], 81)
        self.assertIn("declared_day_on_non_working_day", result.warnings)

    def test_duplicate_declarations_on_one_date_are_merged_and_warned(self):
        declarations = [
            {"date": "2026-12-06", "hours": 4.5},
            {"date": "2026-12-06", "hours": 4.5},
        ]
        result = compute("2026-12-05", "2026-12-19", declarations=declarations)
        self.assertEqual(result.snapshot["counts"]["capacity_hours"], 72)
        self.assertIn("duplicate_declaration", result.warnings)

    def test_an_invalid_declaration_is_a_hard_error(self):
        for bad in (
            {"date": "not-a-date", "hours": 4.5},
            {"date": "2026-12-06", "hours": 0},
            {"date": "2026-12-06", "hours": 10},
            {"date": "2026-12-06", "hours": "four"},
        ):
            with self.assertRaises(capacity.CapacityError) as caught:
                compute("2026-12-05", "2026-12-19", declarations=[bad])
            self.assertEqual(caught.exception.code, "INVALID_DECLARATION", bad)
            # The developer typed it, so the refusal is Persian speech.
            self.assertIn("؛", str(caught.exception), bad)
            self.assertRegex(str(caught.exception), r"[\u0600-\u06FF]", bad)

    def test_an_invalid_workweek_is_a_hard_error(self):
        with self.assertRaises(capacity.CapacityError) as caught:
            capacity.parse_workdays(["sat", "funday"])
        self.assertEqual(caught.exception.code, "INVALID_WORKWEEK")
        # An admin repairs this, so the exact English diagnostic stays and a
        # Persian clause frames it.
        message = str(caught.exception)
        self.assertTrue(message.startswith("'funday' is not a weekday name"), message)
        self.assertRegex(message, r"[\u0600-\u06FF]")

    def test_hours_per_day_is_a_range_not_a_fixed_nine(self):
        result = capacity.compute_capacity(
            sprint=window("2026-12-05", "2026-12-19"),
            config=capacity.CapacityConfig(hours_per_day=8),
            calendar=capacity.CalendarInput(),
            declarations=[],
            tasks=[],
        )
        self.assertEqual(result.snapshot["counts"]["capacity_hours"], 72)
        with self.assertRaises(capacity.CapacityError) as caught:
            capacity.compute_capacity(
                sprint=window("2026-12-05", "2026-12-19"),
                config=capacity.CapacityConfig(hours_per_day=25),
                calendar=capacity.CalendarInput(),
                declarations=[],
                tasks=[],
            )
        self.assertEqual(caught.exception.code, "INVALID_HOURS_PER_DAY")

    def test_the_estimate_day_is_pinned_at_or_below_the_nine_hour_day(self):
        # The nine-hour capacity day stays the default; the eight-hour estimate
        # day may not exceed it, so a shipped config can never claim more
        # estimate hours than a capacity day offers.
        result = capacity.compute_capacity(
            sprint=window("2026-12-05", "2026-12-19"),
            config=capacity.CapacityConfig(),
            calendar=capacity.CalendarInput(),
            declarations=[],
            tasks=[],
        )
        self.assertEqual(
            result.snapshot["calendar"]["estimate_hours_per_day"], 8
        )
        with self.assertRaises(capacity.CapacityError) as caught:
            capacity.compute_capacity(
                sprint=window("2026-12-05", "2026-12-19"),
                config=capacity.CapacityConfig(estimate_hours_per_day=10),
                calendar=capacity.CalendarInput(),
                declarations=[],
                tasks=[],
            )
        self.assertEqual(caught.exception.code, "INVALID_ESTIMATE_HOURS_PER_DAY")


class PayloadTest(unittest.TestCase):
    def test_the_plan_version_payload_has_the_material_inputs_only(self):
        tasks = [{"state": "ready", "hours_needed": 6}]
        result = compute("2026-12-05", "2026-12-19", tasks=tasks)
        payload = result.plan_version_payload
        self.assertEqual(
            set(payload),
            {"sprint", "calendar", "personal_days_off", "capacity", "planned_hours", "overload"},
        )
        self.assertEqual(
            set(payload["capacity"]),
            {"workdays", "gross_hours", "blocked_hours", "capacity_hours"},
        )
        self.assertEqual(payload["planned_hours"], 6)
        self.assertEqual(payload["overload"], {"required": False, "gap_hours": 0})
        self.assertEqual(payload["capacity"]["capacity_hours"], 81)
        self.assertEqual(payload["calendar"]["ceremony_dates"], ["2026-12-05"])
        self.assertNotIn("computed_at", result.snapshot["calendar"])

    def test_overload_gap_and_zero_capacity_with_tasks(self):
        tasks = [{"state": "ready", "hours_needed": 6}]
        result = compute("2026-12-03", "2026-12-05", tasks=tasks)
        self.assertEqual(result.snapshot["planned"]["overload"], True)
        self.assertEqual(result.snapshot["planned"]["gap_hours"], 6)
        self.assertIn("zero_capacity", result.warnings)
        self.assertIn("capacity_zero_with_tasks", result.warnings)


if __name__ == "__main__":
    unittest.main()
