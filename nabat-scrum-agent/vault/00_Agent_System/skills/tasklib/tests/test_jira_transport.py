"""The read-only Jira MCP transport, driven through a fake HTTP session.

Every test injects a session at the transport's HTTP seam, so the suite never
opens a socket. Assertions are on the JSON-RPC wire calls and on the public
results/CLI envelopes.
"""

from __future__ import annotations

import io
import json
import os
import sys
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

import requests

_SKILLS_DIR = Path(__file__).resolve().parents[2]
if str(_SKILLS_DIR) not in sys.path:
    sys.path.insert(0, str(_SKILLS_DIR))

from tasklib.transports import jira as jira_module  # noqa: E402
from tasklib.transports.jira import JiraTransport, JiraUnavailable  # noqa: E402
from tasklib.transports.jira_write import JiraWriteTransport  # noqa: E402

from .support import ENVELOPE_FIELDS

URL = "http://jira-mcp.test:9000/mcp"
TOKEN = "test-token-value"
SESSION_ID = "session-abc123"


class FakeResponse:
    def __init__(self, status_code=200, headers=None, body=""):
        self.status_code = status_code
        self.headers = dict(headers or {})
        self.content = body.encode("utf-8")
        self.text = body

    def json(self):
        return json.loads(self.text)


class FakeSession:
    """Records each POST and replays queued responses (or raises exceptions)."""

    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def post(self, url, json=None, headers=None, timeout=None):
        self.calls.append(
            {
                "url": url,
                "json": json,
                "headers": dict(headers or {}),
                "timeout": timeout,
            }
        )
        if not self.responses:
            raise AssertionError("unexpected extra HTTP request")
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response


def sse(*messages, comments=()):
    """Build an SSE body the way FastMCP emits it: one data frame per event.

    The server uses CRLF line endings, so the fake does too.
    """
    parts = [f": {comment}\r\n\r\n" for comment in comments]
    for message in messages:
        parts.append(
            "event: message\r\ndata: "
            + json.dumps(message, ensure_ascii=False)
            + "\r\n\r\n"
        )
    return "".join(parts)


def initialized(request_id=1):
    return sse(
        {"jsonrpc": "2.0", "id": request_id, "result": {"protocolVersion": "2025-03-26"}}
    )


def tool_result(payload, *, is_error=False, request_id=3):
    text = payload if isinstance(payload, str) else json.dumps(payload, ensure_ascii=False)
    return sse(
        {
            "jsonrpc": "2.0",
            "id": request_id,
            "result": {
                "content": [{"type": "text", "text": text}],
                "isError": is_error,
            },
        }
    )


def search_document():
    return {
        "total": 1,
        "start_at": 0,
        "max_results": 10,
        "issues": [
            {
                "key": "NAB-42",
                "id": "10042",
                "fields": {"summary": "Ship the helper", "status": {"name": "To Do"}},
            }
        ],
    }


def transport_with(*responses, **kwargs):
    session = FakeSession(responses)
    kwargs.setdefault("url", URL)
    kwargs.setdefault("token", TOKEN)
    return JiraTransport(session=session, **kwargs), session


