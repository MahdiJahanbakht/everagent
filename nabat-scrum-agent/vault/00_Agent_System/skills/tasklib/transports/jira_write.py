#!/usr/bin/env python3
"""Write surface for the Jira MCP, layered on the read transport.

The single writer owns these calls; nothing else in the runtime may create,
update, attach, transition, or comment on an issue. The read transport
(``tasklib.transports.jira``) already owns the JSON-RPC session, authentication,
SSE parsing, and the structured-failure rules, so this module only names the
five write tools and normalises their responses.

Every call still raises :class:`tasklib.transports.jira.JiraUnavailable` on a
rejected token, an unreachable server, or an unstructured result. The writer
inspects the returned document for ``isError``, ``operations_failed``, and an
``error`` key before trusting it.
"""

from __future__ import annotations

import json
from typing import Any, Mapping, Sequence

from .jira import JiraTransport, JiraUnavailable

# D13 failure classes. ``partial`` is a failure of one deliverable, not of the
# whole action; ``unknown`` is retried once like ``transient`` and then treated
# as stuck after three consecutive retryable outcomes.
ERROR_CLASSES = (
    "permission",
    "transient",
    "validation",
    "not_found",
    "conflict",
    "partial",
    "unknown",
)


class JiraWriteFailure(JiraUnavailable):
    """A classified Jira write failure.

    The read transport raises ``JiraUnavailable`` for an unreachable server or
    an unstructured result; the writer upgrades it to one of the D13 classes so
    the retry, gate, and report behaviour never depends on a message string.
    """

    def __init__(
        self,
        message: str,
        *,
        error_class: str = "unknown",
        reason: str = "unknown",
        http_status: int | None = None,
        document: Mapping[str, Any] | None = None,
    ) -> None:
        super().__init__(str(message))
        self.message = str(message)
        self.error_class = error_class if error_class in ERROR_CLASSES else "unknown"
        self.reason = str(reason or self.error_class)
        self.http_status = http_status
        self.document = dict(document or {})


WRITE_TOOLS = frozenset(
    {
        "jira_create_issue",
        "jira_update_issue",
        "jira_add_issues_to_sprint",
        "jira_transition_issue",
        "jira_add_comment",
    }
)


class JiraWriteTransport(JiraTransport):
    """Jira MCP reads plus the five calls a write needs."""

    def _call_tool(self, name: str, arguments: Mapping[str, Any]) -> dict[str, Any]:
        """D16: a write call re-checks the feature switch; reads stay available."""
        if str(name) in WRITE_TOOLS:
            from .. import feature

            feature.check_transport()
        return super()._call_tool(name, arguments)

    def search_page(self, jql: str, limit: int, start_at: int) -> dict[str, Any]:
        """One explicit page of a search, for the marker scan."""
        self._ensure_session()
        document = self._call_tool(
            "jira_search",
            {"jql": str(jql), "limit": int(limit), "start_at": int(start_at)},
        )
        issues = document.get("issues")
        if not isinstance(issues, list) or not all(
            isinstance(issue, dict) for issue in issues
        ):
            from .jira import JiraUnavailable

            raise JiraUnavailable("Jira search page returned an unstructured result")
        return {
            "total": int(document.get("total") or len(issues)),
            "start_at": int(document.get("start_at") or start_at),
            "max_results": int(document.get("max_results") or limit),
            "issues": issues,
        }

    def create_issue(
        self,
        *,
        project_key: str,
        summary: str,
        description: str,
        assignee: str,
        reporter: str | None,
    ) -> dict[str, Any]:
        arguments: dict[str, Any] = {
            "project_key": str(project_key),
            "summary": str(summary),
            "issue_type": "Task",
            "description": str(description),
            "assignee": str(assignee),
        }
        if reporter:
            arguments["additional_fields"] = json.dumps(
                {"reporter": {"name": str(reporter)}}
            )
        return self._call_tool("jira_create_issue", arguments)

    def update_issue(self, key: str, fields: Mapping[str, Any]) -> dict[str, Any]:
        return self._call_tool(
            "jira_update_issue",
            {"issue_key": str(key), "fields": json.dumps(dict(fields))},
        )

    def add_to_sprint(self, sprint_id: str, key: str) -> dict[str, Any]:
        return self._call_tool(
            "jira_add_issues_to_sprint",
            {"sprint_id": str(sprint_id), "issue_keys": str(key)},
        )

    def list_boards(self) -> Sequence[Mapping[str, Any]]:
        document = self._call_tool_data(
            "jira_get_agile_boards", {"limit": 50}
        )
        values = document
        if isinstance(document, Mapping):
            values = document.get("boards")
            if values is None:
                values = document.get("values")
        if not isinstance(values, list) or not all(
            isinstance(item, Mapping) for item in values
        ):
            from .jira import JiraUnavailable

            raise JiraUnavailable("Jira board list returned an unstructured result")
        return values

    def create_sprint(
        self,
        *,
        board_id: str,
        name: str,
        start_date: str,
        end_date: str,
        goal: str = "",
    ) -> dict[str, Any]:
        return self._call_tool(
            "jira_create_sprint",
            {
                "board_id": str(board_id),
                "name": str(name),
                "start_date": str(start_date),
                "end_date": str(end_date),
                "goal": str(goal or ""),
            },
        )

    def update_sprint(
        self,
        *,
        sprint_id: str,
        name: str,
        start_date: str,
        end_date: str,
        state: str,
    ) -> dict[str, Any]:
        return self._call_tool(
            "jira_update_sprint",
            {
                "sprint_id": str(sprint_id),
                "name": str(name),
                "start_date": str(start_date),
                "end_date": str(end_date),
                "state": str(state),
            },
        )

    def list_sprints(self, board_id: str) -> Sequence[Mapping[str, Any]]:
        document = self._call_tool_data(
            "jira_get_sprints_from_board", {"board_id": str(board_id)}
        )
        values = document
        if isinstance(document, Mapping):
            values = document.get("sprints")
            if values is None:
                values = document.get("values")
        if not isinstance(values, list) or not all(
            isinstance(item, Mapping) for item in values
        ):
            from .jira import JiraUnavailable

            raise JiraUnavailable("Jira sprint list returned an unstructured result")
        return values

    def get_transitions(self, key: str) -> Sequence[Mapping[str, Any]]:
        document = self._call_tool_data("jira_get_transitions", {"issue_key": str(key)})
        values = document
        if isinstance(document, Mapping):
            values = document.get("transitions")
        if not isinstance(values, list) or not all(
            isinstance(item, Mapping) for item in values
        ):
            from .jira import JiraUnavailable

            raise JiraUnavailable("Jira transitions returned an unstructured result")
        return values

    def transition_issue(self, key: str, transition_id: str) -> dict[str, Any]:
        return self._call_tool(
            "jira_transition_issue",
            {"issue_key": str(key), "transition_id": str(transition_id)},
        )

    def add_comment(self, key: str, text: str) -> dict[str, Any]:
        return self._call_tool(
            "jira_add_comment", {"issue_key": str(key), "body": str(text)}
        )


__all__ = ("ERROR_CLASSES", "JiraWriteFailure", "JiraWriteTransport")
