"""Read-only GitLab merge-request transport over the REST API v4.

The close snapshot needs exactly one read: the merge requests in a project
that were merged after a boundary, so the metrics layer can count them per
author. ``GET /projects/:id/merge_requests`` is the documented endpoint; the
server-side ``updated_after`` filter narrows the page and the caller re-checks
``merged_at`` against the sprint window, because "updated" is not "merged".

Every failure is a :class:`GitLabUnavailable`; the caller records the read as
``failed`` and never invents a count. An empty successful read is the only
signal for "none merged".

The token comes from the environment in this order: ``GITLAB_METRICS_TOKEN``,
then ``GITLAB_GROUP_ACCESS_TOKEN``, then ``GITLAB_TOKEN``. A project bot that
only sees the vault cannot read the team's projects, so the group-scoped token
is preferred when the deployment provides one; the token is never accepted on a
command line or printed. The base URL is deployment identity and arrives from
config; a schemeless host gets ``https://``.
"""

from __future__ import annotations

import os
from typing import Any
from urllib.parse import quote

import requests

MAX_PAGES = 50
PAGE_SIZE = 100
TOKEN_ENV = ("GITLAB_METRICS_TOKEN", "GITLAB_GROUP_ACCESS_TOKEN", "GITLAB_TOKEN")


def _token_from_env() -> str:
    for name in TOKEN_ENV:
        value = os.environ.get(name, "").strip()
        if value:
            return value
    return ""


def _normalise_base(base_url: str | None) -> str:
    base = str(base_url or "").strip().rstrip("/")
    if base and not base.startswith(("http://", "https://")):
        base = "https://" + base
    return base


class GitLabUnavailable(Exception):
    """GitLab could not be read; never report this as "no merged MRs"."""


class GitLabTransport:
    """A minimal read client.

    ``session`` is the HTTP seam: it only needs a ``get(url, params=,
    headers=, timeout=)`` method returning a ``requests``-like response, so a
    test injects a fake without touching the network.
    """

    def __init__(
        self,
        base_url: str | None = None,
        token: str | None = None,
        *,
        session: Any | None = None,
        timeout: float = 20.0,
    ) -> None:
        self._base_url = _normalise_base(base_url)
        self._token = str(token if token is not None else _token_from_env()).strip()
        self._session = session if session is not None else requests.Session()
        self._timeout = timeout

    def merged_after(self, project: str, *, updated_after: str) -> list[dict[str, Any]]:
        """Every merged MR in ``project`` updated after ``updated_after``."""
        if not self._base_url:
            raise GitLabUnavailable("no GitLab base URL is configured")
        if not self._token:
            raise GitLabUnavailable(
                "no GitLab read token is set (GITLAB_METRICS_TOKEN, "
                "GITLAB_GROUP_ACCESS_TOKEN, GITLAB_TOKEN)"
            )
        name = str(project or "").strip()
        if not name:
            raise GitLabUnavailable("a GitLab project is required")

        url = f"{self._base_url}/api/v4/projects/{quote(name, safe='')}/merge_requests"
        page = 1
        found: list[dict[str, Any]] = []
        while page:
            response = self._session.get(
                url,
                params={
                    "state": "merged",
                    "updated_after": updated_after,
                    "order_by": "updated_at",
                    "sort": "asc",
                    "per_page": PAGE_SIZE,
                    "page": page,
                },
                headers={"PRIVATE-TOKEN": self._token},
                timeout=self._timeout,
            )
            status = getattr(response, "status_code", None)
            if status != 200:
                raise GitLabUnavailable(
                    f"GitLab returned HTTP {status} for project {name}"
                )
            try:
                payload = response.json()
            except Exception as exc:  # noqa: BLE001 - any body problem is unreadable
                raise GitLabUnavailable(
                    f"GitLab returned an unreadable body for project {name}: {exc}"
                ) from exc
            if not isinstance(payload, list):
                raise GitLabUnavailable(
                    f"GitLab returned an unstructured result for project {name}"
                )
            found.extend(item for item in payload if isinstance(item, dict))
            next_page = _header(response, "X-Next-Page")
            if not next_page:
                page = 0
            else:
                try:
                    page = int(next_page)
                except ValueError as exc:
                    raise GitLabUnavailable(
                        f"GitLab returned a bad page pointer for project {name}"
                    ) from exc
                if page > MAX_PAGES:
                    raise GitLabUnavailable(
                        f"GitLab pagination for project {name} exceeded {MAX_PAGES} pages"
                    )
        return found


def _header(response: Any, name: str) -> str:
    headers = getattr(response, "headers", None) or {}
    target = name.lower()
    for key, value in headers.items():
        if str(key).lower() == target:
            return str(value or "")
    return ""
