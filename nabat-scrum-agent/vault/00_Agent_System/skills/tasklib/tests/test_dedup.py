"""Deduplication through the public CLI: corpus, choices, escalation, and log.

Every test drives ``tasklib/cli.py`` as a subprocess against a throwaway vault
with a fake Jira transport selected by ``TASK_JIRA_FIXTURE``. Assertions are the
JSON envelope, the exit code, and the Draft and dedup-log files on disk.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import frontmatter
import yaml

from .support import CliTestCase, ready_task

SKILLS_DIR = Path(__file__).resolve().parents[2]
if str(SKILLS_DIR) not in sys.path:
    sys.path.insert(0, str(SKILLS_DIR))

from tasklib import dedup  # noqa: E402

DEVELOPER = "jane.doe"
OTHER = "john.smith"
ADMIN = "alice.admin"
SPRINT = "Sprint-12"


class DedupHarness(CliTestCase):
    def setUp(self):
        super().setUp()
        self.write_team_mapping()
        self.write_registry()
        self.write_root_config()
        self.make_live()
        self.fixture_path = self.root / "jira-fixture.json"

    # ── Fixtures ────────────────────────────────────────────────────────────

    def write_root_config(self, dedup_block=None):
        data = {
            "config_version": 2,
            "nabat": {
                "jira": {"project_keys": ["PROJ"], "base_url": "https://jira.example"},
                "dedup": dedup_block or {},
            },
        }
        (self.root / "config.yaml").write_text(
            yaml.safe_dump(data, sort_keys=False), encoding="utf-8"
        )

    def fixture(self, issues=None, *, total=None, unavailable=False):
        document = {"issues": list(issues or []), "unavailable": unavailable}
        if total is not None:
            document["total"] = total
        self.fixture_path.write_text(json.dumps(document), encoding="utf-8")
        return self.fixture_path

    def env(self, **overrides):
        values = {"TASK_JIRA_FIXTURE": str(self.fixture_path)}
        values.update(overrides)
        return values

    def issue(
        self,
        key="PROJ-123",
        summary="Add SSO callback validation",
        *,
        status="In Progress",
        assignee="jane.doe",
        sprint="Sprint-12",
        updated="2026-11-20T10:00:00+03:00",
    ):
        category = "done" if status.lower() in {"done", "closed", "resolved"} else "indeterminate"
        return {
            "key": key,
            "fields": {
                "summary": summary,
                "status": {"name": status, "statusCategory": {"key": category}},
                "assignee": {"name": assignee, "displayName": assignee},
                "sprint": {"name": sprint},
                "updated": updated,
                "issuetype": {"name": "Task"},
                "project": {"key": "PROJ"},
            },
        }

    # ── CLI helpers ─────────────────────────────────────────────────────────

    def add(self, *extra, developer=DEVELOPER, actor=None):
        return self.vault_cli(
            "task",
            "add",
            "--sprint",
            SPRINT,
            "--developer",
            developer,
            "--actor",
            actor or developer,
            *extra,
            env=self.env(),
        )

    def add_task(self, title, cause="The callback accepts unsigned state.", *, extra=()):
        payload = self.payload(
            self.add("--title", title, "--cause", cause, *extra), 0
        )
        self.assertIs(payload["ok"], True, payload)
        return payload["data"]["task"]["id"]

    def search(self, task_id, *extra, developer=DEVELOPER, actor=None, env=None):
        return self.vault_cli(
            "dedup",
            "search",
            "--sprint",
            SPRINT,
            "--developer",
            developer,
            "--task-id",
            task_id,
            "--actor",
            actor or developer,
            *extra,
            env=env or self.env(),
        )

    def search_ok(self, task_id, *extra, **kwargs):
        payload = self.payload(self.search(task_id, *extra, **kwargs), 0)
        self.assertIs(payload["ok"], True, payload)
        return payload

    def resolve(self, task_id, choice, *extra, actor=DEVELOPER, env=None):
        return self.vault_cli(
            "dedup",
            "resolve",
            "--sprint",
            SPRINT,
            "--developer",
            DEVELOPER,
            "--task-id",
            task_id,
            "--choice",
            choice,
            "--actor",
            actor,
            *extra,
            env=env or self.env(),
        )

    def resolve_ok(self, task_id, choice, *extra, **kwargs):
        payload = self.payload(self.resolve(task_id, choice, *extra, **kwargs), 0)
        self.assertIs(payload["ok"], True, payload)
        return payload

    def resolve_fail(self, code, task_id, choice, *extra, exit_code=2, **kwargs):
        payload = self.payload(
            self.resolve(task_id, choice, *extra, **kwargs), exit_code
        )
        self.assertIs(payload["ok"], False, payload)
        self.assertEqual(payload["code"], code, payload)
        return payload

    def decide(self, task_id, choice, *extra, admin=ADMIN, env=None):
        return self.vault_cli(
            "dedup",
            "decide",
            "--sprint",
            SPRINT,
            "--admin",
            admin,
            "--task-id",
            task_id,
            "--choice",
            choice,
            *extra,
            env=env or {**self.admin_env(ADMIN), **self.env()},
        )

    def decide_ok(self, task_id, choice, *extra, **kwargs):
        payload = self.payload(self.decide(task_id, choice, *extra, **kwargs), 0)
        self.assertIs(payload["ok"], True, payload)
        return payload

    # ── Inspection ──────────────────────────────────────────────────────────

    def metadata(self, developer=DEVELOPER):
        return self.read_draft(SPRINT, developer)[0]

    def task(self, task_id="jane.doe-T1", developer=DEVELOPER):
        for item in self.metadata(developer)["tasks"]:
            if item["id"] == task_id:
                return item
        self.fail(f"task {task_id} not found")

    def log_metadata(self):
        path = self.sprint_root / SPRINT / "planning" / "dedup-log.md"
        self.assertTrue(path.is_file(), "dedup log was not written")
        return path, dict(frontmatter.loads(path.read_text(encoding="utf-8")).metadata)

    def install_tasks(self, tasks, *, developer=DEVELOPER, state=None):
        self.payload(
            self.vault_cli(
                "draft",
                "init",
                "--sprint",
                SPRINT,
                "--actor",
                developer,
                "--developer",
                developer,
                env=self.admin_env(ADMIN),
            ),
            0,
        )
        metadata, _body = self.read_draft(SPRINT, developer)
        metadata["tasks"] = tasks
        metadata["planned_hours"] = sum(
            float(task.get("hours_needed") or 0)
            for task in tasks
            if task.get("state") != "cancelled"
        )
        metadata["state"] = state or (
            "drafting" if any(task.get("state") == "drafting" for task in tasks) else "ready"
        )
        metadata["revision"] = int(metadata.get("revision") or 1) + 1
        self.write_draft(SPRINT, developer, metadata)
        return metadata

    def other_task_with_key(self, key="PROJ-123", title="Unrelated neighbour work"):
        task = ready_task(
            OTHER,
            title=title,
            jira={
                **ready_task(OTHER)["jira"],
                "key": key,
            },
        )
        self.install_tasks([task], developer=OTHER)

class DedupTestCase(DedupHarness):
    # ── Exact title and clear path ──────────────────────────────────────────

    def test_exact_title_candidate_is_likely_and_held_for_clarification(self):
        task_id = self.add_task("Add SSO callback validation")
        self.fixture([self.issue()])

        payload = self.search_ok(task_id)
        data = payload["data"]
        self.assertEqual(data["dedup_status"], "needs_clarification")
        self.assertIsNone(data["dedup_reason"])
        self.assertEqual(len(data["candidates"]), 1)
        candidate = data["candidates"][0]
        self.assertEqual(candidate["key"], "PROJ-123")
        self.assertEqual(candidate["source"], "jira")
        self.assertEqual(candidate["label"], "likely duplicate")
        self.assertIn("exact title", candidate["why"])
        self.assertEqual(candidate["status"], "In Progress")
        self.assertEqual(candidate["assignee"], DEVELOPER)
        self.assertEqual(candidate["sprint"], SPRINT)

        task = self.task(task_id)
        self.assertEqual(task["dedup_status"], "needs_clarification")
        self.assertEqual(task["dedup_candidates"], data["candidates"])
        self.assertIsNotNone(task["dedup_log_ref"])

    def test_a_clear_task_gets_a_compact_log_entry(self):
        task_id = self.add_task("Nothing like the rest of the board")
        self.fixture([])

        payload = self.search_ok(task_id)
        self.assertEqual(payload["data"]["dedup_status"], "clear")
        self.assertEqual(payload["data"]["candidates"], [])

        path, metadata = self.log_metadata()
        self.assertEqual(len(metadata["entries"]), 1)
        entry = metadata["entries"][0]
        self.assertEqual(entry["mode"], "compact")
        self.assertEqual(entry["action"], "search")
        self.assertEqual(entry["status"], "clear")
        self.assertEqual(entry["task_id"], task_id)
        self.assertEqual(entry["prev_hash"], dedup.GENESIS)
        self.assertTrue(dedup.verify_chain(metadata["entries"]))
        self.assertIn("no candidates", path.read_text(encoding="utf-8"))
        self.assertEqual(self.task(task_id)["dedup_log_ref"], entry["log_id"])

    def test_below_threshold_matches_are_not_shown(self):
        title = (
            "alpha bravo charlie delta echo foxtrot golf hotel india juliet "
            "kilo lima mike november oscar papa quebec"
        )
        task_id = self.add_task(title)
        self.fixture(
            [
                self.issue(
                    summary="alpha bravo charlie delta echo foxtrot golf hotel india juliet",
                    assignee=OTHER,
                )
            ]
        )
        payload = self.search_ok(task_id)
        self.assertEqual(payload["data"]["dedup_status"], "clear")
        self.assertEqual(payload["data"]["candidates"], [])

    def test_same_assignee_shared_tokens_are_possible(self):
        task_id = self.add_task(
            "billing retry webhook documentation", "the policy is missing"
        )
        self.fixture(
            [
                self.issue(
                    summary="billing retry webhook owner guide", assignee=DEVELOPER
                )
            ]
        )
        payload = self.search_ok(task_id)
        self.assertEqual(payload["data"]["dedup_status"], "needs_clarification")
        self.assertEqual(payload["data"]["candidates"][0]["label"], "possible")
        self.assertIn("same assignee", payload["data"]["candidates"][0]["why"])

    # ── Choices ─────────────────────────────────────────────────────────────

    def test_new_records_the_resolution_and_a_full_log_entry(self):
        task_id = self.add_task("Add SSO callback validation")
        self.fixture([self.issue()])
        self.search_ok(task_id)

        payload = self.resolve_ok(
            task_id, "new", "--rationale", "Different endpoint"
        )
        task = self.task(task_id)
        self.assertEqual(task["dedup_status"], "clear")
        self.assertEqual(task["dedup_resolution"], "new")
        self.assertEqual(task["dedup_resolved_by"], DEVELOPER)
        self.assertIsNotNone(task["dedup_resolved_at"])
        self.assertIsNone(task["dedup_resolution_key"])
        self.assertEqual(payload["data"]["dedup_resolution"], "new")

        _path, metadata = self.log_metadata()
        last = metadata["entries"][-1]
        self.assertEqual(last["action"], "resolve")
        self.assertEqual(last["decision"], "new")
        self.assertEqual(last["rationale"], "Different endpoint")
        self.assertTrue(dedup.verify_chain(metadata["entries"]))

    def test_update_records_the_key_after_validation(self):
        task_id = self.add_task("Add SSO callback validation")
        self.fixture([self.issue(assignee=DEVELOPER)])
        self.search_ok(task_id)

        self.resolve_ok(task_id, "update", "--key", "PROJ-123")
        task = self.task(task_id)
        self.assertEqual(task["dedup_resolution"], "update_existing")
        self.assertEqual(task["dedup_resolution_key"], "PROJ-123")
        self.assertEqual(task["dedup_status"], "clear")

    def test_cancel_records_duplicate_and_cancels_the_task(self):
        task_id = self.add_task("Add SSO callback validation")
        self.fixture([self.issue()])
        self.search_ok(task_id)

        payload = self.resolve_ok(task_id, "cancel")
        self.assertEqual(payload["data"]["task"]["state"], "cancelled")
        task = self.task(task_id)
        self.assertEqual(task["state"], "cancelled")
        self.assertEqual(task["dedup_resolution"], "cancel")
        self.assertEqual(self.metadata()["state"], "cancelled")
        actions = [entry["action"] for entry in self.metadata()["audit"]]
        self.assertIn("task.cancelled", actions)

    def test_own_task_is_offered_as_an_update_target(self):
        existing = ready_task(DEVELOPER, title="Document billing webhook retry policy")
        self.install_tasks([existing])
        task_id = self.add_task("Document billing webhook retry policy")
        self.fixture([])

        payload = self.search_ok(task_id)
        self.assertEqual(payload["data"]["dedup_status"], "needs_clarification")
        candidate = payload["data"]["candidates"][0]
        self.assertEqual(candidate["source"], "draft")
        self.assertEqual(candidate["task_id"], "jane.doe-T1")
        self.assertEqual(candidate["label"], "likely duplicate")

        self.resolve_ok(task_id, "update", "--key", "jane.doe-T1")
        task = self.task(task_id)
        self.assertEqual(task["dedup_resolution"], "update_existing")
        self.assertEqual(task["dedup_resolution_key"], "jane.doe-T1")

    # ── Escalation ──────────────────────────────────────────────────────────

    def test_a_jira_key_linked_to_another_developer_is_a_hard_collision(self):
        task_id = self.add_task("Add SSO callback validation")
        self.other_task_with_key()
        self.fixture([self.issue()])

        payload = self.search_ok(task_id)
        data = payload["data"]
        self.assertEqual(data["dedup_status"], "escalated")
        self.assertEqual(data["dedup_reason"], "hard_collision")
        self.assertTrue(data["hard_collision"])
        self.assertEqual(data["candidates"][0]["label"], "same-key")

        self.resolve_fail("DEDUP_REQUIRED", task_id, "update", "--key", "PROJ-123")

    def test_a_strong_cross_developer_draft_match_escalates_without_update(self):
        other = ready_task(OTHER, title="Add SSO callback validation")
        self.install_tasks([other], developer=OTHER)
        task_id = self.add_task("Add SSO callback validation")
        self.fixture([])

        payload = self.search_ok(task_id)
        self.assertEqual(payload["data"]["dedup_status"], "escalated")
        candidate = payload["data"]["candidates"][0]
        self.assertEqual(candidate["source"], "draft")
        self.assertEqual(candidate["label"], "same-key")
        self.resolve_fail("DEDUP_REQUIRED", task_id, "new")

    def test_update_on_a_done_issue_escalates(self):
        task_id = self.add_task("Add SSO callback validation")
        self.fixture([self.issue(status="Done")])
        self.search_ok(task_id)

        payload = self.resolve_ok(task_id, "update", "--key", "PROJ-123")
        self.assertEqual(payload["data"]["dedup_status"], "escalated")
        self.assertIn("done", str(payload["data"]["escalation"]).lower())
        self.assertEqual(self.task(task_id)["dedup_resolution"], None)
        _path, metadata = self.log_metadata()
        self.assertEqual(metadata["entries"][-1]["decision"], "escalated")
        self.assertTrue(metadata["entries"][-1]["escalation"]["triggered"])

    def test_update_on_another_sprint_escalates(self):
        task_id = self.add_task("Add SSO callback validation")
        self.fixture([self.issue(sprint="Sprint-11")])
        self.search_ok(task_id)

        payload = self.resolve_ok(task_id, "update", "--key", "PROJ-123")
        self.assertEqual(payload["data"]["dedup_status"], "escalated")
        self.assertIn("sprint", str(payload["data"]["escalation"]).lower())

    def test_escalate_returns_a_private_admin_payload(self):
        task_id = self.add_task("Add SSO callback validation")
        self.fixture([])
        self.search_ok(task_id, env=self.env())

        payload = self.payload(
            self.vault_cli(
                "dedup",
                "escalate",
                "--sprint",
                SPRINT,
                "--developer",
                DEVELOPER,
                "--task-id",
                task_id,
                "--reason",
                "developer asked",
                "--actor",
                DEVELOPER,
                env={**self.env(), **self.admin_env(ADMIN)},
            ),
            0,
        )
        self.assertIs(payload["ok"], True, payload)
        self.assertEqual(payload["data"]["dedup_status"], "escalated")
        admin = payload["data"]["admin_payload"]
        self.assertEqual(admin["channel"], "dm")
        self.assertIs(admin["team_channel"], False)
        self.assertEqual(admin["recipients"], [ADMIN])
        self.assertEqual(admin["task_id"], task_id)
        self.assertEqual(self.task(task_id)["dedup_status"], "escalated")

    # ── Admin decisions ─────────────────────────────────────────────────────

    def test_admin_decide_is_admin_only_and_first_wins(self):
        task_id = self.add_task("Add SSO callback validation")
        self.fixture([self.issue()])
        self.search_ok(task_id)

        denied = self.payload(
            self.decide(task_id, "new", admin=DEVELOPER, env=self.admin_env(ADMIN)), 2
        )
        self.assertEqual(denied["code"], "UNAUTHORIZED")

        self.decide_ok(task_id, "new", "--rationale", "manager says different")
        task = self.task(task_id)
        self.assertEqual(task["dedup_resolution"], "new")
        self.assertEqual(task["dedup_resolved_by"], ADMIN)
        self.assertEqual(task["dedup_status"], "clear")

        conflict = self.payload(self.decide(task_id, "update", "--key", "PROJ-123"), 2)
        self.assertEqual(conflict["code"], "ALREADY_DECIDED")
        self.assertEqual(conflict["details"]["winner"]["choice"], "new")

    def test_an_admin_deciding_their_own_dedup_question_is_allowed_and_marked(self):
        task_id = self.add_task("Add SSO callback validation")
        self.fixture([self.issue()])
        self.search_ok(task_id)

        payload = self.payload(
            self.decide(
                task_id,
                "new",
                admin=DEVELOPER,
                env=self.admin_env(ADMIN, DEVELOPER),
            ),
            0,
        )
        self.assertIs(payload["ok"], True, payload)
        task = self.task(task_id)
        self.assertEqual(task["dedup_status"], "clear")
        self.assertEqual(task["dedup_resolution"], "new")
        self.assertEqual(task["dedup_resolved_by"], DEVELOPER)
        self.assertIs(task["self_consented"], True)
        self.assertEqual(task["consent_source"], "self_consent")
        metadata, _body = self.read_draft(SPRINT, DEVELOPER)
        actions = [entry["action"] for entry in metadata["audit"]]
        self.assertIn("dedup.self_consented", actions)

    def test_a_single_admin_deciding_their_own_dedup_question_is_not_a_deadlock(self):
        task_id = self.add_task("Add SSO callback validation")
        self.fixture([self.issue()])
        self.search_ok(task_id)

        payload = self.payload(
            self.decide(
                task_id,
                "new",
                admin=DEVELOPER,
                env=self.admin_env(DEVELOPER),
            ),
            0,
        )
        self.assertIs(payload["ok"], True, payload)
        self.assertEqual(self.task(task_id)["dedup_status"], "clear")

    def test_admin_override_is_required_to_accept_a_hard_collision_as_new(self):
        task_id = self.add_task("Add SSO callback validation")
        self.other_task_with_key()
        self.fixture([self.issue()])
        self.search_ok(task_id)
        self.assertEqual(self.task(task_id)["dedup_status"], "escalated")

        self.decide_ok(task_id, "new", "--override", "--rationale", "accepted risk")
        task = self.task(task_id)
        self.assertEqual(task["dedup_status"], "clear")
        self.assertEqual(task["dedup_resolution"], "new")
        self.assertIs(task["dedup_override"], True)
        _path, metadata = self.log_metadata()
        self.assertEqual(metadata["entries"][-1]["decision"], "new")
        self.assertEqual(metadata["entries"][-1]["escalation"]["manager"], ADMIN)
        self.assertEqual(metadata["entries"][-1]["escalation"]["manager_decision"], "new")

    def test_admin_update_on_a_done_issue_is_refused(self):
        task_id = self.add_task("Add SSO callback validation")
        self.fixture([self.issue(status="Done")])
        self.search_ok(task_id)

        refused = self.payload(self.decide(task_id, "update", "--key", "PROJ-123"), 2)
        self.assertEqual(refused["code"], "DEDUP_UPDATE_INVALID")

    # ── Jira failure, idempotency, dry run, log integrity ──────────────────

    def test_jira_unavailable_holds_the_task_and_never_clears_it(self):
        task_id = self.add_task(
            "Add SSO callback validation",
            "The callback accepts unsigned state.",
            extra=(
                "--proposed-solution",
                "Validate state and nonce.",
                "--criterion",
                "State is validated.",
                "--hours",
                "6",
            ),
        )
        self.assertEqual(self.task(task_id)["state"], "ready")
        self.fixture(unavailable=True)

        payload = self.search_ok(task_id)
        data = payload["data"]
        self.assertEqual(data["dedup_status"], "needs_clarification")
        self.assertEqual(data["dedup_reason"], "jira_unavailable")
        self.assertTrue(payload["warnings"])
        task = self.task(task_id)
        self.assertEqual(task["state"], "drafting")
        self.assertEqual(task["dedup_status"], "needs_clarification")
        _path, metadata = self.log_metadata()
        self.assertEqual(metadata["entries"][-1]["status"], "needs_clarification")

    def test_resolving_the_same_choice_twice_is_idempotent(self):
        task_id = self.add_task("Add SSO callback validation")
        self.fixture([self.issue()])
        self.search_ok(task_id)
        self.resolve_ok(task_id, "new", "--rationale", "first")
        revision = self.metadata()["revision"]
        _path, before = self.log_metadata()

        payload = self.resolve_ok(task_id, "new", "--rationale", "again")
        self.assertIs(payload["ok"], True)
        self.assertEqual(self.metadata()["revision"], revision)
        _path, after = self.log_metadata()
        self.assertEqual(len(after["entries"]), len(before["entries"]))

    def test_dry_run_writes_no_log_and_changes_no_task(self):
        task_id = self.add_task("Add SSO callback validation")
        self.fixture([self.issue()])
        before = self.task(task_id)
        payload = self.payload(self.search(task_id, "--dry-run"), 0)
        self.assertEqual(payload["code"], "DRY_RUN")
        self.assertIs(payload["dry_run"], True)
        self.assertEqual(payload["data"]["candidates"][0]["key"], "PROJ-123")
        self.assertFalse(
            (self.sprint_root / SPRINT / "planning" / "dedup-log.md").exists()
        )
        self.assertEqual(self.task(task_id), before)

    def test_the_log_chain_survives_appends_and_detects_tampering(self):
        task_id = self.add_task("Add SSO callback validation")
        self.fixture([self.issue()])
        self.search_ok(task_id)
        _path, first = self.log_metadata()
        original = dict(first["entries"][0])

        self.resolve_ok(task_id, "new")
        _path, second = self.log_metadata()
        self.assertEqual(second["entries"][0], original)
        self.assertTrue(dedup.verify_chain(second["entries"]))
        self.assertEqual(
            second["entries"][1]["prev_hash"], second["entries"][0]["entry_hash"]
        )

        # Tamper with the first entry, then any append must refuse.
        path = self.sprint_root / SPRINT / "planning" / "dedup-log.md"
        document = frontmatter.loads(path.read_text(encoding="utf-8"))
        document.metadata["entries"][0]["status"] = "clear"
        path.write_text(
            "---\n" + yaml.safe_dump(document.metadata, sort_keys=False) + "---\n",
            encoding="utf-8",
        )
        payload = self.payload(self.search(task_id), 2)
        self.assertEqual(payload["code"], "DEDUP_LOG_CORRUPT")

    def test_show_is_read_only_and_returns_the_task_history(self):
        task_id = self.add_task("Add SSO callback validation")
        self.fixture([self.issue()])
        self.search_ok(task_id)
        before = self.task(task_id)
        payload = self.payload(
            self.vault_cli(
                "dedup",
                "show",
                "--sprint",
                SPRINT,
                "--developer",
                DEVELOPER,
                "--task-id",
                task_id,
                "--actor",
                DEVELOPER,
                env=self.env(),
            ),
            0,
        )
        self.assertIs(payload["ok"], True, payload)
        self.assertEqual(payload["data"]["dedup_status"], "needs_clarification")
        self.assertEqual(payload["data"]["entries"][-1]["action"], "search")
        self.assertEqual(self.task(task_id), before)

class DedupGateTest(DedupHarness):
    """The ready gate blocks a task that dedup has not settled."""

    def test_draft_validation_rejects_a_ready_task_with_an_open_question(self):
        task = ready_task(
            DEVELOPER,
            state="ready",
            dedup_status="needs_clarification",
        )
        self.install_tasks([task], state="ready")
        payload = self.payload(
            self.vault_cli(
                "draft",
                "validate",
                "--sprint",
                SPRINT,
                "--actor",
                DEVELOPER,
                env=self.env(),
            ),
            2,
        )
        self.assertEqual(payload["code"], "DRAFT_INVALID")
        codes = [item["code"] for item in payload["details"]["errors"]]
        self.assertIn("DEDUP_UNRESOLVED", codes)

    def test_submit_does_not_report_readiness_while_dedup_is_open(self):
        candidate = {
            "key": "PROJ-123",
            "summary": "Add SSO callback validation",
            "source": "jira",
            "task_id": None,
            "status": "In Progress",
            "assignee": DEVELOPER,
            "sprint": SPRINT,
            "score": 0.9,
            "why": "exact title",
            "label": "likely duplicate",
        }
        task = ready_task(
            DEVELOPER,
            state="drafting",
            dedup_status="needs_clarification",
            dedup_candidates=[candidate],
        )
        self.install_tasks([task], state="drafting")
        payload = self.payload(
            self.vault_cli(
                "submit",
                "--sprint",
                SPRINT,
                "--developer",
                DEVELOPER,
                "--actor",
                DEVELOPER,
                env=self.env(),
            ),
            0,
        )
        self.assertIs(payload["ok"], True, payload)
        self.assertIs(payload["data"]["ready"], False)
        codes = [item["code"] for item in payload["data"]["outstanding"]]
        self.assertIn("dedup_needs_clarification", codes)
        self.assertIn("dedup_candidate_unresolved", codes)

    def test_task_confirm_refuses_to_make_a_seeded_task_ready(self):
        task = ready_task(
            DEVELOPER,
            state="drafting",
            origin="manager-assigned",
            dedup_status="needs_clarification",
            assignee_confirmation={"state": "pending", "at": None, "note": None},
        )
        self.install_tasks([task], state="drafting")
        payload = self.payload(
            self.vault_cli(
                "task",
                "confirm",
                "--sprint",
                SPRINT,
                "--developer",
                DEVELOPER,
                "--task-id",
                task["id"],
                "--actor",
                DEVELOPER,
                env=self.env(),
            ),
            2,
        )
        self.assertEqual(payload["code"], "DEDUP_REQUIRED")
        self.assertEqual(self.task(task["id"])["state"], "drafting")

    def test_an_edit_does_not_settle_a_task_while_dedup_is_open(self):
        task = ready_task(
            DEVELOPER,
            state="drafting",
            dedup_status="needs_clarification",
            dedup_candidates=[
                {
                    "key": "PROJ-123",
                    "summary": "Add SSO callback validation",
                    "source": "jira",
                    "task_id": None,
                    "status": "In Progress",
                    "assignee": DEVELOPER,
                    "sprint": SPRINT,
                    "score": 0.9,
                    "why": "exact title",
                    "label": "likely duplicate",
                }
            ],
        )
        self.install_tasks([task], state="drafting")
        payload = self.payload(
            self.vault_cli(
                "task",
                "edit",
                "--sprint",
                SPRINT,
                "--developer",
                DEVELOPER,
                "--task-id",
                task["id"],
                "--field",
                "hours_needed",
                "--value",
                "7",
                "--actor",
                DEVELOPER,
                env=self.env(),
            ),
            0,
        )
        self.assertIs(payload["ok"], True, payload)
        self.assertEqual(self.task(task["id"])["state"], "drafting")
