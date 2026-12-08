"""``templates verify`` over the five artifact contracts, through the CLI.

Every assertion is the JSON envelope, the exit code, or a contract file on
disk. A test copies the real ``99_Templates`` directory into its throwaway
vault, then edits one contract to prove the verifier notices. No network, no
Jira, no Mattermost.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

from .support import CliTestCase

CONTRACTS = (
    "task-draft",
    "manager-plan-review",
    "carry-over-review",
    "dedup-log",
    "team-metrics",
)


class ContractsTestCase(CliTestCase):
    def setUp(self):
        super().setUp()
        self.templates = self.vault / "99_Templates"
        self.templates.mkdir(parents=True, exist_ok=True)
        for name in CONTRACTS:
            shutil.copyfile(
                self.repo_templates / f"{name}-template.md",
                self.templates / f"{name}-template.md",
            )
        (self.vault / "02_Daily_Reports" / "team-metrics").mkdir(parents=True, exist_ok=True)

    def verify(self, *extra, exit_code=0):
        result = self.vault_cli("templates", "verify", "--all", "--strict", *extra)
        if exit_code == 0:
            payload = self.payload(result, 0)
            self.assertIs(payload["ok"], True, payload)
            return payload
        return self.payload(result, exit_code)

    def contract(self, name: str) -> Path:
        return self.templates / f"{name}-template.md"


class ValidContractsTest(ContractsTestCase):
    def test_a_vault_with_no_sprints_validates_the_contracts_and_passes(self):
        payload = self.verify()
        self.assertEqual(payload["code"], None)
        self.assertEqual(payload["data"]["contracts_checked"], 5)
        self.assertEqual(payload["data"]["live_checked"], 0)
        self.assertEqual(payload["data"]["errors"], [])
        self.assertEqual(payload["data"]["warnings"], [])

    def test_without_all_only_the_contracts_are_checked(self):
        payload = self.payload(
            self.vault_cli("templates", "verify", "--strict"), 0
        )
        self.assertIs(payload["ok"], True, payload)
        self.assertEqual(payload["data"]["contracts_checked"], 5)
        self.assertEqual(payload["data"]["live_checked"], 0)

    def test_the_data_block_names_every_contract(self):
        payload = self.verify()
        self.assertEqual(
            sorted(payload["data"]["contracts"]),
            sorted(f"{name}-template.md" for name in CONTRACTS),
        )


class InvalidContractsTest(ContractsTestCase):
    def test_a_missing_contract_fails(self):
        self.contract("dedup-log").unlink()
        payload = self.verify(exit_code=2)
        self.assertEqual(payload["code"], "TEMPLATE_INVALID")
        self.assertTrue(
            any("dedup-log" in json.dumps(issue) for issue in payload["data"]["errors"]),
            payload,
        )

    def test_a_contract_with_a_missing_heading_fails(self):
        path = self.contract("manager-plan-review")
        text = path.read_text(encoding="utf-8")
        path.write_text(text.replace("## دسته‌ها", "## بخش‌ها"), encoding="utf-8")
        payload = self.verify(exit_code=2)
        self.assertEqual(payload["code"], "TEMPLATE_INVALID")
        errors = payload["data"]["errors"]
        self.assertTrue(
            any(issue["code"] == "CONTRACT_HEADING_MISSING" for issue in errors), errors
        )
        self.assertTrue(any("دسته" in issue["message"] for issue in errors), errors)

    def test_a_contract_with_headings_out_of_order_fails(self):
        path = self.contract("task-draft")
        text = path.read_text(encoding="utf-8")
        reordered = (
            text.replace("## ظرفیت", "## TMP_CAPACITY")
            .replace("## خلاصه", "## ظرفیت")
            .replace("## TMP_CAPACITY", "## خلاصه")
        )
        path.write_text(reordered, encoding="utf-8")
        payload = self.verify(exit_code=2)
        self.assertEqual(payload["code"], "TEMPLATE_INVALID")

    def test_a_newer_contract_version_is_too_new(self):
        path = self.contract("carry-over-review")
        text = path.read_text(encoding="utf-8")
        path.write_text(
            text.replace("template_version: 1", "template_version: 2", 1),
            encoding="utf-8",
        )
        payload = self.verify(exit_code=2)
        self.assertEqual(payload["code"], "TEMPLATE_TOO_NEW")

    def test_a_contract_without_frontmatter_fails(self):
        self.contract("team-metrics").write_text("# not a contract\n", encoding="utf-8")
        payload = self.verify(exit_code=2)
        self.assertEqual(payload["code"], "TEMPLATE_INVALID")


class TemplatesUsageTest(ContractsTestCase):
    def test_an_unknown_verb_is_a_usage_error(self):
        payload = self.payload(self.vault_cli("templates", "launch", "--vault", str(self.vault)), 4)
        self.assertEqual(payload["code"], "USAGE_ERROR")

    def test_migrate_without_an_admin_actor_is_a_usage_error(self):
        result = self.vault_cli("templates", "migrate", "--all")
        self.assertEqual(result.returncode, 4, result.stdout)


class RepoTemplateFixtureTest(CliTestCase):
    """The repo's own contract set must pass the executable verifier."""

    def test_the_committed_contracts_validate(self):
        vault = self.root / "repo-vault"
        self.templates = vault / "99_Templates"
        self.templates.mkdir(parents=True)
        for name in CONTRACTS:
            shutil.copyfile(
                self.repo_templates / f"{name}-template.md",
                self.templates / f"{name}-template.md",
            )
        (vault / "02_Daily_Reports" / "team-metrics").mkdir(parents=True)
        payload = self.payload(
            self.cli("templates", "verify", "--all", "--strict", "--vault", str(vault)), 0
        )
        self.assertEqual(payload["data"]["contracts_checked"], 5)
