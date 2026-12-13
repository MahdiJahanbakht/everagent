"""The deterministic Jira writer through the public CLI.

Every test seeds a real Draft, runs the real review flow to get a consent
bundle, then drives ``tasks write`` as a subprocess against a throwaway vault.
Jira is the JSON fixture transport selected by ``TASK_JIRA_FIXTURE``; the
assertions are the envelope, the Draft, the sprint overview, the audit, and the
ordered tool calls the fake recorded.
"""

from __future__ import annotations

import json
import os
import sys
import unittest
from pathlib import Path
from unittest import mock

import frontmatter
import yaml

from .support import CliTestCase, ready_task

SKILLS_DIR = Path(__file__).resolve().parents[2]
if str(SKILLS_DIR) not in sys.path:
    sys.path.insert(0, str(SKILLS_DIR))

from tasklib import model, plan as plan_engine, writer  # noqa: E402
from tasklib.commands import review as review_commands  # noqa: E402

DEVELOPER = "jane.doe"
OTHER = "john.smith"
ADMIN = "alice.admin"
SPRINT = "Sprint-12"
START = "2026-12-05"
END = "2026-12-16"
NOW = "2026-12-02T12:00:00+03:30"


class WriterHarness(CliTestCase):
    def setUp(self):
        super().setUp()
        self.write_team_mapping()
        self.write_registry()
        self.write_root_config()
        self.make_live()
        self.fixture_path = self.root / "jira-fixture.json"
        self.fixture()

    # ── Configuration and Jira fixture ──────────────────────────────────────

    def write_root_config(
        self,
        *,
        project_keys=("PROJ",),
        service="nabat-service",
        board="42",
        cancel_status=None,
    ):
        jira = {"project_keys": list(project_keys), "base_url": "https://jira.example"}
        if service is not None:
            jira["service_username"] = service
        if board is not None:
            jira["board_id"] = board
        if cancel_status:
            jira["cancel_status"] = cancel_status
        (self.root / "config.yaml").write_text(
            yaml.safe_dump(
                {"config_version": 2, "nabat": {"jira": jira}}, sort_keys=False
            ),
            encoding="utf-8",
        )

    def fixture(self, issues=None, sprints=None, **overrides):
        document = {
            "issues": list(issues or []),
            "sprints": sprints
            if sprints is not None
            else [{"id": "7", "name": SPRINT, "state": "active"}],
            "next_key": 201,
            "calls": [],
        }
        document.update(overrides)
        self.fixture_path.write_text(json.dumps(document), encoding="utf-8")
        return self.fixture_path

    def fixture_document(self):
        return json.loads(self.fixture_path.read_text(encoding="utf-8"))

    def calls(self, tool=None):
        calls = self.fixture_document().get("calls") or []
        if tool is None:
            return calls
        return [call for call in calls if call.get("tool") == tool]

    def issue(
        self,
        key="PROJ-100",
        task_id=None,
        *,
        project="PROJ",
        summary="Ship part 1",
        description=None,
        assignee="jane.doe",
        reporter="jane.doe",
        sprint=None,
    ):
        if description is None and task_id:
            description = f"Nabat-Draft-ID: {task_id}\nNabat-Estimate: 6h\nNabat-Remaining: 6h"
        issue_sprint = None
        if sprint:
            issue_sprint = {"id": str(sprint), "name": f"Sprint-{sprint}"}
        return {
            "key": key,
            "id": key.rsplit("-", 1)[-1],
            "fields": {
                "summary": summary,
                "description": description,
                "status": {"name": "To Do", "statusCategory": {"key": "new"}},
                "project": {"key": project},
                "assignee": {"name": assignee},
                "reporter": {"name": reporter},
                "sprint": issue_sprint,
            },
        }

    def env(self, **overrides):
        values = {"TASK_JIRA_FIXTURE": str(self.fixture_path)}
        values.update(overrides)
        return values

    # ── Draft, capacity, and consent ────────────────────────────────────────

    def seed(
        self,
        tasks,
        developer=DEVELOPER,
        *,
        registry=None,
        accept=True,
        extra=None,
    ):
        if registry is not None:
            self.write_registry(registry)
        self.ok("draft", "init", "--sprint", SPRINT, "--actor", developer, env=self.env())
        metadata, _body = self.read_draft(SPRINT, developer)
        metadata["tasks"] = list(tasks)
        metadata["planned_hours"] = sum(
            float(task.get("hours_needed") or 0)
            for task in tasks
            if task.get("state") != "cancelled"
        )
        metadata["state"], metadata["state_reason"] = model.derive_state(metadata["tasks"])
        if extra:
            metadata.update(extra)
        self.write_draft(SPRINT, developer, metadata)
        if not tasks:
            return
        self.ok(
            "capacity",
            "compute",
            "--sprint",
            SPRINT,
            "--developer",
            developer,
            "--actor",
            developer,
            "--today",
            "2026-12-05",
            env=self.env(),
        )
        if accept:
            self.accept_review(developer)

    def accept_review(self, developer=DEVELOPER):
        self.payload(
            self.vault_cli(
                "review",
                "open",
                "--sprint",
                SPRINT,
                "--actor",
                ADMIN,
                "--now",
                NOW,
                "--no-send",
                env={"MM_ADMIN_USERS": ADMIN},
            ),
            0,
        )
        self.ok(
            "review",
            "accept",
            "--sprint",
            SPRINT,
            "--admin",
            ADMIN,
            "--developer",
            developer,
            env={"MM_ADMIN_USERS": ADMIN},
        )

    def refresh_consent(self, developer=DEVELOPER):
        """Re-hash an accepted batch after a test mutates the Draft."""
        path = review_commands.review_path(self.vault, SPRINT)
        record = review_commands.load_review(path)
        metadata, _body = self.read_draft(SPRINT, developer)
        for batch in record.get("batches") or []:
            if str(batch.get("developer")) != developer:
                continue
            ids = {
                str(item.get("id"))
                for item in batch.get("tasks") or []
                if item.get("decision") not in ("cancelled", "expired")
            }
            live = [
                task
                for task in metadata.get("tasks") or []
                if str(task.get("id")) in ids and task.get("state") != "cancelled"
            ]
            bundle = plan_engine.consent_bundle(metadata, live)
            batch["plan_version"] = bundle["plan_version"]
            batch["capacity_snapshot_hash"] = bundle["capacity_hash"]
            hashes = {item["id"]: item["hash"] for item in bundle["tasks"]}
            for item in batch.get("tasks") or []:
                if str(item.get("id")) in hashes:
                    item["task_hash"] = hashes[str(item.get("id"))]
        review_commands.save_review(path, record)

    def activate(self, *, jira_sprint_id="7", method="scrum", **overrides):
        sprint = {
            "number": 12,
            "name": SPRINT,
            "goal": "Ship the draft artifact",
            "start_date": START,
            "end_date": END,
            "status": "active",
            "method": method,
            "jira_sprint_id": jira_sprint_id,
        }
        sprint.update(overrides)
        self.write_registry([sprint])

    # ── Invocations ─────────────────────────────────────────────────────────

    def write(self, *extra, env=None):
        return self.vault_cli(
            "tasks", "write", "--sprint", SPRINT, *extra, env=env or self.env()
        )

    def write_ok(self, *extra, env=None):
        payload = self.payload(self.write(*extra, env=env), 0)
        self.assertIs(payload["ok"], True, payload)
        return payload

    def audit(self, *extra, env=None):
        return self.vault_cli(
            "tasks",
            "audit",
            "--sprint",
            SPRINT,
            "--actor",
            ADMIN,
            *extra,
            env=env or {**self.env(), **self.admin_env(ADMIN)},
        )

    def audit_ok(self, *extra, env=None):
        payload = self.payload(self.audit(*extra, env=env), 0)
        self.assertIs(payload["ok"], True, payload)
        return payload

    def result(self, payload, task_id=None):
        wanted = task_id or f"{DEVELOPER}-T1"
        for item in payload["data"]["results"]:
            if str(item["task_id"]) == wanted:
                return item
        raise AssertionError(f"{wanted} not in {payload['data']['results']}")

    def draft(self, developer=DEVELOPER):
        return self.read_draft(SPRINT, developer)[0]

    def task(self, number=1, **overrides):
        return ready_task(developer=DEVELOPER, number=number, **overrides)


