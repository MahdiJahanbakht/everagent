"""The Persian rendering and Jalali date rules (``docs/agents/language.md``).

These are pure unit tests: no vault, no CLI. They pin the two boundaries that
matter — the stored value is always Gregorian, and a person's Jalali phrase
never reaches a Jira field unconverted.
"""

from __future__ import annotations

import ast
import re
import sys
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path

import jdatetime

from .support import TEMPLATES_DIR, CliTestCase

SKILLS_DIR = Path(__file__).resolve().parents[2]
if str(SKILLS_DIR) not in sys.path:
    sys.path.insert(0, str(SKILLS_DIR))

from tasklib import carry, capacity, intake, language, model, notify, peer, tick  # noqa: E402
from tasklib import manifest as manifest_module  # noqa: E402
from tasklib import review as review_engine  # noqa: E402
from tasklib.errors import TaskError, UsageError  # noqa: E402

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


class VoiceTest(unittest.TestCase):
    """The settled person voice: «problem؛ action», Persian, action last."""

    PERSIAN = re.compile(r"[\u0600-\u06FF]")
    ENGLISH_SENTENCE = re.compile(
        r"[A-Za-z][A-Za-z'’_-]*(?:\s+[A-Za-z][A-Za-z'’_-]*){3,}"
    )

    def test_a_person_failure_is_problem_semicolon_action(self):
        problem = "این تسک در وضعیت بازبینی است"
        action = "پس از تأیید مدیر دوباره تلاش کنید"
        self.assertEqual(language.failure(problem, action), f"{problem}؛ {action}")

    def test_the_action_clause_is_last(self):
        action = "دوباره پاسخ را بفرستید"
        text = language.failure("پاسخ خالی است", action)
        self.assertTrue(text.endswith(action), text)

    def test_a_person_failure_has_persian_and_no_english_sentence(self):
        text = language.failure(
            "شناسه `PROJ-42` در Jira پیدا نشد",
            "کلید را بررسی کنید و `task add` را دوباره بزنید",
        )
        self.assertTrue(self.PERSIAN.search(text), text)
        self.assertIsNone(self.ENGLISH_SENTENCE.search(re.sub(r"`[^`]*`", " ", text)))
        self.assertNotIn("!", text)

    def test_english_copy_is_refused(self):
        with self.assertRaises(ValueError):
            language.failure("the value is empty", "send it again")

    def test_an_exclamation_mark_is_refused(self):
        with self.assertRaises(ValueError):
            language.failure("پاسخ خالی است!", "دوباره بفرستید")

    def test_a_greeting_is_refused(self):
        with self.assertRaises(ValueError):
            language.failure("سلام، پاسخ خالی است", "دوباره بفرستید")

    def test_an_empty_action_is_refused(self):
        with self.assertRaises(ValueError):
            language.failure("پاسخ خالی است", "   ")

    def test_an_unknown_reader_is_refused(self):
        with self.assertRaises(ValueError):
            language.failure("پاسخ خالی است", "دوباره بفرستید", reader="everyone")

    def test_operator_keeps_the_exact_english_and_frames_it_in_persian(self):
        diagnostic = "HTTP 500 from the provider"
        text = language.failure(
            diagnostic,
            "این خطا را به مدیر سیستم بگویید تا آن را برطرف کند",
            reader="operator",
        )
        self.assertTrue(text.startswith(diagnostic), text)
        self.assertIn("؛", text)
        self.assertTrue(self.PERSIAN.search(text), text)

    def test_agent_text_stays_english_and_is_never_relayed(self):
        diagnostic = "the command is missing --sprint"
        self.assertEqual(language.failure(diagnostic, reader="agent"), diagnostic)
        self.assertFalse(language.relayable("agent"))
        self.assertTrue(language.relayable("person"))
        self.assertTrue(language.relayable("operator"))

    def test_the_reader_vocabulary_is_the_three_readers(self):
        self.assertEqual(language.READERS, ("person", "operator", "agent"))


class ExemplarTest(unittest.TestCase):
    """S5–S13 copy these four messages instead of writing new English."""

    PERSIAN = re.compile(r"[\u0600-\u06FF]")

    def test_there_are_four_person_exemplars(self):
        self.assertEqual(len(language.EXEMPLARS), 4)

    def test_every_exemplar_composes_in_the_final_voice(self):
        for exemplar in language.EXEMPLARS:
            with self.subTest(problem=exemplar["problem"]):
                text = language.failure(
                    exemplar["problem"],
                    exemplar["action"],
                    reader=exemplar["reader"],
                )
                self.assertEqual(exemplar["reader"], "person")
                self.assertEqual(text, f"{exemplar['problem']}؛ {exemplar['action']}")
                self.assertTrue(text.endswith(exemplar["action"]))
                self.assertTrue(self.PERSIAN.search(text))
                self.assertNotIn("!", text)

    def test_the_exemplars_name_glossary_terms(self):
        text = " ".join(
            language.failure(item["problem"], item["action"]) for item in language.EXEMPLARS
        )
        # Draft/plan vocabulary from GLOSSARY.md, not a second invented word.
        for term in ("اسپرینت", "تسک", "درخواست همتا"):
            self.assertIn(term, text)

    def test_the_operator_exemplar_keeps_the_english_diagnostic(self):
        text = language.failure(
            language.OPERATOR_EXEMPLAR["problem"],
            language.OPERATOR_EXEMPLAR["action"],
            reader="operator",
        )
        self.assertTrue(text.startswith(language.OPERATOR_EXEMPLAR["problem"]))
        self.assertTrue(self.PERSIAN.search(text))

    def test_the_agent_exemplar_is_english_and_not_relayed(self):
        self.assertEqual(
            language.failure(language.AGENT_EXEMPLAR, reader="agent"),
            language.AGENT_EXEMPLAR,
        )
        self.assertFalse(language.relayable("agent"))


