"""Pure plan-version engine: canonical payload, hashes, bundle, and gate.

No vault and no subprocess: these tests pin the material payload and the
consent/gate rules. The CLI suite (``test_plan.py``) covers persistence, audit,
and the Draft view.
"""

from __future__ import annotations

import copy
import sys
import unittest
from datetime import date
from pathlib import Path

SKILLS_DIR = Path(__file__).resolve().parents[2]
if str(SKILLS_DIR) not in sys.path:
    sys.path.insert(0, str(SKILLS_DIR))

from tasklib import capacity, plan  # noqa: E402

DEVELOPER = "jane.doe"


def ready_task(number: int = 1, hours: float = 6, **overrides):
    """One non-cancelled task carrying every field the plan cares about."""
    value = {
        "id": f"{DEVELOPER}-T{number}",
        "title": f"Ship part {number}",
        "creator": DEVELOPER,
        "assignee": DEVELOPER,
        "cause": "A short sprint must not be planned like a long one.",
        "proposed_solution": "Derive capacity from the real window.",
        "acceptance_criteria": [f"Part {number} works."],
        "hours_needed": hours,
        "origin": "sprint-plan",
        "phase": "sprint-start",
        "state": "ready",
        "dedup_status": "clear",
        "dedup_reason": None,
        "dedup_candidates": [],
        "dedup_resolution": None,
        "manager_consent": "not_requested",
        "jira": {"key": None, "write_status": "pending"},
        "carry": {"status": None},
        "created_at": "2026-12-05T10:00:00+03:30",
        "updated_at": "2026-12-05T10:00:00+03:30",
        "updated_by": DEVELOPER,
    }
    value.update(overrides)
    return value


def draft(tasks=None, *, declarations=(), consent=None, **overrides):
    """Draft metadata plus a real capacity snapshot from the engine."""
    tasks = list(tasks if tasks is not None else [])
    declarations = list(declarations)
    result = capacity.compute_capacity(
        sprint=capacity.SprintWindow(
            name="Sprint-12",
            number=12,
            start_date=date(2026, 12, 5),
            end_date=date(2026, 12, 19),
            timezone="Asia/Tehran",
            method="scrum",
        ),
        declarations=declarations,
        tasks=tasks,
        computed_at="2026-12-07T10:00:00+03:30",
        computed_by=DEVELOPER,
    )
    metadata = {
        "schema_version": 1,
        "sprint": "Sprint-12",
        "sprint_number": 12,
        "developer": DEVELOPER,
        "display_name": "Jane Doe",
        "state": "ready",
        "state_reason": "tasks ready",
        "capacity_hours": result.snapshot["counts"]["capacity_hours"],
        "capacity_status": "computed",
        "capacity_basis": {"snapshot": result.snapshot},
        "planned_hours": result.snapshot["planned"]["hours"],
        "utilization_pct": result.snapshot["planned"]["utilization_pct"],
        "declared_days_off": [
            {"date": item["date"], "hours": item["hours"], "kind": "partial"}
            for item in result.snapshot["personal_days_off"]
        ],
        "overload_consent": consent
        or {
            "consented": False,
            "consented_by": None,
            "consented_at": None,
            "gap_hours": 0,
            "plan_version": None,
            "note": None,
        },
        "review": {"round": 1, "open_batch": [], "plan_version": None},
        "pending": {"action": None},
        "deferred": [],
        "requests": [],
        "tasks": tasks,
        "audit": [
            {
                "seq": 1,
                "at": "2026-12-05T10:00:00+03:30",
                "by": DEVELOPER,
                "role": "developer",
                "action": "intake.started",
                "task_id": None,
                "detail": "draft created",
            }
        ],
        "created_at": "2026-12-05T10:00:00+03:30",
        "updated_at": "2026-12-05T10:00:00+03:30",
        "updated_by": DEVELOPER,
        "revision": 3,
    }
    metadata.update(overrides)
    return metadata


