"""Ad-hoc (mid-sprint) classification and the ad-hoc review's pure rules.

A task first created after the sprint is active — after 23:59:59 on day 1 — is
``phase: mid-sprint`` and follows the ad-hoc path. A self-authored ad-hoc task is
``origin: ad-hoc``; an admin-created one keeps ``origin: manager-assigned``.
Nothing here writes a file, opens a batch, or hashes a plan: this module only
answers "is this creation ad-hoc?" so ``task add``, ``adhoc request``, and the
review command all classify one way.

The one hard boundary is D12's sprint-start deadline: a task created at 23:59:59
on the sprint's first day is still sprint-start work. An existing sprint-start
task is never reclassified later; only a new creation is classified.
"""

from __future__ import annotations

from datetime import date, datetime, time
from typing import Any, Mapping

# D12: the sprint-start hard deadline is 23:59:59 on the sprint's first day.
DAY_ONE_DEADLINE = time(23, 59, 59)

SPRINT_START = "sprint-start"
MID_SPRINT = "mid-sprint"
ADHOC_ORIGIN = "ad-hoc"
MANAGER_ORIGIN = "manager-assigned"

COMPLETED_STATUSES = frozenset({"completed", "closed"})


def deadline_moment(start_date: date, timezone: Any) -> datetime:
    """23:59:59 on day 1, in the sprint's timezone."""
    return datetime.combine(start_date, DAY_ONE_DEADLINE, tzinfo=timezone)


def phase_for_creation(now: datetime, *, start_date: date) -> str:
    """``sprint-start`` through 23:59:59 on day 1, then ``mid-sprint``."""
    boundary = deadline_moment(start_date, now.tzinfo)
    return MID_SPRINT if now > boundary else SPRINT_START


def origin_for(*, creator: str, developer: str) -> str:
    """A self-authored mid-sprint task is ``ad-hoc``; an admin seed is not."""
    return ADHOC_ORIGIN if creator == developer else MANAGER_ORIGIN


def status_of(sprint: Mapping[str, Any] | None) -> str:
    return str((sprint or {}).get("status") or "").strip().lower()


def is_open(now: datetime, *, start_date: date, status: str | None = None) -> bool:
    """Whether new work created now belongs on the ad-hoc path."""
    if str(status or "").strip().lower() in COMPLETED_STATUSES:
        return False
    return phase_for_creation(now, start_date=start_date) == MID_SPRINT


def classification(
    now: datetime,
    *,
    start_date: date,
    developer: str,
    creator: str,
    status: str | None = None,
) -> dict[str, Any]:
    """The classification payload ``adhoc request`` and the skills relay."""
    phase = phase_for_creation(now, start_date=start_date)
    return {
        "phase": phase,
        "origin": origin_for(creator=creator, developer=developer),
        "adhoc": phase == MID_SPRINT,
        "sprint_status": status,
        "deadline": deadline_moment(start_date, now.tzinfo).replace(microsecond=0).isoformat(),
        "now": now.replace(microsecond=0).isoformat(),
    }


__all__ = (
    "ADHOC_ORIGIN",
    "COMPLETED_STATUSES",
    "DAY_ONE_DEADLINE",
    "MANAGER_ORIGIN",
    "MID_SPRINT",
    "SPRINT_START",
    "classification",
    "deadline_moment",
    "is_open",
    "origin_for",
    "phase_for_creation",
    "status_of",
)
