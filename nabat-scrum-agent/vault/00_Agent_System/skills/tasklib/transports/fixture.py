"""Offline Jira transport that records writes in a JSON fixture.

The writer tests drive the CLI as a subprocess, so the fake Jira must live in a
file both processes can see: state (issues, sprints, counters) and the ordered
list of tool calls are persisted on every mutation. Selecting it is the same
environment seam the dedup tests already use: ``TASK_JIRA_FIXTURE``.

This is a test double, but it sits beside the real transport on purpose: the
production selector (``tasklib.writer.transport_for``) must choose it without
importing anything from the test package.
"""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any, Mapping

from .. import atomic
from .jira import JiraUnavailable
from .jira_write import JiraWriteFailure


class FixtureWriteTransport:
    """Search/get plus create/update/attach/transition/comment over a fixture."""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self.document = json.loads(self.path.read_text(encoding="utf-8"))
        if not isinstance(self.document, dict):
            raise JiraUnavailable("fixture: the document must be a JSON object")

    # ── Persistence and call log ────────────────────────────────────────────

    def _record(self, tool: str, **arguments: Any) -> None:
        calls = self.document.setdefault("calls", [])
        calls.append({"tool": tool, "args": arguments})
        self._save()

    def _save(self) -> None:
        atomic.atomic_write_text(
            self.path,
            json.dumps(self.document, indent=2, sort_keys=True, ensure_ascii=False) + "\n",
        )

    def _unavailable(self, key: str) -> bool:
        return bool(self.document.get(key))

    # ── Injected write failures (the taxonomy seam) ─────────────────────────

    def _injected_failure(self, tool: str) -> None:
        """Raise the next queued classified failure for ``tool``, if any."""
        for failure in self.document.get("failures") or []:
            if not isinstance(failure, dict) or str(failure.get("tool")) != tool:
                continue
            times = failure.get("times")
            if isinstance(times, int) and times <= 0:
                continue
            failure["times"] = (int(times) - 1) if isinstance(times, int) else None
            calls = self.document.setdefault("calls", [])
            calls.append({"tool": tool, "args": {"injected_failure": failure.get("class")}})
            self._save()
            raise JiraWriteFailure(
                str(failure.get("message") or failure.get("class") or "fixture failure"),
                error_class=str(failure.get("class") or "unknown"),
                reason=str(failure.get("reason") or failure.get("class") or "unknown"),
                http_status=failure.get("http_status"),
            )

    def _injected_result(self, tool: str, default: dict[str, Any]) -> dict[str, Any]:
        """Return a queued response override for ``tool`` instead of ``default``."""
        queued = self.document.get("results")
        if isinstance(queued, dict):
            entries = queued.get(tool)
            if isinstance(entries, dict):
                entries = [entries]
        else:
            entries = None
        for entry in entries or []:
            if not isinstance(entry, dict):
                continue
            times = entry.get("times")
            if isinstance(times, int) and times <= 0:
                continue
            if isinstance(times, int) or times is None:
                if isinstance(entry.get("times"), int):
                    entry["times"] = int(times) - 1
                    self._save()
                payload = {key: value for key, value in entry.items() if key != "times"}
                return copy.deepcopy(payload)
        return copy.deepcopy(default)

    # ── Reads ───────────────────────────────────────────────────────────────

    def search(self, jql: str, limit: int = 10) -> dict[str, Any]:
        return self._search(jql, limit, 0)

    def search_page(self, jql: str, limit: int, start_at: int) -> dict[str, Any]:
        return self._search(jql, limit, start_at)

    def _search(self, jql: str, limit: int, start_at: int) -> dict[str, Any]:
        self._injected_failure("jira_search")
        if self._unavailable("unavailable") or self._unavailable("search_unavailable"):
            raise JiraUnavailable("fixture: Jira search is unavailable")
        if self._unavailable("search_unstructured"):
            return {"issues": "not-a-list"}
        self.document.setdefault("searches", []).append(str(jql))
        issues = [issue for issue in self.document.get("issues") or [] if isinstance(issue, dict)]
        window = issues[max(0, int(start_at)) : max(0, int(start_at)) + max(1, int(limit))]
        return {
            "total": len(issues),
            "start_at": int(start_at),
            "max_results": max(1, int(limit)),
            "issues": copy.deepcopy(window),
        }

    def get_issue(self, key: str) -> dict[str, Any]:
        self._injected_failure("jira_get_issue")
        if self._unavailable("unavailable") or self._unavailable("get_unavailable"):
            raise JiraUnavailable("fixture: Jira get_issue is unavailable")
        failures = int(self.document.get("get_fail_times") or 0)
        if failures > 0:
            self.document["get_fail_times"] = failures - 1
            self._save()
            raise JiraUnavailable("fixture: transient read failure")
        issue = self._find(key)
        if issue is None:
            raise JiraUnavailable(f"fixture: {key} is not found")
        self._record("jira_get_issue", issue_key=str(key))
        return self._with_readback_overrides(issue)

    def list_sprints(self, board_id: str) -> list[dict[str, Any]]:
        if self._unavailable("sprints_unavailable"):
            raise JiraUnavailable("fixture: Jira sprint list is unavailable")
        self._record("jira_get_sprints_from_board", board_id=str(board_id))
        return copy.deepcopy(list(self.document.get("sprints") or []))

    def list_boards(self) -> list[dict[str, Any]]:
        if self._unavailable("boards_unavailable"):
            raise JiraUnavailable("fixture: Jira board list is unavailable")
        self._record("jira_get_agile_boards", limit=50)
        return copy.deepcopy(list(self.document.get("boards") or []))

    def create_sprint(
        self,
        *,
        board_id: str,
        name: str,
        start_date: str,
        end_date: str,
        goal: str = "",
    ) -> dict[str, Any]:
        self._injected_failure("jira_create_sprint")
        if self._unavailable("unavailable") or self._unavailable(
            "create_sprint_unavailable"
        ):
            raise JiraUnavailable("fixture: jira_create_sprint failed")
        self._record(
            "jira_create_sprint",
            board_id=str(board_id),
            name=str(name),
            start_date=str(start_date),
            end_date=str(end_date),
            goal=str(goal or ""),
        )
        existing = next(
            (
                sprint
                for sprint in self.document.get("sprints") or []
                if str(sprint.get("name")) == str(name)
                and str(sprint.get("state")) != "closed"
            ),
            None,
        )
        if existing is not None:
            return self._injected_result("jira_create_sprint", existing)
        sprint_id = str(self.document.get("next_sprint") or (len(self.document.get("sprints") or []) + 1))
        self.document["next_sprint"] = int(sprint_id) + 1
        created = {
            "id": sprint_id,
            "name": str(name),
            "state": "future",
            "startDate": str(start_date),
            "endDate": str(end_date),
        }
        self.document.setdefault("sprints", []).append(created)
        self._save()
        return self._injected_result("jira_create_sprint", created)

    def update_sprint(
        self,
        *,
        sprint_id: str,
        name: str,
        start_date: str,
        end_date: str,
        state: str,
    ) -> dict[str, Any]:
        self._injected_failure("jira_update_sprint")
        if self._unavailable("unavailable") or self._unavailable(
            "update_sprint_unavailable"
        ):
            raise JiraUnavailable("fixture: jira_update_sprint failed")
        self._record(
            "jira_update_sprint",
            sprint_id=str(sprint_id),
            name=str(name),
            start_date=str(start_date),
            end_date=str(end_date),
            state=str(state),
        )
        sprint = self._sprint(sprint_id)
        if sprint is None:
            raise JiraUnavailable(f"fixture: sprint {sprint_id} is not found")
        sprint["name"] = str(name)
        sprint["startDate"] = str(start_date)
        sprint["endDate"] = str(end_date)
        sprint["state"] = str(state)
        self._save()
        return self._injected_result("jira_update_sprint", sprint)

    def get_transitions(self, key: str) -> list[dict[str, Any]]:
        self._injected_failure("jira_get_transitions")
        if self._unavailable("transitions_unavailable"):
            raise JiraUnavailable("fixture: Jira transitions are unavailable")
        self._record("jira_get_transitions", issue_key=str(key))
        return copy.deepcopy(list(self.document.get("transitions") or []))

    # ── Writes ──────────────────────────────────────────────────────────────

    def create_issue(
        self,
        *,
        project_key: str,
        summary: str,
        description: str,
        assignee: str,
        reporter: str | None = None,
    ) -> dict[str, Any]:
        self._injected_failure("jira_create_issue")
        if self._unavailable("unavailable") or self._unavailable("create_unavailable"):
            raise JiraUnavailable("fixture: jira_create_issue failed")
        self._record(
            "jira_create_issue",
            project_key=str(project_key),
            summary=str(summary),
            description=str(description),
            issue_type="Task",
            assignee=str(assignee),
            reporter=reporter,
        )
        if self._unavailable("create_unstructured"):
            return {"isError": False}
        number = int(self.document.get("next_key") or 101)
        self.document["next_key"] = number + 1
        key = f"{project_key}-{number}"
        issue = {
            "key": key,
            "id": str(number),
            "fields": {
                "summary": str(summary),
                "description": str(description),
                "status": {"name": "To Do", "statusCategory": {"key": "new"}},
                "project": {"key": str(project_key)},
                "assignee": {"name": str(assignee)},
                "reporter": {"name": str(reporter)} if reporter else None,
                "sprint": None,
            },
        }
        self.document.setdefault("issues", []).append(issue)
        self._save()
        return self._injected_result("jira_create_issue", issue)

    def update_issue(self, key: str, fields: Mapping[str, Any]) -> dict[str, Any]:
        self._injected_failure("jira_update_issue")
        if self._unavailable("unavailable") or self._unavailable("update_unavailable"):
            raise JiraUnavailable("fixture: jira_update_issue failed")
        self._record("jira_update_issue", issue_key=str(key), fields=dict(fields))
        issue = self._find(key)
        if issue is None:
            raise JiraUnavailable(f"fixture: {key} is not found")
        payload = issue.setdefault("fields", {})
        for name, value in fields.items():
            if name == "assignee" and isinstance(value, Mapping):
                payload["assignee"] = dict(value)
            elif name == "reporter" and isinstance(value, Mapping):
                payload["reporter"] = dict(value)
            else:
                payload[name] = copy.deepcopy(value)
        self._save()
        return self._injected_result("jira_update_issue", issue)

    def add_to_sprint(self, sprint_id: str, key: str) -> dict[str, Any]:
        self._injected_failure("jira_add_issues_to_sprint")
        if self._unavailable("unavailable") or self._unavailable("attach_unavailable"):
            raise JiraUnavailable("fixture: jira_add_issues_to_sprint failed")
        self._record(
            "jira_add_issues_to_sprint", sprint_id=str(sprint_id), issue_keys=[str(key)]
        )
        if self._unavailable("attach_no_sprint"):
            return {"ok": True}
        issue = self._find(key)
        if issue is None:
            raise JiraUnavailable(f"fixture: {key} is not found")
        sprint = self._sprint(sprint_id)
        issue.setdefault("fields", {})["sprint"] = {
            "id": str(sprint_id),
            "name": str((sprint or {}).get("name") or ""),
        }
        self._save()
        return self._injected_result(
            "jira_add_issues_to_sprint", {"ok": True}
        )

    def transition_issue(self, key: str, transition_id: str) -> dict[str, Any]:
        self._injected_failure("jira_transition_issue")
        if self._unavailable("unavailable") or self._unavailable("transition_unavailable"):
            raise JiraUnavailable("fixture: jira_transition_issue failed")
        self._record(
            "jira_transition_issue", issue_key=str(key), transition_id=str(transition_id)
        )
        issue = self._find(key)
        if issue is None:
            raise JiraUnavailable(f"fixture: {key} is not found")
        target = next(
            (
                item
                for item in self.document.get("transitions") or []
                if str(item.get("id")) == str(transition_id)
            ),
            None,
        )
        if target and target.get("to"):
            issue.setdefault("fields", {})["status"] = {
                "name": str(target.get("to")),
                "statusCategory": {"key": "done"},
            }
        self._save()
        return self._injected_result("jira_transition_issue", {"ok": True})

    def add_comment(self, key: str, text: str) -> dict[str, Any]:
        self._injected_failure("jira_add_comment")
        if self._unavailable("unavailable") or self._unavailable("comment_unavailable"):
            raise JiraUnavailable("fixture: jira_add_comment failed")
        self._record("jira_add_comment", issue_key=str(key), comment=str(text))
        return self._injected_result("jira_add_comment", {"ok": True})

    # ── Helpers ─────────────────────────────────────────────────────────────

    def _find(self, key: str) -> dict[str, Any] | None:
        for issue in self.document.get("issues") or []:
            if isinstance(issue, dict) and str(issue.get("key")) == str(key):
                return issue
        return None

    def _sprint(self, sprint_id: str) -> dict[str, Any] | None:
        for sprint in self.document.get("sprints") or []:
            if isinstance(sprint, dict) and str(sprint.get("id")) == str(sprint_id):
                return sprint
        return None

    def _with_readback_overrides(self, issue: Mapping[str, Any]) -> dict[str, Any]:
        result = copy.deepcopy(dict(issue))
        overrides = self.document.get("readback")
        if not isinstance(overrides, Mapping):
            return result
        after = int(self.document.get("readback_after") or 0)
        if after > 0:
            self.document["readback_after"] = after - 1
            self._save()
            return result
        if self.document.get("readback_once"):
            self.document.pop("readback", None)
            self.document.pop("readback_once", None)
            self.document.pop("readback_after", None)
            self._save()
        fields = result.setdefault("fields", {})
        for name, value in overrides.items():
            if name in ("summary", "description"):
                fields[name] = value
            elif name in ("assignee", "reporter") and isinstance(value, str):
                fields[name] = {"name": value}
            elif name == "key":
                result["key"] = value
            else:
                fields[name] = value
        return result


__all__ = ("FixtureWriteTransport",)