class PlanVersionTest(unittest.TestCase):
    def test_the_version_is_stable_across_reads_and_readable(self):
        metadata = draft([ready_task(1)])
        first = plan.plan_version(metadata)
        second = plan.plan_version(copy.deepcopy(metadata))
        self.assertEqual(first, second)
        self.assertTrue(first.startswith("sha256:"), first)
        self.assertEqual(len(first), len("sha256:") + 64)

    def test_a_material_task_change_changes_the_version(self):
        metadata = draft([ready_task(1)])
        before = plan.plan_version(metadata)
        for field, value in (
            ("title", "A different title"),
            ("cause", "A different cause"),
            ("proposed_solution", "A different solution"),
            ("acceptance_criteria", ["Another criterion."]),
            ("hours_needed", 9),
            ("assignee", "john.smith"),
            ("origin", "ad-hoc"),
            ("phase", "mid-sprint"),
            ("dedup_status", "needs_clarification"),
            ("dedup_resolution", "new"),
        ):
            with self.subTest(field=field):
                changed = copy.deepcopy(metadata)
                changed["tasks"][0][field] = value
                if field == "hours_needed":
                    changed["planned_hours"] = value
                self.assertNotEqual(plan.plan_version(changed), before)

    def test_a_material_capacity_or_declaration_change_changes_the_version(self):
        metadata = draft([ready_task(1, hours=80)])
        before = plan.plan_version(metadata)

        changed_capacity = copy.deepcopy(metadata)
        changed_capacity["capacity_hours"] = 72
        self.assertNotEqual(plan.plan_version(changed_capacity), before)

        changed_hours = copy.deepcopy(metadata)
        changed_hours["tasks"][0]["hours_needed"] = 78
        self.assertNotEqual(plan.plan_version(changed_hours), before)

        declared = draft([ready_task(1, hours=6)], declarations=[{"date": "2026-12-06", "hours": 9}])
        self.assertNotEqual(plan.plan_version(declared), plan.plan_version(draft([ready_task(1, hours=6)])))

    def test_excluded_fields_do_not_change_the_version(self):
        metadata = draft([ready_task(1)])
        before = plan.plan_version(metadata)
        changed = copy.deepcopy(metadata)
        changed["state"] = "manager_review"
        changed["revision"] = 99
        changed["updated_at"] = "2026-12-06T10:00:00+03:30"
        changed["created_at"] = "2026-12-04T10:00:00+03:30"
        changed["updated_by"] = "someone.else"
        changed["display_name"] = "A different display name"
        changed["review"] = {"round": 4, "open_batch": ["jane.doe-T1"], "plan_version": "sha256:deadbeef"}
        changed["pending"] = {"action": "capacity_consent"}
        changed["deferred"] = [{"at": "later", "by": "x", "task_id": "jane.doe-T1"}]
        changed["audit"].append(
            {
                "seq": 2,
                "at": "2026-12-06T10:00:00+03:30",
                "by": "alice.admin",
                "role": "manager",
                "action": "review.accepted",
                "task_id": "jane.doe-T1",
                "detail": "accepted",
            }
        )
        task = changed["tasks"][0]
        task["state"] = "manager_review"
        task["manager_consent"] = "approved"
        task["manager_consent_by"] = "alice.admin"
        task["manager_consent_at"] = "2026-12-06T10:00:00+03:30"
        task["jira"] = {"key": "NAB-42", "write_status": "written"}
        task["carry"] = {"status": "approved", "last_known_remaining": 3}
        task["peer_request_id"] = "jane.doe-R1"
        task["peer_accepted_by"] = DEVELOPER
        task["dedup_reason"] = "looks similar"
        task["updated_at"] = "2026-12-06T10:00:00+03:30"
        task["updated_by"] = "alice.admin"
        self.assertEqual(plan.plan_version(changed), before)

    def test_number_representation_does_not_change_the_version(self):
        metadata = draft([ready_task(1, hours=6)])
        changed = copy.deepcopy(metadata)
        changed["tasks"][0]["hours_needed"] = 6.0
        self.assertEqual(plan.plan_version(changed), plan.plan_version(metadata))

    def test_a_task_outside_the_passed_batch_does_not_affect_the_version(self):
        first = ready_task(1)
        second = ready_task(2)
        metadata = draft([first, second])
        whole = plan.plan_version(metadata)
        batch = plan.plan_version(metadata, tasks=[first])

        added = copy.deepcopy(metadata)
        added["tasks"].append(ready_task(3))
        added["planned_hours"] = float(metadata["planned_hours"]) + 6
        self.assertEqual(plan.plan_version(added, tasks=[first]), batch)
        self.assertNotEqual(plan.plan_version(added), whole)

        edited_outside = copy.deepcopy(metadata)
        edited_outside["tasks"][1]["title"] = "Edited after consent"
        self.assertEqual(plan.plan_version(edited_outside, tasks=[first]), batch)

    def test_cancelled_tasks_are_not_material(self):
        task = ready_task(1)
        metadata = draft([task])
        before = plan.plan_version(metadata)
        changed = copy.deepcopy(metadata)
        changed["tasks"][0]["state"] = "cancelled"
        changed["planned_hours"] = 0
        self.assertNotEqual(plan.plan_version(changed), before)

    def test_tasks_are_sorted_by_numeric_suffix_not_string(self):
        tasks = [ready_task(2), ready_task(10), ready_task(1)]
        ordered = plan.material_payload(draft(tasks))["tasks"]
        self.assertEqual([task["id"] for task in ordered], [
            f"{DEVELOPER}-T1",
            f"{DEVELOPER}-T2",
            f"{DEVELOPER}-T10",
        ])


