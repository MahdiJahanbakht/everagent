"""Draft init, show, and validate, observed through the CLI.

Every assertion is about the JSON envelope, the exit code, or the files in the
temp vault. No private helper is imported here except the pure model in
``test_draft_model.py``.
"""

from __future__ import annotations

import json
import subprocess
import sys

from .support import CLI, CliTestCase


class DraftTestCase(CliTestCase):
    """A temp vault with a registry, a team mapping, and a live switch."""

    DEVELOPER = "jane.doe"
    SPRINT = "Sprint-12"

    def setUp(self):
        super().setUp()
        self.write_team_mapping()
        self.write_registry()
        self.make_live()

    def init(self, *extra, actor=None, sprint=None):
        return self.ok(
            "draft",
            "init",
            "--sprint",
            sprint or self.SPRINT,
            "--actor",
            actor or self.DEVELOPER,
            *extra,
        )

    def show(self, *extra, actor=None, sprint=None):
        return self.ok(
            "draft",
            "show",
            "--sprint",
            sprint or self.SPRINT,
            "--actor",
            actor or self.DEVELOPER,
            *extra,
        )

    def validate(self, *extra, actor=None, sprint=None):
        return self.ok(
            "draft",
            "validate",
            "--sprint",
            sprint or self.SPRINT,
            "--actor",
            actor or self.DEVELOPER,
            *extra,
        )


