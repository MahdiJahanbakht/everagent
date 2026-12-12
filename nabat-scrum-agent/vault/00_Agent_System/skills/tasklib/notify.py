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

A row written by a command stores the exact ``body`` it would send, so a
deferral outside the recipient's window is a ``pending`` row delivered at the
next slot by the sweep — never a dropped message — and a failed first notice is
retried the same way. No ledger write, no send. The ledger lock is
``planning/.locks/notifications.lock`` and is acquired for every mutation.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

import yaml

from . import atomic, language, locking
from .errors import TaskError
from .model import iso_moment as _iso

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
        "due": "09:00 در T-2، T-1 و روز 1",
        "audience": "developer",
    },
    "pending_expiry": {
        "flow": "intake",
        "due": "وقتی مهلت پرسش باز پیش‌نویس می‌گذرد",
        "audience": "developer",
    },
    "awaiting_consent": {
        "flow": "review",
        "due": "00:05 و 09:00 تا وقتی دسته بازبینی باز است",
        "audience": "admin",
    },
    "escalation": {
        "flow": "escalation",
        "due": "09:00 در روز دوم اسپرینت",
        "audience": "admin",
    },
    "peer_deadline": {
        "flow": "peer",
        "due": "09:00 در روز مهلت درخواست همتا",
        "audience": "target",
    },
    "peer_counter_deadline": {
        "flow": "peer",
        "due": "09:00 در روز مهلت پاسخ سازنده به پیشنهاد متقابل",
        "audience": "developer",
    },
    "peer_escalation": {
        "flow": "peer",
        "due": "نخستین پویش پس از گذشتن مهلت درخواست همتا",
        "audience": "admin",
    },
    "provisional_sprint": {
        "flow": "provisional",
        "due": "09:00 تا وقتی پیش‌نویس‌ها اسپرینت ثبت‌نشده را هدف می‌گیرند",
        "audience": "admin",
    },
    "carry_open": {
        "flow": "carry",
        "due": "09:00 در دومین روز کاری مانده به پایان",
        "audience": "developer",
    },
    "carry_reply": {
        "flow": "carry",
        "due": "09:00 در آخرین روز کاری",
        "audience": "developer",
    },
    "carry_decision_open": {
        "flow": "carry",
        "due": "09:00 در آخرین روز کاری",
        "audience": "admin",
    },
    "report_nudge": {
        "flow": "review",
        "due": "وقتی گزارش اصلی ارسال می‌شود",
        "audience": "admin",
    },
    "adhoc_consent": {
        "flow": "adhoc",
        "due": (
            "در لحظه ثبت، داخل پنجره گیرنده در یک روز کاری، وگرنه در نخستین نوبت ارسال؛ "
            "و 09:00/17:00 در روزهای کاری تا تصمیم"
        ),
        "audience": "admin",
    },
    "review_expiry_warning": {
        "flow": "review",
        "due": "09:00 در آخرین روز کاری اسپرینت",
        "audience": "developer",
    },
    "review_expired": {
        "flow": "review",
        "due": "بسته شدن اسپرینت، یک بار برای هر توسعه‌دهنده",
        "audience": "developer",
    },
    # D7: one ledgered private DM per review decision event. The ledger keeps no
    # body; a deferred or crash-recovered row is rebuilt from the review record
    # and the Draft by the sweep.
    "review_decision": {
        "flow": "review",
        "due": "at the decision inside the recipient's window, else the next slot",
        "audience": "developer",
    },
    "task_notice": {
        "flow": "task",
        "due": "لحظه‌ای که یک تغییر تسک به توجه یک نفر نیاز دارد",
        "audience": "person",
    },
    "peer_notice": {
        "flow": "peer",
        "due": "لحظه‌ای که یک درخواست همتا به توجه یک نفر نیاز دارد",
        "audience": "person",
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
    reader = "operator"


def _operator(problem: str) -> str:
    """Frame an exact English operator diagnostic for the person who saw it."""
    return language.failure(
        problem,
        "این خطا را به مدیر سیستم بگویید تا دفتر اعلان را بررسی کند",
        reader="operator",
    )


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
    # D7: a decision notice is keyed by its event, not by the delivery day, so a
    # deferral and a retry address the same row. The override replaces the
    # computed ``sprint:recipient:kind:due:sequence`` key verbatim.
    key_override: str = ""

    @property
    def due_date(self) -> str:
        return self.due_at.date().isoformat()

    @property
    def key(self) -> str:
        if self.key_override:
            return self.key_override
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
            "deadline": self.deadline.replace(microsecond=0).isoformat(),
            "window": self.window,
            "sequence": self.sequence,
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
            # The exact text is kept so a deferred or failed first message is
            # delivered by the sweep without rebuilding copy. Empty for the
            # reminders the sweep renders itself.
            "body": str(self.body or ""),
            "payload": dict(self.payload),
        }


