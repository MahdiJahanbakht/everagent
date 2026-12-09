import os
import unittest
from unittest.mock import patch

import sync_mattermost_team as smt


class TestSyncMattermostTeam(unittest.TestCase):
    def test_uses_one_sso_username_and_default_hours(self):
        members = [
            {"username": "m.jahanbakht", "first_name": "Mahdi", "last_name": "Jahanbakht"},
            {"username": "e.davoudi", "first_name": "Ehsan", "last_name": "Davoudi"},
        ]
        result = smt.build_mapping(members, {"developers": []}, {"m.jahanbakht"})
        devs = {d["username"]: d for d in result["developers"]}

        self.assertEqual(devs["m.jahanbakht"]["role"], "admin")
        self.assertEqual(devs["e.davoudi"]["preferred_dm_hours"], "09:00-17:00")
        self.assertNotIn("jira_username", devs["e.davoudi"])
        self.assertNotIn("gitlab_username", devs["e.davoudi"])

    def test_placeholder_people_are_dropped(self):
        existing = {
            "developers": [
                {
                    "name": "Jane Doe",
                    "jira_username": "jane.doe",
                    "gitlab_username": "jdoe",
                    "mattermost_username": "jane.doe",
                    "preferred_dm_hours": "10:00-18:00",
                    "role": "developer",
                }
            ]
        }
        result = smt.build_mapping(
            [{"username": "real.dev", "first_name": "Real", "last_name": "Dev"}],
            existing,
            set(),
        )
        self.assertEqual([d["username"] for d in result["developers"]], ["real.dev"])

    def test_manual_name_hours_and_override_are_preserved(self):
        existing = {
            "developers": [
                {
                    "name": "علی مهربانی",
                    "username": "a.mehrabani",
                    "gitlab_username": "ali-gl",
                    "preferred_dm_hours": "10:00-18:00",
                    "role": "developer",
                }
            ]
        }
        result = smt.build_mapping(
            [{"username": "a.mehrabani", "first_name": "Ali", "last_name": "Mehrabani"}],
            existing,
            set(),
        )
        dev = result["developers"][0]
        self.assertEqual(dev["name"], "علی مهربانی")
        self.assertEqual(dev["gitlab_username"], "ali-gl")
        self.assertEqual(dev["preferred_dm_hours"], "10:00-18:00")

    def test_sync_skips_when_mattermost_unset(self):
        with patch.dict(os.environ, {}, clear=True):
            self.assertFalse(smt.sync(commit=False))


if __name__ == "__main__":
    unittest.main()