class DraftInitTest(DraftTestCase):
    def test_mapped_developer_gets_a_canonical_draft(self):
        payload = self.init()
        self.assertIs(payload["ok"], True)
        self.assertIsNone(payload["code"])
        self.assertEqual(payload["data"]["created"], True)
        self.assertEqual(payload["data"]["revision"], 1)
        self.assertEqual(payload["data"]["state"], "drafting")

        path = self.draft_path(self.SPRINT, self.DEVELOPER)
        self.assertTrue(path.is_file())
        metadata, body = self.read_draft(self.SPRINT, self.DEVELOPER)

        self.assertEqual(metadata["schema_version"], 1)
        self.assertEqual(metadata["template_version"], 1)
        self.assertEqual(metadata["sprint"], self.SPRINT)
        self.assertEqual(metadata["sprint_number"], 12)
        self.assertIs(metadata["sprint_registered"], True)
        self.assertEqual(metadata["developer"], self.DEVELOPER)
        self.assertEqual(metadata["display_name"], "Jane Doe")
        self.assertEqual(metadata["state"], "drafting")
        self.assertEqual(metadata["revision"], 1)
        self.assertEqual(metadata["updated_by"], self.DEVELOPER)
        self.assertEqual(metadata["tasks"], [])
        self.assertEqual(metadata["requests"], [])
        self.assertEqual(len(metadata["audit"]), 1)
        self.assertEqual(metadata["audit"][0]["seq"], 1)
        self.assertEqual(metadata["audit"][0]["by"], self.DEVELOPER)
        self.assertEqual(metadata["audit"][0]["role"], "developer")
        self.assertEqual(metadata["audit"][0]["action"], "intake.started")
        self.assertTrue(metadata["created_at"])
        self.assertTrue(metadata["updated_at"])

        self.assertTrue(body.startswith("# پیش‌نویس — Jane Doe · Sprint-12"))
        self.assertIn("نسخه 1", body)
        self.assertIn("## خلاصه", body)
        self.assertIn("## تسک‌ها", body)
        self.assertIn("## حسابرسی", body)
        self.assert_no_temp_files(path.parent)

    def test_show_reads_the_parsed_draft_and_derived_state(self):
        self.init()
        payload = self.show()
        self.assertEqual(payload["data"]["revision"], 1)
        self.assertEqual(payload["data"]["state"], "drafting")
        self.assertEqual(payload["data"]["derived_state"], "drafting")
        self.assertEqual(payload["data"]["draft"]["developer"], self.DEVELOPER)
        self.assertEqual(payload["data"]["draft"]["sprint"], self.SPRINT)
        self.assertEqual(payload["data"]["draft"]["audit"][0]["action"], "intake.started")

    def test_validate_accepts_a_fresh_draft(self):
        self.init()
        payload = self.validate()
        self.assertIs(payload["ok"], True)
        self.assertIs(payload["data"]["valid"], True)
        self.assertEqual(payload["data"]["errors"], [])
        self.assertEqual(payload["data"]["state"], "drafting")

    def test_init_is_idempotent_and_returns_the_existing_draft(self):
        self.init()
        payload = self.init()
        self.assertEqual(payload["data"]["created"], False)
        self.assertEqual(payload["data"]["revision"], 1)
        self.assertEqual(len(self.read_draft(self.SPRINT, self.DEVELOPER)[0]["audit"]), 1)

    def test_unknown_sender_gets_one_refusal_and_no_file(self):
        payload = self.fail(
            "UNAUTHORIZED",
            "draft",
            "init",
            "--sprint",
            self.SPRINT,
            "--actor",
            "stranger",
            env=self.admin_env("alice.admin"),
        )
        self.assertIn("team-mapping", payload["message"])
        self.assertEqual(payload["details"]["reason"], "unknown_sender")
        self.assertFalse(self.draft_path(self.SPRINT, "stranger").exists())

    def test_admin_in_mm_admin_users_is_recognized_but_cannot_own_a_draft_unmapped(self):
        payload = self.fail(
            "UNAUTHORIZED",
            "draft",
            "init",
            "--sprint",
            self.SPRINT,
            "--actor",
            "root.admin",
            env=self.admin_env("root.admin"),
        )
        self.assertEqual(payload["details"]["reason"], "admin_not_mapped")
        self.assertFalse(self.draft_path(self.SPRINT, "root.admin").exists())

    def test_admin_may_initialize_a_mapped_developers_draft(self):
        payload = self.ok(
            "draft",
            "init",
            "--sprint",
            self.SPRINT,
            "--actor",
            "alice.admin",
            "--developer",
            self.DEVELOPER,
            env=self.admin_env("alice.admin"),
        )
        self.assertEqual(payload["data"]["developer"], self.DEVELOPER)
        metadata, _ = self.read_draft(self.SPRINT, self.DEVELOPER)
        self.assertEqual(metadata["audit"][0]["by"], "alice.admin")
        self.assertEqual(metadata["audit"][0]["role"], "manager")

    def test_init_requires_the_feature_switch(self):
        (self.sprint_root / ".task-feature.yaml").unlink()
        payload = self.fail(
            "FEATURE_DISABLED",
            "draft",
            "init",
            "--sprint",
            self.SPRINT,
            "--actor",
            self.DEVELOPER,
        )
        self.assertFalse(self.draft_path(self.SPRINT, self.DEVELOPER).exists())
        self.assertFalse(
            (self.sprint_root / self.SPRINT / "drafts" / f"{self.DEVELOPER}.md.lock").exists()
        )

    def test_init_is_dry_runnable(self):
        payload = self.ok(
            "draft",
            "init",
            "--sprint",
            self.SPRINT,
            "--actor",
            self.DEVELOPER,
            "--dry-run",
        )
        self.assertEqual(payload["code"], "DRY_RUN")
        self.assertIs(payload["dry_run"], True)
        self.assertEqual(payload["details"]["planned"][0]["action"], "create")
        self.assertFalse(self.draft_path(self.SPRINT, self.DEVELOPER).exists())

    def test_concurrent_reads_never_see_a_partial_draft(self):
        workers = [
            subprocess.Popen(
                [
                    sys.executable,
                    str(CLI),
                    "draft",
                    "init",
                    "--sprint",
                    self.SPRINT,
                    "--actor",
                    self.DEVELOPER,
                    "--vault",
                    str(self.vault),
                ],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                env=self.environment(),
            )
            for _ in range(5)
        ]
        reads = 0
        try:
            while True:
                result = self.vault_cli(
                    "draft",
                    "show",
                    "--sprint",
                    self.SPRINT,
                    "--actor",
                    self.DEVELOPER,
                )
                payload = json.loads(result.stdout)
                if result.returncode == 0:
                    self.assertEqual(payload["data"]["revision"], 1)
                    self.assertEqual(payload["data"]["state"], "drafting")
                    reads += 1
                else:
                    self.assertEqual(result.returncode, 2, result.stderr)
                    self.assertEqual(payload["code"], "DRAFT_NOT_FOUND", payload)
                if all(worker.poll() is not None for worker in workers):
                    break
        finally:
            results = [worker.communicate(timeout=30) for worker in workers]
        for worker, (stdout, stderr) in zip(workers, results):
            self.assertEqual(worker.returncode, 0, stderr)
            self.assertIn('"ok": true', stdout)
        self.assertGreater(reads, 0, "the reader never observed the completed Draft")
        self.assert_no_temp_files(self.draft_path(self.SPRINT, self.DEVELOPER).parent)

    def test_concurrent_init_produces_one_complete_draft(self):
        workers = [
            subprocess.Popen(
                [
                    sys.executable,
                    str(CLI),
                    "draft",
                    "init",
                    "--sprint",
                    self.SPRINT,
                    "--actor",
                    self.DEVELOPER,
                    "--vault",
                    str(self.vault),
                ],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                env=self.environment(),
            )
            for _ in range(5)
        ]
        results = [worker.communicate(timeout=30) for worker in workers]
        for worker, (stdout, stderr) in zip(workers, results):
            self.assertEqual(worker.returncode, 0, stderr)
            self.assertIn('"ok": true', stdout)

        metadata, _ = self.read_draft(self.SPRINT, self.DEVELOPER)
        self.assertEqual(metadata["revision"], 1)
        self.assertEqual(len(metadata["audit"]), 1)
        self.assert_no_temp_files(self.draft_path(self.SPRINT, self.DEVELOPER).parent)