class ClarifyingQuestionTest(unittest.TestCase):
    """An ambiguous date asks one Persian question instead of guessing."""

    PERSIAN = re.compile(r"[\u0600-\u06FF]")

    def ask(self, phrase, **kwargs):
        with self.assertRaises(UsageError) as caught:
            language.parse_date(phrase, **kwargs)
        message = str(caught.exception)
        self.assertTrue(self.PERSIAN.search(message), message)
        self.assertIn("؛", message)
        self.assertNotIn("!", message)
        return message

    def test_an_ambiguous_yearless_date_asks_for_the_year(self):
        message = self.ask(
            "۱۹ آذر", window=(date(2026, 3, 21), date(2028, 3, 19))
        )
        self.assertIn("سال جلالی", message)

    def test_a_yearless_date_outside_the_window_asks_for_the_year(self):
        message = self.ask(
            "۱ فروردین", window=(date(2026, 12, 8), date(2026, 12, 19))
        )
        self.assertIn("سال جلالی", message)

    def test_a_two_digit_year_is_refused_with_one_question(self):
        message = self.ask("۱۹ آذر ۰۵")
        self.assertIn("دو رقمی", message)

    def test_an_unreadable_date_asks_for_an_accepted_shape(self):
        message = self.ask("فردا")
        self.assertIn("`2026-12-08`", message)


class ParseTest(unittest.TestCase):
    def test_gregorian_iso(self):
        self.assertEqual(language.parse_date("2026-12-08"), date(2026, 12, 8))

    def test_gregorian_with_slashes(self):
        self.assertEqual(language.parse_date("2026/12/08"), date(2026, 12, 8))

    def test_jalali_numeric(self):
        self.assertEqual(language.parse_date("۱۴۰۵/۰۹/۱۷"), date(2026, 12, 8))

    def test_jalali_numeric_with_ascii_digits(self):
        self.assertEqual(language.parse_date("1405/09/17"), date(2026, 12, 8))

    def test_jalali_numeric_with_arabic_indic_digits(self):
        self.assertEqual(language.parse_date("١٤٠٥/٠٩/١٧"), date(2026, 12, 8))

    def test_slashed_gregorian_with_persian_digits(self):
        self.assertEqual(language.parse_date("۲۰۲۶/۱۲/۰۸"), date(2026, 12, 8))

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
    """The templates a person reads are Persian, not English."""

    PERSIAN = re.compile(r"[\u0600-\u06FF]")

    def test_human_templates_carry_persian(self):
        for name in (
            "sprint-input-template.md",
            "daily-management-report-template.md",
            "team-metrics-template.md",
        ):
            text = (TEMPLATES_DIR / name).read_text(encoding="utf-8")
            self.assertTrue(self.PERSIAN.search(text), name)

    def test_the_team_metrics_contract_records_the_fixed_persian_renders(self):
        from tasklib import metrics

        text = (TEMPLATES_DIR / "team-metrics-template.md").read_text(encoding="utf-8")
        for constant in (
            metrics.TEAM_DIGEST_HEADER,
            metrics.TEAM_DIGEST_COMMITMENT,
            metrics.TEAM_DIGEST_HOURS,
            metrics.TEAM_DIGEST_MOVEMENT,
            metrics.TEAM_DIGEST_FLOOR_NOTE,
            metrics.LEAD_HEADING,
            metrics.LEAD_NOTE,
            metrics.LEAD_TABLE_HEADER,
            metrics.LEAD_TABLE_RULE,
            metrics.LEAD_TOTALS_NOTE,
            "## پیشنهادهای ایراد در انتظار",
            "_فقط ادمین._",
        ):
            self.assertIn(constant, text)


