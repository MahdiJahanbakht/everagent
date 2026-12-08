"""The CLI envelope and exit-code contract."""

from __future__ import annotations

import json

from .support import CliTestCase


class EnvelopeTest(CliTestCase):
    def test_read_command_prints_one_envelope_and_nothing_else_on_stdout(self):
        result = self.vault_cli("feature", "show")
        payload = self.payload(result, 0)

        self.assertIs(payload["ok"], True)
        self.assertIsNone(payload["code"])
        self.assertEqual(payload["warnings"], [])
        self.assertEqual(payload["details"], {})
        self.assertIs(payload["dry_run"], False)
        self.assertTrue(payload["message"])
        self.assertEqual(payload["data"]["mode"], "off")

    def test_success_logs_go_to_stderr_only(self):
        result = self.vault_cli(
            "feature", "mode", "--mode", "live", "--actor", "admin",
            "--cutover-sprint-number", "7", env=self.admin_env()
        )
        payload = self.payload(result, 0)
        self.assertIs(payload["ok"], True)
        self.assertIn("tasklib", result.stderr)
        self.assertNotIn("tasklib", result.stdout)

    def test_usage_error_exits_4_with_envelope(self):
        result = self.cli("feature", "show", "--no-such-flag", "--vault", str(self.vault))
        payload = self.payload(result, 4)

        self.assertIs(payload["ok"], False)
        self.assertEqual(payload["code"], "USAGE_ERROR")
        self.assertIn("no-such-flag", payload["message"])
        self.assertNotIn("Traceback", result.stdout)
        self.assertIn("--no-such-flag", result.stderr)

    def test_missing_required_argument_exits_4(self):
        result = self.cli("feature", "mode", "--vault", str(self.vault))
        payload = self.payload(result, 4)
        self.assertEqual(payload["code"], "USAGE_ERROR")
        self.assertIn("--mode", payload["message"])

    def test_unexpected_failure_exits_3_with_internal_error_envelope(self):
        not_a_directory = self.root / "a-file"
        not_a_directory.write_text("not a vault", encoding="utf-8")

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
            str(not_a_directory),
            env=self.admin_env(),
        )
        payload = self.payload(result, 3)

        self.assertIs(payload["ok"], False)
        self.assertEqual(payload["code"], "INTERNAL_ERROR")
        self.assertIn("Traceback", result.stderr)

    def test_code_and_exit_code_come_from_one_contract(self):
        # A handled error is exit 2; usage is 4; an unexpected exception is 3;
        # success is 0. No command invents its own exit code.
        self.write_team_mapping()
        handled = self.cli(
            "draft",
            "init",
            "--sprint",
            "Sprint-12",
            "--actor",
            "jane.doe",
            "--vault",
            str(self.vault),
        )
        self.payload(handled, 2)
        self.assertEqual(json.loads(handled.stdout)["code"], "FEATURE_DISABLED")
