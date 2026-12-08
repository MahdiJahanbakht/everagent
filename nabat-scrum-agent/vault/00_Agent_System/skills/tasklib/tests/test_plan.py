"""Plan version, consent bundle, overload consent, and the review gate via the CLI.

Every assertion is about the JSON envelope, the exit code, or the files in the
temp vault. The pure rules live in ``test_plan_model.py``.
"""

from __future__ import annotations

from .support import CliTestCase, ready_task

DEVELOPER = "jane.doe"
SPRINTS = [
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
        "number": 16,
        "name": "Sprint-16",
        "goal": "Zero workdays",
        "start_date": "2026-12-03",
        "end_date": "2026-12-05",
        "status": "planned",
        "method": "scrum",
    },
]


class PlanTestCase(CliTestCase):
    def setUp(self):
        super().setUp()
        self.write_team_mapping()
        self.write_registry(SPRINTS)
        self.make_live()

    def init(self, sprint="Sprint-12", developer=DEVELOPER) -> dict:
        return self.ok("draft", "init", "--sprint", sprint, "--actor", developer)

    def compute(self, sprint="Sprint-12", developer=DEVELOPER, *extra):
        return self.ok(
            "capacity", "compute", "--sprint", sprint, "--developer", developer, *extra
        )

    def add_tasks(self, sprint="Sprint-12", developer=DEVELOPER, hours=(6,)):
        metadata, body = self.read_draft(sprint, developer)
        tasks = [ready_task(developer, hours=value, number=index + 1) for index, value in enumerate(hours)]
        metadata["tasks"] = tasks
        metadata["planned_hours"] = sum(hours)
        metadata["state"] = "ready"
        metadata["state_reason"] = f"{len(tasks)} task(s) ready for review"
        self.write_draft(sprint, developer, metadata, body)

    def metadata(self, sprint="Sprint-12", developer=DEVELOPER) -> dict:
        metadata, _body = self.read_draft(sprint, developer)
        return metadata

    def plan_show(self, sprint="Sprint-12", developer=DEVELOPER, *extra, actor=DEVELOPER):
        return self.ok(
            "plan", "show", "--sprint", sprint, "--developer", developer, "--actor", actor, *extra
        )

    def plan_check(self, sprint="Sprint-12", developer=DEVELOPER, *extra, actor=DEVELOPER):
        return self.ok(
            "plan", "check", "--sprint", sprint, "--developer", developer, "--actor", actor, *extra
        )

    def consent(self, sprint="Sprint-12", developer=DEVELOPER, *extra, actor=DEVELOPER):
        return self.ok(
            "consent",
            "overload",
            "--sprint",
            sprint,
            "--developer",
            developer,
            "--actor",
            actor,
            *extra,
        )


class PlanShowTest(PlanTestCase):
    def test_plan_show_reports_the_version_bundle_and_gate(self):
        self.init()
        self.add_tasks(hours=(45,))
        self.compute()

        payload = self.plan_show()
        data = payload["data"]
        self.assertTrue(data["plan_version"].startswith("sha256:"), data["plan_version"])
        self.assertEqual(data["sprint"], "Sprint-12")
        self.assertEqual(data["developer"], DEVELOPER)
        self.assertEqual(data["consent_bundle"]["plan_version"], data["plan_version"])
        self.assertTrue(data["consent_bundle"]["capacity_hash"].startswith("sha256:"))
        self.assertEqual(
            [item["id"] for item in data["consent_bundle"]["tasks"]], [f"{DEVELOPER}-T1"]
        )
        self.assertIs(data["gate"]["open"], True, data["gate"])
        self.assertEqual(data["gate"]["reasons"], [])
        self.assertIs(data["overload_consent"]["consented"], False)
        self.assertIs(data["overload_consent"]["valid"], False)

    def test_plan_show_is_read_only(self):
        self.init()
        self.add_tasks(hours=(45,))
        self.compute()
        before = self.metadata()["revision"]
        path = self.draft_path("Sprint-12", DEVELOPER)
        original = path.read_bytes()
        self.plan_show()
        self.plan_check()
        self.assertEqual(self.metadata()["revision"], before)
        self.assertEqual(path.read_bytes(), original)

    def test_plan_check_returns_only_the_gate_and_version(self):
        self.init()
        self.add_tasks(hours=(45,))
        self.compute()
        data = self.plan_check()["data"]
        self.assertIn("gate", data)
        self.assertIn("plan_version", data)
        self.assertNotIn("consent_bundle", data)
        self.assertIs(data["gate"]["open"], True)

    def test_the_version_is_stable_across_reads(self):
        self.init()
        self.add_tasks(hours=(45,))
        self.compute()
        self.assertEqual(self.plan_show()["data"]["plan_version"], self.plan_show()["data"]["plan_version"])

    def test_a_material_task_change_changes_the_version(self):
        self.init()
        self.add_tasks(hours=(45,))
        self.compute()
        before = self.plan_show()["data"]["plan_version"]
        metadata = self.metadata()
        metadata["tasks"][0]["title"] = "A materially different title"
        self.write_draft("Sprint-12", DEVELOPER, metadata)
        self.assertNotEqual(self.plan_show()["data"]["plan_version"], before)

    def test_a_missing_draft_is_reported(self):
        self.fail("DRAFT_NOT_FOUND", "plan", "show", "--sprint", "Sprint-12", "--developer", DEVELOPER, "--actor", DEVELOPER)

    def test_another_developer_cannot_read_the_plan(self):
        self.init()
        self.fail(
            "UNAUTHORIZED",
            "plan", "show",
            "--sprint", "Sprint-12",
            "--developer", DEVELOPER,
            "--actor", "john.smith",
        )