class TransportTestCase(unittest.TestCase):
    def test_search_authenticates_and_reuses_the_session_id(self):
        transport, session = transport_with(
            FakeResponse(200, {"mcp-session-id": SESSION_ID}, initialized()),
            FakeResponse(202, {}, ""),
            FakeResponse(200, {}, tool_result(search_document())),
        )

        transport.search('project = NAB AND text ~ "x"', limit=10)

        initialize, notification, call = session.calls
        self.assertEqual(initialize["url"], URL)
        self.assertEqual(initialize["headers"]["Authorization"], f"Bearer {TOKEN}")
        self.assertEqual(initialize["json"]["method"], "initialize")
        self.assertNotIn("mcp-session-id", initialize["headers"])

        self.assertEqual(notification["json"]["method"], "notifications/initialized")
        self.assertEqual(notification["headers"]["mcp-session-id"], SESSION_ID)

        self.assertEqual(call["json"]["method"], "tools/call")
        self.assertEqual(call["json"]["params"]["name"], "jira_search")
        self.assertEqual(
            call["json"]["params"]["arguments"],
            {"jql": 'project = NAB AND text ~ "x"', "limit": 10},
        )
        self.assertEqual(call["headers"]["mcp-session-id"], SESSION_ID)

    def test_search_returns_structured_issues(self):
        transport, _ = transport_with(
            FakeResponse(200, {"mcp-session-id": SESSION_ID}, initialized()),
            FakeResponse(202, {}, ""),
            FakeResponse(200, {}, tool_result(search_document())),
        )

        result = transport.search("project = NAB", limit=10)

        self.assertEqual(result["total"], 1)
        self.assertEqual(result["max_results"], 10)
        self.assertEqual([issue["key"] for issue in result["issues"]], ["NAB-42"])

    def test_sse_frames_and_plain_json_are_both_understood(self):
        tools = {"tools": [{"name": "jira_search"}, {"name": "jira_get_issue"}]}
        transport, _ = transport_with(
            FakeResponse(
                200,
                {"mcp-session-id": SESSION_ID},
                sse(
                    {"jsonrpc": "2.0", "method": "notifications/message", "params": {}},
                    {"jsonrpc": "2.0", "id": 1, "result": {"protocolVersion": "2025-03-26"}},
                    comments=("ping",),
                ),
            ),
            FakeResponse(202, {}, ""),
            FakeResponse(200, {}, json.dumps({"jsonrpc": "2.0", "id": 2, "result": tools})),
        )

        self.assertEqual(transport.list_tools(), ["jira_get_issue", "jira_search"])

    def test_get_issue_returns_the_issue_document(self):
        issue = {"key": "NAB-7", "fields": {"summary": "One issue"}}
        transport, session = transport_with(
            FakeResponse(200, {"mcp-session-id": SESSION_ID}, initialized()),
            FakeResponse(202, {}, ""),
            FakeResponse(200, {}, tool_result(issue)),
        )

        result = transport.get_issue("NAB-7")

        self.assertEqual(result["key"], "NAB-7")
        self.assertEqual(session.calls[-1]["json"]["params"]["name"], "jira_get_issue")
        self.assertEqual(
            session.calls[-1]["json"]["params"]["arguments"], {"issue_key": "NAB-7"}
        )

    def test_non_ascii_content_survives_the_latin1_http_default(self):
        issue = {"key": "NAB-8", "fields": {"summary": "احسان — بررسی"}}
        call_response = FakeResponse(200, {}, tool_result(issue))
        # requests decodes text/event-stream without a charset as latin-1, so
        # .text is mojibake and some UTF-8 bytes become line separators.
        call_response.text = call_response.content.decode("latin-1")
        transport, _ = transport_with(
            FakeResponse(200, {"mcp-session-id": SESSION_ID}, initialized()),
            FakeResponse(202, {}, ""),
            call_response,
        )

        result = transport.get_issue("NAB-8")

        self.assertEqual(result["fields"]["summary"], "احسان — بررسی")

    def test_rejected_token_is_search_unavailable(self):
        transport, session = transport_with(FakeResponse(401, {}, "unauthorized"))

        with self.assertRaises(JiraUnavailable) as raised:
            transport.search("project = NAB", limit=10)

        self.assertEqual(raised.exception.code, "search_unavailable")
        self.assertIn("401", raised.exception.message)
        self.assertEqual(len(session.calls), 1)

    def test_forbidden_is_search_unavailable(self):
        transport, _ = transport_with(FakeResponse(403, {}, "forbidden"))

        with self.assertRaises(JiraUnavailable) as raised:
            transport.get_issue("NAB-7")

        self.assertEqual(raised.exception.code, "search_unavailable")
        self.assertIn("403", raised.exception.message)

    def test_unstructured_content_is_search_unavailable(self):
        transport, _ = transport_with(
            FakeResponse(200, {"mcp-session-id": SESSION_ID}, initialized()),
            FakeResponse(202, {}, ""),
            FakeResponse(200, {}, tool_result("I could not search, sorry.")),
        )

        with self.assertRaises(JiraUnavailable) as raised:
            transport.search("project = NAB", limit=10)

        self.assertEqual(raised.exception.code, "search_unavailable")
        self.assertIn("unstructured", raised.exception.message)

    def test_content_without_an_issue_list_is_search_unavailable(self):
        transport, _ = transport_with(
            FakeResponse(200, {"mcp-session-id": SESSION_ID}, initialized()),
            FakeResponse(202, {}, ""),
            FakeResponse(200, {}, tool_result({"total": 3})),
        )

        with self.assertRaises(JiraUnavailable) as raised:
            transport.search("project = NAB", limit=10)

        self.assertEqual(raised.exception.code, "search_unavailable")

    def test_tool_level_error_is_search_unavailable(self):
        transport, _ = transport_with(
            FakeResponse(200, {"mcp-session-id": SESSION_ID}, initialized()),
            FakeResponse(202, {}, ""),
            FakeResponse(
                200,
                {},
                tool_result(
                    "Error calling tool 'jira_search': Authentication failed (403)",
                    is_error=True,
                ),
            ),
        )

        with self.assertRaises(JiraUnavailable) as raised:
            transport.search("project = NAB", limit=10)

        self.assertEqual(raised.exception.code, "search_unavailable")

    def test_missing_token_is_search_unavailable_without_any_request(self):
        transport, session = transport_with(token="")

        with self.assertRaises(JiraUnavailable) as raised:
            transport.search("project = NAB", limit=10)

        self.assertEqual(raised.exception.code, "search_unavailable")
        self.assertEqual(session.calls, [])

    def test_unreachable_server_is_search_unavailable(self):
        transport, _ = transport_with(requests.ConnectionError("connection refused"))

        with self.assertRaises(JiraUnavailable) as raised:
            transport.search("project = NAB", limit=10)

        self.assertEqual(raised.exception.code, "search_unavailable")
        self.assertNotIn(TOKEN, raised.exception.message)


