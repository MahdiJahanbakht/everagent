import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import yaml

SCRIPT = Path(__file__).with_name("sprint_state.py")


class SprintStateTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.registry = Path(self.temp.name) / "sprint-registry.yaml"

    def tearDown(self):
        self.temp.cleanup()

    def cli(self, *args):
        return subprocess.run(
            [sys.executable, str(SCRIPT), *args, "--registry", str(self.registry)],
            capture_output=True,
            text=True,
        )

    def ok(self, *args) -> dict:
        result = self.cli(*args)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def fail(self, *args) -> str:
        result = self.cli(*args)
        self.assertEqual(result.returncode, 2, result.stdout)
        self.assertTrue(result.stderr.startswith("ERROR: "), result.stderr)
        return result.stderr.strip()

    def load(self) -> dict:
        return yaml.safe_load(self.registry.read_text())

    def create(self, start="2026-01-05", end="2026-01-18", today="2026-01-01", **extra):
        args = ["create", "--start", start, "--end", end, "--today", today]
        for key, value in extra.items():
            args.extend([f"--{key}", value])
        return self.ok(*args)

    def test_create_allocates_sequential_numbers_as_planned(self):
        first = self.create(name="Alpha", goal="First")
        second = self.create(start="2026-01-19", end="2026-01-31")

        self.assertEqual(first["sprint"]["number"], 1)
        self.assertEqual(first["sprint"]["status"], "planned")
        self.assertEqual(first["sprint"]["name"], "Alpha")
        self.assertEqual(second["sprint"]["number"], 2)
        self.assertEqual(second["sprint"]["name"], "Sprint-2")

        listed = self.ok("list", "--today", "2026-01-01")
        self.assertEqual(listed["next_number"], 3)
        self.assertEqual([s["number"] for s in listed["sprints"]], [1, 2])

    def test_create_activates_when_window_includes_today(self):
        created = self.create(start="2026-01-05", end="2026-01-18", today="2026-01-10")
        self.assertEqual(created["sprint"]["status"], "active")
        self.assertIsNotNone(created["sprint"]["started_at"])

    def test_single_active_day_is_valid(self):
        created = self.create(
            start="2026-01-05", end="2026-01-06", today="2026-01-05"
        )
        self.assertEqual(created["sprint"]["status"], "active")

    def test_create_rejects_past_window(self):
        error = self.fail(
            "create",
            "--start",
            "2026-01-01",
            "--end",
            "2026-01-04",
            "--today",
            "2026-01-10",
        )
        self.assertIn("after today", error)
        self.assertFalse(self.registry.exists())

    def test_create_rejects_same_day_window(self):
        error = self.fail(
            "create",
            "--start",
            "2026-01-05",
            "--end",
            "2026-01-05",
            "--today",
            "2026-01-01",
        )
        self.assertIn("after --start", error)

    def test_create_rejects_end_today(self):
        error = self.fail(
            "create",
            "--start",
            "2026-01-01",
            "--end",
            "2026-01-05",
            "--today",
            "2026-01-05",
        )
        self.assertIn("after today", error)

    def test_create_rejects_overlapping_non_completed_sprint(self):
        self.create(start="2026-01-05", end="2026-01-18")
        error = self.fail(
            "create",
            "--start",
            "2026-01-17",
            "--end",
            "2026-01-25",
            "--today",
            "2026-01-01",
        )
        self.assertIn("overlap", error)
        self.assertEqual(len(self.load()["sprints"]), 1)

    def test_adjacent_sprints_are_allowed(self):
        self.create(start="2026-01-05", end="2026-01-18")
        second = self.create(start="2026-01-18", end="2026-01-25")
        self.assertEqual(second["sprint"]["number"], 2)

    def test_create_rejects_second_active_sprint(self):
        self.create(start="2026-01-01", end="2026-01-05", today="2026-01-03")
        error = self.fail(
            "create",
            "--start",
            "2026-01-06",
            "--end",
            "2026-01-10",
            "--today",
            "2026-01-06",
        )
        self.assertIn("still active", error)

    def test_start_requires_due_date_and_planned_status(self):
        self.create(start="2026-01-05", end="2026-01-18")
        result = self.cli("start", "--number", "1", "--today", "2026-01-04")
        self.assertEqual(result.returncode, 2)
        self.assertIn("starts on 2026-01-05", result.stderr)

        started = self.ok("start", "--number", "1", "--today", "2026-01-05")
        self.assertEqual(started["sprint"]["status"], "active")

        result = self.cli("start", "--number", "1", "--today", "2026-01-06")
        self.assertEqual(result.returncode, 2)
        self.assertIn("only a planned sprint can start", result.stderr)

    def test_start_on_end_date_is_rejected(self):
        self.create(start="2026-01-05", end="2026-01-18")
        error = self.fail("start", "--number", "1", "--today", "2026-01-18")
        self.assertIn("window ends on 2026-01-18", error)

    def test_end_completes_active_sprint(self):
        self.create(start="2026-01-05", end="2026-01-18", today="2026-01-06")
        ended = self.ok("end", "--number", "1", "--today", "2026-01-08")
        self.assertEqual(ended["sprint"]["status"], "completed")
        self.assertTrue(ended["ended_early"])
        self.assertIsNotNone(ended["sprint"]["ended_at"])

    def test_update_changes_properties_and_activates_due_planned_sprint(self):
        self.create(start="2026-01-05", end="2026-01-18")
        updated = self.ok(
            "update",
            "--number",
            "1",
            "--name",
            "Auth Hardening",
            "--goal",
            "Ship it",
            "--start",
            "2026-01-03",
            "--end",
            "2026-01-20",
            "--today",
            "2026-01-04",
        )
        self.assertEqual(updated["sprint"]["name"], "Auth Hardening")
        self.assertEqual(updated["sprint"]["goal"], "Ship it")
        self.assertEqual(updated["transitioned_to"], "active")

    def test_update_rejects_overlap(self):
        self.create(start="2026-01-05", end="2026-01-18")
        self.create(start="2026-01-19", end="2026-01-31")
        error = self.fail(
            "update",
            "--number",
            "2",
            "--start",
            "2026-01-17",
            "--today",
            "2026-01-01",
        )
        self.assertIn("overlap", error)

    def test_completed_sprint_dates_are_immutable(self):
        self.create(start="2026-01-05", end="2026-01-18", today="2026-01-06")
        self.ok("end", "--number", "1", "--today", "2026-01-08")
        error = self.fail(
            "update", "--number", "1", "--end", "2026-01-20", "--today", "2026-01-08"
        )
        self.assertIn("historical", error)

    def test_tick_starts_then_ends_and_tracks_announcements(self):
        self.create(start="2026-01-05", end="2026-01-18")

        first = self.ok("tick", "--today", "2026-01-05")
        self.assertEqual(
            first["transitions"],
            [
                {
                    "number": 1,
                    "name": "Sprint-1",
                    "from": "planned",
                    "to": "active",
                    "reason": "start_date_reached",
                }
            ],
        )
        self.assertEqual(first["pending_announcements"][0]["event"], "start")

        second = self.ok("tick", "--today", "2026-01-05")
        self.assertEqual(second["transitions"], [])
        self.assertEqual(second["pending_announcements"][0]["event"], "start")

        self.ok("mark-announced", "--number", "1", "--event", "start")
        third = self.ok("tick", "--today", "2026-01-05")
        self.assertEqual(third["pending_announcements"], [])

        before_end = self.ok("tick", "--today", "2026-01-17")
        self.assertEqual(before_end["transitions"], [])

        ended = self.ok("tick", "--today", "2026-01-18")
        self.assertEqual(ended["transitions"][0]["to"], "completed")
        self.assertEqual(ended["pending_announcements"][0]["event"], "end")

        self.ok("mark-announced", "--number", "1", "--event", "end")
        last = self.ok("tick", "--today", "2026-01-18")
        self.assertEqual(last["pending_announcements"], [])

    def test_tick_completes_on_end_date(self):
        self.create(start="2026-01-05", end="2026-01-18")
        started = self.ok("tick", "--today", "2026-01-05")
        self.assertEqual(started["transitions"][0]["to"], "active")

        before_end = self.ok("tick", "--today", "2026-01-17")
        self.assertEqual(before_end["transitions"], [])

        ended = self.ok("tick", "--today", "2026-01-18")
        self.assertEqual(ended["transitions"][0]["to"], "completed")
        self.assertEqual(ended["today"], "2026-01-18")

    def test_tick_reports_missed_window_without_guessing_status(self):
        self.create(start="2026-01-05", end="2026-01-18")
        result = self.ok("tick", "--today", "2026-01-18")
        self.assertEqual(result["transitions"], [])
        self.assertEqual(result["anomalies"][0]["type"], "missed_window")
        self.assertEqual(self.load()["sprints"][0]["status"], "planned")

    def test_timezone_matches_zoneinfo(self):
        from datetime import datetime
        from zoneinfo import ZoneInfo

        expected = datetime.now(ZoneInfo("Asia/Tehran")).date().isoformat()
        result = self.ok("list", "--timezone", "Asia/Tehran")
        self.assertEqual(result["today"], expected)

    def test_status_reports_days_remaining(self):
        self.create(start="2026-01-05", end="2026-01-18", today="2026-01-06")
        status = self.ok("status", "--number", "1", "--today", "2026-01-10")
        self.assertEqual(status["days_remaining"], 8)

    def test_unknown_sprint_is_an_error(self):
        error = self.fail("status", "--number", "99", "--today", "2026-01-01")
        self.assertIn("not found", error)


if __name__ == "__main__":
    unittest.main()
