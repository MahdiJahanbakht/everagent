"""The GitLab read transport: request shape, pagination, and failure."""

from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path
from unittest import mock

SKILLS_DIR = Path(__file__).resolve().parents[2]
if str(SKILLS_DIR) not in sys.path:
    sys.path.insert(0, str(SKILLS_DIR))

from tasklib.transports import gitlab  # noqa: E402


class _Response:
    def __init__(self, payload, *, status=200, headers=None):
        self._payload = payload
        self.status_code = status
        self.headers = headers or {}

    def json(self):
        return self._payload


class _Session:
    def __init__(self, pages, *, status=200):
        self.pages = pages
        self.status = status
        self.calls: list[dict] = []

    def get(self, url, params=None, headers=None, timeout=None):
        self.calls.append({"url": url, "params": params, "headers": headers})
        page = int((params or {}).get("page") or 1)
        payload = self.pages.get(page, [])
        next_page = str(page + 1) if page + 1 in self.pages else ""
        return _Response(payload, status=self.status, headers={"X-Next-Page": next_page})


def _mr(login, merged_at):
    return {"author": {"username": login}, "merged_at": merged_at, "state": "merged"}


class GitLabTransportTest(unittest.TestCase):
    def test_a_namespaced_project_is_encoded_and_the_token_is_a_header(self):
        session = _Session({1: [_mr("jdoe", "2026-12-06T10:00:00Z")]})
        transport = gitlab.GitLabTransport(
            "https://gitlab.example/", "secret", session=session
        )

        items = transport.merged_after("team/repo", updated_after="2026-12-05T00:00:00")

        self.assertEqual(len(items), 1)
        call = session.calls[0]
        self.assertIn("/api/v4/projects/team%2Frepo/merge_requests", call["url"])
        self.assertEqual(call["headers"], {"PRIVATE-TOKEN": "secret"})
        self.assertEqual(call["params"]["state"], "merged")
        self.assertEqual(call["params"]["updated_after"], "2026-12-05T00:00:00")
        self.assertEqual(call["params"]["per_page"], 100)

    def test_pagination_follows_the_next_page_header(self):
        session = _Session(
            {
                1: [_mr("jdoe", "2026-12-06T10:00:00Z")],
                2: [_mr("jsmith", "2026-12-07T10:00:00Z")],
            }
        )
        transport = gitlab.GitLabTransport("https://gitlab.example", "t", session=session)

        items = transport.merged_after("1", updated_after="2026-12-05T00:00:00")

        self.assertEqual([item["author"]["username"] for item in items], ["jdoe", "jsmith"])
        self.assertEqual([call["params"]["page"] for call in session.calls], [1, 2])

    def test_a_schemeless_host_gets_https(self):
        session = _Session({1: []})
        transport = gitlab.GitLabTransport("gitlab.example", "t", session=session)
        transport.merged_after("1", updated_after="2026-12-05T00:00:00")
        self.assertTrue(
            session.calls[0]["url"].startswith(
                "https://gitlab.example/api/v4/projects/1/merge_requests"
            ),
            session.calls[0]["url"],
        )

    def test_the_token_preference_is_metrics_then_group_then_bot(self):
        cases = (
            (
                {"GITLAB_METRICS_TOKEN": "metrics", "GITLAB_GROUP_ACCESS_TOKEN": "group",
                 "GITLAB_TOKEN": "bot"},
                "metrics",
            ),
            ({"GITLAB_GROUP_ACCESS_TOKEN": "group", "GITLAB_TOKEN": "bot"}, "group"),
            ({"GITLAB_TOKEN": "bot"}, "bot"),
        )
        for environment, expected in cases:
            with self.subTest(expected=expected):
                session = _Session({1: []})
                with mock.patch.dict(os.environ, environment, clear=True):
                    transport = gitlab.GitLabTransport(
                        "https://gitlab.example", session=session
                    )
                    transport.merged_after("1", updated_after="2026-12-05T00:00:00")
                self.assertEqual(session.calls[0]["headers"]["PRIVATE-TOKEN"], expected)

    def test_a_non_200_is_unavailable_not_an_empty_read(self):
        session = _Session({1: []}, status=403)
        transport = gitlab.GitLabTransport("https://gitlab.example", "t", session=session)
        with self.assertRaises(gitlab.GitLabUnavailable):
            transport.merged_after("1", updated_after="2026-12-05T00:00:00")

    def test_a_missing_token_is_unavailable(self):
        transport = gitlab.GitLabTransport(
            "https://gitlab.example", "", session=_Session({})
        )
        with self.assertRaises(gitlab.GitLabUnavailable):
            transport.merged_after("1", updated_after="2026-12-05T00:00:00")

    def test_a_non_list_body_is_unavailable(self):
        session = _Session({1: {"message": "401 Unauthorized"}})
        transport = gitlab.GitLabTransport("https://gitlab.example", "t", session=session)
        with self.assertRaises(gitlab.GitLabUnavailable):
            transport.merged_after("1", updated_after="2026-12-05T00:00:00")