class ArtifactTemplateLanguageTest(unittest.TestCase):
    """A fenced block a skill writes into the vault is Persian (D9).

    Content beats path: the prose around a template names the sprint folder or
    the daily report, while the skill document itself stays English. Shell,
    YAML, JSON and Mermaid blocks are machine text, and a directory tree is
    structure rather than content, so both stay Latin.
    """

    PERSIAN = re.compile(r"[\u0600-\u06FF]")
    MACHINE_LANGS = {"bash", "sh", "console", "yaml", "json", "mermaid", "text"}
    TREE_MARKERS = ("├──", "└──")
    PATH_MARKERS = (
        "01_Sprints/",
        "02_Daily_Reports/",
        "00_Sprint_Overview.md",
        "01_Daily_Clarifications.md",
        "Daily_Report.md",
    )

    def sections(self, text: str) -> list[tuple[str, list[tuple[str, str]]]]:
        """Heading-delimited sections paired with the fences inside each."""
        sections: list[tuple[str, list[tuple[str, str]]]] = []
        prose: list[str] = []
        fences: list[tuple[str, str]] = []
        in_fence = False
        tag = ""
        body: list[str] = []
        for line in text.splitlines():
            opening = re.match(r"^```(\S*)\s*$", line)
            if opening and not in_fence:
                in_fence, tag, body = True, opening.group(1), []
                continue
            if in_fence:
                if line.strip() == "```":
                    fences.append((tag, "\n".join(body)))
                    in_fence = False
                else:
                    body.append(line)
                continue
            if re.match(r"^#{1,6}\s", line):
                if prose or fences:
                    sections.append(("\n".join(prose), fences))
                prose, fences = [line], []
                continue
            prose.append(line)
        if prose or fences:
            sections.append(("\n".join(prose), fences))
        return sections

    def test_every_fenced_artifact_template_is_persian(self):
        paths = sorted(SKILLS_DIR.glob("*/SKILL.md"))
        paths += sorted(SKILLS_DIR.glob("*/references/*.md"))
        offenders: list[tuple[str, str]] = []
        for path in paths:
            for section, fences in self.sections(path.read_text(encoding="utf-8")):
                if not any(marker in section for marker in self.PATH_MARKERS):
                    continue
                for tag, body in fences:
                    if tag in self.MACHINE_LANGS or not body.strip():
                        continue
                    if any(marker in body for marker in self.TREE_MARKERS):
                        continue
                    if not self.PERSIAN.search(body):
                        offenders.append((str(path), body.splitlines()[0][:60]))
        self.assertEqual(offenders, [])


class ReportEmptyStateTest(unittest.TestCase):
    """The report's empty state matches its template (D9).

    Human prose writes «هیچ»; the metrics section owns its own «—» because a
    renderer emits it. The skill must not promise a line the renderer removed.
    """

    def setUp(self):
        self.skill = (SKILLS_DIR / "daily-management-report" / "SKILL.md").read_text(
            encoding="utf-8"
        )
        self.template = (TEMPLATES_DIR / "daily-management-report-template.md").read_text(
            encoding="utf-8"
        )

    def test_the_template_and_the_skill_use_the_same_empty_word(self):
        self.assertIn("«هیچ»", self.template)
        self.assertIn("«هیچ»", self.skill)
        self.assertNotIn('Write "None"', self.skill)
        self.assertNotIn("«None»", self.skill)

    def test_the_skill_does_not_promise_the_removed_exceptions_line(self):
        self.assertNotIn("No crossed exceptions", self.skill)

    def test_the_metrics_section_owns_its_own_empty_dash(self):
        from tasklib import metrics

        section = "\n".join(metrics.pending_section_lines(None))
        self.assertIn("—", section)
        self.assertNotIn("هیچ", section)
        contract = (TEMPLATES_DIR / "team-metrics-template.md").read_text(encoding="utf-8")
        self.assertIn("## پیشنهادهای ایراد در انتظار", contract)


class VaultCommitTest(unittest.TestCase):
    """One helper, one fixed Persian subject vocabulary (D9)."""

    PERSIAN = re.compile(r"[\u0600-\u06FF]")

    def test_the_subject_vocabulary_is_the_five_fixed_subjects(self):
        self.assertEqual(
            tuple(language.COMMIT_SUBJECTS.values()),
            ("دریافت برنامه", "آغاز اسپرینت", "چرخه اسپرینت", "گزارش روزانه", "ممیزی شبانه"),
        )

    def test_an_intake_message_is_persian_with_latin_ids(self):
        message = language.vault_commit(
            "intake", developer="jane.doe", sprint="Sprint-12", phase="task ready"
        )
        self.assertEqual(
            message, "دریافت برنامه: jane.doe · Sprint-12 · تسک آماده"
        )
        self.assertTrue(self.PERSIAN.search(message))
        self.assertIn("jane.doe", message)
        self.assertIn("Sprint-12", message)

    def test_every_subject_composes_with_a_latin_date(self):
        for kind in language.COMMIT_SUBJECTS:
            with self.subTest(kind=kind):
                text = language.vault_commit(kind, day=date(2026, 12, 8))
                self.assertTrue(text.startswith(language.COMMIT_SUBJECTS[kind]), text)
                self.assertTrue(self.PERSIAN.search(text), text)
                self.assertIn("2026-12-08", text)

    def test_a_lifecycle_message_keeps_the_action_and_number_latin(self):
        text = language.vault_commit("lifecycle", action="start", number=4)
        self.assertEqual(text, "چرخه اسپرینت: start · #4")

    def test_an_unknown_kind_or_phase_is_refused(self):
        with self.assertRaises(ValueError):
            language.vault_commit("deploy")
        with self.assertRaises(ValueError):
            language.vault_commit("intake", developer="jane.doe", phase="rewritten")


def _git_commit_message_expressions(tree: ast.AST) -> list[ast.expr]:
    """Every expression passed as the ``-m`` value of a ``git commit`` call."""
    found: list[ast.expr] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        literals = [
            argument.value
            for argument in node.args
            if isinstance(argument, ast.Constant) and isinstance(argument.value, str)
        ]
        if "commit" not in literals:
            continue
        for index, argument in enumerate(node.args[:-1]):
            if isinstance(argument, ast.Constant) and argument.value == "-m":
                found.append(node.args[index + 1])
    return found


