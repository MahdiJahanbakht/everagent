"""``manifest.json`` is the authoritative command and code registry."""

from __future__ import annotations

import json
import subprocess
import sys
import unittest

from .support import CLI, CliTestCase

SKILLS_DIR = CLI.parent.parent
MANIFEST = CLI.parent / "manifest.json"


class ManifestTest(CliTestCase):
    def setUp(self):
        super().setUp()
        self.document = json.loads(MANIFEST.read_text(encoding="utf-8"))

    def test_manifest_names_every_command_with_an_owner(self):
        names = [command["name"] for command in self.document["commands"]]
        self.assertEqual(len(names), len(set(names)), names)
        for command in self.document["commands"]:
            self.assertTrue(command["name"])
            self.assertTrue(command["skill"], command)
            self.assertIsInstance(command["mutates"], bool)
            self.assertIsInstance(command["requires_feature"], bool)

    def test_every_declared_code_has_one_exit_code(self):
        codes = self.document["codes"]
        self.assertIsInstance(codes["DRY_RUN"]["ok"], bool)
        self.assertIs(codes["DRY_RUN"]["ok"], True)
        for name, entry in codes.items():
            self.assertIn(entry["exit_code"], (0, 2, 3, 4), name)
            self.assertIsInstance(entry["ok"], bool, name)
            self.assertTrue(entry["description"], name)

    def test_codes_the_cli_can_emit_are_declared(self):
        for code in (
            "DRY_RUN",
            "FEATURE_DISABLED",
            "LOCK_TIMEOUT",
            "UNAUTHORIZED",
            "USAGE_ERROR",
            "INTERNAL_ERROR",
            "STALE_REVISION",
            "DRAFT_INVALID",
            "DRAFT_FROZEN",
            "DRAFT_NOT_FOUND",
            "UNKNOWN_SPRINT",
            "TEMPLATE_OUTDATED",
            "TEMPLATE_TOO_NEW",
            "CONSENT_STALE",
            "NO_OVERLOAD_GAP",
            "REVIEW_BLOCKED",
            "ALREADY_DECIDED",
            "DEDUP_REQUIRED",
            "DEDUP_UPDATE_INVALID",
            "DEDUP_LOG_CORRUPT",
            "REVIEW_NOT_FOUND",
            "REVIEW_NOT_READY",
            "ALREADY_REPORTED",
            "REVIEW_BATCH_NOT_FOUND",
            "STALE_PLAN",
            "FIELD_NOT_EDITABLE",
            "ROUND_CAP_REACHED",
            "REFINEMENT_CAP_REACHED",
            "ADHOC_NOT_OPEN",
            "OVERLOAD_CONSENT_REQUIRED",
            "NOTIFICATION_LEDGER_INVALID",
            "REQUEST_NOT_ESCALATED",
            "REQUEST_ALREADY_EXTENDED",
            "SELF_DECISION_EXCLUDED",
            "ADMIN_DEADLOCK",
            "CARRY_NOT_FOUND",
            "CARRY_CLOSED",
            "CARRY_AMBIGUOUS",
            "CARRY_REPLY_INVALID",
            "CARRY_JIRA_UNAVAILABLE",
            "STALE_PROPOSAL",
            "CARRY_NOT_ESTIMATE",
            "CARRY_SELF_DECISION",
            "CARRY_DEADLOCK",
            "NOT_AUTHORIZED",
            "METRICS_NOT_FOUND",
            "METRICS_INVALID",
            "METRICS_LOG_INVALID",
            "METRICS_WRITE_FAILED",
            "METRICS_SYNC_FAILED",
            "SNAPSHOT_ALREADY_WRITTEN",
            "FAULT_UNKNOWN_TYPE",
            "FAULT_PROPOSAL_EXISTS",
            "FAULT_COOLDOWN",
            "FAULT_ALREADY_DECIDED",
            "FAULT_SELF_DECISION",
            "FAULT_PROPOSAL_EXPIRED",
            "FAULT_PROPOSAL_NOT_FOUND",
            "FAULT_INVALID_SEVERITY",
            "FAULT_INVALID_REASON_CODE",
            "FAULT_CORRECTION_INVALID",
            "FAULT_LEDGER_INVALID",
            "PRUNE_RETENTION_INVALID",
        ):
            self.assertIn(code, self.document["codes"])

    def test_feature_switch_contract_is_fail_closed(self):
        switch = self.document["feature_switch"]
        self.assertEqual(switch["modes"], ["off", "dry_run", "live"])
        self.assertEqual(switch["default"], "off")
        self.assertEqual(switch["path"], "01_Sprints/.task-feature.yaml")

    def test_lock_contract_is_exclusive_with_a_ten_second_timeout(self):
        lock = self.document["lock"]
        self.assertEqual(lock["implementation"], "fcntl.flock")
        self.assertEqual(lock["scope"], "exclusive")
        self.assertEqual(lock["timeout_seconds"], 10)

    def test_every_declared_command_is_registered_in_the_cli(self):
        for command in self.document["commands"]:
            result = subprocess.run(
                [sys.executable, str(CLI), *command["name"].split(), "--help"],
                capture_output=True,
                text=True,
                env=self.environment(),
            )
            self.assertEqual(result.returncode, 0, f"{command['name']}: {result.stderr}")
            self.assertIn("usage:", result.stdout, command["name"])

    def test_requires_feature_matches_observed_behaviour(self):
        gated = [
            command["name"]
            for command in self.document["commands"]
            if command.get("requires_feature")
        ]
        self.assertEqual(
            sorted(gated),
            [
                "adhoc request",
                "capacity compute",
                "capacity declare",
                "capacity remove",
                "carry apply",
                "carry collect",
                "carry decide",
                "carry import",
                "carry open",
                "carry propose",
                "consent overload",
                "dedup decide",
                "dedup escalate",
                "dedup resolve",
                "dedup search",
                "draft init",
                "faults correct",
                "faults decide",
                "faults propose",
                "metrics prune",
                "metrics snapshot",
                "metrics sync",
                "pending answer",
                "request accept",
                "request accept-counter",
                "request cancel",
                "request counter",
                "request create",
                "request decline",
                "request extend",
                "request override",
                "request question",
                "request status",
                "request withdraw",
                "review accept",
                "review accept-all",
                "review cancel-task",
                "review edit",
                "review exempt",
                "review expire",
                "review open",
                "review send-back",
                "sample",
                "scheduler catch-up",
                "scheduler sweep",
                "scheduler tick",
                "submit",
                "task add",
                "task assign",
                "task cancel",
                "task confirm",
                "task decline",
                "task edit",
                "task request-change",
                "tasks cancel",
                "tasks post-approve",
                "tasks write",
                "template ingest",
                "template reset",
            ],
        )
        self.fail("FEATURE_DISABLED", "sample")
        self.ok("feature", "show")

    def test_undeclared_command_is_a_usage_error(self):
        payload = self.payload(self.cli("launch", "--vault", str(self.vault)), 4)
        self.assertEqual(payload["code"], "USAGE_ERROR")

    def test_the_package_is_runnable_as_a_module(self):
        result = subprocess.run(
            [sys.executable, "-m", "tasklib", "feature", "show", "--vault", str(self.vault)],
            capture_output=True,
            text=True,
            cwd=str(SKILLS_DIR),
            env=self.environment(),
        )
        payload = self.payload(result, 0)
        self.assertEqual(payload["data"]["mode"], "off")
