import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

import yaml

import sync_keycloak_team as skt


class TestSyncKeycloakTeam(unittest.TestCase):
    def test_build_team_mapping_preserves_preferences_and_sets_admins(self):
        kc_users = [
            {"username": "ali.dev", "firstName": "Ali", "lastName": "Rezaei", "enabled": True},
            {"username": "reza.lead", "firstName": "Reza", "lastName": "Karimi", "enabled": True},
            {"username": "sara.dev", "firstName": "", "lastName": "", "enabled": True},
        ]
        existing = {
            "developers": [
                {
                    "name": "Ali Old",
                    "jira_username": "ali.dev",
                    "gitlab_username": "ali_gl",
                    "mattermost_username": "ali.dev",
                    "preferred_dm_hours": "10:00-18:00",
                    "role": "developer",
                }
            ]
        }

        result = skt.build_team_mapping(
            kc_users=kc_users,
            existing_data=existing,
            admin_usernames={"reza.lead"},
            default_dm_hours="09:00-17:00",
        )
        devs = {d["mattermost_username"]: d for d in result["developers"]}

        self.assertEqual(devs["ali.dev"]["name"], "Ali Rezaei")
        self.assertEqual(devs["ali.dev"]["gitlab_username"], "ali_gl")
        self.assertEqual(devs["ali.dev"]["preferred_dm_hours"], "10:00-18:00")
        self.assertEqual(devs["ali.dev"]["role"], "developer")

        self.assertEqual(devs["reza.lead"]["role"], "admin")
        self.assertEqual(devs["sara.dev"]["name"], "sara.dev")
        self.assertEqual(devs["sara.dev"]["preferred_dm_hours"], "09:00-17:00")

    def test_fetch_users_skips_service_accounts_and_disabled(self):
        session = MagicMock()
        resp = MagicMock()
        resp.json.return_value = [
            {"username": "service-account-nabat", "enabled": True},
            {"username": "disabled.user", "enabled": False},
            {"username": "active.user", "enabled": True},
        ]
        session.get.return_value = resp

        users = skt.fetch_users(session, "https://sso.local", "company")
        self.assertEqual([u["username"] for u in users], ["active.user"])

    def test_sync_skips_when_keycloak_unset(self):
        with patch.dict(os.environ, {}, clear=True):
            self.assertFalse(skt.sync(commit=False))

    def test_sync_writes_yaml_and_is_idempotent(self):
        with tempfile.TemporaryDirectory() as tmp:
            vault = Path(tmp)
            mapping_file = vault / "00_Agent_System" / "team-mapping.yaml"
            mapping_file.parent.mkdir(parents=True)
            mapping_file.write_text(
                yaml.safe_dump(
                    {
                        "developers": [
                            {
                                "name": "Dev One",
                                "jira_username": "dev1",
                                "gitlab_username": "dev1",
                                "mattermost_username": "dev1",
                                "preferred_dm_hours": "11:00-19:00",
                                "role": "developer",
                            }
                        ]
                    }
                ),
                encoding="utf-8",
            )

            env = {
                "KEYCLOAK_URL": "https://sso.local",
                "KEYCLOAK_REALM": "company",
                "KEYCLOAK_CLIENT_ID": "sync-client",
                "KEYCLOAK_CLIENT_SECRET": "secret",
                "MM_ADMIN_USERS": "lead1",
                "VAULT_PATH": str(vault),
            }
            with (
                patch.dict(os.environ, env, clear=True),
                patch.object(skt, "get_access_token", return_value="tok"),
                patch.object(
                    skt,
                    "fetch_users",
                    return_value=[
                        {"username": "dev1", "firstName": "Dev", "lastName": "One", "enabled": True},
                        {"username": "lead1", "firstName": "Lead", "lastName": "One", "enabled": True},
                    ],
                ),
            ):
                changed = skt.sync(commit=False)
                self.assertTrue(changed)
                data = yaml.safe_load(mapping_file.read_text(encoding="utf-8"))
                devs = {d["mattermost_username"]: d for d in data["developers"]}
                self.assertEqual(devs["dev1"]["preferred_dm_hours"], "11:00-19:00")
                self.assertEqual(devs["lead1"]["role"], "admin")

                # Second run with identical users should report no changes
                self.assertFalse(skt.sync(commit=False))


if __name__ == "__main__":
    unittest.main()
