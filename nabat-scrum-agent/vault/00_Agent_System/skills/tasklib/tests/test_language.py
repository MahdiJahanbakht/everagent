"""The Persian rendering and Jalali date rules (``docs/agents/language.md``).

These are pure unit tests: no vault, no CLI. They pin the two boundaries that
matter — the stored value is always Gregorian, and a person's Jalali phrase
never reaches a Jira field unconverted.
"""

from __future__ import annotations

import re
import sys
import unittest
from datetime import date, timedelta
from pathlib import Path

import jdatetime

from .support import TEMPLATES_DIR

SKILLS_DIR = Path(__file__).resolve().parents[2]
if str(SKILLS_DIR) not in sys.path:
    sys.path.insert(0, str(SKILLS_DIR))

from tasklib import language  # noqa: E402
from tasklib.errors import UsageError  # noqa: E402

TODAY = date(2026, 12, 8)  # 17 Azar 1405


class DigitTest(unittest.TestCase):
    def test_persian_and_arabic_indic_digits_become_ascii(self):
        self.assertEqual(language.en_digits("۱۲۳ ٤٥٦"), "123 456")

    def test_ascii_digits_become_persian(self):
        self.assertEqual(language.fa_digits("1405-09-17"), "۱۴۰۵-۰۹-۱۷")

    def test_text_without_digits_is_untouched(self):
        self.assertEqual(language.fa_digits("PROJ-ABC"), "PROJ-ABC")


class FormatTest(unittest.TestCase):
    def test_single_date_adds_the_jalali_label_without_a_year(self):
        self.assertEqual(
            language.format_date(date(2026, 12, 8), today=TODAY),
            "2026-12-08 (۱۷ آذر)",
        )

    def test_the_jalali_year_appears_only_when_it_differs(self):
        self.assertEqual(
            language.format_date(date(2027, 4, 5), today=TODAY),
            "2027-04-05 (۱۶ فروردین ۱۴۰۶)",
        )

    def test_a_range_gets_one_parenthetical(self):
        self.assertEqual(
            language.format_range(date(2026, 12, 8), date(2026, 12, 19), today=TODAY),
            "2026-12-08 → 2026-12-19 (۱۷ آذر → ۲۸ آذر)",
        )

    def test_a_single_day_range_is_one_date(self):
        self.assertEqual(
            language.format_range(date(2026, 12, 8), date(2026, 12, 8), today=TODAY),
            language.format_date(date(2026, 12, 8), today=TODAY),
        )

    def test_a_deadline_adds_jalali_and_keeps_the_clock_latin(self):
        self.assertEqual(
            language.format_moment("2026-12-10T23:59:00+03:30", today=TODAY),
            "2026-12-10 (۱۹ آذر) 23:59",
        )

    def test_a_date_only_deadline_has_no_clock(self):
        self.assertEqual(
            language.format_moment("2026-12-10", today=TODAY),
            "2026-12-10 (۱۹ آذر)",
        )

    def test_an_empty_moment_is_the_dash(self):
        self.assertEqual(language.format_moment(None), "—")

    def test_the_iso_half_stays_latin_and_machine_readable(self):
        formatted = language.format_date(date(2026, 12, 8), today=TODAY)
        iso, label = formatted.split(" (")
        self.assertTrue(iso.isascii())
        self.assertEqual(iso, "2026-12-08")
        self.assertNotIn("Azar", label)


