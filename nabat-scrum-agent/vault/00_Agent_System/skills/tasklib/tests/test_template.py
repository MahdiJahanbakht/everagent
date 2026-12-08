"""Admin template ingestion and per-assignee confirmation, through the CLI.

Every assertion is about the JSON envelope, the exit code, the buffer file, or
the Drafts the helper writes. The admin pastes one chunk per turn; the helper
acknowledges chunks until an explicit completion signal, then fans complete
blocks out into each assignee's Draft. Seeded tasks stay ``drafting`` until the
assignee confirms them.
"""

from __future__ import annotations

import json
import subprocess
import sys

import yaml

from .support import CLI, CliTestCase

SPRINT = "Sprint-12"
ADMIN = "alice.admin"
JANE = "jane.doe"
JOHN = "john.smith"


def task_block(
    title="Add SSO callback validation",
    assignee=JANE,
    cause="The SSO callback accepts unsigned state and can be replayed.",
    solution="Validate state and nonce, reject replays, and add tests.",
    criteria=("State and nonce are validated on every callback.", "Replays are rejected."),
    hours="6",
    *,
    include_title=True,
    include_assignee=True,
    include_cause=True,
    include_solution=True,
    include_criteria=True,
    include_hours=True,
):
    heading = f"### Task: {title}" if include_title else "### Task:"
    lines = [heading]
    if include_assignee:
        lines.append(f"- **Assignee:** {assignee}")
    if include_cause:
        lines.append(f"- **Cause:** {cause}")
    if include_solution:
        lines.append(f"- **Proposed Solution:** {solution}")
    if include_criteria:
        lines.append("- **Acceptance Criteria:**")
        lines.extend(f"  - [ ] {item}" for item in criteria)
    if include_hours:
        lines.append(f"- **Hours Needed:** {hours}")
    return "\n".join(lines)


def template(*blocks, notes=False):
    text = "## Sprint Name\n\nSprint-12\n\n## Tasks\n\n" + "\n\n---\n\n".join(blocks)
    if notes:
        text += "\n\n## Risks & Dependencies\n\n-\n\n## Notes\n"
    return text


