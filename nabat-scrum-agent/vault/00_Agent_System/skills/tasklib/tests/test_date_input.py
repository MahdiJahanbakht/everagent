"""Every date-taking command accepts a Jalali date and stores Gregorian ISO.

S4 wires :func:`tasklib.language.parse_date` into the CLI. The date-taking
surface audited for this slice is:

* ``capacity declare --date`` and ``capacity remove --date`` (declared days off,
  resolved inside the sprint window);
* ``capacity compute --today`` (the fixed clock);
* ``tasks audit --since`` (a date or date-time filter);
* ``sprint_state.py create/update --start/--end`` and ``--today`` (sprint
  dates, resolved around today). Those live in the sprint-lifecycle suite.

Intake fields and carry replies carry no date today, so there was nothing to
wire there. The unit tests pin the parser; this module drives the public CLI as
a subprocess and proves the acceptance criteria from the outside: a Jalali
phrase is accepted, the stored value is ISO, and an ambiguous or two-digit year
asks one question instead of guessing.
"""

from __future__ import annotations

from .support import CliTestCase

DEVELOPER = "jane.doe"
ADMIN = "alice.admin"
SPRINT = "Sprint-12"

SPRINTS = [
    {
        "number": 12,
        "name": SPRINT,
        "goal": "Date input",
        "start_date": "2026-12-05",
        "end_date": "2026-12-19",
        "status": "planned",
        "method": "scrum",
    }
]

# Every shape maps to the same day: 2026-12-06 is 15 Azar 1405 and sits inside
# the Sprint-12 window, so a year-less month name resolves without ambiguity.
SAME_DAY = (
    "2026-12-06",
    "2026/12/06",
    "1405/09/15",
    "۱۴۰۵/۰۹/۱۵",
    "۱۵ آذر",
    "۱۵ آذر ۱۴۰۵",
)


class DateInputTestCase(CliTestCase):
    def setUp(self):
        super().setUp()
        self.write_team_mapping()
        self.write_registry(SPRINTS)
        self.make_live()
        self.ok("draft", "init", "--sprint", SPRINT, "--actor", DEVELOPER)

    def metadata(self) -> dict:
        metadata, _body = self.read_draft(SPRINT, DEVELOPER)
        return metadata

    def declare(self, phrase: str) -> dict:
        return self.ok(
            "capacity",
            "declare",
            "--sprint",
            SPRINT,
            "--developer",
            DEVELOPER,
            "--date",
            phrase,
            "--hours",
            "9",
        )

    def declared_dates(self) -> list[str]:
        return [entry["date"] for entry in self.metadata().get("declared_days_off") or []]


class CapacityDateInputTest(DateInputTestCase):
    def test_declare_accepts_every_shape_and_stores_iso(self):
        for phrase in SAME_DAY:
            with self.subTest(phrase=phrase):
                self.declare(phrase)
                self.assertEqual(self.declared_dates(), ["2026-12-06"])

    def test_a_declaration_shows_iso_with_the_jalali_parenthetical(self):
        payload = self.declare("۱۴۰۵/۰۹/۱۵")
        self.assertIn("2026-12-06 (", payload["message"])
        self.assertIn("آذر", payload["message"])

    def test_remove_accepts_a_jalali_date_for_the_same_day(self):
        self.declare("۱۴۰۵/۰۹/۱۵")
        self.ok(
            "capacity",
            "remove",
            "--sprint",
            SPRINT,
            "--developer",
            DEVELOPER,
            "--date",
            "۱۵ آذر",
        )
        self.assertEqual(self.declared_dates(), [])

    def test_compute_accepts_a_jalali_fixed_clock(self):
        iso = self.ok(
            "capacity",
            "compute",
            "--sprint",
            SPRINT,
            "--developer",
            DEVELOPER,
            "--today",
            "2026-12-06",
        )
        jalali = self.ok(
            "capacity",
            "compute",
            "--sprint",
            SPRINT,
            "--developer",
            DEVELOPER,
            "--today",
            "۱۴۰۵/۰۹/۱۵",
        )
        self.assertEqual(
            iso["data"]["snapshot"]["counts"], jalali["data"]["snapshot"]["counts"]
        )

    def test_a_yearless_date_outside_the_sprint_asks_one_person_question(self):
        payload = self.fail(
            "INVALID_DECLARATION",
            "capacity",
            "declare",
            "--sprint",
            SPRINT,
            "--developer",
            DEVELOPER,
            "--date",
            "۱ فروردین",
            "--hours",
            "9",
        )
        self.assertEqual(payload["reader"], "person")
        self.assertRegex(payload["message"], r"[\u0600-\u06FF]")
        self.assertIn("؛", payload["message"])
        self.assertIn("سال جلالی", payload["message"])
        self.assertEqual(self.declared_dates(), [])

    def test_a_two_digit_year_is_rejected(self):
        payload = self.fail(
            "INVALID_DECLARATION",
            "capacity",
            "declare",
            "--sprint",
            SPRINT,
            "--developer",
            DEVELOPER,
            "--date",
            "۱۵ آذر ۰۵",
            "--hours",
            "9",
        )
        self.assertIn("دو رقمی", payload["message"])
        self.assertEqual(self.declared_dates(), [])


class AuditSinceDateTest(DateInputTestCase):
    def test_tasks_audit_accepts_a_jalali_since_date(self):
        payload = self.ok(
            "tasks",
            "audit",
            "--sprint",
            SPRINT,
            "--actor",
            ADMIN,
            "--since",
            "۱۴۰۵/۰۹/۱۵",
            env=self.admin_env(ADMIN),
        )
        self.assertIs(payload["ok"], True, payload)
        # The filter is normalised before it reaches the audit: the Jalali
        # phrase became the ISO start of 2026-12-06 in the sprint timezone.
        self.assertTrue(payload["data"]["since"].startswith("2026-12-06"), payload["data"])