class ConfigResolutionTest(CliTestCase):
    """The writer expands the deployment's whole ``${VAR}`` references."""

    def write_config(self, jira):
        (self.root / "config.yaml").write_text(
            yaml.safe_dump(
                {"config_version": 2, "nabat": {"jira": jira}}, sort_keys=False
            ),
            encoding="utf-8",
        )

    def test_a_whole_env_reference_is_resolved_for_the_writer(self):
        self.write_config(
            {
                "project_keys": ["${JIRA_PROJECT_KEY}"],
                "service_username": "${JIRA_SERVICE_USERNAME}",
                "board_id": "${JIRA_BOARD_ID}",
                "board_name": "${JIRA_BOARD_NAME}",
                "board_aliases": "${JIRA_BOARD_ALIASES}",
            }
        )
        env = {
            "JIRA_PROJECT_KEY": "NAB",
            "JIRA_SERVICE_USERNAME": "nabat-service",
            "JIRA_BOARD_ID": "36",
            "JIRA_BOARD_NAME": "NAB-Scrum",
            "JIRA_BOARD_ALIASES": "nabat-scrum=NAB-Scrum",
        }
        with mock.patch.dict(os.environ, env):
            config = writer.load_config(self.vault, self.root / "config.yaml")
        self.assertEqual(config.project_keys, ("NAB",))
        self.assertEqual(config.project, "NAB")
        self.assertEqual(config.service_username, "nabat-service")
        self.assertEqual(config.board_id, "36")
        self.assertEqual(config.board_name, "NAB-Scrum")
        self.assertEqual(config.board_aliases, "nabat-scrum=NAB-Scrum")

    def test_an_unresolved_env_reference_reads_as_absent(self):
        self.write_config(
            {
                "project_keys": ["${MISSING_PROJECT_KEY}"],
                "board_id": "${MISSING_BOARD_ID}",
            }
        )
        with mock.patch.dict(
            os.environ,
            {"MISSING_PROJECT_KEY": "", "MISSING_BOARD_ID": ""},
        ):
            config = writer.load_config(self.vault, self.root / "config.yaml")
        self.assertEqual(config.project_keys, ())
        self.assertIsNone(config.project)
        self.assertIsNone(config.board_id)