class TemplateTestCase(CliTestCase):
    def setUp(self):
        super().setUp()
        self.write_team_mapping()
        self.write_registry()
        self.make_live()

    # ── CLI turn helpers ────────────────────────────────────────────────────

    def ingest(self, chunk, *, sprint=SPRINT, admin=ADMIN, dry_run=False, env=None):
        args = [
            "template",
            "ingest",
            "--sprint",
            sprint,
            "--admin",
            admin,
            "--chunk",
            chunk,
        ]
        if dry_run:
            args.append("--dry-run")
        return self.vault_cli(*args, env=env or self.admin_env(ADMIN))

    def ingest_ok(self, chunk, **kwargs) -> dict:
        payload = self.payload(self.ingest(chunk, **kwargs), 0)
        self.assertIs(payload["ok"], True, payload)
        return payload

    def ingest_fail(self, code, chunk, *, exit_code=2, **kwargs) -> dict:
        payload = self.payload(self.ingest(chunk, **kwargs), exit_code)
        self.assertIs(payload["ok"], False, payload)
        self.assertEqual(payload["code"], code, payload)
        return payload

    def status(self, sprint=SPRINT) -> dict:
        payload = self.payload(
            self.vault_cli("template", "status", "--sprint", sprint), 0
        )
        self.assertIs(payload["ok"], True, payload)
        return payload

    def reset(self, *, sprint=SPRINT, admin=ADMIN, dry_run=False, env=None):
        args = ["template", "reset", "--sprint", sprint, "--admin", admin]
        if dry_run:
            args.append("--dry-run")
        return self.vault_cli(*args, env=env or self.admin_env(ADMIN))

    def confirm(self, task_id, *, developer=JANE, actor=None, dry_run=False, env=None):
        args = [
            "task",
            "confirm",
            "--sprint",
            SPRINT,
            "--developer",
            developer,
            "--task-id",
            task_id,
        ]
        args += ["--actor", actor or developer]
        if dry_run:
            args.append("--dry-run")
        return self.vault_cli(*args, env=env)

    def confirm_ok(self, task_id, **kwargs) -> dict:
        payload = self.payload(self.confirm(task_id, **kwargs), 0)
        self.assertIs(payload["ok"], True, payload)
        return payload

    def confirm_fail(self, code, task_id, *, exit_code=2, **kwargs) -> dict:
        payload = self.payload(self.confirm(task_id, **kwargs), exit_code)
        self.assertIs(payload["ok"], False, payload)
        self.assertEqual(payload["code"], code, payload)
        return payload

    def request_change(self, task_id, note, *, developer=JANE, actor=None):
        return self.vault_cli(
            "task",
            "request-change",
            "--sprint",
            SPRINT,
            "--developer",
            developer,
            "--task-id",
            task_id,
            "--note",
            note,
            "--actor",
            actor or developer,
        )

    # ── Inspection ─────────────────────────────────────────────────────────

    def buffer_path(self, sprint=SPRINT):
        return self.sprint_root / sprint / "planning" / "template-ingest.yaml"

    def buffer(self, sprint=SPRINT) -> dict:
        return yaml.safe_load(self.buffer_path(sprint).read_text(encoding="utf-8"))

    def metadata(self, developer=JANE, sprint=SPRINT) -> dict:
        return self.read_draft(sprint, developer)[0]

    def tasks(self, developer=JANE, sprint=SPRINT) -> list[dict]:
        path = self.draft_path(sprint, developer)
        if not path.exists():
            return []
        return self.metadata(developer, sprint)["tasks"]

    def task(self, task_id="jane.doe-T1", developer=JANE) -> dict:
        for item in self.tasks(developer):
            if item["id"] == task_id:
                return item
        self.fail(f"task {task_id!r} not found in {developer}'s Draft")

    def pending(self, developer=JANE) -> dict | None:
        payload = self.payload(
            self.vault_cli(
                "pending",
                "show",
                "--sprint",
                SPRINT,
                "--developer",
                developer,
                "--actor",
                developer,
            ),
            0,
        )
        return payload["data"]["pending"]

    def answer(self, value, *, developer=JANE, confirm=True) -> dict:
        args = [
            "pending",
            "answer",
            "--sprint",
            SPRINT,
            "--developer",
            developer,
            "--actor",
            developer,
            "--value",
            value,
        ]
        if confirm:
            args.append("--confirm")
        payload = self.payload(self.vault_cli(*args), 0)
        self.assertIs(payload["ok"], True, payload)
        return payload

    def ready_block(self, **overrides):
        return task_block(**overrides) + "\n\nEND OF PLAN"


