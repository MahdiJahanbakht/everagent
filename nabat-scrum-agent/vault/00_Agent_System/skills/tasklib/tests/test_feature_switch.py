"""The fail-closed feature switch and its admin command."""

from __future__ import annotations

import yaml

from .support import CliTestCase


class FeatureSwitchTest(CliTestCase):
    def setUp(self):
        super().setUp()
        self.write_team_mapping()

    def test_missing_switch_resolves_to_off(self):
        payload = self.ok("feature", "show")
        self.assertEqual(payload["data"]["mode"], "off")
        self.assertEqual(payload["data"]["source"], "missing")
        self.assertIs(payload["data"]["exists"], False)

    def test_admin_sets_live_and_the_file_records_who_and_why(self):
        payload = self.ok(
            "feature",
            "mode",
            "--mode",
            "live",
            "--actor",
            "@Admin",
            "--reason",
            "stage 2",
            "--cutover-sprint-number",
            "7",
            env=self.admin_env("admin"),
        )
        self.assertEqual(payload["data"]["mode"], "live")
        self.assertEqual(payload["data"]["previous_mode"], "off")

        document = yaml.safe_load((self.sprint_root / ".task-feature.yaml").read_text())
        self.assertEqual(document["mode"], "live")
        self.assertEqual(document["updated_by"], "admin")
        self.assertEqual(document["reason"], "stage 2")
        self.assertEqual(document["cutover_sprint_number"], 7)
        self.assertTrue(document["updated_at"])

        shown = self.ok("feature", "show")
        self.assertEqual(shown["data"]["mode"], "live")
        self.assertEqual(shown["data"]["source"], "file")
        self.assert_no_temp_files()

    def test_live_requires_a_cutover_sprint_number(self):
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
        self.assertEqual(payload["details"]["field"], "cutover_sprint_number")
        self.assertFalse((self.sprint_root / ".task-feature.yaml").exists())

    def test_live_reuses_the_existing_cutover_when_none_is_given(self):
        self.feature_mode("live", cutover=7)

        payload = self.ok(
            "feature", "mode", "--mode", "live", "--actor", "admin", env=self.admin_env()
        )

        self.assertEqual(payload["data"]["cutover_sprint_number"], 7)
        document = yaml.safe_load((self.sprint_root / ".task-feature.yaml").read_text())
        self.assertEqual(document["cutover_sprint_number"], 7)

    def test_switch_change_keeps_a_history(self):
        self.feature_mode("dry_run")
        self.feature_mode("live")

        document = yaml.safe_load((self.sprint_root / ".task-feature.yaml").read_text())
        self.assertEqual(document["mode"], "live")
        self.assertEqual([entry["mode"] for entry in document["history"]], ["dry_run"])

    def test_non_admin_cannot_change_the_switch(self):
        payload = self.fail(
            "UNAUTHORIZED",
            "feature",
            "mode",
            "--mode",
            "live",
            "--actor",
            "developer",
            env={"MM_ADMIN_USERS": "admin"},
        )
        self.assertIn("MM_ADMIN_USERS", payload["details"]["authority"])
        self.assertFalse((self.sprint_root / ".task-feature.yaml").exists())

    def test_empty_admin_list_fails_closed(self):
        self.fail(
            "UNAUTHORIZED",
            "feature",
            "mode",
            "--mode",
            "live",
            "--actor",
            "admin",
            env={},
        )

    def test_mode_change_is_dry_runnable(self):
        payload = self.ok(
            "feature",
            "mode",
            "--mode",
            "live",
            "--actor",
            "admin",
            "--cutover-sprint-number",
            "7",
            "--dry-run",
            env=self.admin_env(),
        )
        self.assertEqual(payload["code"], "DRY_RUN")
        self.assertIs(payload["dry_run"], True)
        self.assertEqual(payload["details"]["planned"][0]["mode"], "live")
        self.assertFalse((self.sprint_root / ".task-feature.yaml").exists())

    def test_unknown_mode_is_off(self):
        self.write_feature("schema_version: 1\nmode: yolo\n")
        payload = self.ok("feature", "show")
        self.assertEqual(payload["data"]["mode"], "off")
        self.assertEqual(payload["data"]["source"], "unknown")
        self.assertEqual(payload["data"]["declared_mode"], "yolo")
        self.assertTrue(payload["warnings"])

    def test_unparseable_switch_is_off(self):
        self.write_feature("mode: [unclosed\n")
        payload = self.ok("feature", "show")
        self.assertEqual(payload["data"]["mode"], "off")
        self.assertEqual(payload["data"]["source"], "invalid")

    def test_non_mapping_switch_is_off(self):
        self.write_feature("just a string\n")
        payload = self.ok("feature", "show")
        self.assertEqual(payload["data"]["mode"], "off")
        self.assertEqual(payload["data"]["source"], "invalid")

    def test_unreadable_switch_is_off(self):
        (self.sprint_root / ".task-feature.yaml").mkdir()
        payload = self.ok("feature", "show")
        self.assertEqual(payload["data"]["mode"], "off")
        self.assertEqual(payload["data"]["source"], "unreadable")
        self.assertTrue(payload["warnings"])

    def init_draft(self, *extra):
        return self.vault_cli(
            "draft", "init", "--sprint", "Sprint-12", "--actor", "jane.doe", *extra
        )

    def draft_path(self):
        return self.sprint_root / "Sprint-12" / "drafts" / "jane.doe.md"

    def test_a_mutation_fails_closed_when_the_switch_is_off(self):
        payload = self.fail("FEATURE_DISABLED", *self.init_args())
        self.assertIn("off", payload["message"])
        self.assertFalse(self.draft_path().exists())

    def test_a_mutation_fails_closed_on_an_unknown_mode(self):
        self.write_feature("mode: live-ish\n")
        self.fail("FEATURE_DISABLED", *self.init_args())

    def test_dry_run_switch_writes_nothing(self):
        self.write_registry()
        self.feature_mode("dry_run")
        payload = self.ok(*self.init_args())
        self.assertEqual(payload["code"], "DRY_RUN")
        self.assertIs(payload["dry_run"], True)
        self.assertEqual(payload["details"]["planned"][0]["action"], "create")
        self.assertFalse(self.draft_path().exists())

    def test_live_switch_allows_the_write(self):
        self.write_registry()
        self.make_live()
        payload = self.ok(*self.init_args())
        self.assertIs(payload["dry_run"], False)
        self.assertIsNone(payload["code"])
        self.assertTrue(self.draft_path().is_file())

    def init_args(self):
        return ("draft", "init", "--sprint", "Sprint-12", "--actor", "jane.doe")

    def test_admin_can_repair_an_unreadable_switch(self):
        self.write_feature("mode: [unclosed\n")
        payload = self.ok(
            "feature", "mode", "--mode", "live", "--actor", "admin",
            "--cutover-sprint-number", "7", env=self.admin_env()
        )
        self.assertEqual(payload["data"]["mode"], "live")
        self.assertTrue(payload["warnings"])
        self.assertEqual(self.ok("feature", "show")["data"]["mode"], "live")

    def test_invalid_mode_argument_is_a_usage_error(self):
        payload = self.payload(
            self.vault_cli(
                "feature", "mode", "--mode", "on", "--actor", "admin", env=self.admin_env()
            ),
            4,
        )
        self.assertEqual(payload["details"]["accepted"], ["off", "dry_run", "live"])
        self.assertFalse((self.sprint_root / ".task-feature.yaml").exists())

    def test_mode_is_written_into_a_missing_sprint_folder(self):
        vault = self.root / "fresh-vault"
        result = self.cli(
            "feature",
            "mode",
            "--mode",
            "live",
            "--actor",
            "admin",
            "--cutover-sprint-number",
            "7",
            "--vault",
            str(vault),
            env=self.admin_env(),
        )
        payload = self.payload(result, 0)
        self.assertEqual(payload["data"]["mode"], "live")
        self.assertTrue((vault / "01_Sprints" / ".task-feature.yaml").is_file())
