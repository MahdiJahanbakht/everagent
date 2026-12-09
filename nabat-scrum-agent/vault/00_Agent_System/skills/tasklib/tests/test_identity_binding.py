"""The gateway's authenticated sender binds every CLI actor.

Hermes exports ``HERMES_SESSION_USER_NAME`` for each chat turn. The helper must
treat it as authoritative: a command may omit ``--actor`` but may never name a
different person, and a chat user may never act as the scheduler. Scheduled
runs have no session sender and keep their explicit actor.
"""

from __future__ import annotations

from .support import CliTestCase


class IdentityBindingTestCase(CliTestCase):
    SPRINT = "Sprint-12"

    def setUp(self):
        super().setUp()
        self.write_team_mapping()
        self.write_registry()
        self.make_live()

    def session(self, username: str) -> dict:
        return {"HERMES_SESSION_USER_NAME": username}

    def test_a_different_actor_is_refused_before_any_write(self):
        payload = self.fail(
            "UNAUTHORIZED",
            "draft",
            "init",
            "--sprint",
            self.SPRINT,
            "--actor",
            "john.smith",
            env=self.session("jane.doe"),
        )

        self.assertEqual(payload["details"]["reason"], "actor_mismatch")
        self.assertEqual(payload["details"]["session_actor"], "jane.doe")
        self.assertFalse(self.draft_path(self.SPRINT, "john.smith").exists())

    def test_normalization_accepts_the_same_sender(self):
        self.ok(
            "draft",
            "init",
            "--sprint",
            self.SPRINT,
            "--actor",
            "@Jane.Doe",
            env=self.session("jane.doe"),
        )

        self.assertTrue(self.draft_path(self.SPRINT, "jane.doe").exists())

    def test_an_omitted_actor_uses_the_session_sender(self):
        self.ok(
            "task",
            "add",
            "--sprint",
            self.SPRINT,
            "--developer",
            "jane.doe",
            env=self.session("jane.doe"),
        )

        metadata, _ = self.read_draft(self.SPRINT, "jane.doe")
        self.assertEqual(metadata["developer"], "jane.doe")
        self.assertEqual(metadata["tasks"][0]["creator"], "jane.doe")

    def test_whoami_reports_the_authenticated_sender(self):
        payload = self.ok("whoami", env=self.session("jane.doe"))
        data = payload["data"]

        self.assertEqual(data["sender"], "jane.doe")
        self.assertIs(data["mapped"], True)
        self.assertIs(data["admin"], False)
        self.assertEqual(data["display_name"], "Jane Doe")
        self.assertEqual(data["next"], "continue")

    def test_admin_whoami_reports_the_authenticated_admin(self):
        payload = self.ok(
            "admin",
            "whoami",
            env={**self.admin_env("alice.admin"), **self.session("alice.admin")},
        )
        self.assertEqual(payload["data"]["sender"], "alice.admin")
        self.assertIs(payload["data"]["admin"], True)

    def test_whoami_refuses_an_unknown_sender_with_candidates(self):
        payload = self.fail(
            "UNAUTHORIZED",
            "whoami",
            env=self.session("jane.doo"),
        )
        self.assertEqual(payload["details"]["reason"], "unknown_sender")
        self.assertIn("jane.doe", payload["details"]["candidates"])

    def test_whoami_refuses_a_run_without_a_session_sender(self):
        payload = self.fail("UNAUTHORIZED", "whoami", env={})
        self.assertEqual(payload["details"]["reason"], "no_session_sender")

    def test_whoami_recognizes_an_unmapped_admin(self):
        payload = self.ok(
            "whoami",
            env={**self.admin_env("ghost.admin"), **self.session("ghost.admin")},
        )
        self.assertIs(payload["data"]["mapped"], False)
        self.assertIs(payload["data"]["admin"], True)
        self.assertEqual(payload["data"]["next"], "admin_not_mapped")

    def test_a_chat_user_cannot_act_as_the_scheduler(self):
        payload = self.fail(
            "UNAUTHORIZED",
            "metrics",
            "sync",
            "--actor",
            "scheduler",
            env=self.session("alice.admin"),
        )

        self.assertEqual(payload["details"]["reason"], "actor_mismatch")
        self.assertEqual(payload["details"]["session_actor"], "alice.admin")

    def test_an_admin_can_still_act_on_another_developers_draft(self):
        self.ok(
            "draft",
            "init",
            "--sprint",
            self.SPRINT,
            "--actor",
            "alice.admin",
            "--developer",
            "jane.doe",
            env={**self.admin_env("alice.admin"), **self.session("alice.admin")},
        )

        self.assertTrue(self.draft_path(self.SPRINT, "jane.doe").exists())