def make_task(**overrides):
    """A complete task from the artifact contract, used as a validation fixture."""
    task = {
        "id": "jane.doe-T1",
        "title": "Add SSO callback validation",
        "creator": "jane.doe",
        "assignee": "jane.doe",
        "cause": "The SSO callback accepts unsigned state and can be replayed.",
        "proposed_solution": "Validate state and nonce, reject replays, and add tests.",
        "acceptance_criteria": [
            "State and nonce are validated on every callback.",
            "Replay attempts are rejected with a test.",
        ],
        "hours_needed": 6,
        "origin": "sprint-plan",
        "phase": "sprint-start",
        "state": "ready",
        "dedup_status": "clear",
        "dedup_reason": None,
        "dedup_candidates": [],
        "dedup_resolution": "new",
        "dedup_resolution_key": None,
        "dedup_override": False,
        "dedup_resolved_by": "jane.doe",
        "dedup_resolved_at": "2026-11-20T10:04:00+03:30",
        "dedup_log_ref": "D-0001",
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
            "reporter": "jane.doe",
            "reporter_source": "creator",
            "write_status": "pending",
            "pending_action": "create",
            "gate_reason": "sprint_not_active",
            "cancel_mode": None,
            "written_at": None,
            "last_error": None,
            "attempts": 0,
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
        "created_at": "2026-11-20T10:00:00+03:30",
        "updated_at": "2026-11-20T10:04:00+03:30",
        "updated_by": "jane.doe",
    }
    task.update(overrides)
    return task


class DraftRevisionTest(DraftTestCase):
    def test_stale_base_revision_is_rejected_and_nothing_changes(self):
        self.init()
        payload = self.fail(
            "STALE_REVISION",
            "draft",
            "init",
            "--sprint",
            self.SPRINT,
            "--actor",
            self.DEVELOPER,
            "--base-revision",
            "99",
        )
        self.assertEqual(payload["details"]["base_revision"], 99)
        self.assertEqual(payload["details"]["current_revision"], 1)
        metadata, _ = self.read_draft(self.SPRINT, self.DEVELOPER)
        self.assertEqual(metadata["revision"], 1)

    def test_matching_base_revision_returns_the_existing_draft(self):
        self.init()
        payload = self.ok(
            "draft",
            "init",
            "--sprint",
            self.SPRINT,
            "--actor",
            self.DEVELOPER,
            "--base-revision",
            "1",
        )
        self.assertEqual(payload["data"]["created"], False)
        self.assertEqual(payload["data"]["revision"], 1)

    def test_base_revision_against_a_missing_draft_is_stale(self):
        payload = self.fail(
            "STALE_REVISION",
            "draft",
            "init",
            "--sprint",
            self.SPRINT,
            "--actor",
            "john.smith",
            "--base-revision",
            "3",
        )
        self.assertIsNone(payload["details"]["current_revision"])
        self.assertFalse(self.draft_path(self.SPRINT, "john.smith").exists())

    def test_base_revision_zero_creates_a_missing_draft(self):
        payload = self.ok(
            "draft",
            "init",
            "--sprint",
            self.SPRINT,
            "--actor",
            "john.smith",
            "--base-revision",
            "0",
        )
        self.assertEqual(payload["data"]["created"], True)


