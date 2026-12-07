"""Pure-model rules: ids, the derived-state table, transitions, freeze, validation.

These are unit tests at the model seam. The CLI suite covers the same rules
through the envelope; this file pins the table-driven pieces that no command
reaches yet (id allocation, transitions, and the freeze hook).
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

# ``discover -s tasklib`` puts the package directory itself on sys.path, so the
# package's parent (the skills directory) has to be added explicitly.
SKILLS_DIR = Path(__file__).resolve().parents[2]
if str(SKILLS_DIR) not in sys.path:
    sys.path.insert(0, str(SKILLS_DIR))

from tasklib import model  # noqa: E402


def task(state="drafting", **overrides):
    value = {"id": "jane.doe-T1", "assignee": "jane.doe", "state": state}
    value.update(overrides)
    return value


class IdAllocationTest(unittest.TestCase):
    def test_first_task_gets_one(self):
        self.assertEqual(model.next_task_id("jane.doe", []), "jane.doe-T1")

    def test_max_plus_one_skips_no_gaps_backwards(self):
        tasks = [task(id="jane.doe-T1"), task(id="jane.doe-T3")]
        self.assertEqual(model.next_task_id("jane.doe", tasks), "jane.doe-T4")

    def test_a_cancelled_id_is_never_reused(self):
        tasks = [task(id="jane.doe-T1", state="cancelled"), task(id="jane.doe-T2")]
        self.assertEqual(model.next_task_id("jane.doe", tasks), "jane.doe-T3")

    def test_another_developers_task_is_ignored(self):
        tasks = [task(id="john.smith-T9", assignee="john.smith")]
        self.assertEqual(model.next_task_id("jane.doe", tasks), "jane.doe-T1")

    def test_request_ids_are_independent_and_never_reused(self):
        requests = [{"id": "jane.doe-R1"}, {"id": "jane.doe-R4", "state": "cancelled"}]
        self.assertEqual(model.next_request_id("jane.doe", requests), "jane.doe-R5")
        self.assertEqual(model.next_request_id("john.smith", requests), "john.smith-R1")


class DerivedStateTableTest(unittest.TestCase):
    def assertState(self, tasks, expected):
        self.assertEqual(model.derive_state(tasks)[0], expected, tasks)

    def test_row_one_no_tasks(self):
        self.assertState([], "drafting")

    def test_row_two_all_cancelled(self):
        self.assertState([task(state="cancelled"), task(state="cancelled")], "cancelled")

    def test_row_three_needs_refinement(self):
        self.assertState([task(state="needs_refinement"), task(state="approved")], "needs_refinement")

    def test_row_four_manager_review(self):
        self.assertState([task(state="manager_review"), task(state="ready")], "manager_review")

    def test_row_five_writing(self):
        self.assertState([task(state="writing"), task(state="drafting")], "writing")

    def test_row_six_drafting(self):
        self.assertState([task(state="drafting"), task(state="written")], "drafting")

    def test_row_seven_ready(self):
        self.assertState([task(state="ready"), task(state="written")], "ready")

    def test_row_eight_approved(self):
        self.assertState([task(state="approved"), task(state="written")], "approved")

    def test_row_nine_all_non_cancelled_written(self):
        self.assertState([task(state="written"), task(state="cancelled")], "written")

    def test_first_match_wins(self):
        self.assertState(
            [task(state="needs_refinement"), task(state="manager_review"), task(state="drafting")],
            "needs_refinement",
        )


class TransitionTest(unittest.TestCase):
    def test_legal_transitions(self):
        for current, new, role in (
            ("drafting", "ready", "developer"),
            ("ready", "manager_review", "agent"),
            ("manager_review", "approved", "manager"),
            ("manager_review", "needs_refinement", "manager"),
            ("needs_refinement", "drafting", "developer"),
            ("approved", "writing", "scheduler"),
            ("writing", "written", "agent"),
            ("writing", "approved", "agent"),
            ("written", "approved", "manager"),
        ):
            self.assertTrue(
                model.transition_allowed(current, new, role)[0], (current, new, role)
            )

    def test_illegal_transitions(self):
        for current, new, role in (
            ("drafting", "approved", "developer"),
            ("ready", "approved", "manager"),
            ("manager_review", "approved", "developer"),
            ("writing", "cancelled", "manager"),
            ("written", "drafting", "developer"),
            ("cancelled", "drafting", "developer"),
        ):
            allowed, reason = model.transition_allowed(current, new, role)
            self.assertFalse(allowed, (current, new, role))
            self.assertTrue(reason)

    def test_cancelling_is_allowed_before_review_and_while_approved(self):
        for current in ("drafting", "ready", "manager_review", "needs_refinement", "approved"):
            self.assertTrue(model.transition_allowed(current, "cancelled", "developer")[0])

    def test_same_state_is_a_no_op(self):
        self.assertTrue(model.transition_allowed("drafting", "drafting", "developer")[0])

    def test_validate_transition_raises_a_manifest_code(self):
        with self.assertRaises(model.DraftModelError) as caught:
            model.validate_transition("drafting", "written", "developer")
        self.assertEqual(caught.exception.code, "DRAFT_INVALID")


class FreezeTest(unittest.TestCase):
    def setUp(self):
        self.draft = {
            "review": {"open_batch": ["jane.doe-T1"]},
        }

    def test_a_developer_edit_inside_the_open_batch_is_deferred(self):
        decision = model.check_task_editable(
            self.draft,
            "jane.doe-T1",
            role="developer",
            field_name="hours_needed",
            value=4,
            at="2026-12-07T10:00:00+00:00",
            by="jane.doe",
        )
        self.assertFalse(decision.allowed)
        self.assertTrue(decision.frozen)
        self.assertEqual(decision.code, "DRAFT_FROZEN")
        self.assertEqual(decision.deferred["task_id"], "jane.doe-T1")
        self.assertEqual(decision.deferred["field"], "hours_needed")
        self.assertEqual(decision.deferred["value"], 4)
        self.assertEqual(decision.deferred["reason"], "draft_frozen")

    def test_a_task_outside_the_batch_stays_editable(self):
        decision = model.check_task_editable(
            self.draft,
            "jane.doe-T2",
            role="developer",
            field_name="hours_needed",
            value=4,
            at="2026-12-07T10:00:00+00:00",
            by="jane.doe",
        )
        self.assertTrue(decision.allowed)

    def test_an_admin_edit_inside_the_batch_is_allowed(self):
        decision = model.check_task_editable(
            self.draft,
            "jane.doe-T1",
            role="manager",
            field_name="title",
            value="Admin edited",
            at="2026-12-07T10:00:00+00:00",
            by="alice.admin",
        )
        self.assertTrue(decision.allowed)

    def test_require_task_editable_raises(self):
        with self.assertRaises(model.DraftModelError) as caught:
            model.require_task_editable(
                self.draft,
                "jane.doe-T1",
                role="developer",
                field_name="title",
                value="Nope",
                at="2026-12-07T10:00:00+00:00",
                by="jane.doe",
            )
        self.assertEqual(caught.exception.code, "DRAFT_FROZEN")


class ValidationTest(unittest.TestCase):
    def test_a_minimal_fresh_draft_is_valid(self):
        from tasklib.commands.draft import Person, SprintRef, TemplateRef, build_draft, Identity

        identity = Identity(
            actor=Person("jane.doe", "Jane Doe", True, False),
            developer=Person("jane.doe", "Jane Doe", True, False),
        )
        draft = build_draft(
            identity,
            SprintRef("Sprint-12", 12, True),
            TemplateRef(None, 1, 1, False),
            at="2026-12-07T10:00:00+00:00",
        )
        report = model.validate_draft(draft)
        self.assertTrue(report.valid, [issue.to_dict() for issue in report.errors])

    def test_an_unknown_top_level_field_is_an_error(self):
        from tasklib.commands.draft import Person, SprintRef, TemplateRef, build_draft, Identity

        identity = Identity(
            actor=Person("jane.doe", "Jane Doe", True, False),
            developer=Person("jane.doe", "Jane Doe", True, False),
        )
        draft = build_draft(
            identity,
            SprintRef("Sprint-12", 12, True),
            TemplateRef(None, 1, 1, False),
            at="2026-12-07T10:00:00+00:00",
        )
        draft["hand_edit"] = True
        report = model.validate_draft(draft)
        self.assertIn("UNKNOWN_FIELD", [issue.code for issue in report.errors])

    def test_body_matches_ignores_the_trailing_newline(self):
        from tasklib.commands.draft import Person, SprintRef, TemplateRef, build_draft, Identity

        identity = Identity(
            actor=Person("jane.doe", "Jane Doe", True, False),
            developer=Person("jane.doe", "Jane Doe", True, False),
        )
        draft = build_draft(
            identity,
            SprintRef("Sprint-12", 12, True),
            TemplateRef(None, 1, 1, False),
            at="2026-12-07T10:00:00+00:00",
        )
        body = model.render_body(draft)
        self.assertTrue(model.body_matches(draft, body))
        self.assertTrue(model.body_matches(draft, body + "\n"))
        self.assertFalse(model.body_matches(draft, body + "\nhand edit\n"))
