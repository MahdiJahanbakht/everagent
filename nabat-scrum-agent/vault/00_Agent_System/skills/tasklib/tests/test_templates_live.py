"""``templates verify --all`` over the live artifacts, through the CLI.

Fixtures are written with the same rendering helpers the commands use, so a
"valid" fixture is the shape the helper itself writes. Each invalid test
mutates exactly one field, heading, hash, or cross-file reference and asserts
the verifier names it. The vault has no sprints unless a test creates one.
"""

from __future__ import annotations

import shutil
import sys
from pathlib import Path

import frontmatter
import yaml

from .support import CliTestCase

SKILLS_DIR = Path(__file__).resolve().parents[2]
if str(SKILLS_DIR) not in sys.path:
    sys.path.insert(0, str(SKILLS_DIR))

from tasklib import carry as carry_engine  # noqa: E402
from tasklib import dedup as dedup_engine  # noqa: E402
from tasklib import model  # noqa: E402
from tasklib import review as review_engine  # noqa: E402

SPRINT = "Sprint-12"
DEVELOPER = "jane.doe"
ADMIN = "alice.admin"
AT = "2026-12-02T10:00:00+03:30"

CONTRACTS = (
    "task-draft",
    "manager-plan-review",
    "carry-over-review",
    "dedup-log",
    "team-metrics",
)


class LiveHarness(CliTestCase):
    def setUp(self):
        super().setUp()
        (self.vault / "99_Templates").mkdir(parents=True, exist_ok=True)
        for name in CONTRACTS:
            shutil.copyfile(
                self.repo_templates / f"{name}-template.md",
                self.vault / "99_Templates" / f"{name}-template.md",
            )
        (self.vault / "02_Daily_Reports" / "team-metrics").mkdir(parents=True, exist_ok=True)
        self.write_team_mapping()
        self.write_registry()
        self.make_live()

    # ── Invocation ──────────────────────────────────────────────────────────

    def verify(self, *extra):
        return self.vault_cli("templates", "verify", "--all", "--strict", *extra)

    def verify_ok(self, *extra):
        payload = self.payload(self.verify(*extra), 0)
        self.assertIs(payload["ok"], True, payload)
        return payload

    def verify_fail(self, code="TEMPLATE_INVALID"):
        payload = self.payload(self.verify(), 2)
        self.assertIs(payload["ok"], False, payload)
        self.assertEqual(payload["code"], code, payload)
        return payload

    def issues(self, payload, *, code=None, field=None, severity="error"):
        found = [
            issue
            for issue in payload["data"]["errors"] + payload["data"]["warnings"]
            if issue.get("severity") == severity
        ]
        if code is not None:
            found = [issue for issue in found if issue.get("code") == code]
        if field is not None:
            found = [issue for issue in found if issue.get("field") == field]
        return found

    # ── Fixtures ────────────────────────────────────────────────────────────

    def sprint_dir(self, sprint: str = SPRINT) -> Path:
        path = self.sprint_root / sprint / "planning"
        path.mkdir(parents=True, exist_ok=True)
        return path

    def empty_draft(self, developer: str = DEVELOPER) -> Path:
        self.ok("draft", "init", "--sprint", SPRINT, "--actor", developer)
        return self.draft_path(SPRINT, developer)

    def write_markdown(self, path: Path, metadata, body: str) -> Path:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            "---\n" + yaml.safe_dump(metadata, sort_keys=False, allow_unicode=True) + "---\n" + body,
            encoding="utf-8",
        )
        return path

    def write_yaml_file(self, path: Path, metadata) -> Path:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            yaml.safe_dump(metadata, sort_keys=False, allow_unicode=True), encoding="utf-8"
        )
        return path

    def empty_review(self) -> Path:
        record = review_engine.new_record(
            sprint=SPRINT, sprint_number=12, timezone="Asia/Tehran", at=AT
        )
        return self.write_markdown(
            self.sprint_dir() / "manager-review.md",
            record,
            review_engine.render_record_body(record),
        )

    def empty_carry(self) -> Path:
        record = carry_engine.new_record(
            sprint=SPRINT,
            sprint_number=12,
            timezone="Asia/Tehran",
            opened_at=AT,
            close_tick=AT,
            decision_open_at=AT,
        )
        return self.write_markdown(
            self.sprint_dir() / "carry-over-review.md",
            record,
            carry_engine.render_body(record),
        )

    def empty_dedup(self) -> Path:
        record = dedup_engine.empty_log(SPRINT, 12, at=AT)
        return self.write_markdown(
            self.sprint_dir() / "dedup-log.md",
            record,
            dedup_engine.render_log(record),
        )

    def edit_frontmatter(self, path: Path, change) -> None:
        document = frontmatter.loads(path.read_text(encoding="utf-8"))
        metadata = dict(document.metadata)
        change(metadata)
        path.write_text(
            "---\n" + yaml.safe_dump(metadata, sort_keys=False, allow_unicode=True) + "---\n"
            + document.content,
            encoding="utf-8",
        )

    def task(self, **overrides):
        from .support import ready_task

        return ready_task(developer=DEVELOPER, **overrides)