def ledger_path(vault: Path, sprint: str) -> Path:
    return Path(vault) / LEDGER_RELATIVE.format(sprint=sprint)


def lock_path(vault: Path, sprint: str) -> Path:
    return Path(vault) / LOCK_RELATIVE.format(sprint=sprint)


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
                _operator(f"cannot read the notification ledger {self.path}: {exc}"),
                details={"path": str(self.path)},
            ) from exc
        except yaml.YAMLError as exc:
            raise NotificationError(
                _operator(f"the notification ledger {self.path} is not valid YAML: {exc}"),
                details={"path": str(self.path)},
            ) from exc
        if not isinstance(raw, Mapping):
            raise NotificationError(
                _operator(f"the notification ledger {self.path} must be a mapping"),
                details={"path": str(self.path)},
            )
        entries = raw.get("entries") or []
        if not isinstance(entries, list) or any(
            not isinstance(entry, Mapping) for entry in entries
        ):
            raise NotificationError(
                _operator(
                    f"the notification ledger {self.path} has a malformed entries list"
                ),
                details={"path": str(self.path)},
            )
        result: list[dict[str, Any]] = []
        for entry in entries:
            record = dict(entry)
            if not isinstance(record.get("key"), str) or not record["key"]:
                raise NotificationError(
                    _operator(
                        f"the notification ledger {self.path} has an entry without a key"
                    ),
                    details={"path": str(self.path), "entry": record},
                )
            if record.get("state") not in STATES:
                raise NotificationError(
                    _operator(
                        f"the notification ledger {self.path} has an entry with state "
                        f"{record.get('state')!r}"
                    ),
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
                _operator(f"cannot write the notification ledger {self.path}: {exc}"),
                details={"path": str(self.path)},
            ) from exc

    def _mutate(self, key: str, change) -> dict[str, Any]:
        self.lock_path.parent.mkdir(parents=True, exist_ok=True)
        with locking.FileLock(self.path, path=self.lock_path):
            entries = self.load()
            target = next((entry for entry in entries if entry.get("key") == key), None)
            if target is None:
                raise NotificationError(
                    _operator(
                        f"the notification ledger has no entry {key!r}; nothing was changed"
                    ),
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
                target["deadline"] = reminder.deadline.replace(microsecond=0).isoformat()
                target["window"] = reminder.window
                target["ref"] = reminder.ref
                if str(reminder.body or "").strip():
                    target["body"] = str(reminder.body)
                if reminder.payload:
                    target["payload"] = dict(reminder.payload)
            target["state"] = "sending"
            target["attempts"] = int(target.get("attempts") or 0) + 1
            target["last_attempt_at"] = _iso(at)
            if not target.get("first_attempt_at"):
                target["first_attempt_at"] = _iso(at)
            target["last_error"] = None
            target["skip_reason"] = None
            self._save(entries)
            return dict(target)

    def claim(
        self, reminder: Reminder, *, at: datetime, recover: bool = False
    ) -> tuple[str, dict[str, Any] | None]:
        """Move the entry to ``sending`` when this caller may send; one winner.

        Read-then-write under the record lock, so two processes that both saw a
        missing entry cannot both send. Outcomes: ``claimed`` (this caller
        sends), ``sent`` (already sent or skipped), ``in_flight`` (another
        sender holds it), and — only with ``recover`` — ``recover`` for a
        failed or stale entry the caller may first adopt by its ``ref``.
        """
        self.lock_path.parent.mkdir(parents=True, exist_ok=True)
        with locking.FileLock(self.path, path=self.lock_path):
            entries = self.load()
            target = next(
                (entry for entry in entries if entry.get("key") == reminder.key), None
            )
            if target is not None:
                state = target.get("state")
                if state in ("sent", "skipped"):
                    return "sent", dict(target)
                if state == "sending" and not is_stale_sending(target, at):
                    return "in_flight", dict(target)
                if recover and (state == "failed" or state == "sending"):
                    return "recover", dict(target)
            if target is None:
                target = reminder.new_entry()
                entries.append(target)
            else:
                target["flow"] = reminder.flow
                target["kind"] = reminder.kind
                target["recipient"] = reminder.recipient
                target["due_at"] = reminder.due_at.replace(microsecond=0).isoformat()
                target["deadline"] = reminder.deadline.replace(microsecond=0).isoformat()
                target["window"] = reminder.window
                target["ref"] = reminder.ref
                if str(reminder.body or "").strip():
                    target["body"] = str(reminder.body)
                if reminder.payload:
                    target["payload"] = dict(reminder.payload)
            target["state"] = "sending"
            target["attempts"] = int(target.get("attempts") or 0) + 1
            target["last_attempt_at"] = _iso(at)
            if not target.get("first_attempt_at"):
                target["first_attempt_at"] = _iso(at)
            target["last_error"] = None
            target["skip_reason"] = None
            self._save(entries)
            return "claimed", dict(target)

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


def deliver_dm(
    vault: Path,
    *,
    sprint: str,
    recipient: str,
    kind: str,
    body: str,
    now: datetime,
    deadline: datetime,
    transport: Any,
    due_at: datetime | None = None,
    window: str = "any",
    sequence: str = "1",
    allowed_outside_window: bool = False,
    defer_outside_window: bool = False,
    payload: Mapping[str, Any] | None = None,
    workdays: Sequence[str] | None = None,
    holidays: Iterable[Any] = (),
) -> dict[str, Any]:
    """Send one ledger-guarded DM, recovering an accepted post by its ``ref``.

    This is the one helper for commands that need to DM outside the reminder
    sweep (carry open, the primary-report nudge, an ad-hoc proposal). It keeps
    the same contract as the sweep: the ledger entry moves to ``sending``
    *before* the transport call, the text carries ``ref: <ref>``, a failed send
    stays ``failed`` for a retry, and a stale or failed entry first adopts an
    existing post instead of resending. No ledger write means no send.

    ``defer_outside_window`` keeps a scheduled caller inside the recipient's
    preferred hours on a working day. Outside them the message is **not
    dropped**: a ``pending`` ledger row with the exact text is written and due
    at the next delivery slot, and the sweep delivers it. No path returns
    ``deferred`` without that row.
    """
    from . import scheduler as calendar
    from .transports import mattermost

    entry = CATALOGUE.get(kind)
    if entry is None:
        raise NotificationError(
            _operator(f"{kind!r} is not a catalogued reminder kind"),
            details={"kind": kind, "catalogue": sorted(CATALOGUE)},
        )
    if not str(body or "").strip():
        raise NotificationError(
            _operator(f"the {kind} reminder for {recipient} is empty; nothing was sent"),
            details={"kind": kind, "recipient": recipient},
        )
    working_days = tuple(workdays or calendar.WEEKDAYS)
    holiday_days = tuple(holidays)
    if (
        defer_outside_window
        and not allowed_outside_window
        and not (
            calendar.is_working_day(
                now.date(), workdays=working_days, holidays=holiday_days
            )
            and calendar.window_contains(window, now)
        )
    ):
        slot = calendar.next_delivery_moment(
            now,
            window,
            workdays=working_days,
            holidays=holiday_days,
        )
        queued = Reminder(
            sprint=sprint,
            flow=str(entry["flow"]),
            kind=kind,
            recipient=recipient,
            due_at=slot,
            deadline=deadline,
            window=window,
            sequence=sequence,
            allowed_outside_window=False,
            payload=dict(payload or {}),
            body=str(body),
        )
        try:
            stored = NotificationLedger(vault, sprint).ensure(queued)
        except NotificationError as exc:
            return {
                "status": "ledger_error",
                "key": queued.key,
                "error": exc.message,
            }
        return {
            "status": "queued",
            "key": queued.key,
            "ref": queued.ref,
            "window": window,
            "due_at": slot.replace(microsecond=0).isoformat(),
            "entry": stored,
        }
    reminder = Reminder(
        sprint=sprint,
        flow=str(entry["flow"]),
        kind=kind,
        recipient=recipient,
        due_at=due_at or now,
        deadline=deadline,
        window=window,
        sequence=sequence,
        allowed_outside_window=allowed_outside_window,
        payload=dict(payload or {}),
        body=str(body),
    )

    ledger = NotificationLedger(vault, sprint)
    try:
        outcome, existing = ledger.claim(reminder, at=now, recover=True)
        if outcome == "sent":
            return {"status": "already_sent", "key": reminder.key, "entry": existing}
        if outcome == "in_flight":
            return {"status": "in_flight", "key": reminder.key, "entry": existing}
        if outcome == "recover":
            try:
                found = transport.find_dm_post(recipient, reminder.ref)
            except mattermost.MattermostUnavailable:
                found = None
            if found is not None:
                adopted = ledger.adopt(
                    reminder.key,
                    message_id=str(found.get("id") or ""),
                    channel_id=str(found.get("channel_id") or ""),
                    at=now,
                )
                return {"status": "recovered", "key": reminder.key, "entry": adopted}
            outcome, existing = ledger.claim(reminder, at=now)
            if outcome != "claimed":
                return {
                    "status": "in_flight" if outcome == "in_flight" else "already_sent",
                    "key": reminder.key,
                    "entry": existing,
                }
    except NotificationError as exc:
        return {
            "status": "ledger_error",
            "key": reminder.key,
            "error": exc.message,
        }

    message = str(body).rstrip() + f"\n\nref: {reminder.ref}"
    try:
        post = transport.send_dm(recipient, message)
    except mattermost.MattermostUnavailable as exc:
        failed = ledger.mark_failed(reminder.key, error=str(exc), at=now)
        return {
            "status": "failed",
            "key": reminder.key,
            "error": str(exc),
            "entry": failed,
        }
    sent = ledger.mark_sent(
        reminder.key,
        message_id=str(post.get("id") or ""),
        channel_id=str(post.get("channel_id") or ""),
        at=now,
    )
    return {"status": "sent", "key": reminder.key, "entry": sent, "post": dict(post)}


def deliver_notice(
    vault: Path,
    *,
    sprint: str,
    recipient: str,
    kind: str,
    text: str,
    now: datetime,
    deadline: datetime,
    transport: Any,
    sequence: str,
    window: str = "any",
    inline: bool = True,
    event_key: str = "",
    payload: Mapping[str, Any] | None = None,
    workdays: Sequence[str] | None = None,
    holidays: Iterable[Any] = (),
) -> dict[str, Any]:
    """Deliver one ledger-guarded DM whose text the command owns.

    This is the decision-notice path of D7. Unlike :func:`deliver_dm` the
    ledger stores **no** body: the command builds the text and sends it, and a
    deferred or crash-recovered row is rebuilt by the sweep from the review
    record and the Draft. ``inline`` delivers now (the caller has already
    checked the recipient's window, so an off-day midday message is allowed);
    otherwise a ``pending`` row is written and due at the next eligible slot —
    never dropped — and the caller returns ``deferred``.
    """
    from . import scheduler as calendar
    from .transports import mattermost

    entry_config = CATALOGUE.get(kind)
    if entry_config is None:
        raise NotificationError(
            f"{kind!r} is not a catalogued reminder kind",
            details={"kind": kind, "catalogue": sorted(CATALOGUE)},
        )
    if not str(text or "").strip():
        raise NotificationError(
            f"the {kind} notice for {recipient} is empty; nothing was sent",
            details={"kind": kind, "recipient": recipient},
        )
    key = str(event_key or sequence)
    if not inline:
        slot = calendar.next_delivery_moment(
            now,
            window,
            workdays=tuple(workdays or calendar.WEEKDAYS),
            holidays=tuple(holidays),
        )
        queued = Reminder(
            sprint=sprint,
            flow=str(entry_config["flow"]),
            kind=kind,
            recipient=recipient,
            due_at=slot,
            deadline=deadline,
            window=window,
            sequence=sequence,
            payload=dict(payload or {}),
            body="",
            key_override=key,
        )
        try:
            stored = NotificationLedger(vault, sprint).ensure(queued)
        except NotificationError as exc:
            return {
                "status": "ledger_error",
                "key": key,
                "error": exc.message,
                "due_at": slot.replace(microsecond=0).isoformat(),
                "sent_at": None,
                "message_id": None,
            }
        return {
            "status": "deferred",
            "key": key,
            "ref": queued.ref,
            "window": window,
            "due_at": slot.replace(microsecond=0).isoformat(),
            "sent_at": None,
            "message_id": None,
            "entry": stored,
        }

    reminder = Reminder(
        sprint=sprint,
        flow=str(entry_config["flow"]),
        kind=kind,
        recipient=recipient,
        due_at=now,
        deadline=deadline,
        window=window,
        sequence=sequence,
        payload=dict(payload or {}),
        body="",
        key_override=key,
    )
    ledger = NotificationLedger(vault, sprint)
    try:
        outcome, existing = ledger.claim(reminder, at=now, recover=True)
        if outcome == "sent":
            return {
                "status": "sent",
                "key": key,
                "due_at": existing.get("due_at"),
                "sent_at": existing.get("sent_at"),
                "message_id": existing.get("message_id"),
                "entry": existing,
            }
        if outcome == "in_flight":
            return {
                "status": "sent",
                "key": key,
                "due_at": existing.get("due_at") if existing else None,
                "sent_at": (existing or {}).get("sent_at"),
                "message_id": (existing or {}).get("message_id"),
                "entry": existing,
            }
        if outcome == "recover":
            try:
                found = transport.find_dm_post(recipient, reminder.ref)
            except mattermost.MattermostUnavailable:
                found = None
            if found is not None:
                adopted = ledger.adopt(
                    key,
                    message_id=str(found.get("id") or ""),
                    channel_id=str(found.get("channel_id") or ""),
                    at=now,
                )
                return {
                    "status": "sent",
                    "key": key,
                    "due_at": adopted.get("due_at"),
                    "sent_at": adopted.get("sent_at"),
                    "message_id": adopted.get("message_id"),
                    "entry": adopted,
                }
            outcome, existing = ledger.claim(reminder, at=now)
            if outcome != "claimed":
                return {
                    "status": "sent",
                    "key": key,
                    "due_at": (existing or {}).get("due_at"),
                    "sent_at": (existing or {}).get("sent_at"),
                    "message_id": (existing or {}).get("message_id"),
                    "entry": existing,
                }
    except NotificationError as exc:
        return {
            "status": "ledger_error",
            "key": key,
            "error": exc.message,
            "due_at": None,
            "sent_at": None,
            "message_id": None,
        }

    message = str(text).rstrip() + f"\n\nref: {reminder.ref}"
    try:
        post = transport.send_dm(recipient, message)
    except mattermost.MattermostUnavailable as exc:
        failed = ledger.mark_failed(key, error=str(exc), at=now)
        return {
            "status": "failed",
            "key": key,
            "error": str(exc),
            "due_at": failed.get("due_at"),
            "sent_at": None,
            "message_id": None,
            "entry": failed,
        }
    sent = ledger.mark_sent(
        key,
        message_id=str(post.get("id") or ""),
        channel_id=str(post.get("channel_id") or ""),
        at=now,
    )
    return {
        "status": "sent",
        "key": key,
        "due_at": sent.get("due_at"),
        "sent_at": sent.get("sent_at"),
        "message_id": sent.get("message_id"),
        "entry": sent,
        "post": dict(post),
    }


def reminder_from_entry(entry: Mapping[str, Any], *, sprint: str) -> Reminder | None:
    """Rebuild the reminder a stored ledger row describes; ``None`` when unusable."""
    key = str(entry.get("key") or "")
    kind = str(entry.get("kind") or "")
    recipient = str(entry.get("recipient") or "")
    if not key or not kind or not recipient or kind not in CATALOGUE:
        return None
    try:
        due_at = datetime.fromisoformat(str(entry.get("due_at") or ""))
        deadline = datetime.fromisoformat(str(entry.get("deadline") or ""))
    except ValueError:
        return None
    payload = entry.get("payload") if isinstance(entry.get("payload"), Mapping) else {}
    return Reminder(
        sprint=sprint,
        flow=str(entry.get("flow") or CATALOGUE[kind]["flow"]),
        kind=kind,
        recipient=recipient,
        due_at=due_at,
        deadline=deadline,
        window=str(entry.get("window") or "any"),
        sequence=str(entry.get("sequence") or key.rsplit(":", 1)[-1]),
        allowed_outside_window=str(entry.get("window") or "") == "outside",
        payload=dict(payload),
        body=str(entry.get("body") or ""),
        key_override=key,
    )


def flush_due(
    vault: Path,
    *,
    sprint: str,
    now: datetime,
    workdays: Sequence[str],
    holidays: Iterable[Any],
    transport: Any,
    kinds: Sequence[str] | None = None,
    rebuild: Any = None,
    rebuild_kinds: Sequence[str] | None = None,
) -> tuple[list[dict[str, Any]], list[str]]:
    """Deliver every stored-body row that is due now, exactly once.

    A first message written by :func:`deliver_dm` carries its own text, so the
    sweep can deliver the deferred copy (and retry a failed one) without the
    command that wrote it. A decision notice (D7) stores no body: ``rebuild``
    names a callable that composes the text from the row's payload, the review
    record and the Draft; ``rebuild_kinds`` limits it to those kinds. Rows the
    sweep renders itself have neither and are left to the normal reminder pass.
    """
    from . import scheduler as calendar
    from .transports import mattermost

    ledger = NotificationLedger(vault, sprint)
    wanted = set(kinds) if kinds is not None else None
    rebuildable = set(rebuild_kinds) if rebuild_kinds is not None else None
    results: list[dict[str, Any]] = []
    warnings: list[str] = []
    try:
        entries = ledger.load()
    except NotificationError as exc:
        return [], [exc.message]
    holiday_set = tuple(holidays)
    for entry in entries:
        kind = str(entry.get("kind"))
        if wanted is not None and kind not in wanted:
            continue
        if entry.get("state") not in ("pending", "failed", "sending"):
            continue
        text = str(entry.get("body") or "")
        if not text.strip():
            if rebuild is None or (rebuildable is not None and kind not in rebuildable):
                continue
            try:
                text = str(rebuild(entry) or "")
            except Exception:  # noqa: BLE001 - one broken row must not stop the sweep
                text = ""
            if not text.strip():
                warnings.append(
                    f"the notification row {entry.get('key')!r} cannot be rebuilt; it was not sent"
                )
                continue
        reminder = reminder_from_entry(entry, sprint=sprint)
        if reminder is None:
            warnings.append(
                _operator(
                    f"the notification row {entry.get('key')!r} cannot be rebuilt; it was not sent"
                )
            )
            continue
        if reminder.due_at > now:
            continue
        if now > reminder.deadline:
            ledger.mark_skipped(str(entry.get("key")), reason="deadline_passed", at=now)
            results.append(
                {
                    "status": "skipped",
                    "action": "skip",
                    "key": reminder.key,
                    "reason": "deadline_passed",
                }
            )
            continue
        if entry.get("state") == "sending" and not is_stale_sending(entry, now):
            continue
        if not calendar.is_working_day(
            now.date(), workdays=workdays, holidays=holiday_set
        ):
            continue
        if not reminder.allowed_outside_window and not calendar.window_contains(
            reminder.window, now
        ):
            continue
        if entry.get("state") in ("failed", "sending"):
            try:
                found = transport.find_dm_post(reminder.recipient, reminder.ref)
            except mattermost.MattermostUnavailable:
                found = None
            if found is not None:
                adopted = ledger.adopt(
                    reminder.key,
                    message_id=str(found.get("id") or ""),
                    channel_id=str(found.get("channel_id") or ""),
                    at=now,
                )
                results.append(
                    {
                        "status": "recovered",
                        "action": "recover",
                        "key": reminder.key,
                        "recipient": reminder.recipient,
                        "entry": adopted,
                    }
                )
                continue
        saved = ledger.begin(reminder, at=now)
        message = str(text).rstrip() + f"\n\nref: {reminder.ref}"
        try:
            post = transport.send_dm(reminder.recipient, message)
        except mattermost.MattermostUnavailable as exc:
            failed = ledger.mark_failed(reminder.key, error=str(exc), at=now)
            warnings.append(
                _operator(
                    f"the deferred {reminder.kind} DM to {reminder.recipient} failed: {exc}"
                )
            )
            results.append(
                {
                    "status": "failed",
                    "action": "failed",
                    "key": reminder.key,
                    "error": str(exc),
                    "entry": failed,
                }
            )
            continue
        sent = ledger.mark_sent(
            reminder.key,
            message_id=str(post.get("id") or ""),
            channel_id=str(post.get("channel_id") or ""),
            at=now,
        )
        results.append(
            {
                "status": "sent",
                "action": "sent",
                "key": reminder.key,
                "recipient": reminder.recipient,
                "kind": reminder.kind,
                "entry": sent,
                "post": dict(post),
            }
        )
    return results, warnings


def skip_notice(
    vault: Path,
    *,
    sprint: str,
    recipient: str,
    kind: str,
    body: str,
    now: datetime,
    deadline: datetime,
    sequence: str,
    reason: str,
    window: str = "any",
    payload: Mapping[str, Any] | None = None,
    event_key: str = "",
) -> dict[str, Any] | None:
    """Record one deliberate non-delivery (for example, the developer is admin)."""
    entry = CATALOGUE.get(kind)
    if entry is None:
        raise NotificationError(
            _operator(f"{kind!r} is not a catalogued reminder kind"),
            details={"kind": kind, "catalogue": sorted(CATALOGUE)},
        )
    reminder = Reminder(
        sprint=sprint,
        flow=str(entry["flow"]),
        kind=kind,
        recipient=recipient,
        due_at=now,
        deadline=deadline,
        window=window,
        sequence=sequence,
        payload=dict(payload or {}),
        body=str(body),
        key_override=str(event_key or ""),
    )
    ledger = NotificationLedger(vault, sprint)
    try:
        ledger.ensure(reminder)
        return ledger.mark_skipped(reminder.key, reason=reason, at=now)
    except NotificationError:
        return None


def skip_decided(
    vault: Path, *, sprint: str, open_review_ids: Iterable[str], at: datetime
) -> list[str]:
    """Mark queued proposal notices for an already-decided batch ``skipped``."""
    ledger = NotificationLedger(vault, sprint)
    open_ids = {str(item) for item in open_review_ids}
    skipped: list[str] = []
    try:
        entries = ledger.load()
    except NotificationError:
        return []
    for entry in entries:
        if entry.get("kind") != "adhoc_consent":
            continue
        if entry.get("state") not in ("pending", "failed", "sending"):
            continue
        payload = entry.get("payload") if isinstance(entry.get("payload"), Mapping) else {}
        review_id = str(payload.get("review_id") or "")
        if not review_id or review_id in open_ids:
            continue
        ledger.mark_skipped(str(entry.get("key")), reason="decided", at=at)
        skipped.append(str(entry.get("key")))
    return skipped


def notice_deliveries(
    vault: Path,
    *,
    sprint: str,
    kind: str,
    sequence: str | Sequence[str],
    day: Any,
) -> dict[str, datetime]:
    """When each recipient's ``sequence`` row for ``day`` was sent, if it was."""
    wanted = {sequence} if isinstance(sequence, str) else set(sequence)
    try:
        entries = NotificationLedger(vault, sprint).load()
    except NotificationError:
        return {}
    found: dict[str, datetime] = {}
    for entry in entries:
        if entry.get("kind") != kind:
            continue
        label = str(entry.get("sequence") or "").split(":", 1)[0]
        if label not in wanted:
            continue
        if entry.get("state") != "sent":
            continue
        stamped = entry.get("sent_at")
        try:
            moment = datetime.fromisoformat(str(stamped or ""))
        except ValueError:
            continue
        if moment.date() != day:
            continue
        recipient = str(entry.get("recipient") or "")
        if recipient:
            found[recipient] = moment
    return found