class DescriptionTest(WriterHarness):
    def test_a_create_writes_the_marker_estimate_remaining_and_sections_in_order(self):
        self.seed([self.task(hours=6)])
        self.activate()
        payload = self.write_ok()

        self.assertEqual(self.result(payload)["status"], "written")
        create = self.calls("jira_create_issue")[0]["args"]
        self.assertEqual(create["project_key"], "PROJ")
        self.assertEqual(create["issue_type"], "Task")
        lines = create["description"].splitlines()
        self.assertEqual(lines[0], f"Nabat-Draft-ID: {DEVELOPER}-T1")
        self.assertEqual(lines[1], "Nabat-Estimate: 6h")
        self.assertEqual(lines[2], "Nabat-Remaining: 6h")
        self.assertEqual(lines[3], "")
        self.assertEqual(lines[4], "## علت")
        self.assertEqual(lines[5], "A short sprint must not be planned like a long one.")
        self.assertEqual(lines[6], "")
        self.assertEqual(lines[7], "## راه‌حل پیشنهادی")
        self.assertEqual(lines[8], "Derive capacity from the real window.")
        self.assertEqual(lines[9], "")
        self.assertEqual(lines[10], "## معیارهای پذیرش")
        self.assertEqual(lines[11], "- Part 1 works.")

    def test_half_hours_render_with_one_decimal(self):
        self.seed([self.task(hours=4.5)])
        self.activate()
        self.write_ok()
        description = self.calls("jira_create_issue")[0]["args"]["description"]
        self.assertIn("Nabat-Estimate: 4.5h", description)
        self.assertIn("Nabat-Remaining: 4.5h", description)
        self.assertNotIn("4.50", description)

    def test_a_create_sends_no_story_points_or_worklog_fields(self):
        self.seed([self.task(hours=6)])
        self.activate()
        self.write_ok()
        create = self.calls("jira_create_issue")[0]["args"]
        self.assertEqual(
            set(create),
            {
                "project_key",
                "summary",
                "description",
                "issue_type",
                "assignee",
                "reporter",
            },
        )

    def test_a_reporter_login_is_sent_as_a_bare_login_on_create_only(self):
        self.seed([self.task(creator=DEVELOPER)])
        self.activate()
        self.write_ok()
        create = self.calls("jira_create_issue")[0]["args"]
        self.assertEqual(create["reporter"], "jane.doe")
        self.assertEqual(self.calls("jira_update_issue"), [])


class ReporterTest(WriterHarness):
    def test_the_creator_login_is_the_first_reporter_source(self):
        self.seed([self.task(creator=DEVELOPER)])
        self.activate()
        self.write_ok()
        jira = self.draft()["tasks"][0]["jira"]
        self.assertEqual(jira["reporter"], "jane.doe")
        self.assertEqual(jira["reporter_source"], "creator")

    def test_the_service_login_is_the_fallback_reporter(self):
        self.seed([self.task(creator="ghost.user")])
        self.activate()
        payload = self.write_ok()
        self.assertEqual(self.result(payload)["status"], "written")
        self.assertEqual(self.calls("jira_create_issue")[0]["args"]["reporter"], "nabat-service")
        jira = self.draft()["tasks"][0]["jira"]
        self.assertEqual(jira["reporter_source"], "service")

    def test_no_reporter_login_blocks_before_any_create(self):
        self.write_root_config(service=None)
        self.seed([self.task(creator="ghost.user")])
        self.activate()
        payload = self.write_ok()
        self.assertEqual(self.result(payload)["status"], "blocked")
        self.assertEqual(self.result(payload)["gate_reason"], "reporter_missing")
        self.assertEqual(self.calls("jira_create_issue"), [])
        self.assertEqual(self.draft()["tasks"][0]["jira"]["write_status"], "blocked")


class PreflightTest(WriterHarness):
    def test_more_than_one_project_blocks_without_a_call(self):
        self.write_root_config(project_keys=("PROJ", "OTHER"))
        self.seed([self.task()])
        self.activate()
        payload = self.write_ok()
        self.assertEqual(self.result(payload)["gate_reason"], "multi_project")
        self.assertEqual(self.calls(), [])

    def test_a_missing_project_key_blocks(self):
        self.write_root_config(project_keys=())
        self.seed([self.task()])
        self.activate()
        payload = self.write_ok()
        self.assertEqual(self.result(payload)["gate_reason"], "multi_project")

    def test_an_unknown_jira_assignee_blocks(self):
        self.seed([self.task()])
        self.activate()
        self.write_team_mapping(
            [
                {
                    "name": "John Smith",
                    "jira_username": "john.smith",
                    "mattermost_username": OTHER,
                }
            ]
        )
        payload = self.write_ok()
        self.assertEqual(self.result(payload)["gate_reason"], "unknown_assignee")
        self.assertEqual(self.calls("jira_create_issue"), [])

    def test_an_invalid_hours_value_blocks(self):
        self.seed([self.task(hours=6)])
        self.activate()
        metadata = self.draft()
        metadata["tasks"][0]["hours_needed"] = 7.25
        self.write_draft(SPRINT, DEVELOPER, metadata)
        self.refresh_consent()
        payload = self.write_ok()
        self.assertEqual(self.result(payload)["gate_reason"], "invalid_hours")

    def test_a_title_over_255_characters_blocks(self):
        self.seed([self.task()])
        self.activate()
        metadata = self.draft()
        metadata["tasks"][0]["title"] = "x" * 256
        self.write_draft(SPRINT, DEVELOPER, metadata)
        self.refresh_consent()
        payload = self.write_ok()
        self.assertEqual(self.result(payload)["gate_reason"], "invalid_title")

    def test_a_description_over_30000_characters_blocks_without_truncation(self):
        self.seed([self.task()])
        self.activate()
        metadata = self.draft()
        metadata["tasks"][0]["cause"] = "x" * 30_100
        self.write_draft(SPRINT, DEVELOPER, metadata)
        self.refresh_consent()
        payload = self.write_ok()
        self.assertEqual(self.result(payload)["gate_reason"], "content")
        self.assertEqual(self.calls("jira_create_issue"), [])