class TaskHashTest(unittest.TestCase):
    def test_the_task_hash_tracks_material_fields_only(self):
        task = ready_task(1)
        before = plan.task_hash(task)
        self.assertTrue(before.startswith("sha256:"))
        changed = copy.deepcopy(task)
        changed["jira"] = {"key": "NAB-1", "write_status": "written"}
        changed["state"] = "manager_review"
        changed["updated_at"] = "2026-12-06T10:00:00+03:30"
        self.assertEqual(plan.task_hash(changed), before)
        changed["hours_needed"] = 7.5
        self.assertNotEqual(plan.task_hash(changed), before)


class ConsentBundleTest(unittest.TestCase):
    def test_the_bundle_carries_the_plan_version_capacity_hash_and_task_hashes(self):
        metadata = draft([ready_task(1), ready_task(2)])
        bundle = plan.consent_bundle(metadata)
        self.assertEqual(bundle["plan_version"], plan.plan_version(metadata))
        self.assertTrue(bundle["capacity_hash"].startswith("sha256:"))
        self.assertEqual(
            [item["id"] for item in bundle["tasks"]],
            [f"{DEVELOPER}-T1", f"{DEVELOPER}-T2"],
        )
        self.assertEqual(bundle["tasks"][0]["hash"], plan.task_hash(ready_task(1)))

    def test_a_mismatched_bundle_raises_consent_stale(self):
        metadata = draft([ready_task(1)])
        bundle = plan.consent_bundle(metadata)

        changed = copy.deepcopy(metadata)
        changed["tasks"][0]["hours_needed"] = 8
        changed["planned_hours"] = 8
        with self.assertRaises(plan.PlanError) as raised:
            plan.verify_bundle(changed, bundle)
        self.assertEqual(raised.exception.code, "CONSENT_STALE")

        capacity_changed = copy.deepcopy(metadata)
        capacity_changed["capacity_hours"] = 72
        with self.assertRaises(plan.PlanError) as raised:
            plan.verify_bundle(capacity_changed, bundle)
        self.assertEqual(raised.exception.code, "CONSENT_STALE")

        malformed = dict(bundle)
        malformed.pop("tasks")
        with self.assertRaises(plan.PlanError):
            plan.verify_bundle(metadata, malformed)

    def test_the_matching_bundle_verifies(self):
        metadata = draft([ready_task(1)])
        bundle = plan.consent_bundle(metadata)
        self.assertEqual(plan.verify_bundle(metadata, bundle), bundle)


