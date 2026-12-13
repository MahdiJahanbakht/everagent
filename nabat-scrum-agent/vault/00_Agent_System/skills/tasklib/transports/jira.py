#!/usr/bin/env python3
"""Read-only Jira MCP transport over streamable HTTP.

The Jira MCP server (``mcp-atlassian``) speaks JSON-RPC 2.0 over HTTP and
answers with server-sent events. This module performs the four calls a read
needs — ``initialize``, ``notifications/initialized``, ``tools/list``, and
``tools/call`` — with ``requests`` only, so the helper does not depend on an
MCP client library.

Every failure is reported as ``search_unavailable``: a rejected token
(HTTP 401/403), an unreachable server, a tool-level error, or content that is
not the documented JSON document. An empty issue list is the only signal for
"no matches".

Run it as a command::

    python -m tasklib.transports.jira search --jql 'project = NAB' --limit 10
    python -m tasklib.transports.jira get --key NAB-42
    python -m tasklib.transports.jira tools

``JIRA_MCP_URL`` and ``JIRA_TOKEN`` come from the environment; the token is
never accepted on the command line and never printed.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any, Mapping

if __package__ in (None, ""):  # executed as a script: make the package importable
    _skills = str(Path(__file__).resolve().parent.parent.parent)
    if _skills not in sys.path:
        sys.path.insert(0, _skills)

import requests

from tasklib import envelope
from tasklib.errors import TaskError, UsageError

SEARCH_TOOL = "jira_search"
GET_TOOL = "jira_get_issue"
PROTOCOL_VERSION = "2025-03-26"
CLIENT_NAME = "tasklib-jira"
CLIENT_VERSION = "1"

SEARCH_UNAVAILABLE = "search_unavailable"
MAX_SEARCH_LIMIT = 50
DEFAULT_SEARCH_LIMIT = 10

# Exit codes mirror manifest.json: 0 success, 2 handled error, 3 unexpected,
# 4 usage. ``search_unavailable`` is added to the manifest by the ticket that
# owns it, so this module does not consult the registry for it.
EXIT_HANDLED = 2
EXIT_UNEXPECTED = 3
EXIT_USAGE = 4

ACCEPT = "application/json, text/event-stream"


class JiraUnavailable(TaskError):
    """Jira could not be read: never report this as "no matches"."""

    code = SEARCH_UNAVAILABLE
    reader = "operator"


def _header(headers: Mapping[str, Any] | None, name: str) -> Any:
    target = name.lower()
    for key, value in (headers or {}).items():
        if str(key).lower() == target:
            return value
    return None


def _as_int(value: Any, default: int) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


class JiraTransport:
    """A small, one-session (lazy) MCP client for Jira reads.

    ``session`` is the HTTP seam: it only needs a ``post(url, json=, headers=,
    timeout=)`` method returning a ``requests``-like response, and a test can
    inject a fake. The MCP session is opened on the first call, not at
    construction, so importing and configuring the transport never touches the
    network.
    """

    def __init__(
        self,
        url: str | None = None,
        token: str | None = None,
        *,
        session: Any | None = None,
        timeout: float = 20.0,
    ) -> None:
        configured_url = os.environ.get("JIRA_MCP_URL", "") if url is None else url
        configured_token = os.environ.get("JIRA_TOKEN", "") if token is None else token
        self._url = str(configured_url or "").strip()
        self._token = str(configured_token or "").strip()
        self._session = session if session is not None else requests.Session()
        self._timeout = timeout
        self._session_id: str | None = None
        self._initialized = False
        self._next_id = 0

    # ── Public reads ────────────────────────────────────────────────────────

    def search(self, jql: str, limit: int = DEFAULT_SEARCH_LIMIT) -> dict[str, Any]:
        """Search by JQL; return ``total``/``start_at``/``max_results``/``issues``."""
        query = str(jql or "").strip()
        if not query:
            raise JiraUnavailable("A JQL query is required for a Jira search")
        bounded = max(1, min(_as_int(limit, DEFAULT_SEARCH_LIMIT), MAX_SEARCH_LIMIT))

        self._ensure_session()
        document = self._call_tool(SEARCH_TOOL, {"jql": query, "limit": bounded})
        issues = document.get("issues")
        if not isinstance(issues, list) or not all(
            isinstance(issue, dict) for issue in issues
        ):
            raise JiraUnavailable(
                "Jira search returned an unstructured result (no issue list)"
            )
        return {
            "total": _as_int(document.get("total"), len(issues)),
            "start_at": _as_int(document.get("start_at"), 0),
            "max_results": _as_int(document.get("max_results"), bounded),
            "issues": issues,
        }

    def get_issue(self, key: str) -> dict[str, Any]:
        """Fetch one issue by key; return the issue document as Jira sent it."""
        issue_key = str(key or "").strip()
        if not issue_key:
            raise JiraUnavailable("A Jira issue key is required")
        self._ensure_session()
        document = self._call_tool(GET_TOOL, {"issue_key": issue_key})
        if not document.get("key"):
            raise JiraUnavailable(
                f"Jira get_issue returned an unstructured result for {issue_key}"
            )
        return document

    def list_tools(self) -> list[str]:
        """Return the server's tool names, sorted (a ``tools/list`` read)."""
        self._ensure_session()
        result = self._request("tools/list", {})
        tools = result.get("tools") if isinstance(result, dict) else None
        if not isinstance(tools, list):
            raise JiraUnavailable("Jira MCP tools/list returned an unstructured result")
        return sorted(
            str(tool["name"])
            for tool in tools
            if isinstance(tool, dict) and tool.get("name")
        )

    # ── JSON-RPC over streamable HTTP ───────────────────────────────────────

    def _require_config(self) -> None:
        if not self._url:
            raise JiraUnavailable("Jira MCP URL is not configured (JIRA_MCP_URL)")
        if not self._token:
            raise JiraUnavailable("Jira token is not configured (JIRA_TOKEN)")

    def _ensure_session(self) -> None:
        if self._initialized:
            return
        result = self._request(
            "initialize",
            {
                "protocolVersion": PROTOCOL_VERSION,
                "capabilities": {},
                "clientInfo": {"name": CLIENT_NAME, "version": CLIENT_VERSION},
            },
        )
        if not isinstance(result, dict) or not result.get("protocolVersion"):
            raise JiraUnavailable("Jira MCP initialize returned an unstructured result")
        self._request("notifications/initialized", notify=True)
        self._initialized = True

    def _request(
        self,
        method: str,
        params: Mapping[str, Any] | None = None,
        *,
        notify: bool = False,
    ) -> Any:
        self._require_config()
        self._next_id += 1
        request_id = self._next_id
        payload: dict[str, Any] = {"jsonrpc": "2.0", "method": method}
        if not notify:
            payload["id"] = request_id
        if params is not None:
            payload["params"] = dict(params)

        headers = {
            "Authorization": f"Bearer {self._token}",
            "Accept": ACCEPT,
            "Content-Type": "application/json",
        }
        if self._session_id:
            headers["mcp-session-id"] = self._session_id

        try:
            response = self._session.post(
                self._url, json=payload, headers=headers, timeout=self._timeout
            )
        except requests.RequestException as exc:
            raise JiraUnavailable(
                f"Jira MCP is unreachable at {self._url} ({type(exc).__name__})"
            ) from None

        status = int(getattr(response, "status_code", 0) or 0)
        if status in (401, 403):
            raise JiraUnavailable(
                f"Jira MCP rejected the credentials (HTTP {status}); check JIRA_TOKEN"
            )
        if status >= 400:
            raise JiraUnavailable(f"Jira MCP request failed (HTTP {status})")

        session_id = _header(getattr(response, "headers", None), "mcp-session-id")
        if session_id:
            self._session_id = str(session_id)
        if notify:
            return None
        return self._rpc_result(response, request_id)

    def _rpc_result(self, response: Any, request_id: int) -> Any:
        messages = self._messages(response)
        for message in messages:
            if message.get("id") == request_id:
                return self._unwrap(message)
        for message in messages:
            if "result" in message or "error" in message:
                return self._unwrap(message)
        raise JiraUnavailable("Jira MCP returned an unstructured response")

    @staticmethod
    def _unwrap(message: Mapping[str, Any]) -> Any:
        if "error" in message:
            error = message["error"]
            detail = error.get("message", error) if isinstance(error, dict) else error
            raise JiraUnavailable(f"Jira MCP error: {detail}")
        if "result" in message:
            return message["result"]
        raise JiraUnavailable("Jira MCP returned an unstructured response")

    def _messages(self, response: Any) -> list[dict[str, Any]]:
        # ``response.text`` is unreliable for event streams: requests decodes a
        # text/event-stream without a charset as latin-1, which mangles non-ASCII
        # content and turns some UTF-8 bytes into line separators. Read the raw
        # bytes and decode UTF-8 like JSON itself.
        content = getattr(response, "content", None)
        if isinstance(content, (bytes, bytearray)):
            body = bytes(content).decode("utf-8", errors="replace").strip()
        else:
            body = str(getattr(response, "text", "") or "").strip()
        if not body:
            return []
        content_type = str(
            _header(getattr(response, "headers", None), "content-type") or ""
        ).lower()
        if "text/event-stream" in content_type or body.startswith(
            ("event:", "data:", ":")
        ):
            return self._parse_sse(body)
        try:
            document = json.loads(body)
        except ValueError:
            raise JiraUnavailable(
                "Jira MCP returned unstructured content instead of JSON"
            ) from None
        if isinstance(document, dict):
            return [document]
        if isinstance(document, list):
            return [item for item in document if isinstance(item, dict)]
        raise JiraUnavailable("Jira MCP returned unstructured content instead of JSON")

    @staticmethod
    def _parse_sse(body: str) -> list[dict[str, Any]]:
        """Collect JSON payloads from ``data:`` frames, ignoring comments."""
        messages: list[dict[str, Any]] = []
        data: list[str] = []

        def flush() -> None:
            if not data:
                return
            text = "\n".join(data)
            data.clear()
            try:
                document = json.loads(text)
            except ValueError:
                return
            if isinstance(document, dict):
                messages.append(document)

        for line in body.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
            if not line.strip():
                flush()
                continue
            if line.startswith(":"):
                continue
            if line.startswith("data:"):
                data.append(line[len("data:") :].lstrip())
        flush()
        return messages

    def _call_tool_data(self, name: str, arguments: Mapping[str, Any]) -> Any:
        """One initialized tool call, parsed as the server sent it.

        Some tools answer with an object (a search page, a created issue) and
        some with a list (boards, sprints, transitions). The caller decides
        which shape it requires.
        """
        self._ensure_session()
        result = self._request("tools/call", {"name": name, "arguments": dict(arguments)})
        if not isinstance(result, dict):
            raise JiraUnavailable(f"Jira tool {name} returned an unstructured result")

        text = ""
        content = result.get("content")
        if isinstance(content, list):
            text = "\n".join(
                block["text"]
                for block in content
                if isinstance(block, dict) and isinstance(block.get("text"), str)
            ).strip()

        if result.get("isError"):
            raise JiraUnavailable(
                f"Jira tool {name} failed: {text or 'no detail returned'}"
            )
        if not text:
            raise JiraUnavailable(f"Jira tool {name} returned no content")
        try:
            document = json.loads(text)
        except ValueError:
            raise JiraUnavailable(
                f"Jira tool {name} returned unstructured content instead of JSON"
            ) from None
        if not isinstance(document, (dict, list)):
            raise JiraUnavailable(
                f"Jira tool {name} returned unstructured content instead of JSON"
            )
        return document

    def _call_tool(self, name: str, arguments: Mapping[str, Any]) -> dict[str, Any]:
        """One tool call whose document must be an object."""
        document = self._call_tool_data(name, arguments)
        if not isinstance(document, dict):
            raise JiraUnavailable(
                f"Jira tool {name} returned unstructured content instead of JSON"
            )
        return document


