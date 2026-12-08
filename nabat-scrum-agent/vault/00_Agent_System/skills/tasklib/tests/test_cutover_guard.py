"""The cutover guard names the path that owns one sprint.

The guard is the deterministic answer a skill uses before it parses, writes, or
announces anything: the new task flow, the legacy ``sprint-kickoff`` path, or
nobody at all. It is read-only and never changes the switch.
"""

from __future__ import annotations

from .support import CliTestCase


class CutoverGuardTest(CliTestCase):
    def setUp(self):
        super().setUp()
        self.write_registry(
            [
                {
                    "number": number,
                    "name": f"Sprint-{number}",
                    "goal": "One sprint",
                    "start_date": "2026-12-05",
                    "end_date": "2026-12-16",
                    "status": "planned",
                    "method": "scrum",
                }
                for number in (11, 12, 13)
            ]
        )

    def guard(self, sprint: str) -> dict:
        return self.ok("feature", "guard", "--sprint", sprint)["data"]

    def make_live(self, cutover: int = 12) -> None:
        self.ok(
            "feature",
            "mode",
            "--mode",
            "live",
            "--actor",
            "admin",
            "--cutover-sprint-number",
            str(cutover),
            env=self.admin_env(),
        )

    def test_live_gives_the_cutover_sprint_to_the_new_flow(self):
        self.make_live(12)

        data = self.guard("Sprint-12")

        self.assertEqual(data["mode"], "live")
        self.assertEqual(data["sprint_number"], 12)
        self.assertEqual(data["cutover_sprint_number"], 12)
        self.assertEqual(data["owner"], "task-flow")
        self.assertIs(data["new_flow_owns"], True)
        self.assertIs(data["legacy_owns"], False)
        self.assertIs(data["dry_run"], False)
        self.assertIs(data["new_flow_writes"], True)
        self.assertIs(data["legacy_writes"], False)

    def test_live_gives_later_sprints_to_the_new_flow(self):
        self.make_live(12)

        data = self.guard("13")

        self.assertEqual(data["owner"], "task-flow")
        self.assertIs(data["new_flow_owns"], True)
        self.assertIs(data["legacy_owns"], False)

    def test_live_keeps_older_sprints_on_the_legacy_path(self):
        self.make_live(12)

        data = self.guard("Sprint-11")

        self.assertEqual(data["sprint_number"], 11)
        self.assertEqual(data["owner"], "sprint-kickoff")
        self.assertIs(data["new_flow_owns"], False)
        self.assertIs(data["legacy_owns"], True)
        self.assertIs(data["new_flow_writes"], False)
        self.assertIs(data["legacy_writes"], True)

    def test_off_leaves_the_legacy_path_in_charge(self):
        data = self.guard("Sprint-12")

        self.assertEqual(data["mode"], "off")
        self.assertEqual(data["source"], "missing")
        self.assertEqual(data["owner"], "sprint-kickoff")
        self.assertIs(data["legacy_owns"], True)
        self.assertIs(data["legacy_writes"], True)
        self.assertIs(data["dry_run"], False)

    def test_unknown_switch_is_off_and_legacy(self):
        self.write_feature("schema_version: 1\nmode: yolo\n")

        data = self.guard("Sprint-12")

        self.assertEqual(data["mode"], "off")
        self.assertEqual(data["source"], "unknown")
        self.assertEqual(data["owner"], "sprint-kickoff")
        self.assertIs(data["legacy_writes"], True)

    def test_invalid_switch_is_off_and_legacy(self):
        self.write_feature("mode: [unclosed\n")

        data = self.guard("Sprint-12")

        self.assertEqual(data["mode"], "off")
        self.assertEqual(data["source"], "invalid")
        self.assertEqual(data["owner"], "sprint-kickoff")
        self.assertIs(data["legacy_writes"], True)

    def test_unreadable_switch_is_off_and_legacy(self):
        (self.sprint_root / ".task-feature.yaml").mkdir()

        data = self.guard("Sprint-12")

        self.assertEqual(data["mode"], "off")
        self.assertEqual(data["source"], "unreadable")
        self.assertEqual(data["owner"], "sprint-kickoff")
        self.assertIs(data["legacy_writes"], True)
        self.assertTrue(data["warnings"])

    def test_dry_run_rehearses_the_new_flow_without_writing(self):
        self.ok(
            "feature",
            "mode",
            "--mode",
            "dry_run",
            "--actor",
            "admin",
            "--cutover-sprint-number",
            "12",
            env=self.admin_env(),
        )

        data = self.guard("Sprint-12")

        self.assertEqual(data["owner"], "task-flow")
        self.assertIs(data["dry_run"], True)
        self.assertIs(data["new_flow_owns"], True)
        self.assertIs(data["new_flow_writes"], False)
        self.assertIs(data["legacy_writes"], False)

    def test_dry_run_blocks_the_legacy_path_below_the_cutover_too(self):
        self.ok(
            "feature",
            "mode",
            "--mode",
            "dry_run",
            "--actor",
            "admin",
            "--cutover-sprint-number",
            "13",
            env=self.admin_env(),
        )

        data = self.guard("Sprint-12")

        self.assertEqual(data["owner"], "sprint-kickoff")
        self.assertIs(data["dry_run"], True)
        self.assertIs(data["legacy_owns"], True)
        self.assertIs(data["legacy_writes"], False)

    def test_live_without_a_cutover_is_refused_and_the_flow_stays_off(self):
        payload = self.payload(
            self.vault_cli(
                "feature",
                "mode",
                "--mode",
                "live",
                "--actor",
                "admin",
                env=self.admin_env(),
            ),
            4,
        )

        self.assertEqual(payload["code"], "USAGE_ERROR")
        data = self.guard("Sprint-12")
        self.assertEqual(data["mode"], "off")
        self.assertEqual(data["owner"], "sprint-kickoff")
        self.assertIs(data["new_flow_writes"], False)

    def test_live_predicts_the_next_number_for_an_unregistered_sprint(self):
        self.make_live(12)

        data = self.guard("Sprint-99")

        self.assertEqual(data["sprint_number"], 14)
        self.assertIs(data["registered"], False)
        self.assertEqual(data["owner"], "task-flow")
        self.assertIs(data["new_flow_owns"], True)
        self.assertIs(data["new_flow_writes"], True)

    def test_live_keeps_a_predicted_sprint_below_the_cutover_on_the_legacy_path(self):
        self.make_live(20)

        data = self.guard("Sprint-99")

        self.assertEqual(data["sprint_number"], 14)
        self.assertEqual(data["owner"], "sprint-kickoff")
        self.assertIs(data["legacy_writes"], True)

    def test_an_empty_sprint_is_owned_by_nobody(self):
        self.make_live(12)

        data = self.guard("")

        self.assertIsNone(data["sprint_number"])
        self.assertEqual(data["owner"], "none")
        self.assertIs(data["new_flow_writes"], False)
        self.assertIs(data["legacy_writes"], False)

    def test_a_sprint_without_a_usable_number_is_owned_by_nobody(self):
        self.write_registry(
            [
                {
                    "number": "not-a-number",
                    "name": "Sprint-X",
                    "start_date": "2026-12-05",
                    "end_date": "2026-12-16",
                    "status": "planned",
                    "method": "scrum",
                }
            ]
        )
        self.make_live(12)

        data = self.guard("Sprint-X")

        self.assertIsNone(data["sprint_number"])
        self.assertEqual(data["owner"], "none")
        self.assertIs(data["new_flow_writes"], False)
        self.assertIs(data["legacy_writes"], False)