class WriteTransportTestCase(unittest.TestCase):
    """The write surface shares the read handshake and accepts list tools."""

    def test_a_list_tool_initializes_the_session_before_the_call(self):
        sprints = [{"id": "125", "name": "Sprint-4", "state": "active"}]
        session = FakeSession(
            [
                FakeResponse(200, {"mcp-session-id": SESSION_ID}, initialized()),
                FakeResponse(202, {}, ""),
                FakeResponse(200, {}, tool_result(sprints)),
            ]
        )
        transport = JiraWriteTransport(url=URL, token=TOKEN, session=session)

        values = transport.list_sprints("36")

        self.assertEqual([sprint["id"] for sprint in values], ["125"])
        initialize, notification, call = session.calls
        self.assertEqual(initialize["json"]["method"], "initialize")
        self.assertEqual(notification["headers"]["mcp-session-id"], SESSION_ID)
        self.assertEqual(call["headers"]["mcp-session-id"], SESSION_ID)
        self.assertEqual(
            call["json"]["params"],
            {"name": "jira_get_sprints_from_board", "arguments": {"board_id": "36"}},
        )

    def test_a_board_list_is_parsed_without_a_wrapping_object(self):
        boards = [{"id": "36", "name": "NAB-Scrum", "type": "scrum"}]
        session = FakeSession(
            [
                FakeResponse(200, {"mcp-session-id": SESSION_ID}, initialized()),
                FakeResponse(202, {}, ""),
                FakeResponse(200, {}, tool_result(boards)),
            ]
        )
        transport = JiraWriteTransport(url=URL, token=TOKEN, session=session)

        values = transport.list_boards()

        self.assertEqual([board["id"] for board in values], ["36"])

    def write_transport(self, payload=None):
        session = FakeSession(
            [
                FakeResponse(200, {"mcp-session-id": SESSION_ID}, initialized()),
                FakeResponse(202, {}, ""),
                FakeResponse(
                    200, {}, tool_result(payload if payload is not None else {"ok": True})
                ),
            ]
        )
        return JiraWriteTransport(url=URL, token=TOKEN, session=session), session

    def arguments(self, session):
        return session.calls[2]["json"]["params"]["arguments"]

    def test_create_issue_sends_a_task_with_json_additional_fields(self):
        transport, session = self.write_transport({"key": "NAB-1"})
        with mock.patch("tasklib.feature.check_transport", return_value=None):
            transport.create_issue(
                project_key="NAB",
                summary="One",
                description="Body",
                assignee="a.mehrabani",
                reporter="a.mehrabani",
            )

        arguments = self.arguments(session)
        self.assertEqual(arguments["issue_type"], "Task")
        self.assertEqual(arguments["project_key"], "NAB")
        self.assertEqual(arguments["assignee"], "a.mehrabani")
        self.assertEqual(
            json.loads(arguments["additional_fields"]),
            {"reporter": {"name": "a.mehrabani"}},
        )

    def test_update_issue_sends_a_json_fields_string(self):
        transport, session = self.write_transport({"key": "NAB-1"})
        with mock.patch("tasklib.feature.check_transport", return_value=None):
            transport.update_issue("NAB-1", {"summary": "New"})

        arguments = self.arguments(session)
        self.assertEqual(arguments["issue_key"], "NAB-1")
        self.assertEqual(arguments["fields"], json.dumps({"summary": "New"}))

    def test_add_to_sprint_sends_a_key_string(self):
        transport, session = self.write_transport()
        with mock.patch("tasklib.feature.check_transport", return_value=None):
            transport.add_to_sprint("125", "NAB-1")

        self.assertEqual(
            self.arguments(session),
            {"sprint_id": "125", "issue_keys": "NAB-1"},
        )

    def test_add_comment_uses_the_body_argument(self):
        transport, session = self.write_transport()
        with mock.patch("tasklib.feature.check_transport", return_value=None):
            transport.add_comment("NAB-1", "hello")

        self.assertEqual(
            self.arguments(session),
            {"issue_key": "NAB-1", "body": "hello"},
        )