class SprintGateTest(WriterHarness):
    def test_a_planned_sprint_gates(self):
        self.seed([self.task()])
        payload = self.write_ok()
        self.assertEqual(self.result(payload)["status"], "gated")
        self.assertEqual(self.result(payload)["gate_reason"], "sprint_not_active")
        self.assertEqual(self.calls("jira_create_issue"), [])

    def test_a_provisional_sprint_is_refused(self):
        self.seed([self.task()])
        payload = self.payload(
            self.vault_cli(
                "tasks", "write", "--sprint", "Sprint-99", env=self.env()
            ),
            2,
        )
        self.assertEqual(payload["code"], "UNKNOWN_SPRINT")

    def test_a_kanban_sprint_gates(self):
        self.seed([self.task()])
        self.activate(method="kanban")
        payload = self.write_ok()
        self.assertEqual(self.result(payload)["gate_reason"], "sprint_not_scrum")

    def test_a_missing_jira_sprint_gates_before_create(self):
        self.seed([self.task()])
        self.activate()
        self.fixture(sprints=[])
        payload = self.write_ok()
        self.assertEqual(self.result(payload)["gate_reason"], "sprint_missing")
        self.assertEqual(self.calls("jira_create_issue"), [])

    def test_a_closed_jira_sprint_gates_before_create(self):
        self.seed([self.task()])
        self.activate()
        self.fixture(sprints=[{"id": "7", "name": SPRINT, "state": "closed"}])
        payload = self.write_ok()
        self.assertEqual(self.result(payload)["gate_reason"], "sprint_closed")
        self.assertEqual(self.calls("jira_create_issue"), [])

    def test_a_pending_migration_gates(self):
        self.seed([self.task()])
        self.activate(jira_migration={"status": "pending"})
        payload = self.write_ok()
        self.assertEqual(self.result(payload)["gate_reason"], "sprint_migration")


class CreateAttachTest(WriterHarness):
    def test_a_create_then_attaches_to_the_active_sprint(self):
        self.seed([self.task()])
        self.activate()
        payload = self.write_ok()
        self.assertEqual(self.result(payload)["status"], "written")
        attach = self.calls("jira_add_issues_to_sprint")
        self.assertEqual(len(attach), 1)
        self.assertEqual(attach[0]["args"]["sprint_id"], "7")
        self.assertEqual(attach[0]["args"]["issue_keys"], ["PROJ-201"])
        task = self.draft()["tasks"][0]
        self.assertEqual(task["state"], "written")
        self.assertEqual(task["jira"]["key"], "PROJ-201")
        self.assertEqual(task["jira"]["sprint_id"], "7")
        self.assertEqual(task["jira"]["write_status"], "written")
        self.assertIsNotNone(task["jira"]["written_at"])
        self.assertIsNone(task["jira"]["pending_action"])

    def test_an_issue_already_in_the_target_sprint_skips_attach(self):
        self.seed([self.task()])
        self.activate()
        self.fixture(
            issues=[self.issue(task_id=f"{DEVELOPER}-T1", sprint="7")]
        )
        payload = self.write_ok()
        self.assertEqual(self.result(payload)["status"], "written")
        self.assertEqual(self.calls("jira_create_issue"), [])
        self.assertEqual(self.calls("jira_add_issues_to_sprint"), [])

    def test_an_issue_in_another_sprint_gates_without_moving_it(self):
        self.seed([self.task()])
        self.activate()
        self.fixture(
            issues=[self.issue(task_id=f"{DEVELOPER}-T1", sprint="8")]
        )
        payload = self.write_ok()
        self.assertEqual(self.result(payload)["status"], "gated")
        self.assertEqual(self.result(payload)["gate_reason"], "wrong_sprint")
        self.assertEqual(self.calls("jira_create_issue"), [])
        self.assertEqual(self.calls("jira_add_issues_to_sprint"), [])
        task = self.draft()["tasks"][0]
        self.assertEqual(task["jira"]["sprint_id"], "8")

    def test_an_attach_failure_is_partial_with_the_key_retained(self):
        self.seed([self.task()])
        self.activate()
        self.fixture(attach_unavailable=True)
        payload = self.write_ok()
        result = self.result(payload)
        self.assertEqual(result["status"], "partial")
        self.assertEqual(result["jira_key"], "PROJ-201")
        task = self.draft()["tasks"][0]
        self.assertEqual(task["state"], "approved")
        self.assertEqual(task["jira"]["write_status"], "partial")
        self.assertEqual(task["jira"]["pending_action"], "attach")
        self.assertEqual(task["jira"]["key"], "PROJ-201")
        self.assertEqual(task["jira"]["sprint_id"], None)

    def test_a_retry_after_partial_attach_retries_only_the_attach(self):
        self.seed([self.task()])
        self.activate()
        self.fixture(attach_unavailable=True)
        self.write_ok()
        self.assertEqual(len(self.calls("jira_create_issue")), 1)

        document = self.fixture_document()
        document["attach_unavailable"] = False
        self.fixture_path.write_text(json.dumps(document), encoding="utf-8")
        payload = self.write_ok()

        self.assertEqual(self.result(payload)["status"], "written")
        self.assertEqual(len(self.calls("jira_create_issue")), 1)
        self.assertEqual(len(self.calls("jira_add_issues_to_sprint")), 1)
        task = self.draft()["tasks"][0]
        self.assertEqual(task["state"], "written")
        self.assertEqual(task["jira"]["write_status"], "written")
        self.assertIsNone(task["jira"]["pending_action"])