class DraftStateTest(DraftTestCase):
    def test_derived_state_is_recomputed_and_a_hand_set_mismatch_is_rejected(self):
        self.init()
        metadata, body = self.read_draft(self.SPRINT, self.DEVELOPER)
        metadata["tasks"] = [make_task()]
        metadata["planned_hours"] = 6
        metadata["state"] = "manager_review"
        metadata["state_reason"] = "hand set"
        self.write_draft(self.SPRINT, self.DEVELOPER, metadata, body)

        payload = self.fail(
            "DRAFT_INVALID",
            "draft",
            "validate",
            "--sprint",
            self.SPRINT,
            "--actor",
            self.DEVELOPER,
        )
        codes = [error["code"] for error in payload["details"]["errors"]]
        self.assertIn("STATE_MISMATCH", codes)
        self.assertIn("وضعیت ذخیره‌شده", payload["message"])

    def test_validate_accepts_the_derived_ready_state(self):
        self.init()
        metadata, body = self.read_draft(self.SPRINT, self.DEVELOPER)
        metadata["tasks"] = [make_task()]
        metadata["planned_hours"] = 6
        metadata["state"] = "ready"
        metadata["state_reason"] = "1 task(s) ready for review"
        self.write_draft(self.SPRINT, self.DEVELOPER, metadata, body)

        payload = self.validate()
        self.assertEqual(payload["data"]["state"], "ready")
        self.assertEqual(payload["data"]["derived_state"], "ready")
        self.assertEqual(payload["data"]["errors"], [])
        self.assertTrue(
            any(warning["code"] == "BODY_OUTDATED" for warning in payload["data"]["warnings"])
        )

    def test_all_cancelled_tasks_derive_a_cancelled_draft(self):
        self.init()
        metadata, body = self.read_draft(self.SPRINT, self.DEVELOPER)
        metadata["tasks"] = [make_task(state="cancelled")]
        metadata["planned_hours"] = 0
        metadata["state"] = "cancelled"
        metadata["state_reason"] = "all 1 task(s) cancelled"
        self.write_draft(self.SPRINT, self.DEVELOPER, metadata, body)

        payload = self.validate()
        self.assertEqual(payload["data"]["derived_state"], "cancelled")

    def test_show_reports_the_derived_state_without_writing(self):
        self.init()
        metadata, body = self.read_draft(self.SPRINT, self.DEVELOPER)
        metadata["tasks"] = [make_task(state="manager_review")]
        metadata["planned_hours"] = 6
        metadata["state"] = "drafting"
        self.write_draft(self.SPRINT, self.DEVELOPER, metadata, body)

        payload = self.show()
        self.assertEqual(payload["data"]["state"], "drafting")
        self.assertEqual(payload["data"]["derived_state"], "manager_review")
        self.assertEqual(self.read_draft(self.SPRINT, self.DEVELOPER)[0]["revision"], 1)


class DraftBodyTest(DraftTestCase):
    def test_generated_body_matches_the_frontmatter(self):
        self.init()
        metadata, body = self.read_draft(self.SPRINT, self.DEVELOPER)
        self.assertEqual(body.splitlines()[0], "# پیش‌نویس — Jane Doe · Sprint-12")
        self.assertIn(
            f"> نسخه 1 · آخرین به‌روزرسانی {metadata['updated_at']} توسط jane.doe.", body
        )
        self.assertIn("| وضعیت | drafting — هنوز تسکی نیست |", body)
        self.assertIn("| اسپرینت | Sprint-12 (12) |", body)
        self.assertIn("| ثبت‌شده | true |", body)
        self.assertIn("| تسک‌ها | 0 (0 نوشته‌شده، 0 لغوشده) |", body)
        self.assertIn("| برنامه‌ریزی‌شده / ظرفیت | 0h / — |", body)
        self.assertIn("| درصد استفاده | — |", body)
        self.assertIn("| بازبینی | دور 1 · — · نسخه برنامه — |", body)
        self.assertIn("| — | — | — | — | — | 0h | — | false |", body)
        self.assertIn("### روزهای مرخصی اعلام‌شده", body)
        self.assertIn("## تسک‌ها\n\n—", body)
        self.assertIn("| 1 |", body)
        self.assertIn("intake.started", body)
        self.assertIn("## متریک‌های ثبت‌شده", body)

    def test_hand_edited_body_is_reported_and_never_trusted(self):
        self.init()
        metadata, body = self.read_draft(self.SPRINT, self.DEVELOPER)
        self.write_draft(self.SPRINT, self.DEVELOPER, metadata, body + "\nHAND EDIT\n")

        payload = self.validate()
        self.assertEqual(payload["data"]["errors"], [])
        self.assertTrue(
            any(warning["code"] == "BODY_OUTDATED" for warning in payload["data"]["warnings"])
        )
        shown = self.show()
        self.assertIs(shown["data"]["body_matches"], False)

    def test_a_frontmatter_change_makes_the_body_outdated(self):
        self.init()
        metadata, body = self.read_draft(self.SPRINT, self.DEVELOPER)
        metadata["display_name"] = "Jane Q. Doe"
        self.write_draft(self.SPRINT, self.DEVELOPER, metadata, body)

        payload = self.validate()
        self.assertEqual(payload["data"]["errors"], [])
        self.assertTrue(
            any(warning["code"] == "BODY_OUTDATED" for warning in payload["data"]["warnings"])
        )