class CliTestCase(unittest.TestCase):
    """The ``python -m tasklib.transports.jira`` entry point, in process."""

    def invoke(self, argv, session):
        stdout, stderr = io.StringIO(), io.StringIO()
        with mock.patch.dict(
            os.environ, {"JIRA_MCP_URL": URL, "JIRA_TOKEN": TOKEN}, clear=False
        ):
            with redirect_stdout(stdout), redirect_stderr(stderr):
                code = jira_module.main(argv, session=session)
        lines = [line for line in stdout.getvalue().splitlines() if line.strip()]
        self.assertEqual(len(lines), 1, stdout.getvalue())
        return code, json.loads(lines[0])

    def test_search_reports_one_envelope_with_the_issues(self):
        session = FakeSession(
            [
                FakeResponse(200, {"mcp-session-id": SESSION_ID}, initialized()),
                FakeResponse(202, {}, ""),
                FakeResponse(200, {}, tool_result(search_document())),
            ]
        )

        code, payload = self.invoke(["search", "--jql", "project = NAB", "--limit", "5"], session)

        self.assertEqual(code, 0)
        self.assertEqual(list(payload), ENVELOPE_FIELDS)
        self.assertIs(payload["ok"], True)
        self.assertIsNone(payload["code"])
        self.assertIsNone(payload["reader"])
        self.assertEqual(payload["data"]["total"], 1)
        self.assertEqual(payload["data"]["issues"][0]["key"], "NAB-42")
        self.assertEqual(session.calls[-1]["json"]["params"]["arguments"]["limit"], 5)

    def test_get_reports_one_envelope_with_the_issue(self):
        issue = {"key": "NAB-7", "fields": {"summary": "One issue"}}
        session = FakeSession(
            [
                FakeResponse(200, {"mcp-session-id": SESSION_ID}, initialized()),
                FakeResponse(202, {}, ""),
                FakeResponse(200, {}, tool_result(issue)),
            ]
        )

        code, payload = self.invoke(["get", "--key", "NAB-7"], session)

        self.assertEqual(code, 0)
        self.assertIs(payload["ok"], True)
        self.assertEqual(payload["data"]["issue"]["key"], "NAB-7")

    def test_rejected_token_prints_search_unavailable_and_exits_two(self):
        code, payload = self.invoke(
            ["search", "--jql", "project = NAB"], FakeSession([FakeResponse(401, {}, "")])
        )

        self.assertEqual(code, 2)
        self.assertIs(payload["ok"], False)
        self.assertEqual(payload["code"], "search_unavailable")
        # A provider sentinel, not a manifest code: the class declares the reader.
        self.assertEqual(payload["reader"], "operator")
        self.assertNotIn(TOKEN, json.dumps(payload))


if __name__ == "__main__":
    unittest.main()