class MarkerSearchTest(WriterHarness):
    def test_zero_markers_creates_exactly_one_issue(self):
        self.seed([self.task()])
        self.activate()
        self.write_ok()
        self.assertEqual(len(self.calls("jira_create_issue")), 1)

    def test_one_marker_is_adopted_instead_of_creating(self):
        self.seed([self.task()])
        self.activate()
        self.fixture(issues=[self.issue(task_id=f"{DEVELOPER}-T1")])
        payload = self.write_ok()
        self.assertEqual(self.result(payload)["status"], "written")
        self.assertIs(self.result(payload)["adopted"], True)
        self.assertEqual(self.calls("jira_create_issue"), [])
        self.assertEqual(self.draft()["tasks"][0]["jira"]["key"], "PROJ-100")

    def test_two_markers_are_a_conflict(self):
        self.seed([self.task()])
        self.activate()
        self.fixture(
            issues=[
                self.issue(key="PROJ-100", task_id=f"{DEVELOPER}-T1"),
                self.issue(key="PROJ-101", task_id=f"{DEVELOPER}-T1"),
            ]
        )
        payload = self.write_ok()
        self.assertEqual(self.result(payload)["status"], "blocked")
        self.assertEqual(self.result(payload)["gate_reason"], "conflict")
        self.assertEqual(self.calls("jira_create_issue"), [])

    def test_a_marker_in_another_project_is_a_conflict(self):
        self.seed([self.task()])
        self.activate()
        self.fixture(
            issues=[self.issue(key="OTHER-1", project="OTHER", task_id=f"{DEVELOPER}-T1")]
        )
        payload = self.write_ok()
        self.assertEqual(self.result(payload)["gate_reason"], "conflict")
        self.assertEqual(self.calls("jira_create_issue"), [])

    def test_an_unavailable_search_gates_and_is_never_no_match(self):
        self.seed([self.task()])
        self.activate()
        self.fixture(search_unavailable=True)
        payload = self.write_ok()
        self.assertEqual(self.result(payload)["status"], "gated")
        self.assertEqual(self.result(payload)["gate_reason"], "search_unavailable")
        self.assertEqual(self.calls("jira_create_issue"), [])

    def test_an_unstructured_search_gates(self):
        self.seed([self.task()])
        self.activate()
        self.fixture(search_unstructured=True)
        payload = self.write_ok()
        self.assertEqual(self.result(payload)["gate_reason"], "search_unavailable")
        self.assertEqual(self.calls("jira_create_issue"), [])

    def test_a_key_linked_to_another_draft_task_is_a_hard_collision(self):
        self.seed([self.task(dedup_resolution="update_existing", dedup_resolution_key="PROJ-100")])
        self.activate()
        self.fixture(issues=[self.issue(key="PROJ-100", task_id=f"{DEVELOPER}-T1")])
        self.ok("draft", "init", "--sprint", SPRINT, "--actor", OTHER, env=self.env())
        other, _body = self.read_draft(SPRINT, OTHER)
        foreign = ready_task(developer=OTHER, number=1, state="ready")
        foreign["jira"] = {**foreign["jira"], "key": "PROJ-100", "write_status": "written"}
        other["tasks"] = [foreign]
        self.write_draft(SPRINT, OTHER, other)

        payload = self.write_ok()
        self.assertEqual(self.result(payload)["gate_reason"], "hard_collision")
        self.assertEqual(self.calls("jira_update_issue"), [])


class RecoveryTest(WriterHarness):
    def test_a_crash_before_the_key_was_recorded_adopts_the_marker(self):
        self.seed([self.task()])
        self.activate()
        self.fixture(issues=[self.issue(task_id=f"{DEVELOPER}-T1")])
        payload = self.write_ok()
        self.assertEqual(self.result(payload)["status"], "written")
        self.assertEqual(self.calls("jira_create_issue"), [])
        self.assertEqual(self.draft()["tasks"][0]["jira"]["key"], "PROJ-100")

    def test_a_stale_writing_state_is_reset_and_written(self):
        self.seed([self.task()])
        self.activate()
        metadata = self.draft()
        task = metadata["tasks"][0]
        task["state"] = "writing"
        task["updated_at"] = "2020-01-01T00:00:00+00:00"
        task["jira"]["write_status"] = "writing"
        self.write_draft(SPRINT, DEVELOPER, metadata)

        payload = self.write_ok()
        self.assertEqual(self.result(payload)["status"], "written")
        task = self.draft()["tasks"][0]
        self.assertEqual(task["state"], "written")
        actions = [entry["action"] for entry in self.draft()["audit"]]
        self.assertIn("jira.write.recovered", actions)

    def test_a_dry_run_reads_and_plans_but_writes_nothing(self):
        self.seed([self.task()])
        self.activate()
        before = self.draft()
        payload = self.write_ok("--dry-run")
        result = self.result(payload)
        self.assertEqual(payload["code"], "DRY_RUN")
        self.assertEqual(result["status"], "dry_run")
        calls = [call["call"] for call in result["planned_calls"]]
        self.assertIn("jira_create_issue", calls)
        self.assertIn("jira_add_issues_to_sprint", calls)
        self.assertEqual(self.calls("jira_create_issue"), [])
        self.assertEqual(self.calls("jira_add_issues_to_sprint"), [])
        after = self.draft()
        self.assertEqual(after["tasks"][0]["jira"], before["tasks"][0]["jira"])
        self.assertEqual(after["revision"], before["revision"])
        self.assertFalse((self.sprint_root / SPRINT / "00_Sprint_Overview.md").exists())


class ReadBackTest(WriterHarness):
    def test_a_read_back_success_verifies_key_summary_assignee_and_reporter(self):
        self.seed([self.task()])
        self.activate()
        payload = self.write_ok()
        self.assertIs(self.result(payload)["verified"], True)
        self.assertEqual(len(self.calls("jira_get_issue")), 2)

    def test_a_summary_mismatch_corrects_only_the_summary(self):
        self.seed([self.task()])
        self.activate()
        self.fixture(
            readback={"summary": "Stale provider title"},
            readback_after=1,
            readback_once=True,
        )
        payload = self.write_ok()
        self.assertEqual(self.result(payload)["status"], "written")
        updates = self.calls("jira_update_issue")
        self.assertEqual(len(updates), 1)
        self.assertEqual(set(updates[0]["args"]["fields"]), {"summary"})
        self.assertEqual(updates[0]["args"]["fields"]["summary"], "Ship part 1")

    def test_a_reporter_mismatch_is_partial_because_it_cannot_be_updated(self):
        self.seed([self.task()])
        self.activate()
        self.fixture(
            readback={"reporter": "someone.else", "summary": "Stale title"},
            readback_after=1,
            readback_once=True,
        )
        payload = self.write_ok()
        self.assertEqual(self.result(payload)["status"], "partial")
        self.assertEqual(self.draft()["tasks"][0]["jira"]["pending_action"], "verify")
        self.assertEqual(self.calls("jira_create_issue")[0]["args"]["reporter"], "jane.doe")
        updates = self.calls("jira_update_issue")
        self.assertEqual([call["args"]["fields"] for call in updates], [{"summary": "Ship part 1"}])
        self.assertEqual(
            [
                call
                for call in updates
                if "reporter" in call["args"]["fields"]
            ],
            [],
        )

    def test_a_transient_read_failure_sets_verification_pending(self):
        self.seed([self.task()])
        self.activate()
        metadata = self.draft()
        task = metadata["tasks"][0]
        task["jira"].update(
            {"key": "PROJ-100", "write_status": "partial", "pending_action": "verify"}
        )
        self.write_draft(SPRINT, DEVELOPER, metadata)
        self.fixture(
            issues=[self.issue(task_id=f"{DEVELOPER}-T1", sprint="7")],
            get_fail_times=1,
        )
        payload = self.write_ok()
        self.assertEqual(self.result(payload)["status"], "verification_pending")
        task = self.draft()["tasks"][0]
        self.assertEqual(task["jira"]["write_status"], "verification_pending")
        self.assertEqual(task["jira"]["pending_action"], "verify")
        self.assertEqual(self.calls("jira_create_issue"), [])