class EmptyVaultTest(LiveHarness):
    def test_a_vault_with_no_sprints_validates_the_contracts_and_passes(self):
        payload = self.verify_ok()
        self.assertEqual(payload["data"]["live_checked"], 0)

    def test_one_empty_draft_passes(self):
        self.empty_draft()
        payload = self.verify_ok()
        self.assertGreaterEqual(payload["data"]["live_checked"], 1)


class DraftValidationTest(LiveHarness):
    def test_an_invalid_state_enum_is_named(self):
        path = self.empty_draft()
        self.edit_frontmatter(path, lambda metadata: metadata.__setitem__("state", "bogus"))
        payload = self.verify_fail()
        self.assertTrue(self.issues(payload, code="INVALID_ENUM", field="state"), payload)

    def test_an_unknown_top_level_field_is_an_error(self):
        path = self.empty_draft()
        self.edit_frontmatter(path, lambda metadata: metadata.__setitem__("hand_edited", True))
        payload = self.verify_fail()
        self.assertTrue(self.issues(payload, code="UNKNOWN_FIELD", field="hand_edited"), payload)

    def test_a_planned_hours_mismatch_is_named(self):
        path = self.empty_draft()
        self.edit_frontmatter(path, lambda metadata: metadata.__setitem__("planned_hours", 6))
        payload = self.verify_fail()
        self.assertTrue(
            self.issues(payload, code="PLANNED_HOURS_MISMATCH", field="planned_hours"), payload
        )

    def test_a_missing_body_heading_is_named(self):
        path = self.empty_draft()
        text = path.read_text(encoding="utf-8")
        path.write_text(text.replace("## خلاصه", "## مرور"), encoding="utf-8")
        payload = self.verify_fail()
        self.assertTrue(self.issues(payload, code="HEADING_MISSING"), payload)

    def test_an_outdated_body_is_a_warning_without_strict(self):
        path = self.empty_draft()
        text = path.read_text(encoding="utf-8")
        path.write_text(text.replace("> این فایل", "> دست‌کاری‌شده"), encoding="utf-8")
        strict = self.payload(self.verify(), 2)
        self.assertTrue(self.issues(strict, code="STRICT_BODY_OUTDATED"), strict)
        loose = self.payload(
            self.vault_cli("templates", "verify", "--all"), 0
        )
        self.assertTrue(self.issues(loose, code="BODY_OUTDATED", severity="warning"), loose)

    def test_a_dangling_dedup_log_ref_is_named(self):
        path = self.empty_draft()
        self.empty_dedup()

        def add_task(metadata):
            task = self.task()
            task["dedup_log_ref"] = "D-0099"
            metadata["tasks"] = [task]
            metadata["state"], metadata["state_reason"] = model.derive_state([task])
            metadata["planned_hours"] = task["hours_needed"]

        self.edit_frontmatter(path, add_task)
        document = frontmatter.loads(path.read_text(encoding="utf-8"))
        path.write_text(
            "---\n"
            + yaml.safe_dump(dict(document.metadata), sort_keys=False, allow_unicode=True)
            + "---\n"
            + model.render_body(dict(document.metadata)),
            encoding="utf-8",
        )
        payload = self.verify_fail()
        self.assertTrue(
            self.issues(payload, code="CROSS_FILE_UNRESOLVED", field="tasks[0].dedup_log_ref"),
            payload,
        )