class SplitTemplateTest(TemplateTestCase):
    def test_a_split_template_is_acknowledged_but_not_parsed_until_the_end_marker(self):
        first, second = task_block().split("\n- **Proposed Solution:", 1)
        payload = self.ingest_ok(first)

        self.assertEqual(payload["data"]["status"], "collecting")
        self.assertIs(payload["data"]["acknowledged"], True)
        self.assertIsNone(payload["data"]["completion_signal"])
        self.assertEqual(payload["data"]["result"]["created"], [])
        self.assertFalse(self.draft_path(SPRINT, JANE).exists())
        self.assertEqual(self.status()["data"]["status"], "collecting")

        payload = self.ingest_ok("- **Proposed Solution:" + second + "\n\nEND OF PLAN")

        self.assertEqual(payload["data"]["status"], "ingested")
        self.assertEqual(payload["data"]["completion_signal"], "END OF PLAN")
        self.assertEqual(len(payload["data"]["result"]["created"]), 1)
        self.assertEqual(payload["data"]["result"]["created"][0]["state"], "drafting")
        self.assertTrue(self.draft_path(SPRINT, JANE).is_file())
        self.assertEqual(
            [task["title"] for task in self.tasks()], ["Add SSO callback validation"]
        )

    def test_done_completes_the_plan(self):
        payload = self.ingest_ok(task_block() + "\n\nDONE\n")
        self.assertEqual(payload["data"]["status"], "ingested", payload)
        self.assertEqual(payload["data"]["completion_signal"], "DONE")
        self.assertEqual(len(payload["data"]["result"]["created"]), 1)

    def test_the_final_notes_section_completes_the_plan(self):
        payload = self.ingest_ok(template(task_block(), notes=True))
        self.assertEqual(payload["data"]["status"], "ingested", payload)
        self.assertEqual(payload["data"]["completion_signal"], "## Notes")
        self.assertEqual(len(payload["data"]["result"]["created"]), 1)

    def test_a_repeated_chunk_is_acknowledged_and_creates_no_duplicate(self):
        chunk = task_block()
        first = self.ingest_ok(chunk)
        second = self.ingest_ok(chunk)

        self.assertIs(first["data"]["duplicate_chunk"], False)
        self.assertIs(second["data"]["duplicate_chunk"], True)
        self.assertEqual(first["data"]["chunk_count"], 1)
        self.assertEqual(second["data"]["chunk_count"], 1)
        self.assertFalse(self.draft_path(SPRINT, JANE).exists())

        payload = self.ingest_ok("END OF PLAN")
        self.assertEqual(len(payload["data"]["result"]["created"]), 1)
        self.assertEqual(len(self.tasks()), 1)

    def test_the_buffer_survives_a_restart_between_processes(self):
        self.ingest_ok(task_block())

        stored = self.buffer()
        self.assertEqual(stored["status"], "collecting")
        self.assertEqual(stored["admin"], ADMIN)
        self.assertEqual(len(stored["chunks"]), 1)
        self.assertEqual(stored["chunks"][0]["by"], ADMIN)

        payload = self.ingest_ok("END OF PLAN")
        self.assertEqual(payload["data"]["status"], "ingested")
        self.assertEqual(self.status()["data"]["status"], "ingested")


class MalformedTemplateTest(TemplateTestCase):
    def test_complete_blocks_are_created_even_when_one_block_is_malformed(self):
        payload = self.ingest_ok(
            template(
                task_block(title="Good one"),
                task_block(include_title=False),
                task_block(title="Second good", assignee=JOHN, hours="4"),
            )
            + "\n\nEND OF PLAN"
        )

        created = payload["data"]["result"]["created"]
        self.assertEqual([entry["title"] for entry in created], ["Good one", "Second good"])
        self.assertEqual([entry["assignee"] for entry in created], [JANE, JOHN])
        errors = payload["data"]["result"]["errors"]
        self.assertEqual(len(errors), 1)
        self.assertEqual(errors[0]["code"], "MISSING_TITLE")
        self.assertEqual(errors[0]["block"], 2)
        self.assertEqual(len(self.tasks(JANE)), 1)
        self.assertEqual(len(self.tasks(JOHN)), 1)

    def test_an_unknown_assignee_is_reported_and_creates_no_draft(self):
        payload = self.ingest_ok(
            template(
                task_block(title="Known", assignee=JANE),
                task_block(title="Orphan", assignee="stranger"),
            )
            + "\n\nEND OF PLAN"
        )

        created = payload["data"]["result"]["created"]
        self.assertEqual([entry["title"] for entry in created], ["Known"])
        errors = payload["data"]["result"]["errors"]
        self.assertEqual(errors[0]["code"], "UNKNOWN_ASSIGNEE")
        self.assertEqual(errors[0]["assignee"], "stranger")
        self.assertFalse(self.draft_path(SPRINT, "stranger").exists())
        self.assertEqual(self.status()["data"]["result"]["errors"], errors)

    def test_a_missing_assignee_is_reported_and_creates_no_draft(self):
        payload = self.ingest_ok(
            task_block(title="No owner", include_assignee=False) + "\n\nEND OF PLAN"
        )

        self.assertEqual(payload["data"]["result"]["created"], [])
        self.assertEqual(payload["data"]["result"]["errors"][0]["code"], "MISSING_ASSIGNEE")
        self.assertFalse(self.draft_path(SPRINT, JANE).exists())