class ConsentAndDedupTest(WriterHarness):
    def test_a_stale_consent_bundle_refuses_the_write(self):
        self.seed([self.task()])
        self.activate()
        metadata = self.draft()
        metadata["tasks"][0]["title"] = "A materially different title"
        self.write_draft(SPRINT, DEVELOPER, metadata)
        payload = self.write_ok()
        self.assertEqual(self.result(payload)["status"], "blocked")
        self.assertEqual(self.result(payload)["gate_reason"], "consent_stale")
        self.assertEqual(self.calls(), [])

    def test_unsettled_dedup_refuses_the_write(self):
        self.seed([self.task()])
        self.activate()
        metadata = self.draft()
        metadata["tasks"][0]["dedup_status"] = "needs_clarification"
        metadata["tasks"][0]["dedup_reason"] = "candidate"
        self.write_draft(SPRINT, DEVELOPER, metadata)
        self.refresh_consent()
        payload = self.write_ok()
        self.assertEqual(self.result(payload)["gate_reason"], "dedup_unresolved")
        self.assertEqual(self.calls(), [])

    def test_a_dedup_cancel_never_reaches_the_writer(self):
        self.seed([self.task()])
        self.activate()
        metadata = self.draft()
        metadata["tasks"][0]["dedup_resolution"] = "cancel"
        self.write_draft(SPRINT, DEVELOPER, metadata)
        self.refresh_consent()
        payload = self.write_ok()
        self.assertEqual(self.result(payload)["gate_reason"], "dedup_cancel")


class OverviewAndAuditTest(WriterHarness):
    def carried_task(self):
        task = ready_task(
            developer=DEVELOPER,
            number=1,
            origin="carried",
            phase="carryover",
        )
        task["carry"] = {
            **task["carry"],
            "from_sprint": "Sprint-11",
            "kind": "valid",
            "last_known_remaining": 6,
        }
        return task

    def test_a_successful_write_updates_the_overview_key_cell(self):
        self.seed([self.carried_task()])
        self.activate()
        self.write_text(
            f"01_Sprints/{SPRINT}/00_Sprint_Overview.md",
            "\n".join(
                [
                    f"# {SPRINT}",
                    "",
                    "| # | Key | Title | Assignee | Hours | Status |",
                    "|---|-----|-------|----------|-------|--------|",
                    f"| 1 |  | Ship part 1 | {DEVELOPER} | 6 | To Do |",
                    "",
                ]
            ),
        )
        self.write_ok()
        overview = (self.sprint_root / SPRINT / "00_Sprint_Overview.md").read_text(
            encoding="utf-8"
        )
        self.assertIn("| 1 | PROJ-201 | Ship part 1 |", overview)
        self.assertEqual(self.draft()["tasks"][0]["jira"]["overview_sync"], "done")

    def test_an_adhoc_task_appends_a_row(self):
        task = ready_task(
            developer=DEVELOPER, number=1, origin="ad-hoc", phase="mid-sprint"
        )
        self.seed([task])
        self.activate()
        self.write_text(
            f"01_Sprints/{SPRINT}/00_Sprint_Overview.md",
            "\n".join(
                [
                    f"# {SPRINT}",
                    "",
                    "| # | Key | Title | Assignee | Hours | Status |",
                    "|---|-----|-------|----------|-------|--------|",
                    "| 1 | PROJ-1 | Something else | john.smith | 3 | To Do |",
                    "",
                ]
            ),
        )
        self.write_ok()
        overview = (self.sprint_root / SPRINT / "00_Sprint_Overview.md").read_text(
            encoding="utf-8"
        )
        self.assertIn("| 2 | PROJ-201 | Ship part 1 |", overview)

    def test_the_audit_carries_enum_only_payloads(self):
        self.seed([self.task()])
        self.activate()
        self.write_ok()
        entries = [
            entry
            for entry in self.draft()["audit"]
            if str(entry.get("action", "")).startswith("jira.write.")
        ]
        actions = [entry["action"] for entry in entries]
        self.assertIn("jira.write.started", actions)
        self.assertIn("jira.write.succeeded", actions)
        for entry in entries:
            self.assertNotIn("Ship part", entry["detail"] or "")
            self.assertNotIn("A short sprint", entry["detail"] or "")
            self.assertIn("task_id=", entry["detail"])

    def test_a_recorded_jira_key_does_not_invalidate_the_plan_version(self):
        self.seed([self.task()])
        self.activate()
        before = self.ok(
            "plan", "show", "--sprint", SPRINT, "--developer", DEVELOPER, "--actor", DEVELOPER
        )
        self.write_ok()
        after = self.ok(
            "plan", "show", "--sprint", SPRINT, "--developer", DEVELOPER, "--actor", DEVELOPER
        )
        self.assertEqual(before["data"]["plan_version"], after["data"]["plan_version"])


