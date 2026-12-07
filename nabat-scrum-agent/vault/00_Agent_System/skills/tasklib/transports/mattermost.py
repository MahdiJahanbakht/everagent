"""Mattermost REST transport: one post to the management channel by name.

The helper never posts to a team channel. This transport resolves the
management channel from ``MM_TEAM_NAME`` / ``MM_MANAGEMENT_CHANNEL``, posts the
exact report text, and returns the post id, channel id, and permalink. A test
selects :class:`FixtureTransport` through ``TASK_MATTERMOST_FIXTURE``.

The notification ledger, DM recovery, and retry bookkeeping are ticket #30; this
module only needs to send once and report a retryable failure.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Mapping

import requests

USER_AGENT = "nabat-tasklib/1"
SENT_SUFFIX = ".sent.json"


class MattermostUnavailable(Exception):
    """The management channel cannot be resolved or the post cannot be sent."""


def management_channel(env: Mapping[str, str] | None = None) -> str:
    source = env if env is not None else os.environ
    return str(source.get("MM_MANAGEMENT_CHANNEL") or "management").strip() or "management"


def _config(env: Mapping[str, str] | None) -> dict[str, str]:
    source = env if env is not None else os.environ
    return {
        "url": str(source.get("MATTERMOST_URL") or "").strip(),
        "token": str(source.get("MATTERMOST_BOT_TOKEN") or "").strip(),
        "team": str(source.get("MM_TEAM_NAME") or "").strip(),
        "channel": management_channel(source),
    }


class MattermostTransport:
    """A minimal REST client with an injectable HTTP session."""

    def __init__(
        self,
        url: str | None = None,
        token: str | None = None,
        *,
        team: str | None = None,
        channel: str | None = None,
        session: Any | None = None,
        timeout: float = 20.0,
        env: Mapping[str, str] | None = None,
    ) -> None:
        configured = _config(env)
        self._url = str(url if url is not None else configured["url"]).rstrip("/")
        self._token = str(token if token is not None else configured["token"])
        self._team = str(team if team is not None else configured["team"])
        self._channel = str(channel if channel is not None else configured["channel"])
        self._session = session if session is not None else requests.Session()
        self._timeout = timeout

    def _require_config(self) -> None:
        if not self._url:
            raise MattermostUnavailable("Mattermost URL is not configured (MATTERMOST_URL)")
        if not self._token:
            raise MattermostUnavailable(
                "Mattermost bot token is not configured (MATTERMOST_BOT_TOKEN)"
            )
        if not self._team:
            raise MattermostUnavailable("Mattermost team is not configured (MM_TEAM_NAME)")

    def _headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self._token}",
            "Content-Type": "application/json",
            "User-Agent": USER_AGENT,
        }

    def resolve_channel(self) -> str:
        self._require_config()
        url = (
            f"{self._url}/api/v4/teams/name/{self._team}"
            f"/channels/name/{self._channel}"
        )
        try:
            response = self._session.get(url, headers=self._headers(), timeout=self._timeout)
        except requests.RequestException as exc:
            raise MattermostUnavailable(f"cannot reach Mattermost: {exc}") from exc
        if response.status_code != 200:
            raise MattermostUnavailable(
                f"cannot resolve the management channel {self._channel!r} "
                f"(HTTP {response.status_code})"
            )
        try:
            document = response.json()
        except ValueError as exc:
            raise MattermostUnavailable("Mattermost returned a non-JSON channel") from exc
        channel_id = document.get("id") if isinstance(document, Mapping) else None
        if not channel_id:
            raise MattermostUnavailable(
                f"the management channel {self._channel!r} has no id"
            )
        return str(channel_id)

    def create_post(self, message: str, *, channel_id: str | None = None) -> dict[str, Any]:
        self._require_config()
        target = channel_id or self.resolve_channel()
        url = f"{self._url}/api/v4/posts"
        try:
            response = self._session.post(
                url,
                headers=self._headers(),
                json={"channel_id": target, "message": message},
                timeout=self._timeout,
            )
        except requests.RequestException as exc:
            raise MattermostUnavailable(f"cannot reach Mattermost: {exc}") from exc
        if response.status_code not in (200, 201):
            raise MattermostUnavailable(
                f"the management post failed (HTTP {response.status_code})"
            )
        try:
            document = response.json()
        except ValueError as exc:
            raise MattermostUnavailable("Mattermost returned a non-JSON post") from exc
        post_id = document.get("id") if isinstance(document, Mapping) else None
        if not post_id:
            raise MattermostUnavailable("Mattermost did not return a post id")
        permalink = document.get("permalink") if isinstance(document, Mapping) else None
        return {
            "id": str(post_id),
            "channel_id": str(document.get("channel_id") or target),
            "permalink": str(permalink or f"{self._url}/{self._team}/pl/{post_id}"),
        }

    def send_report(self, text: str) -> dict[str, Any]:
        message = str(text or "")
        if not message.strip():
            raise MattermostUnavailable("the report is empty; nothing was posted")
        channel_id = self.resolve_channel()
        return self.create_post(message, channel_id=channel_id)


class FixtureTransport:
    """Offline transport for tests; writes the sent messages beside the fixture."""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        try:
            self.document = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise MattermostUnavailable(f"cannot read the Mattermost fixture: {exc}") from exc

    def _check(self) -> None:
        if self.document.get("unavailable"):
            raise MattermostUnavailable("fixture: Mattermost is unavailable")
        if self.document.get("fail_channel"):
            raise MattermostUnavailable("fixture: the management channel cannot be resolved")

    def resolve_channel(self) -> str:
        self._check()
        return str(self.document.get("channel_id") or "fixture-channel")

    def create_post(self, message: str, *, channel_id: str | None = None) -> dict[str, Any]:
        self._check()
        target = channel_id or self.resolve_channel()
        post_id = str(self.document.get("post_id") or "fixture-post")
        record = {
            "channel_id": target,
            "message": message,
            "id": post_id,
            "permalink": str(
                self.document.get("permalink") or f"https://mattermost.example/pl/{post_id}"
            ),
        }
        sent = self.path.with_suffix(SENT_SUFFIX)
        history: list[dict[str, Any]] = []
        if sent.is_file():
            try:
                history = json.loads(sent.read_text(encoding="utf-8"))
            except ValueError:
                history = []
        history.append(record)
        sent.write_text(json.dumps(history, indent=2), encoding="utf-8")
        return {
            "id": record["id"],
            "channel_id": record["channel_id"],
            "permalink": record["permalink"],
        }

    def send_report(self, text: str) -> dict[str, Any]:
        if not str(text or "").strip():
            raise MattermostUnavailable("the report is empty; nothing was posted")
        return self.create_post(str(text), channel_id=self.resolve_channel())


def transport_for(env: Mapping[str, str] | None = None) -> Any:
    source = env if env is not None else os.environ
    fixture = source.get("TASK_MATTERMOST_FIXTURE")
    if fixture:
        return FixtureTransport(fixture)
    return MattermostTransport(env=source)