class SeededTaskTest(TemplateTestCase):
    def test_a_seeded_task_stays_drafting_until_the_assignee_confirms(self):
        payload = self.ingest_ok(self.ready_block())
        created = payload["data"]["result"]["created"][0]

        self.assertEqual(created["state"], "drafting")
        task = self.task(created["task_id"])
        self.assertEqual(task["state"], "drafting")
        self.assertEqual(task["origin"], "manager-assigned")
        self.assertIs(task["self_consented"], True)
        self.assertEqual(task["consent_source"], "self_consent")
        self.assertEqual(task["assignee_confirmation"], {"state": "pending", "at": None, "note": None})
        self.assertEqual(task["creator"], ADMIN)
        self.assertEqual(task["assignee"], JANE)
        self.assertEqual(self.metadata()["state"], "drafting")
        self.assertEqual(self.metadata()["planned_hours"], 6)

        confirmations = payload["data"]["result"]["confirmations"]
        self.assertEqual(confirmations[0]["developer"], JANE)
        self.assertEqual(confirmations[0]["tasks"], [created["task_id"]])

        confirmed = self.confirm_ok(created["task_id"])
        self.assertEqual(confirmed["data"]["task"]["state"], "ready")
        task = self.task(created["task_id"])
        self.assertEqual(task["state"], "ready")
        self.assertEqual(task["assignee_confirmation"]["state"], "confirmed")
        self.assertTrue(task["assignee_confirmation"]["at"])
        actions = [entry["action"] for entry in self.metadata()["audit"]]
        self.assertIn("task.assignee_confirmed", actions)
        self.assertIn("task.ready", actions)
        self.assertEqual(self.metadata()["state"], "ready")

    def test_confirm_is_assignee_only(self):
        payload = self.ingest_ok(self.ready_block())
        task_id = payload["data"]["result"]["created"][0]["task_id"]

        refused = self.confirm_fail(
            "UNAUTHORIZED",
            task_id,
            actor=ADMIN,
            developer=JANE,
            env=self.admin_env(ADMIN),
        )
        self.assertEqual(refused["details"]["reason"], "not_the_assignee")
        self.assertEqual(self.task(task_id)["state"], "drafting")

        unknown = self.confirm_fail("UNAUTHORIZED", task_id, actor="stranger", developer=JANE)
        self.assertEqual(unknown["details"]["reason"], "unknown_sender")
        self.assertEqual(self.task(task_id)["state"], "drafting")

    def test_an_incomplete_block_asks_its_assignee_for_the_missing_field(self):
        payload = self.ingest_ok(
            template(task_block(title="Half done", include_hours=False)) + "\n\nEND OF PLAN"
        )
        created = payload["data"]["result"]["created"][0]

        self.assertEqual(created["state"], "drafting")
        self.assertIn("hours_needed", created["missing_fields"])
        pending = self.pending()
        self.assertEqual(pending["action"], "intake_question")
        self.assertEqual(pending["field"], "hours_needed")
        self.assertEqual(pending["task_id"], created["task_id"])
        self.assertEqual(self.metadata()["state"], "drafting")

        refused = self.confirm_fail("TASK_INCOMPLETE", created["task_id"])
        self.assertIn("hours_needed", refused["details"]["missing_fields"])
        self.assertEqual(self.task(created["task_id"])["state"], "drafting")
        self.assertEqual(
            self.task(created["task_id"])["assignee_confirmation"]["state"], "pending"
        )

        self.answer("4")
        task = self.task(created["task_id"])
        self.assertEqual(task["hours_needed"], 4)
        self.assertEqual(task["state"], "drafting")
        self.assertEqual(task["assignee_confirmation"]["state"], "pending")

        confirmed = self.confirm_ok(created["task_id"])
        self.assertEqual(confirmed["data"]["task"]["state"], "ready")

    def test_confirm_reaches_ready_only_when_the_content_is_valid(self):
        payload = self.ingest_ok(self.ready_block())
        task_id = payload["data"]["result"]["created"][0]["task_id"]

        first = self.confirm_ok(task_id)
        revision = self.metadata()["revision"]
        second = self.confirm_ok(task_id)
        self.assertEqual(first["data"]["task"]["state"], "ready")
        self.assertEqual(second["data"]["task"]["state"], "ready")
        self.assertIn("already", second["message"])
        self.assertEqual(self.metadata()["revision"], revision)

    def test_request_change_records_the_note_and_leaves_the_task_drafting(self):
        payload = self.ingest_ok(self.ready_block())
        task_id = payload["data"]["result"]["created"][0]["task_id"]
        self.confirm_ok(task_id)
        self.assertEqual(self.task(task_id)["state"], "ready")

        result = self.payload(self.request_change(task_id, "Please cut this to 4h"), 0)
        self.assertIs(result["ok"], True)
        task = self.task(task_id)
        self.assertEqual(task["state"], "drafting")
        self.assertEqual(task["assignee_confirmation"]["state"], "change_requested")
        self.assertEqual(task["assignee_confirmation"]["note"], "Please cut this to 4h")
        self.assertIn(
            "task.change_requested",
            [entry["action"] for entry in self.metadata()["audit"]],
        )

    def test_confirm_is_dry_runnable(self):
        payload = self.ingest_ok(self.ready_block())
        task_id = payload["data"]["result"]["created"][0]["task_id"]
        before = self.metadata()["revision"]

        result = self.payload(self.confirm(task_id, dry_run=True), 0)
        self.assertEqual(result["code"], "DRY_RUN")
        self.assertEqual(self.metadata()["revision"], before)
        self.assertEqual(self.task(task_id)["state"], "drafting")