class ParseTest(unittest.TestCase):
    def test_gregorian_iso(self):
        self.assertEqual(language.parse_date("2026-12-08"), date(2026, 12, 8))

    def test_gregorian_with_slashes(self):
        self.assertEqual(language.parse_date("2026/12/08"), date(2026, 12, 8))

    def test_jalali_numeric(self):
        self.assertEqual(language.parse_date("۱۴۰۵/۰۹/۱۷"), date(2026, 12, 8))

    def test_jalali_numeric_with_arabic_indic_digits(self):
        self.assertEqual(language.parse_date("١٤٠٥/٠٩/١٧"), date(2026, 12, 8))

    def test_month_name_inside_the_sprint_window(self):
        window = (date(2026, 12, 8), date(2026, 12, 19))
        self.assertEqual(language.parse_date("۱۹ آذر", window=window), date(2026, 12, 10))

    def test_month_name_survives_latin_digits_and_a_plain_alef(self):
        window = (date(2026, 12, 8), date(2026, 12, 19))
        self.assertEqual(language.parse_date("19 اذر", window=window), date(2026, 12, 10))

    def test_month_name_with_an_explicit_jalali_year(self):
        self.assertEqual(language.parse_date("۱۹ آذر ۱۴۰۵"), date(2026, 12, 10))

    def test_month_name_with_arabic_indic_year(self):
        self.assertEqual(language.parse_date("١٩ آذر ١٤٠٥"), date(2026, 12, 10))

    def test_yearless_without_a_window_takes_the_nearest_past_date(self):
        self.assertEqual(
            language.parse_date("۲۵ آبان", today=TODAY),
            date(2026, 11, 16),
        )

    def test_yearless_without_a_window_rolls_forward_when_far_past(self):
        self.assertEqual(
            language.parse_date("۱ فروردین", today=TODAY),
            date(2027, 3, 21),
        )

    def test_yearless_outside_the_window_is_refused(self):
        window = (date(2026, 12, 8), date(2026, 12, 19))
        with self.assertRaises(UsageError):
            language.parse_date("۱ فروردین", window=window)

    def test_yearless_in_a_wide_window_is_ambiguous(self):
        window = (date(2026, 3, 21), date(2028, 3, 19))
        with self.assertRaises(UsageError):
            language.parse_date("۱۹ آذر", window=window)

    def test_a_two_digit_year_is_refused(self):
        with self.assertRaises(UsageError):
            language.parse_date("۱۹ آذر ۰۵")

    def test_a_two_digit_numeric_year_is_refused(self):
        with self.assertRaises(UsageError):
            language.parse_date("05/09/17")

    def test_a_non_leap_esfand_30_is_refused(self):
        with self.assertRaises(UsageError):
            language.parse_date("1404/12/30")

    def test_the_leap_esfand_30_is_accepted(self):
        self.assertEqual(language.parse_date("1403/12/30"), date(2025, 3, 20))

    def test_relative_words_are_not_the_parser_s_job(self):
        with self.assertRaises(UsageError):
            language.parse_date("فردا")

    def test_empty_text_is_refused(self):
        with self.assertRaises(UsageError):
            language.parse_date("   ")


class RoundTripTest(unittest.TestCase):
    def test_every_day_of_a_jalali_year_round_trips(self):
        start = date(2026, 3, 21)  # 1405-01-01
        for offset in range(365):
            day = start + timedelta(days=offset)
            jalali = jdatetime.date.fromgregorian(date=day)
            phrase = f"{jalali.year}/{jalali.month}/{jalali.day}"
            self.assertEqual(language.parse_date(phrase), day, phrase)
            formatted = language.format_date(day, today=start)
            self.assertTrue(formatted.startswith(day.isoformat() + " ("), formatted)


class AgentInstructionFilesTest(unittest.TestCase):
    """Hermes blocks context/skill files that contain invisible Unicode."""

    INVISIBLE = "\u200b\u200c\u200d\u200e\u200f\ufeff"

    def test_instruction_files_have_no_invisible_unicode(self):
        agent_root = TEMPLATES_DIR.parent / "00_Agent_System"
        files = [
            agent_root / "SOUL.md",
            *sorted((agent_root / "skills").glob("*/SKILL.md")),
        ]
        for path in files:
            text = path.read_text(encoding="utf-8")
            for char in self.INVISIBLE:
                self.assertNotIn(char, text, f"{path} contains U+{ord(char):04X}")


class TemplateLanguageTest(unittest.TestCase):
    """The two templates a person fills in are Persian, not English."""

    PERSIAN = re.compile(r"[\u0600-\u06FF]")

    def test_human_templates_carry_persian(self):
        for name in (
            "sprint-input-template.md",
            "daily-management-report-template.md",
        ):
            text = (TEMPLATES_DIR / name).read_text(encoding="utf-8")
            self.assertTrue(self.PERSIAN.search(text), name)


if __name__ == "__main__":
    unittest.main()