class ReviewGateCliTest(PlanTestCase):
    def test_within_capacity_passes(self):
        self.init()
        self.add_tasks(hours=(45,))
        self.compute()
        gate = self.plan_check()["data"]["gate"]
        self.assertIs(gate["open"], True)
        self.assertEqual(gate["planned_hours"], 45)
        self.assertEqual(gate["capacity_hours"], 81)
        self.assertEqual(gate["gap_hours"], 0)

    def test_over_capacity_without_consent_blocks(self):
        self.init()
        self.add_tasks(hours=(90,))
        self.compute()
        gate = self.plan_check()["data"]["gate"]
        self.assertIs(gate["open"], False)
        self.assertIn("overload_unconsented", gate["reasons"])
        self.assertEqual(gate["gap_hours"], 9)

    def test_zero_capacity_with_tasks_blocks_even_with_consent(self):
        self.init("Sprint-16")
        self.add_tasks("Sprint-16", hours=(6,))
        self.compute("Sprint-16")
        gate = self.plan_check("Sprint-16")["data"]["gate"]
        self.assertIs(gate["open"], False)
        self.assertIn("zero_capacity_with_tasks", gate["reasons"])

    def test_pending_capacity_blocks(self):
        self.init()
        self.add_tasks(hours=(45,))
        gate = self.plan_check()["data"]["gate"]
        self.assertIs(gate["open"], False)
        self.assertIn("capacity_pending", gate["reasons"])

    def test_a_declaration_makes_the_gate_stale_until_recomputed(self):
        self.init()
        self.add_tasks(hours=(45,))
        self.compute()
        self.ok("capacity", "declare", "--sprint", "Sprint-12", "--developer", DEVELOPER, "--date", "2026-12-06", "--hours", "9")
        gate = self.plan_check()["data"]["gate"]
        self.assertIs(gate["open"], False)
        self.assertIn("capacity_stale", gate["reasons"])