class IdempotentTemplateTest(TemplateTestCase):
    def test_re_sending_the_same_template_reports_blocks_as_already_present(self):
        text = template(task_block(title="Add SSO callback validation")) + "\n\nEND OF PLAN"
        first = self.ingest_ok(text)
        self.assertEqual(len(first["data"]["result"]["created"]), 1)

        second = self.ingest_ok(text)
        self.assertEqual(second["data"]["status"], "ingested")
        self.assertEqual(second["data"]["result"]["created"], [])
        self.assertEqual(len(second["data"]["result"]["already_present"]), 1)
        self.assertEqual(
            second["data"]["result"]["already_present"][0]["title"],
            "Add SSO callback validation",
        )
        self.assertEqual(len(self.tasks()), 1)

    def test_idempotency_normalizes_title_case_and_whitespace(self):
        self.ingest_ok(task_block(title="Add SSO callback validation") + "\n\nEND OF PLAN")
        payload = self.ingest_ok(
            task_block(title="  add   sso  CALLBACK validation  ") + "\n\nEND OF PLAN"
        )

        self.assertEqual(payload["data"]["result"]["created"], [])
        self.assertGreaterEqual(len(payload["data"]["result"]["already_present"]), 1)
        self.assertEqual(len(self.tasks()), 1)

    def test_reset_discards_a_collecting_buffer(self):
        self.ingest_ok(task_block())
        self.assertTrue(self.buffer_path().is_file())

        result = self.payload(self.reset(), 0)
        self.assertIs(result["ok"], True)
        self.assertFalse(self.buffer_path().exists())
        self.assertEqual(self.status()["data"]["status"], "none")

    def test_reset_refuses_an_ingested_buffer(self):
        self.ingest_ok(self.ready_block())
        payload = self.payload(self.reset(), 2)
        self.assertEqual(payload["code"], "TEMPLATE_NOT_COLLECTING")
        self.assertTrue(self.buffer_path().is_file())