class ReviewGateTest(unittest.TestCase):
    def test_within_capacity_opens(self):
        gate = plan.review_gate(draft([ready_task(1, hours=45)]))
        self.assertIs(gate.open, True, gate.reasons)
        self.assertEqual(gate.reasons, [])

    def test_over_capacity_without_consent_is_blocked(self):
        gate = plan.review_gate(draft([ready_task(1, hours=90)]))
        self.assertIs(gate.open, False)
        self.assertIn("overload_unconsented", gate.reasons)

    def test_over_capacity_with_a_current_consent_opens(self):
        metadata = draft([ready_task(1, hours=90)])
        metadata["overload_consent"] = {
            "consented": True,
            "consented_by": DEVELOPER,
            "consented_at": "2026-12-07T10:00:00+03:30",
            "gap_hours": 9,
            "plan_version": plan.plan_version(metadata),
            "note": None,
        }
        gate = plan.review_gate(metadata)
        self.assertIs(gate.open, True, gate.reasons)

    def test_a_consent_for_another_version_is_blocked(self):
        metadata = draft([ready_task(1, hours=90)])
        metadata["overload_consent"] = {
            "consented": True,
            "consented_by": DEVELOPER,
            "consented_at": "2026-12-07T10:00:00+03:30",
            "gap_hours": 9,
            "plan_version": "sha256:deadbeef",
            "note": None,
        }
        gate = plan.review_gate(metadata)
        self.assertIs(gate.open, False)
        self.assertIn("consent_stale", gate.reasons)
        self.assertIn("overload_unconsented", gate.reasons)

    def test_zero_capacity_with_tasks_is_blocked_even_with_consent(self):
        metadata = draft([ready_task(1, hours=6)])
        metadata["capacity_hours"] = 0
        metadata["overload_consent"] = {
            "consented": True,
            "consented_by": DEVELOPER,
            "consented_at": "2026-12-07T10:00:00+03:30",
            "gap_hours": 6,
            "plan_version": plan.plan_version(metadata),
            "note": None,
        }
        gate = plan.review_gate(metadata)
        self.assertIs(gate.open, False)
        self.assertIn("zero_capacity_with_tasks", gate.reasons)

    def test_pending_or_stale_capacity_is_blocked(self):
        for status in ("pending", "stale"):
            with self.subTest(status=status):
                metadata = draft([ready_task(1, hours=6)])
                metadata["capacity_status"] = status
                gate = plan.review_gate(metadata)
                self.assertIs(gate.open, False)
                self.assertIn(f"capacity_{status}", gate.reasons)

    def test_a_draft_without_tasks_cannot_open_a_batch(self):
        gate = plan.review_gate(draft([]))
        self.assertIs(gate.open, False)
        self.assertIn("no_tasks", gate.reasons)


class ConsentStatusTest(unittest.TestCase):
    def test_consent_is_valid_only_for_the_current_version(self):
        metadata = draft([ready_task(1, hours=90)])
        status = plan.consent_status(metadata)
        self.assertIs(status["consented"], False)
        self.assertIs(status["valid"], False)

        metadata["overload_consent"] = {
            "consented": True,
            "consented_by": DEVELOPER,
            "consented_at": "2026-12-07T10:00:00+03:30",
            "gap_hours": 9,
            "plan_version": plan.plan_version(metadata),
            "note": "accepted the gap",
        }
        status = plan.consent_status(metadata)
        self.assertIs(status["valid"], True)
        self.assertEqual(status["gap_hours"], 9)

    def test_a_later_hours_change_invalidates_the_consent(self):
        metadata = draft([ready_task(1, hours=90)])
        metadata["overload_consent"] = {
            "consented": True,
            "consented_by": DEVELOPER,
            "consented_at": "2026-12-07T10:00:00+03:30",
            "gap_hours": 9,
            "plan_version": plan.plan_version(metadata),
            "note": None,
        }
        metadata["tasks"][0]["hours_needed"] = 96
        metadata["planned_hours"] = 96
        status = plan.consent_status(metadata)
        self.assertIs(status["valid"], False)
        self.assertEqual(status["reason"], "consent_stale")
        gate = plan.review_gate(metadata)
        self.assertIs(gate.open, False)


if __name__ == "__main__":
    unittest.main()