class ReviewValidationTest(LiveHarness):
    def test_a_valid_empty_review_passes(self):
        self.empty_draft()
        self.empty_review()
        self.verify_ok()

    def test_a_batch_task_must_exist_in_the_draft(self):
        self.empty_draft()
        path = self.empty_review()
        digest = "sha256:" + "0" * 64

        def add_batch(metadata):
            metadata["batches"] = [
                {
                    "review_id": f"{SPRINT}:{DEVELOPER}:R1",
                    "developer": DEVELOPER,
                    "round": 1,
                    "kind": "primary",
                    "plan_version": digest,
                    "capacity_snapshot": {},
                    "capacity_snapshot_hash": digest,
                    "tasks": [
                        {
                            "id": f"{DEVELOPER}-T9",
                            "hours": 6,
                            "task_hash": digest,
                            "decision": "pending",
                        }
                    ],
                    "report": {},
                    "decision": None,
                    "decided_by": None,
                    "decided_at": None,
                    "notes": None,
                    "late": False,
                    "consent_at": None,
                    "sprint_started_at": None,
                    "state": "open",
                    "edits": [],
                    "escalation": {"at": None, "reason": None},
                    "consent": None,
                }
            ]

        self.edit_frontmatter(path, add_batch)
        payload = self.verify_fail()
        self.assertTrue(
            self.issues(payload, code="CROSS_FILE_UNRESOLVED", field="batches[0].tasks[0].id"),
            payload,
        )

    def test_a_report_hash_mismatch_is_named(self):
        self.empty_draft()
        path = self.empty_review()

        def add_report(metadata):
            metadata["report_log"] = [
                {"review_id": f"{SPRINT}:primary", "at": AT, "kind": "primary_report",
                 "sha256": "sha256:" + "1" * 64, "text": "the exact report"},
            ]

        self.edit_frontmatter(path, add_report)
        payload = self.verify_fail()
        self.assertTrue(self.issues(payload, code="REPORT_HASH_MISMATCH"), payload)

    def test_a_missing_review_heading_is_named(self):
        self.empty_draft()
        path = self.empty_review()
        text = path.read_text(encoding="utf-8")
        path.write_text(text.replace("## گزارش ارسال", "## گزارش‌های ارسالی"), encoding="utf-8")
        payload = self.verify_fail()
        self.assertTrue(self.issues(payload, code="HEADING_MISSING"), payload)


