"""Reachability for the four manifest codes the older suites only exercised.

The manifest meta-test scans test sources for every documented code. Three of
these are emitted in data after the tick classifies a failure instead of
raising, so the assertion is on the structured envelope: the code is still
machine-readable, not swallowed into a message.
"""

from __future__ import annotations

import json

import yaml

from . import test_dedup, test_peer, test_tick
from .support import CliTestCase

SPRINT = "Sprint-12"
DEVELOPER = "jane.doe"
ADMIN = "alice.admin"


class InvalidConfigTest(CliTestCase):
    def test_a_non_mapping_capacity_block_is_invalid_config(self):
        self.write_team_mapping()
        self.write_registry()
        self.make_live()
        (self.root / "config.yaml").write_text(
            yaml.safe_dump(
                {"config_version": 2, "nabat": {"capacity": "not-a-mapping"}},
                sort_keys=False,
            ),
            encoding="utf-8",
        )
        self.ok("draft", "init", "--sprint", SPRINT, "--actor", DEVELOPER)
        payload = self.fail(
            "INVALID_CONFIG",
            "capacity",
            "compute",
            "--sprint",
            SPRINT,
            "--developer",
            DEVELOPER,
            "--actor",
            DEVELOPER,
        )
        self.assertEqual(payload["code"], "INVALID_CONFIG")


class UnreadableConfigTest(CliTestCase):
    def test_an_unreadable_config_is_invalid_config_for_a_reader(self):
        harness = test_dedup.DedupHarness("runTest")
        harness.setUp()
        self.addCleanup(harness.doCleanups)
        task_id = harness.add_task("Add SSO callback validation")
        (harness.root / "config.yaml").write_text("\x00\x01 not yaml", encoding="utf-8")

        payload = harness.fail(
            "INVALID_CONFIG",
            "dedup",
            "search",
            "--sprint",
            SPRINT,
            "--developer",
            DEVELOPER,
            "--task-id",
            task_id,
            "--actor",
            DEVELOPER,
            env=harness.env(),
        )
        self.assertEqual(payload["code"], "INVALID_CONFIG")


class RequestExpiredTest(CliTestCase):
    def peer(self):
        peer = test_peer.PeerHarness("runTest")
        peer.setUp()
        self.addCleanup(peer.doCleanups)
        return peer

    def test_accepting_a_counter_after_the_creator_deadline_is_request_expired(self):
        peer = self.peer()
        peer.init_draft(DEVELOPER)
        peer.seed_target(6)
        peer.create_request()
        peer.ok(
            "request",
            "counter",
            "--sprint",
            SPRINT,
            "--request-id",
            "jane.doe-R1",
            "--hours",
            "6",
            "--actor",
            "john.smith",
            "--now",
            "2026-12-05T12:00:00+03:30",
            env=peer.env(),
        )
        # The counter reply deadline is 2026-12-06T17:00; accept-counter one
        # minute later is the creator's missed decision.
        payload = peer.fail(
            "REQUEST_EXPIRED",
            "request",
            "accept-counter",
            "--sprint",
            SPRINT,
            "--request-id",
            "jane.doe-R1",
            "--actor",
            DEVELOPER,
            "--now",
            "2026-12-06T17:01:00+03:30",
            env=peer.env(),
        )
        self.assertEqual(payload["code"], "REQUEST_EXPIRED")


class RegistryTickFailedTest(CliTestCase):
    def tick(self):
        harness = test_tick.TickHarness("runTest")
        harness.setUp()
        self.addCleanup(harness.doCleanups)
        return harness

    def test_a_broken_registry_is_classified_with_its_manifest_code(self):
        harness = self.tick()
        (harness.sprint_root / "sprint-registry.yaml").write_text(
            "version: 1\nsprints: [{bad\n", encoding="utf-8"
        )
        payload = harness.tick_ok()
        anomalies = payload["data"]["anomalies"]
        self.assertEqual(len(anomalies), 1, anomalies)
        self.assertEqual(anomalies[0]["type"], "registry_tick_failed")
        self.assertEqual(anomalies[0]["code"], "REGISTRY_TICK_FAILED")


class JiraMigrationFailedTest(CliTestCase):
    def tick(self):
        harness = test_tick.TickHarness("runTest")
        harness.setUp()
        self.addCleanup(harness.doCleanups)
        return harness

    def test_creating_no_sprint_id_is_classified_with_its_manifest_code(self):
        harness = self.tick()
        harness.write_registry(harness.adjacent_registry())
        document = harness.fixture_document()
        document["results"] = {"jira_create_sprint": {}}
        harness.jira_path.write_text(json.dumps(document), encoding="utf-8")

        payload = harness.tick_ok()

        migration = payload["data"]["migration"]
        self.assertEqual(len(migration), 1, migration)
        self.assertEqual(migration[0]["status"], "failed")
        self.assertEqual(migration[0]["error_code"], "JIRA_MIGRATION_FAILED")