class LateAndShowTest(WriterHarness):
    def test_late_consent_is_recorded_on_the_draft(self):
        self.seed([self.task()])
        self.activate()
        payload = self.write_ok("--late")
        self.assertIs(payload["data"]["late"], True)
        self.assertIs(self.draft()["review"]["late_consent"], True)

    def test_tasks_show_reads_without_writing(self):
        self.seed([self.task()])
        self.activate()
        payload = self.ok("tasks", "show", "--sprint", SPRINT)
        self.assertEqual(payload["data"]["sprint"], SPRINT)
        self.assertEqual(payload["data"]["developers"][0]["tasks"][0]["state"], "approved")
        self.assertEqual(self.calls(), [])


class OrderingAndIsolationTest(WriterHarness):
    def test_tasks_are_written_in_numeric_id_order(self):
        first = self.task(number=1)
        second = self.task(number=2)
        self.seed([second, first])
        self.activate()
        self.write_ok()
        summaries = [call["args"]["summary"] for call in self.calls("jira_create_issue")]
        self.assertEqual(summaries, ["Ship part 1", "Ship part 2"])

    def test_one_refusal_does_not_block_the_other_task(self):
        first = self.task(number=1)
        second = self.task(number=2)
        self.seed([first, second])
        self.activate()
        self.fixture(
            issues=[
                self.issue(key="PROJ-100", task_id=f"{DEVELOPER}-T1"),
                self.issue(key="PROJ-101", task_id=f"{DEVELOPER}-T1"),
            ]
        )
        payload = self.write_ok()
        statuses = {
            item["task_id"]: item["status"] for item in payload["data"]["results"]
        }
        self.assertEqual(statuses[f"{DEVELOPER}-T1"], "blocked")
        self.assertEqual(statuses[f"{DEVELOPER}-T2"], "written")


class CutoverWriteTest(WriterHarness):
    def test_a_sprint_below_the_cutover_is_skipped(self):
        self.seed([self.task()])
        self.activate()
        self.feature_mode("live", cutover=13)

        payload = self.write_ok()

        self.assertEqual(payload["data"]["skipped"]["reason"], "below_cutover")
        self.assertEqual(payload["data"]["counts"]["written"], 0)
        self.assertEqual(payload["data"]["results"], [])
        self.assertEqual(self.calls("jira_create_issue"), [])
        self.assertEqual(self.draft()["tasks"][0]["state"], "approved")

    def test_a_sprint_at_the_cutover_is_written(self):
        self.seed([self.task()])
        self.activate()
        self.feature_mode("live", cutover=12)

        payload = self.write_ok()

        self.assertNotIn("skipped", payload["data"])
        self.assertEqual(payload["data"]["counts"]["written"], 1)
        self.assertEqual(len(self.calls("jira_create_issue")), 1)

    def test_a_sprint_above_the_cutover_is_written(self):
        self.seed([self.task()])
        self.activate()
        self.feature_mode("live", cutover=11)

        payload = self.write_ok()

        self.assertEqual(payload["data"]["counts"]["written"], 1)
        self.assertEqual(len(self.calls("jira_create_issue")), 1)


class UpdateExistingTest(WriterHarness):
    def test_an_update_appends_the_managed_block_below_human_text(self):
        task = self.task(
            dedup_resolution="update_existing", dedup_resolution_key="PROJ-100"
        )
        self.seed([task])
        self.activate()
        self.fixture(
            issues=[
                self.issue(
                    key="PROJ-100",
                    description=(
                        "Human note above the block.\n\n"
                        f"Nabat-Draft-ID: {DEVELOPER}-T1\n"
                        "Nabat-Estimate: 6h\nNabat-Remaining: 6h\n\n"
                        "## Cause\nold\n\n## Proposed Solution\nold\n\n"
                        "## Acceptance Criteria\n- old"
                    ),
                )
            ]
        )
        payload = self.write_ok()
        self.assertEqual(self.result(payload)["status"], "written")
        self.assertEqual(self.calls("jira_create_issue"), [])
        update = self.calls("jira_update_issue")[0]["args"]
        self.assertEqual(update["issue_key"], "PROJ-100")
        description = update["fields"]["description"]
        self.assertTrue(description.startswith("Human note above the block."))
        self.assertIn("## علت\nA short sprint must not be planned like a long one.", description)
        self.assertEqual(description.count("Nabat-Draft-ID:"), 1)
        self.assertEqual(len(self.calls("jira_add_issues_to_sprint")), 1)


class PartialDeliverableTest(WriterHarness):
    def test_an_overview_failure_keeps_the_task_written_and_flags_the_sync(self):
        self.seed([self.task()])
        self.activate()
        (self.sprint_root / SPRINT / "00_Sprint_Overview.md").mkdir()
        payload = self.write_ok()
        self.assertEqual(self.result(payload)["status"], "written")
        task = self.draft()["tasks"][0]
        self.assertEqual(task["state"], "written")
        self.assertEqual(task["jira"]["overview_sync"], "pending")
        self.assertTrue(any("نمای کلی" in warning for warning in payload["warnings"]))


class TransportShapeTest(unittest.TestCase):
    def test_the_create_call_sends_the_reporter_only_through_additional_fields(self):
        from tasklib.transports.jira_write import JiraWriteTransport

        class Recorder(JiraWriteTransport):
            def __init__(self):
                self.calls = []

            def _call_tool(self, name, arguments):
                self.calls.append((name, arguments))
                return {"key": "PROJ-9", "fields": {}}

        transport = Recorder()
        transport.create_issue(
            project_key="PROJ",
            summary="Summary",
            description="Description",
            assignee="jane.doe",
            reporter="alice.admin",
        )
        name, arguments = transport.calls[0]
        self.assertEqual(name, "jira_create_issue")
        self.assertEqual(
            json.loads(arguments["additional_fields"]),
            {"reporter": {"name": "alice.admin"}},
        )
        self.assertNotIn("reporter", arguments)
        self.assertNotIn("sprint", arguments)
        self.assertEqual(arguments["issue_type"], "Task")