class CarryValidationTest(LiveHarness):
    def test_a_valid_empty_carry_passes(self):
        self.empty_draft()
        self.empty_carry()
        self.verify_ok()

    def test_an_applied_proposal_without_an_import_row_is_named(self):
        self.empty_draft()
        path = self.empty_carry()
        self.edit_frontmatter(path, lambda metadata: metadata.update({"candidates": [], "proposals": []}))

        def add_applied(metadata):
            metadata["candidates"] = [
                {
                    "task_id": f"{DEVELOPER}-T1",
                    "jira_key": "PROJ-1",
                    "assignee": DEVELOPER,
                    "title": "Ship it",
                    "original_hours": 6,
                    "last_known_remaining": 4,
                    "jira_status_category": "In Progress",
                    "jira_status": "In Progress",
                    "flags": [],
                    "source_sprint": SPRINT,
                }
            ]
            proposal = {
                "task_id": f"{DEVELOPER}-T1",
                "jira_key": "PROJ-1",
                "kind": "reduced",
                "original_hours": 6,
                "last_known_remaining": 4,
                "proposed_remaining": 3,
                "progress_note": None,
                "blocked_reason": None,
                "scope_note": None,
                "source": "developer",
                "supplied_by": None,
                "verbatim_reply": "remain 3 reduced",
                "replied_at": AT,
                "proposal_version": "",
                "decision": "approved",
                "decided_by": ADMIN,
                "decided_at": AT,
                "apply_status": "applied",
                "applied_at": AT,
                "late": False,
                "last_error": None,
            }
            proposal["proposal_version"] = carry_engine.proposal_version(proposal, 1)
            metadata["proposals"] = [proposal]

        self.edit_frontmatter(path, add_applied)
        payload = self.verify_fail()
        self.assertTrue(self.issues(payload, code="CARRY_IMPORT_MISSING"), payload)

    def test_an_audit_sequence_gap_is_named(self):
        self.empty_draft()
        path = self.empty_carry()
        self.edit_frontmatter(
            path,
            lambda metadata: metadata.__setitem__(
                "audit",
                [{"seq": 2, "at": AT, "by": ADMIN, "role": "manager", "action": "x",
                  "task_id": None, "detail": None}],
            ),
        )
        payload = self.verify_fail()
        self.assertTrue(self.issues(payload, code="APPEND_ONLY_BROKEN"), payload)


class DedupValidationTest(LiveHarness):
    def test_a_valid_empty_log_passes(self):
        self.empty_draft()
        self.empty_dedup()
        self.verify_ok()

    def test_a_tampered_entry_hash_is_named(self):
        self.empty_draft()
        path = self.empty_dedup()
        self.edit_frontmatter(path, lambda metadata: metadata.update({"entries": []}))
        entry = {
            "log_id": "D-0001",
            "mode": "compact",
            "action": "search",
            "at": AT,
            "developer": DEVELOPER,
            "task_id": f"{DEVELOPER}-T1",
            "task_title": "Ship it",
            "query": None,
            "corpus": {"jira_results": 0, "draft_tasks": 0, "requests": 0},
            "candidates": [],
            "status": "clear",
            "decision": "new",
            "decided_by": DEVELOPER,
            "decided_at": AT,
            "rationale": None,
            "escalation": {"triggered": False, "reason": None, "manager": None,
                           "manager_decision": None},
            "resulting_jira_key": None,
            "prev_hash": dedup_engine.GENESIS,
        }
        entry["entry_hash"] = dedup_engine.entry_digest(entry)
        self.edit_frontmatter(path, lambda metadata: metadata.update({"entries": [entry]}))
        self.edit_frontmatter(
            path, lambda metadata: metadata["entries"][0].update({"entry_hash": "sha256:" + "0" * 64})
        )
        payload = self.verify_fail()
        self.assertTrue(self.issues(payload, code="DEDUP_LOG_CORRUPT"), payload)


