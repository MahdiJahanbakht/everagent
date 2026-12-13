"""The Mattermost REST transport's environment contract.

Hermes treats ``MATTERMOST_*`` as messaging config and strips it from sandboxed
tool processes, which is where a skill runs tasklib. ``entrypoint.sh`` mirrors
the URL into ``NABAT_MATTERMOST_URL`` so the transport still resolves it, while
the canonical name keeps working for any non-sandboxed caller.
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

SKILLS_DIR = Path(__file__).resolve().parents[2]
if str(SKILLS_DIR) not in sys.path:
    sys.path.insert(0, str(SKILLS_DIR))

from tasklib.transports import mattermost  # noqa: E402


class StubResponse:
    status_code = 200

    def __init__(self, payload):
        self.payload = payload

    def json(self):
        return self.payload


class StubSession:
    """Records the URLs the transport builds; answers one channel lookup."""

    def __init__(self):
        self.urls = []

    def get(self, url, **_kwargs):
        self.urls.append(url)
        return StubResponse({"id": "channel-1"})


class UrlResolutionTest(unittest.TestCase):
    def transport(self, env, session=None):
        return mattermost.MattermostTransport(
            token="token",
            team="nabat",
            channel="management",
            session=session or StubSession(),
            env=env,
        )

    def test_the_sandbox_alias_supplies_the_url(self):
        session = StubSession()
        transport = self.transport({"NABAT_MATTERMOST_URL": "https://chat.example"}, session)
        self.assertEqual(transport.resolve_channel(), "channel-1")
        self.assertEqual(
            session.urls,
            [
                "https://chat.example/api/v4/teams/name/nabat"
                "/channels/name/management"
            ],
        )

    def test_the_canonical_name_still_wins_when_both_are_set(self):
        session = StubSession()
        transport = self.transport(
            {
                "MATTERMOST_URL": "https://canonical.example",
                "NABAT_MATTERMOST_URL": "https://alias.example",
            },
            session,
        )
        transport.resolve_channel()
        self.assertTrue(session.urls[0].startswith("https://canonical.example/"))

    def test_neither_name_fails_loudly_and_names_both(self):
        transport = self.transport({})
        with self.assertRaises(mattermost.MattermostUnavailable) as caught:
            transport.resolve_channel()
        self.assertIn("MATTERMOST_URL", str(caught.exception))
        self.assertIn("NABAT_MATTERMOST_URL", str(caught.exception))
