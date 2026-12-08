"""Per-sprint notification ledger and the reminder record.

The ledger is ``01_Sprints/<Sprint>/planning/notifications.yaml``. It is
append-only: one entry per logical reminder, keyed
``<sprint>:<recipient>:<kind>:<due-date>:<sequence>``. An entry starts
``pending``, moves to ``sending`` *before* the Mattermost call, and becomes
``sent`` only when the transport returned a post id. A failed send stays
``failed`` with its attempt count and last error so the next sweep retries.

Crash safety: ``ref: <ref>`` is written into every DM. A ``sending`` entry older
than ten minutes is recoverable: the sweep searches the recipient's direct
channel for that ref and adopts the existing post instead of resending.

No ledger write, no send. The ledger lock is
``planning/.locks/notifications.lock`` and is acquired for every mutation.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Mapping

import yaml

from . import atomic, locking
from .errors import TaskError

SCHEMA_VERSION = 1
LEDGER_RELATIVE = "01_Sprints/{sprint}/planning/notifications.yaml"
LOCK_RELATIVE = "01_Sprints/{sprint}/planning/.locks/notifications.lock"
SENDING_STALE_AFTER = timedelta(minutes=10)
REF_PREFIX = "nabat-reminder/"
STATES = ("pending", "sending", "sent", "failed", "skipped")

# The reminder catalogue. A sweep may only build a reminder from a kind named
# here; each entry fixes its flow, the logical moment it becomes due, and the
# copy contract. Carry-over reminders are scheduled from the closing sprint's
# working days; their delivery is the same window-first sweep as intake.
CATALOGUE: dict[str, dict[str, Any]] = {
    "intake_reminder": {
        "flow": "intake",
        "due": "09:00 on T-2, T-1, and day 1",
        "audience": "developer",
    },
    "pending_expiry": {
        "flow": "intake",
        "due": "when the Draft's open question expires",
        "audience": "developer",
    },
    "awaiting_consent": {
        "flow": "review",
        "due": "00:05 and 09:00 while a review batch is open",
        "audience": "admin",
    },
    "escalation": {
        "flow": "escalation",
        "due": "09:00 on the second sprint day",
        "audience": "admin",
    },
    "peer_deadline": {
        "flow": "peer",
        "due": "09:00 on the peer request's deadline day",
        "audience": "target",
    },
    "peer_counter_deadline": {
        "flow": "peer",
        "due": "09:00 on the creator's counter reply deadline day",
        "audience": "developer",
    },
    "peer_escalation": {
        "flow": "peer",
        "due": "the first sweep at/after a missed peer deadline",
        "audience": "admin",
    },
    "provisional_sprint": {
        "flow": "provisional",
        "due": "09:00 while Drafts target an unregistered sprint",
        "audience": "admin",
    },
    "carry_open": {
        "flow": "carry",
        "due": "09:00 on the second-to-last working day",
        "audience": "developer",
    },
    "carry_reply": {
        "flow": "carry",
        "due": "09:00 on the last working day",
        "audience": "developer",
    },
    "carry_decision_open": {
        "flow": "carry",
        "due": "09:00 on the last working day",
        "audience": "admin",
    },
}

CARRY_KINDS = ("carry_open", "carry_reply", "carry_decision_open")

HEADER = (
    "# Per-sprint notification ledger — written only by the task-scheduler sweep.\n"
    "# Append-only; `sent` means Mattermost returned a post id.\n"
)


class NotificationError(TaskError):
    """The ledger is unreadable, malformed, or cannot be written."""

    code = "NOTIFICATION_LEDGER_INVALID"


@dataclass(frozen=True)
class Reminder:
    """One logical reminder before it enters the ledger."""

    sprint: str
    flow: str
    kind: str
    recipient: str
    due_at: datetime
    deadline: datetime
    window: str
    sequence: str = "1"
    allowed_outside_window: bool = False
    payload: Mapping[str, Any] = field(default_factory=dict)
    body: str = ""

    @property
    def due_date(self) -> str:
        return self.due_at.date().isoformat()

    @property
    def key(self) -> str:
        return f"{self.sprint}:{self.recipient}:{self.kind}:{self.due_date}:{self.sequence}"

    @property
    def ref(self) -> str:
        return f"{REF_PREFIX}{self.key}"

    def new_entry(self) -> dict[str, Any]:
        return {
            "key": self.key,
            "flow": self.flow,
            "kind": self.kind,
            "recipient": self.recipient,
            "due_at": self.due_at.replace(microsecond=0).isoformat(),
            "window": self.window,
            "state": "pending",
            "attempts": 0,
            "first_attempt_at": None,
            "last_attempt_at": None,
            "sent_at": None,
            "message_id": None,
            "channel_id": None,
            "ref": self.ref,
            "skip_reason": None,
            "last_error": None,
        }


def ledger_path(vault: Path, sprint: str) -> Path:
    return Path(vault) / LEDGER_RELATIVE.format(sprint=sprint)


def lock_path(vault: Path, sprint: str) -> Path:
    return Path(vault) / LOCK_RELATIVE.format(sprint=sprint)


def _iso(moment: datetime) -> str:
    return moment.replace(microsecond=0).isoformat()


class NotificationLedger:
    """Read and mutate one sprint's append-only ledger."""

    def __init__(self, vault: Path, sprint: str) -> None:
        self.vault = Path(vault)
        self.sprint = sprint
        self.path = ledger_path(self.vault, sprint)
        self.lock_path = lock_path(self.vault, sprint)

    # ── Reading ─────────────────────────────────────────────────────────────

    def load(self) -> list[dict[str, Any]]:
        if not self.path.is_file():
            return []
        try:
            raw = yaml.safe_load(self.path.read_text(encoding="utf-8")) or {}
        except OSError as exc:
            raise NotificationError(
                f"cannot read the notification ledger {self.path}: {exc}",
                details={"path": str(self.path)},
            ) from exc
        except yaml.YAMLError as exc:
            raise NotificationError(
                f"the notification ledger {self.path} is not valid YAML: {exc}",
                details={"path": str(self.path)},
            ) from exc
        if not isinstance(raw, Mapping):
            raise NotificationError(
                f"the notification ledger {self.path} must be a mapping",
                details={"path": str(self.path)},
            )
        entries = raw.get("entries") or []
        if not isinstance(entries, list) or any(
            not isinstance(entry, Mapping) for entry in entries
        ):
            raise NotificationError(
                f"the notification ledger {self.path} has a malformed entries list",
                details={"path": str(self.path)},
            )
        result: list[dict[str, Any]] = []
        for entry in entries:
            record = dict(entry)
            if not isinstance(record.get("key"), str) or not record["key"]:
                raise NotificationError(
                    f"the notification ledger {self.path} has an entry without a key",
                    details={"path": str(self.path), "entry": record},
                )
            if record.get("state") not in STATES:
                raise NotificationError(
                    f"the notification ledger {self.path} has an entry with state "
                    f"{record.get('state')!r}",
                    details={"path": str(self.path), "entry": record},
                )
            result.append(record)
        return result

    def find(self, key: str) -> dict[str, Any] | None:
        for entry in self.load():
            if entry.get("key") == key:
                return entry
        return None

    # ── Writing ─────────────────────────────────────────────────────────────

    def _save(self, entries: list[dict[str, Any]]) -> None:
        document = {
            "schema_version": SCHEMA_VERSION,
            "sprint": self.sprint,
            "entries": entries,
        }
        text = HEADER + yaml.safe_dump(
            document, sort_keys=False, allow_unicode=True, default_flow_style=False
        )
        try:
            atomic.atomic_write_text(self.path, text)
        except OSError as exc:
            raise NotificationError(
                f"cannot write the notification ledger {self.path}: {exc}",
                details={"path": str(self.path)},
            ) from exc

    def _mutate(self, key: str, change) -> dict[str, Any]:
        self.lock_path.parent.mkdir(parents=True, exist_ok=True)
        with locking.FileLock(self.path, path=self.lock_path):
            entries = self.load()
            target = next((entry for entry in entries if entry.get("key") == key), None)
            if target is None:
                raise NotificationError(
                    f"the notification ledger has no entry {key!r}; nothing was changed",
                    details={"path": str(self.path), "key": key},
                )
            change(target)
            self._save(entries)
            return dict(target)

    def _emit(self, entry: Mapping[str, Any]) -> None:
        """Record the outcome in the private metrics log; never block the send."""
        try:
            from . import metrics as metrics_engine

            metrics_engine.emit_for_notify(
                self.vault,
                entry,
                sprint=self.sprint,
                sprint_number=metrics_engine.sprint_number(self.vault, self.sprint),
            )
        except Exception:  # noqa: BLE001 - metrics never rolls back the ledger
            pass

    def ensure(self, reminder: Reminder) -> dict[str, Any]:
        """Append a ``pending`` entry when the reminder has never been recorded."""
        self.lock_path.parent.mkdir(parents=True, exist_ok=True)
        with locking.FileLock(self.path, path=self.lock_path):
            entries = self.load()
            target = next(
                (entry for entry in entries if entry.get("key") == reminder.key), None
            )
            if target is None:
                target = reminder.new_entry()
                entries.append(target)
                self._save(entries)
            return dict(target)

    def begin(self, reminder: Reminder, *, at: datetime) -> dict[str, Any]:
        """Append the entry (or bump a retry) to ``sending`` before the send."""
        self.lock_path.parent.mkdir(parents=True, exist_ok=True)
        with locking.FileLock(self.path, path=self.lock_path):
            entries = self.load()
            target = next(
                (entry for entry in entries if entry.get("key") == reminder.key), None
            )
            if target is None:
                target = reminder.new_entry()
                entries.append(target)
            else:
                target["flow"] = reminder.flow
                target["kind"] = reminder.kind
                target["recipient"] = reminder.recipient
                target["due_at"] = reminder.due_at.replace(microsecond=0).isoformat()
                target["window"] = reminder.window
                target["ref"] = reminder.ref
            target["state"] = "sending"
            target["attempts"] = int(target.get("attempts") or 0) + 1
            target["last_attempt_at"] = _iso(at)
            if not target.get("first_attempt_at"):
                target["first_attempt_at"] = _iso(at)
            target["last_error"] = None
            target["skip_reason"] = None
            self._save(entries)
            return dict(target)

    def mark_sent(
        self,
        key: str,
        *,
        message_id: str,
        channel_id: str,
        at: datetime,
    ) -> dict[str, Any]:
        def change(entry: dict[str, Any]) -> None:
            entry["state"] = "sent"
            entry["message_id"] = str(message_id)
            entry["channel_id"] = str(channel_id)
            entry["sent_at"] = _iso(at)
            entry["last_error"] = None
            entry["skip_reason"] = None

        entry = self._mutate(key, change)
        self._emit(entry)
        return entry

    def adopt(
        self,
        key: str,
        *,
        message_id: str,
        channel_id: str,
        at: datetime,
    ) -> dict[str, Any]:
        """Adopt a post found by its ref after a crash: same outcome as sent."""
        return self.mark_sent(key, message_id=message_id, channel_id=channel_id, at=at)

    def mark_failed(self, key: str, *, error: str, at: datetime) -> dict[str, Any]:
        def change(entry: dict[str, Any]) -> None:
            entry["state"] = "failed"
            entry["last_error"] = str(error)
            entry["sent_at"] = None
            entry["message_id"] = None
            entry["channel_id"] = None

        entry = self._mutate(key, change)
        self._emit(entry)
        return entry

    def mark_skipped(self, key: str, *, reason: str, at: datetime) -> dict[str, Any]:
        def change(entry: dict[str, Any]) -> None:
            entry["state"] = "skipped"
            entry["skip_reason"] = str(reason)
            entry["last_error"] = None

        entry = self._mutate(key, change)
        self._emit(entry)
        return entry


def is_stale_sending(entry: Mapping[str, Any], now: datetime) -> bool:
    """A ``sending`` entry older than ten minutes may be recovered."""
    if entry.get("state") != "sending":
        return False
    stamped = entry.get("last_attempt_at") or entry.get("first_attempt_at")
    if not isinstance(stamped, str) or not stamped:
        return False
    try:
        moment = datetime.fromisoformat(stamped.replace("Z", "+00:00"))
    except ValueError:
        return True
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=now.tzinfo)
    return now - moment > SENDING_STALE_AFTER
