"""``manifest.json`` is the authoritative command and code registry."""

from __future__ import annotations

import json
import re
import subprocess
import sys
import unittest
from pathlib import Path

from .support import CLI, CliTestCase

SKILLS_DIR = CLI.parent.parent
MANIFEST = CLI.parent / "manifest.json"
TESTS_DIR = Path(__file__).resolve().parent
if str(SKILLS_DIR) not in sys.path:
    sys.path.insert(0, str(SKILLS_DIR))

from tasklib import cli as cli_module  # noqa: E402
from tasklib import entrypoint  # noqa: E402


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
            "CARRY_NOT_FOUND",
            "CARRY_CLOSED",
            "CARRY_AMBIGUOUS",
            "CARRY_REPLY_INVALID",
            "CARRY_JIRA_UNAVAILABLE",
            "STALE_PROPOSAL",
            "CARRY_NOT_ESTIMATE",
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

    def test_every_feature_command_is_documented_in_its_owning_skill(self):
        # The manifest owns the command list; a skill that implements a command
        # without documenting it leaves the agent to improvise (for example a
        # shell redirect that bypasses the audited `feature mode`).
        page = (SKILLS_DIR / "task-approval" / "SKILL.md").read_text(encoding="utf-8")
        for command in self.document["commands"]:
            if command["name"].split()[0] != "feature":
                continue
            self.assertIn(command["name"], page, command["name"])

    def test_feature_disabled_guidance_names_the_admin_command(self):
        page = (SKILLS_DIR / "task-intake" / "SKILL.md").read_text(encoding="utf-8")
        self.assertIn("FEATURE_DISABLED", page)
        self.assertIn("feature mode --mode live", page)
        self.assertIn("Never suggest editing", page)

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
                "capacity holiday add",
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
                "metrics digest",
                "metrics prune",
                "metrics snapshot",
                "metrics sync",
                "pending answer",
                "request accept",
                "request accept-counter",
                "request cancel",
                "request contest",
                "request counter",
                "request create",
                "request decline",
                "request extend",
                "request override",
                "request question",
                "request status",
                "request uphold",
                "request withdraw",
                "review accept",
                "review accept-all",
                "review cancel-task",
                "review edit",
                "review exempt",
                "review expire",
                "review open",
                "review send-back",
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


class OwnershipAndReachabilityTest(CliTestCase):
    """The manifest's ownership, entry points, and test reachability agree."""

    def setUp(self):
        super().setUp()
        self.document = json.loads(MANIFEST.read_text(encoding="utf-8"))

    def test_every_command_belongs_to_a_known_skill_with_an_entry_point(self):
        skills = {command["skill"] for command in self.document["commands"]}
        self.assertTrue(skills <= set(entrypoint.known_skills()), skills)
        for skill in skills:
            self.assertTrue((SKILLS_DIR / entrypoint.ENTRY_POINTS[skill]).is_file(), skill)

    def test_each_entry_point_registers_exactly_its_owners_commands(self):
        # Meta-test, not a behavior test: argparse exposes no public way to
        # enumerate subcommands, so this reads ``_actions`` to prove the pruned
        # parser and the manifest agree. Every command is also invoked for real
        # in ``test_every_declared_command_is_registered_in_the_cli``.
        for skill in entrypoint.known_skills():
            owned = {
                command["name"]
                for command in self.document["commands"]
                if command["skill"] == skill
            }
            self.assertEqual(set(entrypoint.commands_for_skill(skill)), owned, skill)
            parser = cli_module.build_parser(skill)
            root = next(
                action
                for action in parser._actions
                if action.__class__.__name__ == "_SubParsersAction"
            )
            registered: set[str] = set()

            def walk(prefix: str, node) -> None:
                verbs = [
                    action
                    for action in node._actions
                    if action.__class__.__name__ == "_SubParsersAction"
                ]
                if not verbs:
                    registered.add(prefix)
                    return
                for verb, child in verbs[0].choices.items():
                    walk(f"{prefix} {verb}", child)

            for group, group_parser in root.choices.items():
                walk(group, group_parser)
            self.assertEqual(registered, owned, skill)

    def test_a_skill_entry_point_refuses_another_skills_command(self):
        commands = self.document["commands"]
        for skill in entrypoint.known_skills():
            parser = cli_module.build_parser(skill)
            foreign = [
                command for command in commands if command["skill"] != skill
            ]
            refused = 0
            for command in foreign:
                tokens = command["name"].split()
                probe = tokens[:2] if len(tokens) > 1 else tokens
                try:
                    parser.parse_args(probe)
                except cli_module.UsageError:
                    refused += 1
                except SystemExit:
                    refused += 1
            self.assertEqual(refused, len(foreign), f"{skill} accepted a foreign command")

    def test_every_command_is_exercised_by_at_least_one_test(self):
        sources = {
            path.name: path.read_text(encoding="utf-8")
            for path in TESTS_DIR.glob("test_*.py")
        }
        missing = []
        for command in self.document["commands"]:
            tokens = [re.escape(part) for part in command["name"].split()]
            pattern = re.compile(
                r".*?".join(r"['\"]" + token + r"['\"]" for token in tokens),
                re.S,
            )
            if not any(pattern.search(text) for text in sources.values()):
                missing.append(command["name"])
        self.assertEqual(missing, [])

    def test_every_documented_error_code_is_reachable_from_a_test(self):
        sources = "\n".join(
            path.read_text(encoding="utf-8") for path in TESTS_DIR.glob("test_*.py")
        )
        missing = [
            code
            for code in self.document["codes"]
            if not re.search(r"['\"]" + re.escape(code) + r"['\"]", sources)
        ]
        self.assertEqual(missing, [])
