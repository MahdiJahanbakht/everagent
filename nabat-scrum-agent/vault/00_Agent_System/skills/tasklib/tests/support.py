"""Shared harness for the tasklib CLI suite.

Every CLI test drives the public CLI as a subprocess against a throwaway vault
and asserts the JSON envelope, the exit code, and the files on disk. The pure
model and writer unit tests (``test_*_model``, ``test_writer_failures``) are the
documented exception: they call the module seam directly to pin table-driven
rules and injected failures that no single CLI invocation can reach. No test
calls an underscore-prefixed helper.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import yaml

CLI = Path(__file__).resolve().parents[1] / "cli.py"
TEMPLATES_DIR = Path(__file__).resolve().parents[4] / "99_Templates"
VAULT_DIR = TEMPLATES_DIR.parent

# Import bootstrap for tests that reach into ``tasklib`` in-process. Running a
# single module (``python -m unittest tests.test_tick``) puts the tests
# directory on sys.path, not the skills directory, so ``from tasklib import
# locking`` only worked for modules that did this themselves — the rest
# inherited it from a sibling module's import in the same discovery process.
# Sharding each module into its own process (run_offline_gate.sh) made that
# dependence visible, so it lives here, where every CLI test already imports.
SKILLS_DIR = Path(__file__).resolve().parents[2]
if str(SKILLS_DIR) not in sys.path:
    sys.path.insert(0, str(SKILLS_DIR))

# The deployment installs config.yaml at /app and the vault at /workspace/vault,
# so the vault's parent directory is not the agent root there. Resolve the way
# verify.sh does: CONFIG_FILE, then /app, then the checkout that holds the vault.
CONFIG = Path(os.environ.get("CONFIG_FILE", "/app/config.yaml"))
if not CONFIG.is_file():
    CONFIG = Path(__file__).resolve().parents[5] / "config.yaml"

ENVELOPE_FIELDS = [
    "ok",
    "code",
    "reader",
    "message",
    "details",
    "warnings",
    "data",
    "dry_run",
]

CLEAN_ENV_KEYS = (
    "MM_ADMIN_USERS",
    "VAULT_PATH",
    "SPRINT_REGISTRY",
    # When the suite runs inside a Hermes terminal tool call, the gateway
    # exports the chat sender. Tests drive many actors, so drop it and let each
    # identity-binding test set it explicitly.
    "HERMES_SESSION_USER_NAME",
)


class CliTestCase(unittest.TestCase):
    """Base test: a temp vault plus helpers to invoke and unpack the CLI."""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.vault = self.root / "vault"
        (self.vault / "01_Sprints").mkdir(parents=True)
        self.sprint_root = self.vault / "01_Sprints"
        # The committed contract set, so a test can seed a vault that passes
        # `templates verify` without re-declaring the whole template.
        self.repo_templates = TEMPLATES_DIR

    def environment(self, env=None) -> dict[str, str]:
        base = {key: value for key, value in os.environ.items() if key not in CLEAN_ENV_KEYS}
        base.update(env or {})
        return base

    def cli(self, *args, env=None, cwd=None):
        base = self.environment(env)
        return subprocess.run(
            [sys.executable, str(CLI), *args],
            capture_output=True,
            text=True,
            env=base,
            cwd=str(cwd or self.root),
        )

    def vault_cli(self, *args, env=None):
        """Invoke the CLI with this test's vault as the target."""
        return self.cli(*args, "--vault", str(self.vault), env=env)

    def payload(self, result, expected_exit=0) -> dict:
        self.assertEqual(result.returncode, expected_exit, result.stderr)
        lines = [line for line in result.stdout.splitlines() if line.strip()]
        self.assertEqual(len(lines), 1, f"expected exactly one envelope, got: {result.stdout!r}")
        payload = json.loads(lines[0])
        self.assertEqual(list(payload), ENVELOPE_FIELDS, payload)
        self.assertIsInstance(payload["message"], str)
        self.assertIsInstance(payload["details"], dict)
        self.assertIsInstance(payload["warnings"], list)
        self.assertIsInstance(payload["data"], dict)
        self.assertIsInstance(payload["dry_run"], bool)
        return payload

    def ok(self, *args, env=None) -> dict:
        payload = self.payload(self.vault_cli(*args, env=env), 0)
        self.assertIs(payload["ok"], True, payload)
        return payload

    def fail(self, code, *args, env=None, exit_code=2) -> dict:
        # ``unittest.TestCase.fail`` is shadowed by this CLI helper on purpose.
        # A plain one-argument call is the assertion failure, not a command.
        if not args and env is None and exit_code == 2:
            raise self.failureException(code)
        payload = self.payload(self.vault_cli(*args, env=env), exit_code)
        self.assertIs(payload["ok"], False, payload)
        self.assertEqual(payload["code"], code, payload)
        return payload

    # ── Fixtures ────────────────────────────────────────────────────────────

    def admin_env(self, *admins: str) -> dict:
        return {"MM_ADMIN_USERS": ",".join(admins or ("admin",))}

    def write_feature(self, text: str) -> Path:
        path = self.sprint_root / ".task-feature.yaml"
        path.write_text(text, encoding="utf-8")
        return path

    def feature_mode(self, mode="live", actor="admin", *, cutover=None) -> dict:
        extra = (
            ("--cutover-sprint-number", str(cutover if cutover is not None else 1))
            if mode == "live"
            else ()
        )
        return self.ok(
            "feature",
            "mode",
            "--mode",
            mode,
            "--actor",
            actor,
            *extra,
            env=self.admin_env(actor),
        )

    def make_live(self) -> None:
        self.feature_mode("live")

    def record(self) -> Path:
        return self.sprint_root / ".task-sample.json"

    def read_record(self) -> dict:
        return json.loads(self.record().read_text(encoding="utf-8"))

    def write_yaml(self, relative: str, data) -> Path:
        path = self.vault / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            yaml.safe_dump(data, sort_keys=False, allow_unicode=True), encoding="utf-8"
        )
        return path

    def write_text(self, relative: str, text: str) -> Path:
        path = self.vault / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    def write_team_mapping(self, developers=None) -> Path:
        developers = developers or [
            {
                "name": "Jane Doe",
                "jira_username": "jane.doe",
                "gitlab_username": "jdoe",
                "mattermost_username": "jane.doe",
                "preferred_dm_hours": "09:00-17:00",
                "role": "developer",
            },
            {
                "name": "John Smith",
                "jira_username": "john.smith",
                "gitlab_username": "jsmith",
                "mattermost_username": "john.smith",
                "preferred_dm_hours": "10:00-18:00",
                "role": "developer",
            },
            {
                "name": "Alice Admin",
                "jira_username": "alice.admin",
                "gitlab_username": "aalice",
                "mattermost_username": "alice.admin",
                "preferred_dm_hours": "08:00-19:00",
                "role": "admin",
            },
        ]
        return self.write_yaml("00_Agent_System/team-mapping.yaml", {"developers": developers})

    def write_registry(self, sprints=None) -> Path:
        if sprints is None:
            sprints = [
                {
                    "number": 12,
                    "name": "Sprint-12",
                    "goal": "Ship the draft artifact",
                    "start_date": "2026-12-05",
                    "end_date": "2026-12-16",
                    "status": "planned",
                    "method": "scrum",
                }
            ]
        return self.write_yaml(
            "01_Sprints/sprint-registry.yaml", {"version": 1, "sprints": sprints}
        )

    def draft_path(self, sprint: str, developer: str) -> Path:
        return self.sprint_root / sprint / "drafts" / f"{developer}.md"

    def read_draft(self, sprint: str, developer: str):
        """Return (frontmatter dict, body) for a live Draft."""
        import frontmatter

        path = self.draft_path(sprint, developer)
        document = frontmatter.loads(path.read_text(encoding="utf-8"))
        return dict(document.metadata), document.content

    def write_draft(self, sprint: str, developer: str, metadata: dict, body: str = "") -> Path:
        path = self.sprint_root / sprint / "drafts" / f"{developer}.md"
        path.parent.mkdir(parents=True, exist_ok=True)
        document = (
            "---\n"
            + yaml.safe_dump(metadata, sort_keys=False, allow_unicode=True)
            + "---\n"
            + body
        )
        path.write_text(document, encoding="utf-8")
        return path

    def assert_no_temp_files(self, directory: Path | None = None) -> None:
        directory = directory or self.sprint_root
        leftovers = [p.name for p in directory.iterdir() if p.name.endswith(".tmp")]
        self.assertEqual(leftovers, [], f"temp files left behind in {directory}")