class McpShapeTransport:
    """Answer like the Jira MCP server, not like the raw REST API.

    ``jira_create_issue`` nests the created issue under ``issue`` and
    ``jira_get_issue`` returns a flat issue object with no ``fields`` wrapper.
    """

    def __init__(self, inner):
        self.inner = inner

    def create_issue(self, **arguments):
        issue = self.inner.create_issue(**arguments)
        return {"message": "Issue created successfully", "issue": issue}

    def get_issue(self, key):
        issue = self.inner.get_issue(key)
        flat = {"key": issue.get("key"), "id": issue.get("id")}
        flat.update(issue.get("fields") or {})
        return flat

    def __getattr__(self, name):
        return getattr(self.inner, name)


class McpResponseShapeTest(WriterHarness):
    """The create key nests; the get_issue document is flat."""

    def test_a_nested_create_and_a_flat_read_back_are_written_and_verified(self):
        from tasklib.transports.fixture import FixtureWriteTransport

        self.seed([self.task()])
        self.activate()
        metadata, _body = self.read_draft(SPRINT, DEVELOPER)
        context = writer.sprint_context(self.vault, SPRINT)
        config = writer.load_config(self.vault)
        record = review_commands.load_review(
            review_commands.review_path(self.vault, SPRINT)
        )

        result = writer.write_task(
            vault=self.vault,
            sprint=context,
            config=config,
            metadata=metadata,
            task=metadata["tasks"][0],
            record=record,
            transport=McpShapeTransport(FixtureWriteTransport(self.fixture_path)),
            dry_run=False,
        )

        self.assertEqual(result.status, "written")
        self.assertIs(result.verified, True)
        self.assertEqual(result.jira_key, "PROJ-201")
        self.assertEqual(len(self.calls("jira_create_issue")), 1)
        self.assertEqual(
            self.calls("jira_add_issues_to_sprint")[0]["args"]["issue_keys"],
            ["PROJ-201"],
        )

    def test_a_create_response_with_a_nested_key_is_not_missing_key(self):
        document = {
            "message": "Issue created successfully",
            "issue": {"key": "NAB-480", "id": "480"},
        }
        self.assertEqual(writer.issue_key(document), "NAB-480")
        self.assertIsNone(
            writer.failure_from_document(document, "jira_create_issue", expect="key")
        )

    def test_a_create_response_without_any_key_still_reports_missing_key(self):
        document = {"message": "Issue created successfully", "issue": {"id": "480"}}
        self.assertIsNone(writer.issue_key(document))
        failure = writer.failure_from_document(
            document, "jira_create_issue", expect="key"
        )
        self.assertIsNotNone(failure)
        self.assertEqual(failure.error_class, writer.UNKNOWN)
        self.assertEqual(failure.reason, "missing_key")

    def test_a_flat_get_issue_is_read_without_the_fields_wrapper(self):
        issue = {
            "key": "NAB-480",
            "summary": "Ship part 1",
            "description": "Nabat-Draft-ID: jane.doe-T1",
            "assignee": {"name": "jane.doe"},
            "reporter": {"name": "alice.admin"},
            "status": {"name": "To Do"},
        }
        self.assertEqual(writer.issue_summary(issue), "Ship part 1")
        self.assertEqual(
            writer.issue_description(issue), "Nabat-Draft-ID: jane.doe-T1"
        )
        self.assertEqual(writer.issue_assignee(issue), "jane.doe")
        self.assertEqual(writer.issue_reporter(issue), "alice.admin")
        self.assertEqual(writer.issue_status(issue), "To Do")

    def test_the_fields_wrapper_still_wins_when_both_shapes_appear(self):
        issue = {"key": "NAB-1", "summary": "flat", "fields": {"summary": "wrapped"}}
        self.assertEqual(writer.issue_summary(issue), "wrapped")


class AuditTest(WriterHarness):
    def test_audit_reports_consent_marker_and_write_state(self):
        self.seed([self.task(hours=6)])
        self.activate()
        self.write_ok()

        payload = self.audit_ok()
        rows = payload["data"]["tasks"]
        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertEqual(row["task_id"], f"{DEVELOPER}-T1")
        self.assertEqual(row["draft_state"], "written")
        self.assertIsNotNone(row["plan_version"])
        self.assertIs(row["consent_match"], True)
        self.assertEqual(row["jira_key"], "PROJ-201")
        self.assertIs(row["marker_match"], True)
        self.assertEqual(row["write_status"], "written")
        self.assertIsNone(row["last_error"])
        self.assertEqual(payload["data"]["counts"]["consent_mismatch"], 0)
        self.assertEqual(payload["data"]["counts"]["marker_mismatch"], 0)

    def test_audit_reports_a_marker_mismatch(self):
        self.seed([self.task(hours=6)])
        self.activate()
        self.write_ok()
        document = self.fixture_document()
        document["issues"][0]["fields"]["description"] = "Nabat-Draft-ID: someone.else-T9"
        self.fixture_path.write_text(json.dumps(document), encoding="utf-8")

        payload = self.audit_ok()

        row = payload["data"]["tasks"][0]
        self.assertIs(row["marker_match"], False)
        self.assertEqual(payload["data"]["counts"]["marker_mismatch"], 1)

    def test_since_filters_by_task_or_audit_timestamp(self):
        self.seed([self.task(hours=6)])
        self.activate()
        self.write_ok()

        included = self.audit_ok("--since", "2000-01-01")
        self.assertEqual(len(included["data"]["tasks"]), 1)

        excluded = self.audit_ok("--since", "2999-01-01")
        self.assertEqual(excluded["data"]["tasks"], [])