class MetricsValidationTest(LiveHarness):
    def test_an_unknown_event_name_is_named(self):
        self.empty_draft()
        path = self.vault / "02_Daily_Reports" / "team-metrics" / f"{DEVELOPER}.yaml"
        metadata = yaml.safe_load(path.read_text(encoding="utf-8"))
        metadata["events"].append(
            {
                "schema_version": 1,
                "event_id": f"{SPRINT}:{DEVELOPER}:bogus.event:1",
                "event": "bogus.event",
                "at": AT,
                "sprint": SPRINT,
                "sprint_number": 12,
                "subject": DEVELOPER,
                "actor": DEVELOPER,
                "actor_role": "developer",
                "task_id": None,
                "pair_id": None,
                "payload": {},
            }
        )
        self.write_yaml_file(path, metadata)
        payload = self.verify_fail()
        self.assertTrue(self.issues(payload, code="METRICS_INVALID"), payload)

    def test_an_event_task_must_resolve_to_a_draft(self):
        self.empty_draft()
        path = self.vault / "02_Daily_Reports" / "team-metrics" / f"{DEVELOPER}.yaml"
        metadata = yaml.safe_load(path.read_text(encoding="utf-8"))
        metadata["events"].append(
            {
                "schema_version": 1,
                "event_id": f"{SPRINT}:{DEVELOPER}:task.ready:{DEVELOPER}-T9",
                "event": "task.ready",
                "at": AT,
                "sprint": SPRINT,
                "sprint_number": 12,
                "subject": DEVELOPER,
                "actor": DEVELOPER,
                "actor_role": "developer",
                "task_id": f"{DEVELOPER}-T9",
                "pair_id": None,
                "payload": {},
            }
        )
        self.write_yaml_file(path, metadata)
        payload = self.verify_fail()
        self.assertTrue(
            self.issues(payload, code="CROSS_FILE_UNRESOLVED", field="events[1].task_id"), payload
        )

    def test_a_failed_jira_snapshot_needs_a_null_done_count(self):
        self.empty_draft()
        path = self.sprint_dir() / "metrics-snapshot.yaml"
        self.write_yaml_file(
            path,
            {
                "schema_version": 1,
                "template_version": 1,
                "sprint": SPRINT,
                "sprint_number": 12,
                "start_date": "2026-12-05",
                "end_date": "2026-12-16",
                "method": "scrum",
                "timezone": "Asia/Tehran",
                "generated_at": AT,
                "generated_by": "nabat-scrum-agent",
                "event_count": 3,
                "jira_read": "failed",
                "team": {},
                "developers": [{"developer": DEVELOPER, "tasks_done_from_jira": 0}],
            },
        )
        payload = self.verify_fail()
        self.assertTrue(self.issues(payload, code="SNAPSHOT_JIRA_READ"), payload)


class FaultLedgerValidationTest(LiveHarness):
    def test_a_ledger_state_mismatch_is_named(self):
        path = self.vault / "02_Daily_Reports" / "team-metrics" / "fault-proposals.yaml"
        self.write_yaml_file(
            path,
            {
                "schema_version": 1,
                "template_version": 1,
                "proposals": [
                    {
                        "proposal_id": f"{SPRINT}:{DEVELOPER}:commitment_pattern",
                        "subject": DEVELOPER,
                        "type": "commitment_pattern",
                        "proposed_at": AT,
                        "deadline_at": AT,
                        "current_state": "recorded",
                        "current_severity": "low",
                        "cooldown_until_sprint": None,
                        "evidence": {},
                        "history": [{"at": AT, "state": "proposed", "by": "agent"}],
                    }
                ],
            },
        )
        payload = self.verify_fail()
        self.assertTrue(self.issues(payload, code="LEDGER_STATE_MISMATCH"), payload)