def ready_task(developer: str = "jane.doe", hours: float = 6, number: int = 1, **overrides):
    """A canonical, valid task the Draft validator accepts."""
    value = {
        "id": f"{developer}-T{number}",
        "title": f"Ship part {number}",
        "creator": developer,
        "assignee": developer,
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
        "dedup_resolution_key": None,
        "dedup_override": False,
        "dedup_resolved_by": None,
        "dedup_resolved_at": None,
        "dedup_log_ref": None,
        "manager_consent": "not_requested",
        "manager_consent_by": None,
        "manager_consent_at": None,
        "manager_consent_round": 1,
        "consent_source": "review",
        "self_consented": False,
        "assignee_confirmation": {"state": "not_required", "at": None, "note": None},
        "peer_request_id": None,
        "peer_accepted_by": None,
        "peer_accepted_at": None,
        "peer_override": False,
        "override_by": None,
        "override_at": None,
        "override_reason": None,
        "jira": {
            "key": None,
            "sprint_id": None,
            "issue_type": "Task",
            "reporter": None,
            "reporter_source": None,
            "write_status": "pending",
            "pending_action": None,
            "gate_reason": None,
            "cancel_mode": None,
            "written_at": None,
            "last_error": None,
            "attempts": 0,
            "overview_sync": None,
            "vault_sync": None,
        },
        "carry": {
            "from_sprint": None,
            "original_hours": None,
            "last_known_remaining": None,
            "proposed_remaining": None,
            "kind": None,
            "progress_note": None,
            "blocked_reason": None,
            "scope_note": None,
            "source": None,
            "supplied_by": None,
            "proposal_id": None,
            "proposal_version": None,
            "replied_at": None,
            "status": None,
            "reviewed_by": None,
            "reviewed_at": None,
            "apply_status": "none",
            "applied_at": None,
            "last_error": None,
        },
        "created_at": "2026-12-05T10:00:00+03:30",
        "updated_at": "2026-12-05T10:00:00+03:30",
        "updated_by": developer,
    }
    value.update(overrides)
    return value
