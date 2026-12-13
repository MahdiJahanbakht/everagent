import json
import subprocess
import sys
import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path

import yaml

SCRIPT = Path(__file__).with_name("sprint_state.py")


class SprintStateTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.sprint_root = Path(self.temp.name) / "01_Sprints"
        self.sprint_root.mkdir()
        self.registry = self.sprint_root / "sprint-registry.yaml"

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

    def fail_cli(self, *args) -> str:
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

    def write_overview(self, name, rows):
        directory = self.sprint_root / name
        directory.mkdir(parents=True, exist_ok=True)
        content = [
            f"# {name}",
            "",
            "**Goal:** Test sprint",
            "**Duration:** 2026-01-05 → 2026-01-19",
            "",
            "## Tasks",
            "",
            "| # | Key | Title | Assignee | Hours | Status |",
            "|---|-----|-------|----------|-------|--------|",
            *rows,
            "",
        ]
        (directory / "00_Sprint_Overview.md").write_text("\n".join(content))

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

    def test_create_defaults_to_scrum(self):
        created = self.create()
        self.assertEqual(created["sprint"]["method"], "scrum")

    def test_create_accepts_persian_month_names_and_stores_iso(self):
        created = self.ok(
            "create", "--start", "۱۵ دی", "--end", "۲۸ دی", "--today", "1404/10/11"
        )
        self.assertEqual(created["today"], "2026-01-01")
        self.assertEqual(created["sprint"]["start_date"], "2026-01-05")
        self.assertEqual(created["sprint"]["end_date"], "2026-01-18")
        stored = self.load()["sprints"][0]
        self.assertEqual(stored["start_date"], "2026-01-05")
        self.assertEqual(stored["end_date"], "2026-01-18")

    def test_update_accepts_a_jalali_numeric_date_and_stores_iso(self):
        self.create()
        updated = self.ok(
            "update", "--number", "1", "--end", "1404/11/01", "--today", "2026-01-06"
        )
        self.assertEqual(updated["sprint"]["end_date"], "2026-01-21")
        self.assertEqual(self.load()["sprints"][0]["end_date"], "2026-01-21")

    def test_create_and_update_kanban_method(self):
        created = self.create(method="kanban")
        self.assertEqual(created["sprint"]["method"], "kanban")
        updated = self.ok(
            "update", "--number", "1", "--method", "scrum", "--today", "2026-01-01"
        )
        self.assertEqual(updated["sprint"]["method"], "scrum")

    def test_invalid_method_is_rejected(self):
        result = self.cli(
            "create",
            "--start",
            "2026-01-05",
            "--end",
            "2026-01-18",
            "--today",
            "2026-01-01",
            "--method",
            "waterfall",
        )
        self.assertEqual(result.returncode, 2)
        self.assertIn("invalid choice", result.stderr)

    def test_update_method_rejected_for_completed_sprint(self):
        self.create(
            start="2026-01-05",
            end="2026-01-18",
            today="2026-01-06",
            method="kanban",
        )
        self.ok("end", "--number", "1", "--today", "2026-01-08")
        error = self.fail_cli(
            "update", "--number", "1", "--method", "scrum", "--today", "2026-01-08"
        )
        self.assertIn("completed", error)

    def test_update_method_rejected_after_jira_attach(self):
        self.create(method="kanban")
        self.ok("attach-jira", "--number", "1", "--sprint-id", "10002")
        error = self.fail_cli(
            "update", "--number", "1", "--method", "scrum", "--today", "2026-01-01"
        )
        self.assertIn("Jira sprint", error)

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
        error = self.fail_cli(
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
        error = self.fail_cli(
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
        error = self.fail_cli(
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
        error = self.fail_cli(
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
        error = self.fail_cli(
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

    def test_start_pins_the_capacity_baseline(self):
        self.create(start="2026-01-05", end="2026-01-18")
        started = self.ok(
            "start", "--number", "1", "--today", "2026-01-05", "--actor", "jane.doe"
        )
        baseline = started["sprint"]["capacity_baseline"]
        self.assertEqual(baseline["hours_per_day"], 9)
        self.assertEqual(baseline["estimate_hours_per_day"], 8)
        self.assertEqual(baseline["workdays"], ["sat", "sun", "mon", "tue", "wed"])
        self.assertEqual(baseline["pinned_by"], "jane.doe")
        self.assertTrue(baseline["pinned_at"])
        self.assertEqual(self.load()["sprints"][0]["capacity_baseline"], baseline)

    def test_create_on_its_start_date_pins_the_baseline(self):
        created = self.create(
            start="2026-01-05", end="2026-01-18", today="2026-01-06"
        )
        self.assertEqual(created["sprint"]["status"], "active")
        self.assertEqual(created["sprint"]["capacity_baseline"]["hours_per_day"], 9)
        self.assertEqual(self.load()["sprints"][0]["status"], "active")

    def test_update_that_activates_a_sprint_pins_the_baseline(self):
        self.create(start="2026-01-05", end="2026-01-18")
        updated = self.ok(
            "update", "--number", "1", "--end", "2026-01-20", "--today", "2026-01-06"
        )
        self.assertEqual(updated["transitioned_to"], "active")
        self.assertIn("capacity_baseline", updated["sprint"])
        self.assertEqual(
            self.load()["sprints"][0]["capacity_baseline"]["hours_per_day"], 9
        )

    def test_start_on_end_date_is_rejected(self):
        self.create(start="2026-01-05", end="2026-01-18")
        error = self.fail_cli("start", "--number", "1", "--today", "2026-01-18")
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
        error = self.fail_cli(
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
        error = self.fail_cli(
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
        self.ok("mark-announced", "--number", "2", "--event", "start")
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

    def test_tick_auto_rollover_carries_unfinished_tasks(self):
        self.create(start="2026-01-05", end="2026-01-19", today="2026-01-01")
        self.write_overview(
            "Sprint-1",
            [
                "| 1 | PROJ-1 | Unfinished | dev | 5 | In Progress |",
                "| 2 | PROJ-2 | Finished | dev | 2 | Done |",
                "| 3 | PROJ-3 | Review | dev | 3 | In Review |",
            ],
        )
        self.ok("tick", "--today", "2026-01-05")
        result = self.ok("tick", "--today", "2026-01-19")

        self.assertEqual(len(result["rollovers"]), 1)
        rollover = result["rollovers"][0]
        self.assertEqual(rollover["old"]["number"], 1)
        self.assertEqual(rollover["new"]["number"], 2)
        self.assertEqual(rollover["new"]["name"], "Sprint-2")
        self.assertEqual(rollover["new"]["method"], "scrum")
        self.assertEqual(rollover["new"]["start_date"], "2026-01-19")
        self.assertEqual(rollover["new"]["end_date"], "2026-02-02")
        self.assertEqual(rollover["new"]["status"], "active")
        self.assertEqual(rollover["carried_task_keys"], ["PROJ-1", "PROJ-3"])
        self.assertEqual(result["pending_jira_migrations"][0]["number"], 2)

        new_overview = self.sprint_root / "Sprint-2" / "00_Sprint_Overview.md"
        self.assertTrue(new_overview.exists())
        text = new_overview.read_text()
        self.assertIn("PROJ-1", text)
        self.assertIn("PROJ-3", text)
        self.assertNotIn("PROJ-2", text)
        self.assertTrue(
            (self.sprint_root / "Sprint-2" / "01_Daily_Clarifications.md").exists()
        )

        again = self.ok("tick", "--today", "2026-01-20")
        self.assertEqual(again["rollovers"], [])
        self.assertEqual(len(self.load()["sprints"]), 2)

    def test_rollover_inherits_kanban_method(self):
        self.create(start="2026-01-05", end="2026-01-19", method="kanban")
        self.ok("tick", "--today", "2026-01-05")
        result = self.ok("tick", "--today", "2026-01-19")

        self.assertEqual(result["rollovers"][0]["new"]["method"], "kanban")
        self.assertEqual(result["pending_jira_migrations"], [])

    def test_switching_scrum_rollover_to_kanban_skips_jira(self):
        self.create(start="2026-01-05", end="2026-01-19")
        self.ok("tick", "--today", "2026-01-05")
        result = self.ok("tick", "--today", "2026-01-19")
        self.assertEqual(result["pending_jira_migrations"][0]["number"], 2)

        self.ok(
            "update",
            "--number",
            "2",
            "--method",
            "kanban",
            "--today",
            "2026-01-19",
        )
        after = self.ok("tick", "--today", "2026-01-19")
        self.assertEqual(after["pending_jira_migrations"], [])

    def test_rollover_is_skipped_when_next_sprint_exists(self):
        self.create(start="2026-01-05", end="2026-01-19")
        self.create(start="2026-01-19", end="2026-02-02")
        self.ok("tick", "--today", "2026-01-05")
        result = self.ok("tick", "--today", "2026-01-19")

        self.assertEqual(result["rollovers"], [])
        statuses = {s["number"]: s["status"] for s in self.load()["sprints"]}
        self.assertEqual(statuses[1], "completed")
        self.assertEqual(statuses[2], "active")

    def test_rollover_name_increments_trailing_number(self):
        self.create(start="2026-01-05", end="2026-01-19", name="Sprint-09")
        self.ok("tick", "--today", "2026-01-05")
        result = self.ok("tick", "--today", "2026-01-19")
        self.assertEqual(result["rollovers"][0]["new"]["name"], "Sprint-10")

    def test_rollover_name_falls_back_for_custom_name(self):
        self.create(start="2026-01-05", end="2026-01-19", name="Auth Hardening")
        self.ok("tick", "--today", "2026-01-05")
        result = self.ok("tick", "--today", "2026-01-19")
        self.assertEqual(result["rollovers"][0]["new"]["name"], "Auth Hardening-2")

    def test_rollover_is_skipped_when_rollover_window_has_passed(self):
        self.create(start="2026-01-05", end="2026-01-19")
        self.ok("tick", "--today", "2026-01-05")
        result = self.ok("tick", "--today", "2026-02-03")

        self.assertEqual(result["rollovers"], [])
        self.assertIn(
            "rollover_window_missed", {item["type"] for item in result["anomalies"]}
        )

    def test_manual_scrum_sprint_queues_jira_migration(self):
        created = self.create(start="2026-01-05", end="2026-01-19")
        self.assertEqual(
            created["pending_jira_migration"]["name"], "Sprint-1"
        )
        self.assertFalse(created["pending_jira_migration"]["activate"])

        tick = self.ok("tick", "--today", "2026-01-01")
        self.assertEqual(
            [item["number"] for item in tick["pending_jira_migrations"]], [1]
        )

    def test_active_manual_scrum_sprint_requests_activation(self):
        created = self.create(start="2026-01-01", end="2026-01-19", today="2026-01-05")
        self.assertTrue(created["pending_jira_migration"]["activate"])

        tick = self.ok("tick", "--today", "2026-01-05")
        self.assertEqual(
            [item["number"] for item in tick["pending_jira_migrations"]], [1]
        )

    def test_manual_kanban_sprint_has_no_jira_migration(self):
        created = self.create(method="kanban")
        self.assertIsNone(created["pending_jira_migration"])
        tick = self.ok("tick", "--today", "2026-01-01")
        self.assertEqual(tick["pending_jira_migrations"], [])

    def test_start_queues_jira_migration_for_planned_scrum_sprint(self):
        self.create(start="2026-01-05", end="2026-01-19")
        started = self.ok("start", "--number", "1", "--today", "2026-01-05")
        self.assertTrue(started["pending_jira_migration"]["activate"])

    def test_attach_jira_clears_pending_migration(self):
        self.create(start="2026-01-05", end="2026-01-19")
        self.ok("tick", "--today", "2026-01-05")
        result = self.ok("tick", "--today", "2026-01-19")
        self.assertEqual(result["pending_jira_migrations"][0]["number"], 2)

        self.ok("attach-jira", "--number", "2", "--sprint-id", "10002")
        again = self.ok("tick", "--today", "2026-01-20")
        self.assertEqual(again["pending_jira_migrations"], [])

    def test_unknown_sprint_is_an_error(self):
        error = self.fail_cli("status", "--number", "99", "--today", "2026-01-01")
        self.assertIn("not found", error)

    def test_concurrent_creates_are_serialized_by_the_shared_lock(self):
        first = date(2026, 1, 5)
        windows = [
            (
                (first + timedelta(days=index * 14)).isoformat(),
                (first + timedelta(days=index * 14 + 13)).isoformat(),
            )
            for index in range(5)
        ]
        processes = [
            subprocess.Popen(
                [
                    sys.executable,
                    str(SCRIPT),
                    "create",
                    "--start",
                    start,
                    "--end",
                    end,
                    "--today",
                    "2026-01-01",
                    "--registry",
                    str(self.registry),
                ],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
            for start, end in windows
        ]
        for process in processes:
            stdout, stderr = process.communicate(timeout=60)
            self.assertEqual(process.returncode, 0, stderr)
            json.loads(stdout)

        sprints = self.load()["sprints"]
        self.assertEqual(len(sprints), 5)
        self.assertEqual(sorted(sprint["number"] for sprint in sprints), [1, 2, 3, 4, 5])


if __name__ == "__main__":
    unittest.main()