class TemplateGuardTest(TemplateTestCase):
    def test_a_mapped_developer_cannot_ingest_a_template(self):
        payload = self.ingest_fail("UNAUTHORIZED", task_block(), admin=JANE)
        self.assertFalse(self.buffer_path().exists())
        self.assertEqual(payload["details"]["authority"], "MM_ADMIN_USERS")

    def test_an_unknown_sender_is_refused(self):
        payload = self.ingest_fail("UNAUTHORIZED", task_block(), admin="stranger")
        self.assertEqual(payload["details"]["authority"], "MM_ADMIN_USERS")
        self.assertFalse(self.buffer_path().exists())

    def test_a_non_admin_cannot_reset_the_buffer(self):
        self.ingest_ok(task_block())
        payload = self.payload(self.reset(admin=JANE, env=self.admin_env(ADMIN)), 2)
        self.assertEqual(payload["code"], "UNAUTHORIZED")
        self.assertTrue(self.buffer_path().is_file())

    def test_the_feature_switch_disables_ingestion(self):
        self.ok(
            "feature",
            "mode",
            "--mode",
            "off",
            "--actor",
            "admin",
            env=self.admin_env("admin"),
        )
        payload = self.ingest_fail("FEATURE_DISABLED", task_block())
        self.assertFalse(self.buffer_path().exists())

    def test_a_provisional_sprint_is_allowed(self):
        payload = self.ingest_ok(self.ready_block(), sprint="Sprint-99")

        self.assertEqual(payload["data"]["sprint"], "Sprint-99")
        self.assertTrue(self.buffer_path("Sprint-99").is_file())
        metadata = self.metadata(sprint="Sprint-99")
        self.assertEqual(metadata["sprint"], "Sprint-99")
        self.assertIs(metadata["sprint_registered"], False)

    def test_a_kanban_sprint_is_refused(self):
        self.write_registry(
            [
                {
                    "number": 18,
                    "name": "Sprint-18",
                    "start_date": "2026-12-05",
                    "end_date": "2026-12-19",
                    "status": "planned",
                    "method": "kanban",
                }
            ]
        )
        payload = self.ingest_fail("SPRINT_NOT_SCRUM", task_block(), sprint="Sprint-18")
        self.assertEqual(payload["details"]["method"], "kanban")

    def test_template_ingestion_writes_no_jira_data(self):
        self.ingest_ok(self.ready_block())
        task = self.task()

        self.assertIsNone(task["jira"]["key"])
        self.assertEqual(task["jira"]["write_status"], "pending")
        self.assertIsNone(task["jira"]["pending_action"])
        self.assertIsNone(task["jira"]["sprint_id"])
        source = (CLI.parent / "template_ingest.py").read_text(encoding="utf-8")
        self.assertNotIn("jira_create_issue", source)
        self.assertNotIn("jira_update_issue", source)


class TemplateDryRunTest(TemplateTestCase):
    def test_a_dry_run_chunk_writes_nothing(self):
        payload = self.payload(self.ingest(task_block(), dry_run=True), 0)
        self.assertEqual(payload["code"], "DRY_RUN")
        self.assertIs(payload["dry_run"], True)
        self.assertFalse(self.buffer_path().exists())

    def test_a_dry_run_completion_writes_no_draft_and_parses_nothing(self):
        payload = self.payload(self.ingest(self.ready_block(), dry_run=True), 0)
        self.assertEqual(payload["code"], "DRY_RUN")
        self.assertFalse(self.buffer_path().exists())
        self.assertFalse(self.draft_path(SPRINT, JANE).exists())
        self.assertEqual(payload["details"]["planned"][0]["action"], "ingest_template")


class BufferShapeTest(TemplateTestCase):
    def test_the_buffer_records_chunks_in_arrival_order_and_the_result(self):
        self.ingest_ok("first part\n")
        self.ingest_ok(self.ready_block())

        stored = self.buffer()
        self.assertEqual(stored["schema_version"], 1)
        self.assertEqual(stored["sprint"], SPRINT)
        self.assertEqual(stored["status"], "ingested")
        self.assertEqual(stored["admin"], ADMIN)
        self.assertEqual([chunk["text"].strip() for chunk in stored["chunks"]][0], "first part")
        self.assertTrue(stored["created_at"])
        self.assertTrue(stored["completed_at"])
        self.assertTrue(stored["ingested_at"])
        self.assertEqual(len(stored["result"]["created"]), 1)
        self.assertEqual([entry["action"] for entry in stored["audit"]][-1], "template.ingested")
        self.assertTrue(
            any(entry["action"] == "template.chunk_received" for entry in stored["audit"])
        )