def _list_commit_message_expressions(tree: ast.AST) -> list[ast.expr]:
    """The same, for ``subprocess.run([..., "commit", "-m", <message>])``."""
    found: list[ast.expr] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        for argument in node.args:
            if not isinstance(argument, (ast.List, ast.Tuple)):
                continue
            items = argument.elts
            literals = [
                item.value
                for item in items
                if isinstance(item, ast.Constant) and isinstance(item.value, str)
            ]
            if "commit" not in literals:
                continue
            for index, item in enumerate(items[:-1]):
                if isinstance(item, ast.Constant) and item.value == "-m":
                    found.append(items[index + 1])
    return found


def _deployment_root(skills: Path) -> Path | None:
    """The tree that holds the entrypoint and sync helpers, if it is present.

    In a checkout the vault lives under ``nabat-scrum-agent/vault``; in the
    image the vault is a volume at ``/workspace/vault`` and the deployment is
    ``/app``. Search both shapes, and let a bare vault checkout skip.
    """
    for candidate in (skills, *skills.parents, Path("/app")):
        if (candidate / "entrypoint.sh").is_file() and (
            candidate / "sync_keycloak_team.py"
        ).is_file():
            return candidate
    return None


class VaultCommitProducerTest(unittest.TestCase):
    """Every commit path asks the helper; none composes a subject itself."""

    TASKLIB = Path(__file__).resolve().parents[1]
    SKILLS = TASKLIB.parent
    PERSIAN = re.compile(r"[\u0600-\u06FF]")
    ENGLISH_SUBJECTS = (
        "Intake:",
        "Sprint kickoff:",
        "Sprint lifecycle:",
        "Daily report:",
        "Nightly audit:",
    )

    def test_a_git_commit_message_comes_from_the_helper(self):
        producers: set[str] = set()
        for path in sorted(self.TASKLIB.rglob("*.py")):
            if "tests" in path.parts:
                continue
            source = path.read_text(encoding="utf-8")
            messages = _git_commit_message_expressions(ast.parse(source))
            if not messages:
                continue
            producers.add(path.name)
            self.assertIn("language.vault_commit(", source, path.name)
            for message in messages:
                if isinstance(message, ast.Name):
                    # A producer may assign the helper's output first.
                    continue
                if isinstance(message, ast.Call) and isinstance(message.func, ast.Attribute):
                    self.assertEqual(message.func.attr, "vault_commit", path.name)
                    continue
                # checkpoint.message() is the named producer; its own test pins it.
                self.assertIsInstance(message, ast.Call, path.name)
                self.assertEqual(getattr(message.func, "id", None), "message", path.name)
        self.assertEqual(producers, {"checkpoint.py", "tick.py"})

    def test_the_checkpoint_message_is_persian_helper_output(self):
        from tasklib import checkpoint

        message = checkpoint.message("jane.doe", "Sprint-12", "task cancelled")
        self.assertEqual(
            message,
            language.vault_commit(
                "intake", developer="jane.doe", sprint="Sprint-12", phase="task cancelled"
            ),
        )
        self.assertTrue(message.startswith(language.COMMIT_SUBJECTS["intake"]), message)
        self.assertTrue(self.PERSIAN.search(message), message)

    def test_no_python_module_composes_an_english_commit_subject(self):
        for path in sorted(self.TASKLIB.rglob("*.py")):
            if "tests" in path.parts:
                continue
            tree = ast.parse(path.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if not isinstance(node, ast.Constant) or not isinstance(node.value, str):
                    continue
                for english in self.ENGLISH_SUBJECTS:
                    self.assertNotIn(
                        english, node.value, f"{path.name} still composes {english!r}"
                    )

    # Deployment-level vault commits are outside D9 by decision (see
    # `.out-of-scope/deployment-vault-commits.md`). They are allowlisted by
    # name here, so a new producer fails the build instead of hiding outside
    # the tasklib scan above.
    DEPLOYMENT_SUBJECTS = {
        "entrypoint.sh": ["chore: auto-scaffold Nabat-Scrum-Agent vault structure"],
        "sync_keycloak_team.py": ["chore: sync team-mapping.yaml from Keycloak"],
        "sync_mattermost_team.py": [
            "chore: sync team-mapping.yaml from the Mattermost team directory"
        ],
    }
    SHELL_COMMIT = re.compile(r'\bcommit\s+-m\s+"([^"]+)"')

    def test_deployment_commit_producers_are_an_explicit_english_allowlist(self):
        deployment = _deployment_root(self.SKILLS)
        if deployment is None:
            self.skipTest("the deployment tree is not present beside this vault")
        found: dict[str, list[str]] = {}
        for path in sorted(deployment.rglob("*")):
            if path.suffix not in (".py", ".sh"):
                continue
            if any(part.startswith("vault") for part in path.parts):
                continue
            if ".git" in path.parts or "__pycache__" in path.parts:
                continue
            if path.name.startswith("test_"):
                continue
            source = path.read_text(encoding="utf-8")
            if path.suffix == ".sh":
                subjects = self.SHELL_COMMIT.findall(source)
            else:
                tree = ast.parse(source)
                nodes = _git_commit_message_expressions(tree) + _list_commit_message_expressions(tree)
                for node in nodes:
                    self.assertIsInstance(
                        node, ast.Constant, f"{path.name} composes a non-literal subject"
                    )
                subjects = [node.value for node in nodes]
            if subjects:
                found[path.name] = subjects
        self.assertEqual(
            set(found),
            set(self.DEPLOYMENT_SUBJECTS),
            "a deployment vault-commit producer is missing from the allowlist",
        )
        for name, subjects in found.items():
            self.assertEqual(subjects, self.DEPLOYMENT_SUBJECTS[name], name)
            for subject in subjects:
                self.assertTrue(subject.startswith("chore: "), subject)
                self.assertFalse(self.PERSIAN.search(subject), subject)

    def test_every_vault_commit_template_is_persian(self):
        sites = {
            "sprint-kickoff/SKILL.md": "آغاز اسپرینت",
            "sprint-lifecycle/SKILL.md": "چرخه اسپرینت",
            "daily-management-report/SKILL.md": "گزارش روزانه",
            "nightly-audit-and-ping/SKILL.md": "ممیزی شبانه",
        }
        for relative, subject in sites.items():
            text = (self.SKILLS / relative).read_text(encoding="utf-8")
            self.assertIn(subject, text, relative)
            for english in self.ENGLISH_SUBJECTS:
                self.assertNotIn(english, text, f"{relative} still says {english!r}")


class IntakeFlowLanguageTest(CliTestCase):
    """The intake, capacity and draft flow split speech from diagnostics (S14).

    Structure only: a person failure is Persian in «problem؛ action»; an
    operator diagnostic keeps its exact English and gains a Persian frame; an
    internal ``ValueError`` stays English.
    """

    PERSIAN = re.compile(r"[\u0600-\u06FF]")
    ENGLISH_SENTENCE = re.compile(
        r"[A-Za-z][A-Za-z'’_-]*(?:\s+[A-Za-z][A-Za-z'’_-]*){3,}"
    )

    def assert_person_voice(self, text):
        self.assertTrue(self.PERSIAN.search(text), text)
        self.assertIn("؛", text)
        self.assertNotIn("!", text)
        self.assertIsNone(
            self.ENGLISH_SENTENCE.search(re.sub(r"`[^`]*`", " ", text)), text
        )

    def test_every_intake_answer_rejection_is_persian(self):
        for field, value, code in (
            ("title", "   ", "INVALID_TITLE"),
            ("title", "x" * 256, "INVALID_TITLE"),
            ("cause", "  ", "INVALID_VALUE"),
            ("proposed_solution", "", "INVALID_VALUE"),
            ("acceptance_criteria", " ; ", "INVALID_CRITERIA"),
            ("hours_needed", "3.3", "INVALID_HOURS"),
        ):
            with self.subTest(field=field, value=value):
                with self.assertRaises(intake.FieldValueError) as caught:
                    intake.parse_field(field, value)
                error = caught.exception
                self.assertEqual(error.code, code)
                self.assertTrue(self.PERSIAN.search(error.what_failed), error.what_failed)
                message = intake.failure_message(error, task_id=None)
                self.assert_person_voice(message)
                self.assertIn("پذیرفته‌شده:", message)

    def test_the_intake_failure_action_is_last(self):
        error = intake.FieldValueError("INVALID_HOURS", "hours_needed", "ساعت نامعتبر است")
        text = intake.failure_message(error, task_id="jane.doe-T1")
        self.assertTrue(text.endswith("` را بزنید"), text)
        self.assertIn("task edit --task-id jane.doe-T1", text)

    def test_every_derived_state_reason_is_persian(self):
        cases = [
            [],
            [{"state": "cancelled"}],
            [{"state": "needs_refinement"}],
            [{"state": "manager_review"}],
            [{"state": "writing"}],
            [{"state": "drafting"}],
            [{"state": "ready"}],
            [{"state": "approved"}],
            [{"state": "written"}],
        ]
        for tasks in cases:
            with self.subTest(tasks=tasks):
                _state, reason = model.derive_state(tasks)
                self.assertTrue(self.PERSIAN.search(reason), reason)

    def test_draft_validation_issues_are_persian(self):
        report = model.validate_draft({})
        self.assertFalse(report.valid)
        for issue in report.errors:
            self.assertTrue(issue.code.isascii(), issue.code)
            self.assertTrue(self.PERSIAN.search(issue.message), issue.message)

    def test_a_transition_refusal_is_persian(self):
        allowed, reason = model.transition_allowed("drafting", "written", "developer")
        self.assertFalse(allowed)
        self.assertTrue(self.PERSIAN.search(reason), reason)

    def test_a_person_declaration_failure_is_persian(self):
        self.write_team_mapping()
        self.write_registry()
        self.make_live()
        self.ok("draft", "init", "--sprint", "Sprint-12", "--actor", "jane.doe")
        payload = self.fail(
            "INVALID_DECLARATION",
            "capacity", "declare",
            "--sprint", "Sprint-12",
            "--developer", "jane.doe",
            "--date", "2026-12-06",
            "--hours", "10",
        )
        self.assertEqual(payload["reader"], "person")
        self.assert_person_voice(payload["message"])

    def test_a_capacity_warning_is_persian_with_latin_codes(self):
        result = capacity.compute_capacity(
            sprint=capacity.SprintWindow(
                name="Sprint-12",
                number=12,
                start_date=date(2026, 12, 8),
                end_date=date(2026, 12, 19),
            ),
            declarations=[{"date": "2026-12-20", "hours": 9}],
        )
        self.assertIn("declared_day_outside_window", result.warnings)
        for detail in result.warning_details:
            self.assertTrue(detail["code"].isascii(), detail["code"])
            self.assertTrue(self.PERSIAN.search(detail["message"]), detail["message"])

    def test_an_operator_diagnostic_keeps_english_and_gains_a_persian_frame(self):
        with self.assertRaises(TaskError) as caught:
            capacity.config_from_mapping("not a mapping")
        message = str(caught.exception)
        self.assertTrue(message.startswith("capacity must be a mapping"), message)
        self.assertTrue(self.PERSIAN.search(message), message)

    def test_a_programming_error_stays_english(self):
        with self.assertRaises(ValueError) as caught:
            intake.parse_estimate("4", hours_per_day=0)
        self.assertTrue(str(caught.exception).isascii(), str(caught.exception))
        self.assertNotIn("؛", str(caught.exception))


class ReviewLanguageTest(unittest.TestCase):
    """The review surface speaks one language (S15).

    The manager report posted to the channel and the private decision DM are
    both Persian, both spell hours with Latin digits and the Persian word, and
    neither carries an English sentence. Structure only: the header contract,
    the admin attribution and the shared hour wording.
    """

    PERSIAN = re.compile(r"[\u0600-\u06FF]")
    ENGLISH_SENTENCE = re.compile(
        r"[A-Za-z][A-Za-z'’_-]*(?:\s+[A-Za-z][A-Za-z'’_-]*){3,}"
    )

    def report(self) -> str:
        task = {
            "id": "jane.doe-T1",
            "title": "Login flow",
            "hours_needed": 8,
            "state": "ready",
            "origin": "new",
            "dedup_status": "clear",
        }
        metadata = {
            "display_name": "Jane",
            "capacity_hours": 40,
            "planned_hours": 8,
            "utilization_pct": 20,
            "capacity_status": "computed",
            "tasks": [task],
        }
        readiness = review_engine.Readiness(
            developer="jane.doe",
            status="ready",
            detail="1 تسک آماده",
            tasks=[task],
            metadata=metadata,
        )
        batch = {
            "review_id": "Sprint-12:jane.doe:R1",
            "developer": "jane.doe",
            "round": 1,
            "kind": "supplemental",
            "plan_version": "sha256:abc",
            "tasks": [{"id": "jane.doe-T1", "hours": 8, "task_hash": "sha256:t"}],
        }
        return review_engine.render_report(
            sprint="Sprint-12",
            sprint_number=12,
            start_date=date(2026, 12, 5),
            end_date=date(2026, 12, 16),
            method="scrum",
            sent_at=datetime(2026, 12, 4, 12, 0),
            blocks=[(readiness, batch)],
            exceptions=[{"developer": "john.smith", "detail": "ظرفیت صفر است"}],
            kind="supplemental",
            developer="jane.doe",
        )

    def notice(self) -> str:
        return review_engine.render_decision_notice(
            {
                "action": "accept",
                "sprint": "Sprint-12",
                "admin": "alice.admin",
                "tasks": [
                    {"id": "jane.doe-T1", "hours": 8, "write": {"status": "written", "key": "PROJ-1"}}
                ],
            }
        )

    def assert_no_english_sentence(self, text: str) -> None:
        stripped = re.sub(r"`[^`]*`", " ", text)
        self.assertIsNone(self.ENGLISH_SENTENCE.search(stripped), text)

    def test_the_review_dm_and_the_report_agree_in_language(self):
        report = self.report()
        notice = self.notice()
        for text in (report, notice):
            self.assertTrue(self.PERSIAN.search(text), text)
            self.assert_no_english_sentence(text)
            self.assertNotIn("!", text)
            self.assertIn("ساعت", text)
        self.assertIn("8 ساعت", notice)
        self.assertNotIn("۸", report + notice)

    def test_the_decision_notice_keeps_the_header_and_names_the_admin(self):
        notice = self.notice()
        self.assertTrue(notice.startswith("Nabat · Sprint-12 · تأیید شد"), notice)
        self.assertIn("مدیر (alice.admin)", notice)

    def test_the_expiry_notice_speaks_as_the_sprint_end(self):
        notice = review_engine.render_decision_notice(
            {
                "action": "expired",
                "sprint": "Sprint-12",
                "developer": "jane.doe",
                "task_ids": ["jane.doe-T1"],
                "assignee_task_ids": [],
                "hours": 8,
            }
        )
        self.assertTrue(notice.startswith("Nabat · Sprint-12 · پایان اسپرینت"), notice)
        self.assertIn("8 ساعت", notice)
        self.assert_no_english_sentence(notice)


class PersonReaderLanguageTest(unittest.TestCase):
    """Every module speaks Persian to a person and English to the machine (D9).

    Structure only: a person-reader literal is Persian in ``problem؛ action``;
    an operator diagnostic keeps its exact English and gains a Persian frame;
    the machine values — codes, enums, ids, flows and audiences — stay Latin.
    The AST walk covers every runtime module, not an allowlist, so a new
    person-facing string cannot land untranslated.
    """

    PERSIAN = re.compile(r"[\u0600-\u06FF]")

    def modules(self) -> tuple[str, ...]:
        root = Path(language.__file__).parent
        return tuple(
            sorted(
                str(path.relative_to(root))
                for path in root.rglob("*.py")
                if "tests" not in path.parts
                and "__pycache__" not in path.parts
                and path.name != "__init__.py"
            )
        )

    def message_text(self, node: ast.AST) -> str | None:
        """The literal copy of a raise, or ``None`` when it is computed."""
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            return node.value
        if isinstance(node, ast.JoinedStr):
            return "".join(
                part.value for part in node.values if isinstance(part, ast.Constant)
            )
        return None

    def person_raise(self, relative: str, call: ast.Call, codes) -> ast.AST | None:
        """The message expression when this raise speaks to a ``person``."""
        name = getattr(call.func, "id", None)
        if name not in ("TaskError", "Unauthorized", "RequestError"):
            return None
        code = None
        for keyword in call.keywords:
            if keyword.arg == "code" and isinstance(keyword.value, ast.Constant):
                code = keyword.value.value
        if code is None and len(call.args) >= 2 and isinstance(call.args[0], ast.Constant):
            code = call.args[0].value
        if (codes.get(code) or {}).get("reader") != "person":
            return None
        if not call.args:
            return None
        first = call.args[0]
        if isinstance(first, ast.Constant) and first.value == code:
            return call.args[1] if len(call.args) > 1 else None
        return first

    def test_every_person_literal_in_every_module_is_persian(self):
        codes = manifest_module.api().codes
        offenders = []
        for relative in self.modules():
            path = Path(language.__file__).parent / relative
            tree = ast.parse(path.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if not isinstance(node, ast.Raise) or not isinstance(node.exc, ast.Call):
                    continue
                message = self.person_raise(relative, node.exc, codes)
                if message is None or isinstance(message, ast.Call):
                    continue
                text = self.message_text(message)
                if text is None:
                    continue
                if not self.PERSIAN.search(text):
                    offenders.append((relative, node.lineno, text[:70]))
        self.assertEqual(offenders, [])

    def test_every_person_failure_envelope_in_every_module_is_persian(self):
        codes = manifest_module.api().codes
        offenders = []
        for relative in self.modules():
            path = Path(language.__file__).parent / relative
            tree = ast.parse(path.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if not isinstance(node, ast.Call):
                    continue
                if getattr(node.func, "attr", None) != "failure":
                    continue
                if getattr(node.func.value, "id", None) != "envelope":
                    continue
                if len(node.args) < 2 or not isinstance(node.args[0], ast.Constant):
                    continue
                code = node.args[0].value
                if (codes.get(code) or {}).get("reader") != "person":
                    continue
                text = self.message_text(node.args[1])
                if text is not None and not self.PERSIAN.search(text):
                    offenders.append((relative, node.lineno, code))
        self.assertEqual(offenders, [])

    def test_every_reminder_kind_renders_persian_due_copy(self):
        self.assertEqual(len(notify.CATALOGUE), 18)
        for kind, entry in notify.CATALOGUE.items():
            with self.subTest(kind=kind):
                self.assertTrue(self.PERSIAN.search(entry["due"]), entry["due"])
                self.assertTrue(str(entry["flow"]).isascii(), kind)
                self.assertTrue(str(entry["audience"]).isascii(), kind)

    def test_a_carry_reply_error_is_persian_with_the_latin_form(self):
        parsed = carry.parse_reply(
            "jane.doe-T1: remain 9 reduced",
            [
                {
                    "task_id": "jane.doe-T1",
                    "last_known_remaining": 4,
                    "jira_key": "PROJ-1",
                }
            ],
        )
        self.assertFalse(parsed.ok)
        message = " ".join(parsed.errors)
        self.assertIn("؛", message)
        self.assertTrue(self.PERSIAN.search(message), message)
        self.assertIn("jane.doe-T1", message)
        empty = carry.parse_reply("   ", [])
        self.assertIn(carry.REPLY_FORM, " ".join(empty.errors))

    def test_a_peer_content_refusal_is_persian_and_keeps_the_code(self):
        with self.assertRaises(peer.RequestError) as caught:
            peer.validate_content({})
        self.assertEqual(caught.exception.code, "TASK_INCOMPLETE")
        message = str(caught.exception)
        self.assertIn("؛", message)
        self.assertTrue(self.PERSIAN.search(message), message)
        self.assertIn("درخواست همتا", message)

    def test_the_decline_record_stays_a_band_and_a_deadline(self):
        fields = peer.decline_fields(
            at="2026-12-08T09:00:00+03:30",
            reason_band="not_now",
            contest_deadline="2026-12-09T17:00:00+03:30",
            appealable=True,
        )
        self.assertEqual(fields["reason_band"], "not_now")
        self.assertIs(fields["appealable"], True)
        self.assertNotIn("reason_code", fields)

    def test_the_notice_bodies_carry_the_glossary_terms(self):
        notice = peer.render_decline_notice(
            {
                "id": "jane.doe-R1",
                "title": "validate the callback",
                "decline": {
                    "reason_band": "not_now",
                    "contest_deadline": "2026-12-09T17:00:00+03:30",
                },
            },
            creator_display="Jane",
            target="ali",
            contest_deadline_at="2026-12-09T17:00:00+03:30",
        )
        self.assertIn("درخواست همتا", notice)
        self.assertIn("باند دلیل", notice)
        self.assertIn("not_now", notice)

    def test_the_carry_dm_keeps_its_pinned_headings(self):
        text = carry.render_dm(
            "jane.doe",
            [
                {
                    "task_id": "jane.doe-T1",
                    "jira_key": "PROJ-1",
                    "title": "validate the callback",
                    "original_hours": 6,
                    "last_known_remaining": 4,
                    "jira_status_category": "In Progress",
                }
            ],
            sprint="Sprint-12",
            reply_deadline=None,
        )
        self.assertIn(language.HEADINGS["carry_review"], text)
        self.assertIn(carry.REPLY_FORM, text)

    def test_the_operator_ledger_diagnostic_is_framed(self):
        import tempfile

        with tempfile.TemporaryDirectory() as temp:
            vault = Path(temp)
            path = notify.ledger_path(vault, "Sprint-12")
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("entries: [\n", encoding="utf-8")
            with self.assertRaises(notify.NotificationError) as caught:
                notify.NotificationLedger(vault, "Sprint-12").load()
        message = str(caught.exception)
        self.assertTrue(message.startswith("the notification ledger"), message)
        self.assertIn("؛", message)
        self.assertTrue(self.PERSIAN.search(message), message)

    def test_the_carry_and_draft_contracts_keep_the_pinned_headings(self):
        carry_text = (TEMPLATES_DIR / "carry-over-review-template.md").read_text(
            encoding="utf-8"
        )
        for key in (
            "carry_review",
            "summary",
            "candidates",
            "proposals",
            "progress_notes",
            "unmatched",
            "imports",
            "report_log",
            "audit",
            "metrics_captured",
        ):
            self.assertIn(language.HEADINGS[key], carry_text, key)
        draft_text = (TEMPLATES_DIR / "task-draft-template.md").read_text(
            encoding="utf-8"
        )
        for key in (
            "draft",
            "summary",
            "capacity",
            "declared_days_off",
            "tasks",
            "peer_requests",
            "deferred_changes",
            "audit",
            "metrics_captured",
        ):
            self.assertIn(language.HEADINGS[key], draft_text, key)

    def test_the_tick_operator_diagnostics_stay_english_and_framed(self):
        message = tick._team_failure_text("start", "sprint-team", "timeout")
        self.assertTrue(message.startswith("the team post for"), message)
        self.assertIn("؛", message)
        self.assertTrue(self.PERSIAN.search(message), message)
        self.assertIn("MM_TEAM_CHANNEL", message)


class AdhocEnvelopeLanguageTest(CliTestCase):
    """`adhoc request` names its reader in the envelope, not in a private helper."""

    PERSIAN = re.compile(r"[\u0600-\u06FF]")
    DEVELOPER = "jane.doe"
    SPRINT = "Sprint-12"
    NOW = "2026-12-06T10:00:00+03:30"

    def setUp(self):
        super().setUp()
        self.write_team_mapping()
        self.write_registry()
        self.make_live()
        self.ok("draft", "init", "--sprint", self.SPRINT, "--actor", self.DEVELOPER)

    def adhoc(self, *extra, env=None):
        return self.vault_cli(
            "adhoc",
            "request",
            "--sprint",
            self.SPRINT,
            "--developer",
            self.DEVELOPER,
            "--actor",
            self.DEVELOPER,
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
            self.NOW,
            *extra,
            env=env,
        )

    def test_a_person_failure_is_persian_and_keeps_the_person_reader(self):
        payload = self.payload(self.adhoc("--hours", "0"), 2)
        self.assertEqual(payload["reader"], "person")
        self.assertIn("؛", payload["message"])
        self.assertTrue(self.PERSIAN.search(payload["message"]), payload["message"])
        self.assertNotIn("hours_needed", payload["message"])

    def test_an_operator_failure_keeps_the_english_diagnostic_and_a_persian_frame(self):
        self.write_text(
            f"01_Sprints/{self.SPRINT}/planning/calendar.yaml", "schema_version: [\n"
        )
        payload = self.payload(self.adhoc(), 2)
        self.assertEqual(payload["code"], "INVALID_CALENDAR")
        self.assertEqual(payload["reader"], "operator")
        self.assertIn("is not valid YAML", payload["message"])
        self.assertTrue(self.PERSIAN.search(payload["message"]), payload["message"])

    def test_an_agent_usage_error_stays_english_and_unframed(self):
        payload = self.payload(self.adhoc("--now", "not-a-time"), 4)
        self.assertEqual(payload["code"], "USAGE_ERROR")
        self.assertEqual(payload["reader"], "agent")
        self.assertEqual(
            payload["message"],
            "--now must be an ISO date-time, for example 2026-12-02T10:00:00+03:30",
        )
        self.assertIsNone(self.PERSIAN.search(payload["message"]))


if __name__ == "__main__":
    unittest.main()