class OverloadConsentTest(PlanTestCase):
    def test_consent_is_recorded_revisioned_and_audited(self):
        self.init()
        self.add_tasks(hours=(90,))
        self.compute()
        before = self.metadata()["revision"]

        payload = self.consent("Sprint-12", DEVELOPER, "--note", "accepted the gap")
        data = payload["data"]
        self.assertIs(data["overload_consent"]["valid"], True)
        metadata = self.metadata()
        consent = metadata["overload_consent"]
        self.assertIs(consent["consented"], True)
        self.assertEqual(consent["consented_by"], DEVELOPER)
        self.assertEqual(consent["gap_hours"], 9)
        self.assertTrue(consent["plan_version"].startswith("sha256:"))
        self.assertEqual(consent["plan_version"], data["plan_version"])
        self.assertEqual(consent["note"], "accepted the gap")
        self.assertEqual(metadata["audit"][-1]["action"], "capacity.overload_consented")
        self.assertEqual(metadata["audit"][-1]["by"], DEVELOPER)
        self.assertEqual(metadata["audit"][-1]["role"], "developer")
        self.assertEqual(metadata["revision"], before + 1)

    def test_consent_opens_the_gate_for_the_current_version(self):
        self.init()
        self.add_tasks(hours=(90,))
        self.compute()
        self.assertIs(self.plan_check()["data"]["gate"]["open"], False)
        self.consent()
        gate = self.plan_check()["data"]["gate"]
        self.assertIs(gate["open"], True, gate)
        self.assertIs(gate["consent_valid"], True)

    def test_consent_requires_an_actual_gap(self):
        self.init()
        self.add_tasks(hours=(45,))
        self.compute()
        payload = self.fail(
            "NO_OVERLOAD_GAP",
            "consent", "overload",
            "--sprint", "Sprint-12",
            "--developer", DEVELOPER,
            "--actor", DEVELOPER,
        )
        self.assertEqual(payload["details"]["planned_hours"], 45)
        self.assertEqual(payload["details"]["capacity_hours"], 81)
        self.assertIs(self.metadata()["overload_consent"]["consented"], False)

    def test_consent_is_refused_for_zero_capacity_with_tasks(self):
        self.init("Sprint-16")
        self.add_tasks("Sprint-16", hours=(6,))
        self.compute("Sprint-16")
        payload = self.fail(
            "REVIEW_BLOCKED",
            "consent", "overload",
            "--sprint", "Sprint-16",
            "--developer", DEVELOPER,
            "--actor", DEVELOPER,
        )
        self.assertIn("zero_capacity_with_tasks", payload["details"]["reasons"])
        self.assertIs(self.metadata("Sprint-16")["overload_consent"]["consented"], False)

    def test_consent_refuses_a_stale_capacity_snapshot(self):
        self.init()
        self.add_tasks(hours=(90,))
        self.compute()
        self.ok("capacity", "declare", "--sprint", "Sprint-12", "--developer", DEVELOPER, "--date", "2026-12-06", "--hours", "9")
        self.fail(
            "STALE_CAPACITY",
            "consent", "overload",
            "--sprint", "Sprint-12",
            "--developer", DEVELOPER,
            "--actor", DEVELOPER,
        )

    def test_a_later_hours_change_invalidates_the_consent(self):
        self.init()
        self.add_tasks(hours=(90,))
        self.compute()
        self.consent()
        version = self.plan_show()["data"]["plan_version"]

        metadata = self.metadata()
        metadata["tasks"][0]["hours_needed"] = 96
        metadata["planned_hours"] = 96
        self.write_draft("Sprint-12", DEVELOPER, metadata)
        self.compute()

        shown = self.plan_show()["data"]
        self.assertNotEqual(shown["plan_version"], version)
        self.assertIs(shown["overload_consent"]["valid"], False)
        self.assertEqual(shown["overload_consent"]["reason"], "consent_stale")
        gate = self.plan_check()["data"]["gate"]
        self.assertIs(gate["open"], False)
        self.assertIn("consent_stale", gate["reasons"])
        self.assertIn("overload_unconsented", gate["reasons"])

    def test_recomputing_the_same_capacity_keeps_the_consent_valid(self):
        self.init()
        self.add_tasks(hours=(90,))
        self.compute()
        self.consent()
        version = self.plan_show()["data"]["plan_version"]

        self.compute()
        shown = self.plan_show()["data"]
        self.assertEqual(shown["plan_version"], version)
        self.assertIs(shown["overload_consent"]["valid"], True)
        self.assertIs(shown["gate"]["open"], True)

    def test_consent_is_dry_runnable_and_writes_nothing(self):
        self.init()
        self.add_tasks(hours=(90,))
        self.compute()
        path = self.draft_path("Sprint-12", DEVELOPER)
        before = path.read_bytes()
        payload = self.payload(
            self.vault_cli(
                "consent", "overload",
                "--sprint", "Sprint-12",
                "--developer", DEVELOPER,
                "--actor", DEVELOPER,
                "--dry-run",
            ),
            0,
        )
        self.assertEqual(payload["code"], "DRY_RUN")
        self.assertIs(payload["dry_run"], True)
        self.assertEqual(path.read_bytes(), before)
        self.assertIs(self.metadata()["overload_consent"]["consented"], False)

    def test_a_stale_base_revision_is_rejected(self):
        self.init()
        self.add_tasks(hours=(90,))
        self.compute()
        self.fail(
            "STALE_REVISION",
            "consent", "overload",
            "--sprint", "Sprint-12",
            "--developer", DEVELOPER,
            "--actor", DEVELOPER,
            "--base-revision", "99",
        )

    def test_an_admin_may_consent_for_a_developer(self):
        self.init()
        self.add_tasks(hours=(90,))
        self.compute()
        payload = self.ok(
            "consent", "overload",
            "--sprint", "Sprint-12",
            "--developer", DEVELOPER,
            "--actor", "alice.admin",
            env=self.admin_env("alice.admin"),
        )
        self.assertIs(payload["data"]["overload_consent"]["valid"], True)
        self.assertEqual(self.metadata()["audit"][-1]["role"], "manager")
        self.assertEqual(self.metadata()["overload_consent"]["consented_by"], "alice.admin")


class DraftShowPlanTest(PlanTestCase):
    def test_draft_show_includes_the_plan_version_and_consent_status(self):
        self.init()
        self.add_tasks(hours=(90,))
        self.compute()
        shown = self.ok("draft", "show", "--sprint", "Sprint-12", "--actor", DEVELOPER)["data"]
        self.assertTrue(shown["plan_version"].startswith("sha256:"))
        self.assertIs(shown["plan"]["overload_consent"]["consented"], False)

        self.consent()
        shown = self.ok("draft", "show", "--sprint", "Sprint-12", "--actor", DEVELOPER)["data"]
        self.assertEqual(shown["plan_version"], shown["plan"]["version"])
        self.assertIs(shown["plan"]["overload_consent"]["valid"], True)
        self.assertIs(shown["plan"]["gate"]["open"], True)


if __name__ == "__main__":
    import unittest

    unittest.main()