class MigrationTest(LiveHarness):
    def test_an_older_template_version_is_rejected_until_migrate_runs(self):
        path = self.empty_draft()
        self.edit_frontmatter(path, lambda metadata: metadata.__setitem__("template_version", 0))
        payload = self.verify_fail("TEMPLATE_MIGRATION_REQUIRED")
        self.assertTrue(self.issues(payload, code="TEMPLATE_OUTDATED"), payload)

        migrated = self.ok(
            "templates",
            "migrate",
            "--all",
            "--actor",
            ADMIN,
            env=self.admin_env(ADMIN),
        )
        self.assertEqual(len(migrated["data"]["migrated"]), 1)
        self.verify_ok()

    def test_migrate_is_idempotent(self):
        self.empty_draft()
        self.ok(
            "templates", "migrate", "--all", "--actor", ADMIN, env=self.admin_env(ADMIN)
        )
        second = self.ok(
            "templates", "migrate", "--all", "--actor", ADMIN, env=self.admin_env(ADMIN)
        )
        self.assertEqual(second["data"]["migrated"], [])

    def test_migrate_dry_run_writes_nothing(self):
        path = self.empty_draft()
        self.edit_frontmatter(path, lambda metadata: metadata.__setitem__("template_version", 0))
        before = path.read_text(encoding="utf-8")
        payload = self.payload(
            self.vault_cli(
                "templates", "migrate", "--all", "--actor", ADMIN, "--dry-run",
                env=self.admin_env(ADMIN),
            ),
            0,
        )
        self.assertEqual(payload["code"], "DRY_RUN")
        self.assertEqual(path.read_text(encoding="utf-8"), before)

    def test_migrate_requires_an_admin(self):
        self.empty_draft()
        payload = self.fail(
            "UNAUTHORIZED",
            "templates",
            "migrate",
            "--all",
            "--actor",
            DEVELOPER,
            env={"MM_ADMIN_USERS": ADMIN},
        )
        self.assertEqual(payload["code"], "UNAUTHORIZED")

    def test_a_newer_version_is_not_migrated(self):
        path = self.empty_draft()
        self.edit_frontmatter(path, lambda metadata: metadata.__setitem__("template_version", 2))
        payload = self.verify_fail("TEMPLATE_TOO_NEW")
        self.assertTrue(self.issues(payload, code="TEMPLATE_TOO_NEW"), payload)


class MetricsSeriesValidationTest(LiveHarness):
    """The append-only series section is validated by strict verification."""

    def series_point(self, **overrides):
        point = {
            "point_id": f"{SPRINT}:{DEVELOPER}:12",
            "sprint": SPRINT,
            "sprint_number": 12,
            "closed_at": AT,
            "tasks_planned": 4,
            "tasks_done": 2,
            "committed_hours": 24,
            "delivered_hours": 12,
            "merged_mrs": 1,
            "self_decisions": 0,
            "refusals": 1,
        }
        point.update(overrides)
        return point

    def series_log(self, point=None):
        self.empty_draft()
        path = self.vault / "02_Daily_Reports" / "team-metrics" / f"{DEVELOPER}.yaml"
        metadata = yaml.safe_load(path.read_text(encoding="utf-8"))
        metadata["series"] = [point if point is not None else self.series_point()]
        self.write_yaml_file(path, metadata)
        return path

    def test_a_valid_series_point_passes_strict_verification(self):
        self.series_log()
        self.verify_ok()

    def test_a_log_written_before_the_series_existed_passes_strict_verification(self):
        # The live vault contains logs from before S13. The series is optional
        # on read and must not become a mandatory migration.
        path = self.series_log()
        metadata = yaml.safe_load(path.read_text(encoding="utf-8"))
        metadata.pop("series")
        self.write_yaml_file(path, metadata)
        self.verify_ok()

    def test_a_stored_ratio_is_refused(self):
        path = self.series_log()
        point = self.series_point()
        point["utilization_pct"] = 42
        metadata = yaml.safe_load(path.read_text(encoding="utf-8"))
        metadata["series"] = [point]
        self.write_yaml_file(path, metadata)
        payload = self.verify_fail()
        self.assertTrue(
            self.issues(payload, code="METRICS_INVALID", field="series[0]"), payload
        )

    def test_a_duplicate_point_id_is_refused(self):
        point = self.series_point()
        path = self.series_log(point)
        metadata = yaml.safe_load(path.read_text(encoding="utf-8"))
        metadata["series"] = [point, dict(point)]
        self.write_yaml_file(path, metadata)
        payload = self.verify_fail()
        self.assertTrue(
            self.issues(
                payload, code="DUPLICATE_EVENT", field="series[1].point_id"
            ),
            payload,
        )

    def test_a_series_sprint_must_resolve(self):
        path = self.series_log(
            self.series_point(
                sprint="Sprint-99", sprint_number=99, point_id=f"Sprint-99:{DEVELOPER}:99"
            )
        )
        payload = self.verify_fail()
        self.assertTrue(
            self.issues(payload, code="CROSS_FILE_UNRESOLVED", field="series[0].sprint"),
            payload,
        )
