"""The capacity baseline pinned into the sprint registry (D8 story 19).

The registry is the sprint owner's record; these tests observe the tasklib side
of the contract: an active sprint computes from its pin, a differing config
warns and never applies mid-sprint, and a sprint already active without a pin
records one on its first computation.
"""

from __future__ import annotations

import yaml

from .support import CliTestCase

DEVELOPER = "jane.doe"
SPRINT = "Sprint-12"


class BaselineTest(CliTestCase):
    def setUp(self):
        super().setUp()
        self.write_team_mapping()
        self.registry = self.write_registry(
            [
                {
                    "number": 12,
                    "name": SPRINT,
                    "goal": "Baseline pin",
                    "start_date": "2026-12-05",
                    "end_date": "2026-12-19",
                    "status": "active",
                    "method": "scrum",
                }
            ]
        )
        self.make_live()
        self.write_config()
        self.ok("draft", "init", "--sprint", SPRINT, "--actor", DEVELOPER)

    def write_config(self, **capacity) -> None:
        block = {
            "workdays": ["sat", "sun", "mon", "tue", "wed"],
            "hours_per_day": 9,
            "estimate_hours_per_day": 8,
            "ceremony_days": 1,
            "task_hours_step": 0.5,
            **capacity,
        }
        (self.root / "config.yaml").write_text(
            yaml.safe_dump(
                {
                    "config_version": 2,
                    "nabat": {"capacity": block, "sprint": {"timezone": "Asia/Tehran"}},
                },
                sort_keys=False,
            ),
            encoding="utf-8",
        )

    def compute(self) -> dict:
        return self.ok(
            "capacity", "compute", "--sprint", SPRINT, "--developer", DEVELOPER
        )

    def entry(self) -> dict:
        data = yaml.safe_load(self.registry.read_text(encoding="utf-8"))
        return data["sprints"][0]

    def test_an_active_sprint_without_a_pin_records_one_on_first_compute(self):
        self.assertNotIn("capacity_baseline", self.entry())
        self.compute()
        baseline = self.entry()["capacity_baseline"]
        self.assertEqual(baseline["hours_per_day"], 9)
        self.assertEqual(baseline["pinned_by"], DEVELOPER)
        self.assertTrue(baseline["pinned_at"])

    def test_a_mid_sprint_config_change_uses_the_pin_and_warns(self):
        first = self.compute()
        self.assertEqual(first["data"]["snapshot"]["counts"]["capacity_hours"], 81)

        self.write_config(hours_per_day=8)
        second = self.compute()

        self.assertEqual(second["data"]["snapshot"]["counts"]["capacity_hours"], 81)
        drift = [warning for warning in second["warnings"] if "hours_per_day" in warning]
        self.assertEqual(len(drift), 1, second["warnings"])
        self.assertIn("اسپرینت بعدی", drift[0])
        # The pin is not rewritten by the differing config.
        self.assertEqual(self.entry()["capacity_baseline"]["hours_per_day"], 9)

    def test_config_check_reports_the_drift_of_the_active_sprint(self):
        self.compute()
        self.write_config(hours_per_day=8, ceremony_days=2)
        payload = self.ok("config", "check")
        self.assertEqual(payload["data"]["capacity_drift"]["sprint"], SPRINT)
        self.assertEqual(
            payload["data"]["capacity_drift"]["fields"],
            ["hours_per_day", "ceremony_days"],
        )
        self.assertTrue(
            any("اسپرینت بعدی" in warning for warning in payload["warnings"]),
            payload["warnings"],
        )

    def test_a_dry_run_preview_does_not_record_the_recovery_pin(self):
        payload = self.ok(
            "capacity",
            "compute",
            "--sprint",
            SPRINT,
            "--developer",
            DEVELOPER,
            "--dry-run",
        )
        self.assertTrue(payload["dry_run"])
        self.assertNotIn("capacity_baseline", self.entry())

    def test_a_planned_sprint_stays_on_live_config_and_is_not_pinned(self):
        data = yaml.safe_load(self.registry.read_text(encoding="utf-8"))
        data["sprints"][0]["status"] = "planned"
        self.registry.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")

        payload = self.compute()

        self.assertNotIn("capacity_baseline", self.entry())
        self.assertEqual(payload["data"]["snapshot"]["counts"]["capacity_hours"], 81)
        self.assertFalse(
            any("اسپرینت بعدی" in warning for warning in payload["warnings"]),
            payload["warnings"],
        )

    def test_a_draft_basis_matches_the_pinned_config(self):
        self.compute()
        self.write_config(hours_per_day=8)
        self.compute()
        metadata, _body = self.read_draft(SPRINT, DEVELOPER)
        self.assertEqual(metadata["capacity_basis"]["hours_per_day"], 9)
        self.assertEqual(metadata["capacity_basis"]["snapshot"]["counts"]["capacity_hours"], 81)