class DraftTemplateTest(DraftTestCase):
    def test_installed_contract_declares_the_same_version_as_the_helper(self):
        import frontmatter

        template = CLI.parents[3] / "99_Templates" / "task-draft-template.md"
        self.assertTrue(template.is_file())
        document = frontmatter.loads(template.read_text(encoding="utf-8"))
        self.assertEqual(document.metadata["template"], "task-draft")
        self.assertEqual(document.metadata["template_version"], 1)
        self.assertEqual(document.metadata["schema_version"], 1)

    def test_a_newer_record_template_is_rejected(self):
        self.init()
        metadata, body = self.read_draft(self.SPRINT, self.DEVELOPER)
        metadata["template_version"] = 2
        self.write_draft(self.SPRINT, self.DEVELOPER, metadata, body)

        payload = self.fail(
            "TEMPLATE_TOO_NEW",
            "draft",
            "validate",
            "--sprint",
            self.SPRINT,
            "--actor",
            self.DEVELOPER,
        )
        self.assertIn("newer", payload["message"])

    def test_an_older_record_template_is_rejected(self):
        self.init()
        metadata, body = self.read_draft(self.SPRINT, self.DEVELOPER)
        metadata["template_version"] = 0
        self.write_draft(self.SPRINT, self.DEVELOPER, metadata, body)

        payload = self.fail(
            "TEMPLATE_OUTDATED",
            "draft",
            "validate",
            "--sprint",
            self.SPRINT,
            "--actor",
            self.DEVELOPER,
        )
        self.assertIn("older", payload["message"])

    def test_the_installed_contract_beside_the_helper_supplies_the_version(self):
        self.init()
        # The target vault has no 99_Templates, so the installed contract beside
        # the helper is used; the warning never blocks a valid Draft.
        payload = self.validate()
        self.assertIs(payload["data"]["valid"], True)
        self.assertEqual(payload["data"]["installed_template_version"], 1)

    def test_a_tampered_contract_cannot_loosen_the_installed_version(self):
        self.write_text(
            "99_Templates/task-draft-template.md",
            "---\ntemplate: task-draft\ntemplate_version: 2\nschema_version: 1\n---\n\ncontract\n",
        )
        payload = self.init()
        self.assertEqual(payload["data"]["template_version"], 1)
        self.assertTrue(any("authoritative" in warning for warning in payload["warnings"]))


class DraftTargetTest(DraftTestCase):
    def test_unknown_sprint_is_rejected_with_candidates(self):
        payload = self.fail(
            "UNKNOWN_SPRINT",
            "draft",
            "init",
            "--sprint",
            "Sprint-99",
            "--actor",
            self.DEVELOPER,
        )
        self.assertEqual(payload["details"]["candidates"], ["Sprint-12"])
        self.assertFalse((self.sprint_root / "Sprint-99").exists())

    def test_provisional_flag_allows_an_unregistered_sprint(self):
        payload = self.ok(
            "draft",
            "init",
            "--sprint",
            "Sprint-99",
            "--actor",
            self.DEVELOPER,
            "--provisional",
        )
        self.assertEqual(payload["data"]["sprint_registered"], False)
        self.assertIsNone(payload["data"]["sprint_number"])

    def test_an_empty_registry_makes_the_draft_provisional_by_default(self):
        self.write_registry([])
        payload = self.ok(
            "draft",
            "init",
            "--sprint",
            "Sprint-99",
            "--actor",
            self.DEVELOPER,
        )
        self.assertEqual(payload["data"]["sprint_registered"], False)

    def test_folder_traversal_in_the_sprint_name_is_a_usage_error(self):
        for name in ("../escape", "Sprint-12/../escape", "..", "Sprint-12/sub"):
            payload = self.payload(
                self.vault_cli(
                    "draft",
                    "init",
                    "--sprint",
                    name,
                    "--actor",
                    self.DEVELOPER,
                ),
                4,
            )
            self.assertEqual(payload["code"], "USAGE_ERROR", name)
        self.assertFalse((self.vault / "escape").exists())
        self.assertFalse((self.sprint_root / "Sprint-12" / "sub").exists())

    def test_show_does_not_create_a_lock(self):
        self.init()
        lock = self.draft_path(self.SPRINT, self.DEVELOPER).with_suffix(".md.lock")
        if lock.exists():
            lock.unlink()
        self.show()
        self.assertFalse(lock.exists())

    def test_show_of_a_missing_draft_is_not_found(self):
        payload = self.fail(
            "DRAFT_NOT_FOUND",
            "draft",
            "show",
            "--sprint",
            self.SPRINT,
            "--actor",
            "john.smith",
        )
        self.assertFalse(self.draft_path(self.SPRINT, "john.smith").exists())