# ── Command line ────────────────────────────────────────────────────────────


class Parser(argparse.ArgumentParser):
    """Report malformed invocations as a usage envelope, not an argparse exit."""

    def error(self, message: str) -> None:  # type: ignore[override]
        raise UsageError(message, details={"usage": self.format_usage().strip()})


def build_parser() -> Parser:
    parser = Parser(
        prog="python -m tasklib.transports.jira",
        description="Read-only Jira MCP helper (search, get, tools).",
    )
    commands = parser.add_subparsers(dest="command", required=True)

    search = commands.add_parser("search", help="search issues by JQL")
    search.add_argument("--jql", required=True, help="JQL query text")
    search.add_argument(
        "--limit",
        type=int,
        default=DEFAULT_SEARCH_LIMIT,
        help=f"page size, 1-{MAX_SEARCH_LIMIT} (default {DEFAULT_SEARCH_LIMIT})",
    )

    get = commands.add_parser("get", help="fetch one issue by key")
    get.add_argument("--key", required=True, help="Jira issue key, e.g. NAB-42")

    commands.add_parser("tools", help="list the server's tool names")
    return parser


def _report(error: TaskError, exit_code: int) -> int:
    # This entry point carries a transport sentinel (``search_unavailable``),
    # not a manifest code, so the reader comes from the class that raised it:
    # ``operator`` for an unavailable provider, ``agent`` for a bad invocation.
    reader = error.reader_override or type(error).reader or "operator"
    envelope.emit(
        envelope.failure(
            error.code, error.message, details=error.details, reader=reader
        )
    )
    print(f"tasklib.jira: {error.message}", file=sys.stderr)
    return exit_code


def main(argv: list[str] | None = None, *, session: Any | None = None) -> int:
    try:
        args = build_parser().parse_args(argv)
    except TaskError as exc:
        return _report(exc, EXIT_USAGE)

    try:
        transport = JiraTransport(session=session)
        if args.command == "search":
            result = transport.search(args.jql, limit=args.limit)
            envelope.emit(
                envelope.ok(
                    f"Jira search matched {result['total']} issue(s)", data=result
                )
            )
        elif args.command == "get":
            issue = transport.get_issue(args.key)
            envelope.emit(
                envelope.ok(f"Fetched Jira issue {issue['key']}", data={"issue": issue})
            )
        else:
            names = transport.list_tools()
            envelope.emit(
                envelope.ok(f"Jira MCP exposes {len(names)} tool(s)", data={"tools": names})
            )
    except TaskError as exc:
        return _report(exc, EXIT_HANDLED)
    except Exception as exc:  # unexpected: still one envelope, traceback on stderr
        import traceback

        traceback.print_exc()
        envelope.emit(envelope.failure("INTERNAL_ERROR", str(exc)))
        return EXIT_UNEXPECTED
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
