"""Mattermost REST transport: management posts and private DMs.

The helper never posts a reminder to a team channel. This transport resolves the
management channel from ``MM_TEAM_NAME`` / ``MM_MANAGEMENT_CHANNEL`` for the
review report, and resolves a private direct channel per recipient for scheduled
reminders. A scheduled DM returns the post id and channel id; a failed send is a
retryable :class:`MattermostUnavailable`. The DM footer carries a ``ref:`` that
recovery searches for after a crash.

A test selects :class:`FixtureTransport` through ``TASK_MATTERMOST_FIXTURE``.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Mapping

import requests

USER_AGENT = "nabat-tasklib/1"
SENT_SUFFIX = ".sent.json"
REF_PREFIX = "ref: "


class MattermostUnavailable(Exception):
    """A channel cannot be resolved or a post cannot be sent (retryable)."""


def management_channel(env: Mapping[str, str] | None = None) -> str:
    source = env if env is not None else os.environ
    return str(source.get("MM_MANAGEMENT_CHANNEL") or "management").strip() or "management"


def _config(env: Mapping[str, str] | None) -> dict[str, str]:
    source = env if env is not None else os.environ
    # Hermes strips MATTERMOST_* from sandboxed tool processes (it treats them
    # as messaging config), and its env_passthrough refuses to re-allow that
    # category. entrypoint.sh publishes the same URL under NABAT_MATTERMOST_URL,
    # which survives the scrub, so a skill-driven tasklib run can still post.
    url = (
        source.get("MATTERMOST_URL") or source.get("NABAT_MATTERMOST_URL") or ""
    )
    return {
        "url": str(url).strip(),
        "token": str(source.get("MATTERMOST_BOT_TOKEN") or "").strip(),
        "team": str(source.get("MM_TEAM_NAME") or "").strip(),
        "channel": management_channel(source),
        "team_channel": str(source.get("MM_TEAM_CHANNEL") or "").strip(),
    }


def _post_record(document: Mapping[str, Any], *, fallback_channel: str, url: str, team: str) -> dict[str, Any]:
    post_id = document.get("id")
    if not post_id:
        raise MattermostUnavailable("Mattermost did not return a post id")
    permalink = document.get("permalink")
    return {
        "id": str(post_id),
        "channel_id": str(document.get("channel_id") or fallback_channel),
        "permalink": str(permalink or f"{url}/{team}/pl/{post_id}"),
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
        self._team_channel = str(configured["team_channel"])
        self._session = session if session is not None else requests.Session()
        self._timeout = timeout
        self._bot_user_id: str | None = None

    def _require_config(self) -> None:
        if not self._url:
            raise MattermostUnavailable(
                "Mattermost URL is not configured "
                "(MATTERMOST_URL / NABAT_MATTERMOST_URL)"
            )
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

    def _get_json(self, path: str, *, what: str) -> Any:
        url = f"{self._url}/api/v4{path}"
        try:
            response = self._session.get(url, headers=self._headers(), timeout=self._timeout)
        except requests.RequestException as exc:
            raise MattermostUnavailable(f"cannot reach Mattermost: {exc}") from exc
        if response.status_code != 200:
            raise MattermostUnavailable(
                f"cannot resolve {what} (HTTP {response.status_code})"
            )
        try:
            return response.json()
        except ValueError as exc:
            raise MattermostUnavailable(f"Mattermost returned non-JSON for {what}") from exc

    def resolve_channel(self) -> str:
        self._require_config()
        document = self._get_json(
            f"/teams/name/{self._team}/channels/name/{self._channel}",
            what=f"the management channel {self._channel!r}",
        )
        channel_id = document.get("id") if isinstance(document, Mapping) else None
        if not channel_id:
            raise MattermostUnavailable(
                f"the management channel {self._channel!r} has no id"
            )
        return str(channel_id)

    def resolve_named_channel(self, name: str) -> str:
        self._require_config()
        document = self._get_json(
            f"/teams/name/{self._team}/channels/name/{name}",
            what=f"the channel {name!r}",
        )
        channel_id = document.get("id") if isinstance(document, Mapping) else None
        if not channel_id:
            raise MattermostUnavailable(f"the channel {name!r} has no id")
        return str(channel_id)

    def resolve_user_id(self, username: str) -> str:
        self._require_config()
        document = self._get_json(
            f"/users/username/{username}", what=f"the Mattermost user {username!r}"
        )
        user_id = document.get("id") if isinstance(document, Mapping) else None
        if not user_id:
            raise MattermostUnavailable(f"the Mattermost user {username!r} has no id")
        return str(user_id)

    def resolve_bot_user_id(self) -> str:
        if self._bot_user_id is None:
            document = self._get_json("/users/me", what="the bot identity")
            user_id = document.get("id") if isinstance(document, Mapping) else None
            if not user_id:
                raise MattermostUnavailable("the Mattermost bot identity has no id")
            self._bot_user_id = str(user_id)
        return self._bot_user_id

    def resolve_dm_channel(self, username: str) -> str:
        """Resolve (and open) the private direct channel with one recipient."""
        self._require_config()
        user_id = self.resolve_user_id(username)
        bot_id = self.resolve_bot_user_id()
        url = f"{self._url}/api/v4/channels/direct"
        try:
            response = self._session.post(
                url,
                headers=self._headers(),
                json=[bot_id, user_id],
                timeout=self._timeout,
            )
        except requests.RequestException as exc:
            raise MattermostUnavailable(f"cannot reach Mattermost: {exc}") from exc
        if response.status_code not in (200, 201):
            raise MattermostUnavailable(
                f"cannot open the direct channel with {username!r} "
                f"(HTTP {response.status_code})"
            )
        try:
            document = response.json()
        except ValueError as exc:
            raise MattermostUnavailable("Mattermost returned a non-JSON direct channel") from exc
        channel_id = document.get("id") if isinstance(document, Mapping) else None
        if not channel_id:
            raise MattermostUnavailable(
                f"the direct channel with {username!r} has no id"
            )
        return str(channel_id)

    def create_post(self, message: str, *, channel_id: str | None = None) -> dict[str, Any]:
        from .. import feature

        feature.check_transport()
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
            raise MattermostUnavailable(f"the post failed (HTTP {response.status_code})")
        try:
            document = response.json()
        except ValueError as exc:
            raise MattermostUnavailable("Mattermost returned a non-JSON post") from exc
        return _post_record(
            document if isinstance(document, Mapping) else {},
            fallback_channel=target,
            url=self._url,
            team=self._team,
        )

    def send_report(self, text: str) -> dict[str, Any]:
        message = str(text or "")
        if not message.strip():
            raise MattermostUnavailable("the report is empty; nothing was posted")
        channel_id = self.resolve_channel()
        return self.create_post(message, channel_id=channel_id)

    def send_dm(self, username: str, text: str) -> dict[str, Any]:
        """Send one private reminder and return its post id and channel id."""
        message = str(text or "")
        if not message.strip():
            raise MattermostUnavailable("the reminder is empty; nothing was sent")
        channel_id = self.resolve_dm_channel(username)
        return self.create_post(message, channel_id=channel_id)

    def send_team(self, text: str) -> dict[str, Any]:
        """Post a sprint announcement to the team channel, never a DM."""
        message = str(text or "")
        if not message.strip():
            raise MattermostUnavailable("the announcement is empty; nothing was posted")
        return self.create_post(message, channel_id=self.resolve_team_channel())

    def resolve_team_channel(self) -> str:
        """Resolve ``MM_TEAM_CHANNEL``; a missing value fails loudly.

        There is no fallback to the management channel. Team-addressed copy that
        silently arrives in a manager room is still team-addressed copy, and the
        address is what the privacy boundary rests on.
        """
        if not self._team_channel:
            raise MattermostUnavailable(
                "MM_TEAM_CHANNEL is not configured; a team post needs the team "
                "channel, so nothing was posted and nothing was substituted"
            )
        return self.resolve_named_channel(self._team_channel)

    def find_dm_post(self, username: str, ref: str) -> dict[str, Any] | None:
        """Find an existing DM carrying ``ref: <ref>`` (crash recovery)."""
        channel_id = self.resolve_dm_channel(username)
        return self._find_post(channel_id, ref, what=f"the direct channel with {username!r}")

    def find_channel_post(self, ref: str) -> dict[str, Any] | None:
        """Find an existing management-channel post carrying ``ref: <ref>``."""
        channel_id = self.resolve_channel()
        return self._find_post(channel_id, ref, what="the management channel")

    def _find_post(self, channel_id: str, ref: str, *, what: str) -> dict[str, Any] | None:
        document = self._get_json(
            f"/channels/{channel_id}/posts?per_page=200",
            what=what,
        )
        order = document.get("order") if isinstance(document, Mapping) else None
        posts = document.get("posts") if isinstance(document, Mapping) else None
        if not isinstance(order, list) or not isinstance(posts, Mapping):
            return None
        needle = f"{REF_PREFIX}{ref}"
        for post_id in order:
            post = posts.get(post_id)
            if not isinstance(post, Mapping):
                continue
            if needle in str(post.get("message") or ""):
                return {
                    "id": str(post.get("id") or post_id),
                    "channel_id": str(post.get("channel_id") or channel_id),
                    "permalink": str(
                        post.get("permalink")
                        or f"{self._url}/{self._team}/pl/{post.get('id') or post_id}"
                    ),
                }
        return None


class FixtureTransport:
    """Offline transport for tests; records management posts and DMs beside the fixture."""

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
            raise MattermostUnavailable("fixture: the channel cannot be resolved")

    @property
    def _sent_path(self) -> Path:
        return self.path.with_suffix(SENT_SUFFIX)

    def _history(self) -> list[dict[str, Any]]:
        if not self._sent_path.is_file():
            return []
        try:
            history = json.loads(self._sent_path.read_text(encoding="utf-8"))
        except ValueError:
            return []
        return history if isinstance(history, list) else []

    def _record(self, record: dict[str, Any]) -> None:
        history = self._history()
        history.append(record)
        self._sent_path.write_text(json.dumps(history, indent=2), encoding="utf-8")

    def resolve_channel(self) -> str:
        self._check()
        return str(self.document.get("channel_id") or "fixture-channel")

    def resolve_dm_channel(self, username: str) -> str:
        self._check()
        prefix = str(self.document.get("dm_channel_prefix") or "dm-")
        return f"{prefix}{username}"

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
        self._record(record)
        return {
            "id": record["id"],
            "channel_id": record["channel_id"],
            "permalink": record["permalink"],
        }

    def send_report(self, text: str) -> dict[str, Any]:
        if not str(text or "").strip():
            raise MattermostUnavailable("the report is empty; nothing was posted")
        if self.document.get("fail_report"):
            raise MattermostUnavailable("fixture: the management report failed")
        return self.create_post(str(text), channel_id=self.resolve_channel())

    def send_dm(self, username: str, text: str) -> dict[str, Any]:
        self._check()
        if not str(text or "").strip():
            raise MattermostUnavailable("the reminder is empty; nothing was sent")
        failing = set(self.document.get("fail_dm_users") or [])
        if self.document.get("fail_dm") or username in failing:
            raise MattermostUnavailable(f"fixture: the DM to {username!r} failed")
        channel_id = self.resolve_dm_channel(username)
        post_id = str(self.document.get("dm_post_id") or f"dm-post-{len(self._history()) + 1}")
        record = {
            "channel_id": channel_id,
            "message": str(text),
            "id": post_id,
            "recipient": username,
            "permalink": str(
                self.document.get("dm_permalink")
                or f"https://mattermost.example/pl/{post_id}"
            ),
        }
        self._record(record)
        if self.document.get("crash_after_dm"):
            # Simulate a process death between the accepted post and the ledger
            # write: the post exists, the ledger entry is still ``sending``.
            raise SystemExit(9)
        return {
            "id": record["id"],
            "channel_id": record["channel_id"],
            "permalink": record["permalink"],
        }

    def resolve_team_channel(self) -> str:
        self._check()
        channel = str(self.document.get("team_channel_id") or "").strip()
        if not channel:
            raise MattermostUnavailable(
                "fixture: MM_TEAM_CHANNEL is not configured; no fallback channel"
            )
        return channel

    def send_team(self, text: str) -> dict[str, Any]:
        self._check()
        if not str(text or "").strip():
            raise MattermostUnavailable("the announcement is empty; nothing was posted")
        if self.document.get("fail_team"):
            raise MattermostUnavailable("fixture: the team post failed")
        return self.create_post(str(text), channel_id=self.resolve_team_channel())

    def find_dm_post(self, username: str, ref: str) -> dict[str, Any] | None:
        self._check()
        needle = f"{REF_PREFIX}{ref}"
        candidates: list[dict[str, Any]] = []
        for record in self.document.get("dm_posts") or []:
            if isinstance(record, dict):
                candidates.append(record)
        candidates.extend(self._history())
        for record in reversed(candidates):
            if record.get("recipient") != username:
                continue
            if needle not in str(record.get("message") or ""):
                continue
            return {
                "id": str(record.get("id") or "fixture-dm-post"),
                "channel_id": str(record.get("channel_id") or self.resolve_dm_channel(username)),
                "permalink": str(
                    record.get("permalink")
                    or f"https://mattermost.example/pl/{record.get('id') or 'fixture-dm-post'}"
                ),
            }
        return None

    def find_channel_post(self, ref: str) -> dict[str, Any] | None:
        self._check()
        needle = f"{REF_PREFIX}{ref}"
        channel_id = self.resolve_channel()
        for record in reversed(self._history()):
            if str(record.get("channel_id")) != channel_id:
                continue
            if needle not in str(record.get("message") or ""):
                continue
            return {
                "id": str(record.get("id") or "fixture-post"),
                "channel_id": channel_id,
                "permalink": str(
                    record.get("permalink")
                    or f"https://mattermost.example/pl/{record.get('id') or 'fixture-post'}"
                ),
            }
        return None


def transport_for(env: Mapping[str, str] | None = None) -> Any:
    source = env if env is not None else os.environ
    fixture = source.get("TASK_MATTERMOST_FIXTURE")
    if fixture:
        return FixtureTransport(fixture)
    return MattermostTransport(env=source)