class DraftPrivacyTest(DraftTestCase):
    def setUp(self):
        super().setUp()
        self.init()

    def test_another_developer_cannot_read_the_draft(self):
        payload = self.fail(
            "UNAUTHORIZED",
            "draft",
            "show",
            "--sprint",
            self.SPRINT,
            "--actor",
            "john.smith",
            "--developer",
            self.DEVELOPER,
        )
        self.assertEqual(payload["details"]["reason"], "not_your_draft")

    def test_an_admin_can_read_another_developers_draft(self):
        payload = self.ok(
            "draft",
            "show",
            "--sprint",
            self.SPRINT,
            "--actor",
            "alice.admin",
            "--developer",
            self.DEVELOPER,
            env=self.admin_env("alice.admin"),
        )
        self.assertEqual(payload["data"]["developer"], self.DEVELOPER)

    def test_an_unknown_sender_cannot_probe_for_a_draft(self):
        payload = self.fail(
            "UNAUTHORIZED",
            "draft",
            "show",
            "--sprint",
            self.SPRINT,
            "--actor",
            "stranger",
        )
        self.assertEqual(payload["details"]["reason"], "unknown_sender")

    def test_a_mapped_admin_without_a_mapping_cannot_be_the_owner(self):
        payload = self.fail(
            "UNAUTHORIZED",
            "draft",
            "init",
            "--sprint",
            self.SPRINT,
            "--actor",
            "root.admin",
            env=self.admin_env("root.admin"),
        )
        self.assertEqual(payload["details"]["reason"], "admin_not_mapped")


class DraftMalformedFrontmatterTest(DraftTestCase):
    def test_a_malformed_nested_mapping_is_a_validation_error_not_a_crash(self):
        self.init()
        metadata, body = self.read_draft(self.SPRINT, self.DEVELOPER)
        metadata["tasks"] = [make_task(jira="not a mapping", carry=["not", "a", "mapping"])]
        metadata["planned_hours"] = 6
        metadata["state"] = "ready"
        self.write_draft(self.SPRINT, self.DEVELOPER, metadata, body)

        payload = self.fail(
            "DRAFT_INVALID",
            "draft",
            "validate",
            "--sprint",
            self.SPRINT,
            "--actor",
            self.DEVELOPER,
        )
        codes = [error["code"] for error in payload["details"]["errors"]]
        self.assertIn("INVALID_TYPE", codes)
        self.assertNotIn("INTERNAL_ERROR", codes)


class DraftRegistryFailureTest(DraftTestCase):
    def test_a_corrupt_registry_blocks_init_with_a_clear_reason(self):
        self.write_text("01_Sprints/sprint-registry.yaml", "sprints: [unclosed\n")
        payload = self.fail(
            "UNKNOWN_SPRINT",
            "draft",
            "init",
            "--sprint",
            self.SPRINT,
            "--actor",
            self.DEVELOPER,
        )
        self.assertEqual(payload["details"]["reason"], "registry_invalid")
        self.assertFalse(self.draft_path(self.SPRINT, self.DEVELOPER).exists())

    def test_show_and_validate_do_not_depend_on_the_registry(self):
        self.init()
        self.write_text("01_Sprints/sprint-registry.yaml", "sprints: [unclosed\n")
        self.assertEqual(self.show()["data"]["revision"], 1)
        self.assertIs(self.validate()["data"]["valid"], True)
