"""``draft init``, ``draft show`` and ``draft validate``.

A Draft lives at ``01_Sprints/<Sprint>/drafts/<developer>.md``. The YAML
frontmatter is canonical; the Markdown body is rendered from it. ``init`` is the
only mutation here: it takes the per-record lock, writes atomically, and is
idempotent. ``show`` and ``validate`` are lock-free reads.

Later tickets add task capture, capacity, review, peer requests, carry-over, and
the Jira writer as commands on this same record; this module keeps their fields
in the canonical shape but implements none of their behaviour.
"""

from __future__ import annotations

import difflib
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping

import frontmatter
import yaml

from .. import atomic, diagnostics, envelope, feature, identity, language, locking, model, paths, rbac
from .. import capacity as capacity_engine
from .. import intake as intake_engine
from .. import plan as plan_engine
from ..errors import TaskError, Unauthorized, UsageError

SKILL = "task-intake"
SPRINT_ROOT = "01_Sprints"
DRAFTS_FOLDER = "drafts"
TEAM_MAPPING_RELATIVE = "00_Agent_System/team-mapping.yaml"
REGISTRY_RELATIVE = "01_Sprints/sprint-registry.yaml"

_DEVELOPER_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
_CONTROL_CHARACTERS = re.compile(r"[\x00-\x1f\x7f]")


# ── Small value objects ─────────────────────────────────────────────────────


@dataclass(frozen=True)
class Person:
    username: str
    display_name: str
    mapped: bool
    admin: bool

    @property
    def role(self) -> str:
        return "manager" if self.admin else "developer"


@dataclass(frozen=True)
class Identity:
    actor: Person
    developer: Person

    @property
    def actor_role(self) -> str:
        return self.actor.role


@dataclass(frozen=True)
class SprintRef:
    name: str
    number: int | None
    registered: bool


@dataclass(frozen=True)
class TemplateRef:
    path: Path | None
    schema_version: int
    template_version: int
    found: bool
    declared_schema_version: int | None = None
    declared_template_version: int | None = None
    warning: str | None = None


# ── Identity and team mapping ───────────────────────────────────────────────


def load_team_mapping(vault: Path) -> dict[str, dict[str, Any]]:
    path = vault / TEAM_MAPPING_RELATIVE
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except FileNotFoundError:
        return {}
    except (OSError, yaml.YAMLError):
        return {}
    if not isinstance(raw, dict) or not isinstance(raw.get("developers"), list):
        return {}
    developers: dict[str, dict[str, Any]] = {}
    for entry in raw["developers"]:
        if not isinstance(entry, dict):
            continue
        username = identity.mattermost_username(entry)
        if not username:
            continue
        developers[username] = {
            "display_name": str(entry.get("name") or username).strip() or username,
            "jira_username": identity.jira_username(entry) or None,
            "gitlab_username": identity.gitlab_username(entry) or None,
            "mattermost_username": username,
            "preferred_dm_hours": identity.dm_hours(entry),
            "role": str(entry.get("role") or "developer").strip().lower(),
        }
    return developers


def _person(mapping: Mapping[str, dict[str, Any]], username: str, *, admin: bool) -> Person:
    entry = mapping.get(username)
    if entry is None:
        return Person(username=username, display_name=username, mapped=False, admin=admin)
    return Person(
        username=username,
        display_name=str(entry.get("display_name") or username),
        mapped=True,
        admin=admin,
    )


def _candidate_names(mapping: Mapping[str, dict[str, Any]], needle: str) -> list[str]:
    """Up to three likely usernames for an unknown sender or assignee."""
    names = list(mapping)
    lowered = str(needle or "").strip().lower()
    if not lowered:
        return []
    matches = [
        name
        for name, entry in mapping.items()
        if lowered in name or lowered in str(entry.get("display_name") or "").lower()
    ]
    if not matches:
        matches = difflib.get_close_matches(lowered, names, n=3, cutoff=0.6)
    return matches[:3]


def resolve_identity(
    vault: Path,
    actor: str | None,
    developer: str | None = None,
    *,
    env: dict[str, str] | None = None,
) -> Identity:
    """The first guard: only a mapped person or an admin is recognized.

    An admin listed in ``MM_ADMIN_USERS`` may initialize or read another mapped
    developer's Draft, but cannot own a Draft until they are mapped themselves.
    """
    username = rbac.normalize(actor)
    if not username:
        raise Unauthorized(
            language.failure(
                "برای باز کردن پیش‌نویس به نام کاربری Mattermost شما نیاز دارم",
                "نام کاربری خود را با `--actor` بفرستید یا از مدیر بخواهید شما را به نگاشت تیم اضافه کند",
            ),
            details={"reason": "missing_actor", "authority": "team-mapping.yaml"},
        )

    mapping = load_team_mapping(vault)
    admin = rbac.is_admin(username, env)
    actor_person = _person(mapping, username, admin=admin)
    if not actor_person.mapped and not admin:
        raise Unauthorized(
            language.failure(
                "I can't find you in the team mapping, so I cannot open a Draft. "
                "Please ask an admin to add your Mattermost username to team-mapping.yaml.",
                "این خطا را به مدیر سیستم بگویید تا نام کاربری شما را به نگاشت تیم اضافه کند",
                reader="operator",
            ),
            reader="operator",
            details={
                "reason": "unknown_sender",
                "actor": username or None,
                "candidates": _candidate_names(mapping, username),
                "authority": "team-mapping.yaml",
                "admin_authority": "MM_ADMIN_USERS",
            },
        )

    target_name = rbac.normalize(developer) or username
    target_person = _person(mapping, target_name, admin=admin)
    if target_name != username and not admin:
        raise Unauthorized(
            language.failure(
                "هر کس فقط می‌تواند پیش‌نویس خودش را باز کند",
                "برای پیش‌نویس دیگران از مدیر بخواهید با نقش مدیر آن را باز کند",
            ),
            details={
                "reason": "not_your_draft",
                "actor": username,
                "developer": target_name,
            },
        )
    if not target_person.mapped:
        reason = "admin_not_mapped" if target_name == username and admin else "unknown_sender"
        message = language.failure(
            "you are an admin, but you are not in the team mapping, so you cannot own a Draft "
            "until an admin adds you"
            if reason == "admin_not_mapped"
            else "I can't find that developer in the team mapping, so there is no Draft to open",
            "این خطا را به مدیر سیستم بگویید تا نگاشت تیم را اصلاح کند",
            reader="operator",
        )
        # Both branches need an admin to edit team-mapping.yaml.
        raise Unauthorized(
            message,
            reader="operator",
            details={
                "reason": reason,
                "actor": username,
                "developer": target_name,
                "authority": "team-mapping.yaml",
                "admin_authority": "MM_ADMIN_USERS",
            },
        )
    return Identity(actor=actor_person, developer=target_person)


# ── Sprint targeting and safe paths ─────────────────────────────────────────


def _safe_sprint_name(name: str) -> str:
    value = str(name or "").strip()
    if not value:
        raise UsageError("--sprint must not be empty", details={"accepted": "a sprint name"})
    if value in (".", "..") or "/" in value or "\\" in value:
        raise UsageError(
            "--sprint must be a single folder name, not a path",
            details={"sprint": name, "accepted": "Sprint-12"},
        )
    if len(value) > model.MAX_NAME_LENGTH:
        raise UsageError(
            f"--sprint must be at most {model.MAX_NAME_LENGTH} characters",
            details={"sprint": name},
        )
    if _CONTROL_CHARACTERS.search(value):
        raise UsageError("--sprint contains a control character", details={"sprint": name})
    return value


def _safe_developer_name(name: str) -> str:
    value = rbac.normalize(name)
    if not _DEVELOPER_PATTERN.match(value):
        raise UsageError(
            "a Mattermost username may contain letters, digits, dots, dashes and underscores",
            details={"developer": name, "accepted": _DEVELOPER_PATTERN.pattern},
        )
    return value


def _registry_sprints(vault: Path) -> list[dict[str, Any]] | None:
    path = vault / REGISTRY_RELATIVE
    if not path.exists():
        return None
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError) as exc:
        raise TaskError(
            language.failure(
                "رجیستری اسپرینت خوانا نیست",
                "پیش از باز کردن پیش‌نویس از مدیر بخواهید رجیستری را اصلاح کند",
            ),
            code="UNKNOWN_SPRINT",
            details={"reason": "registry_invalid", "path": str(path), "error": str(exc)},
        ) from exc
    if not isinstance(raw, dict) or not isinstance(raw.get("sprints"), list):
        raise TaskError(
            language.failure(
                "ساختار رجیستری اسپرینت درست نیست و فهرست `sprints` ندارد",
                "از مدیر بخواهید رجیستری اسپرینت را اصلاح کند",
            ),
            code="UNKNOWN_SPRINT",
            details={"reason": "registry_invalid", "path": str(path)},
        )
    return [item for item in raw["sprints"] if isinstance(item, dict)]


def resolve_sprint(vault: Path, name: str, *, provisional: bool = False) -> SprintRef:
    value = _safe_sprint_name(name)
    sprints = _registry_sprints(vault)
    if sprints:
        for sprint in sprints:
            if str(sprint.get("name") or "") == value:
                number = sprint.get("number")
                return SprintRef(
                    name=value,
                    number=number if isinstance(number, int) and not isinstance(number, bool) else None,
                    registered=True,
                )
        if not provisional:
            candidates = [str(sprint.get("name")) for sprint in sprints if sprint.get("name")]
            raise TaskError(
                language.failure(
                    f"اسپرینت `{value}` در رجیستری نیست",
                    "یکی از کاندیدها را بفرستید یا `--provisional` را اضافه کنید",
                ),
                code="UNKNOWN_SPRINT",
                details={"sprint": value, "candidates": candidates},
            )
    return SprintRef(name=value, number=None, registered=False)


def draft_path(vault: Path, sprint: str, developer: str) -> Path:
    sprint_name = _safe_sprint_name(sprint)
    developer_name = _safe_developer_name(developer)
    path = vault / SPRINT_ROOT / sprint_name / DRAFTS_FOLDER / f"{developer_name}.md"
    try:
        return paths.inside_vault(vault, path)
    except ValueError as exc:
        raise UsageError(
            "--sprint or --developer escapes the vault",
            details={"sprint": sprint, "developer": developer},
        ) from exc


# ── Template contract ───────────────────────────────────────────────────────


def read_template(vault: Path) -> TemplateRef:
    """Find the contract for its declared version, but the helper installs truth.

    A Draft is validated against the helper's ``model.SCHEMA_VERSION`` and
    ``model.TEMPLATE_VERSION``. The file beside the helper is the human-readable
    contract; if it declares a different version, that is a deployment warning,
    never a way to loosen validation.
    """
    for base in (Path(vault), paths.VAULT_ROOT):
        candidate = base / model.TEMPLATE_RELATIVE
        if not candidate.is_file():
            continue
        try:
            document = frontmatter.loads(candidate.read_text(encoding="utf-8"))
        except (OSError, yaml.YAMLError):
            continue
        metadata = document.metadata if isinstance(document.metadata, dict) else {}
        declared_schema = metadata.get("schema_version")
        declared_template = metadata.get("template_version")
        warning = None
        if declared_schema != model.SCHEMA_VERSION or declared_template != model.TEMPLATE_VERSION:
            warning = language.failure(
                f"the Draft template contract declares schema {declared_schema!r} / "
                f"template {declared_template!r}, but this helper installs "
                f"schema {model.SCHEMA_VERSION} / template {model.TEMPLATE_VERSION}; "
                "the helper version is authoritative",
                "این وضعیت را به مدیر سیستم بگویید تا قالب پیش‌نویس را بررسی کند",
                reader="operator",
            )
        return TemplateRef(
            path=candidate,
            schema_version=model.SCHEMA_VERSION,
            template_version=model.TEMPLATE_VERSION,
            found=True,
            declared_schema_version=declared_schema if isinstance(declared_schema, int) else None,
            declared_template_version=declared_template
            if isinstance(declared_template, int)
            else None,
            warning=warning,
        )
    return TemplateRef(
        path=None,
        schema_version=model.SCHEMA_VERSION,
        template_version=model.TEMPLATE_VERSION,
        found=False,
    )


# ── Reading and writing a Draft ─────────────────────────────────────────────


def load_draft(path: Path) -> tuple[dict[str, Any], str]:
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError as exc:
        raise TaskError(
            language.failure(
                f"پیش‌نویسی در `{path}` نیست",
                "اول `draft init` را بزنید",
            ),
            code="DRAFT_NOT_FOUND",
            details={"path": str(path)},
        ) from exc
    try:
        document = frontmatter.loads(text)
    except yaml.YAMLError as exc:
        raise TaskError(
            language.failure(
                "frontmatter پیش‌نویس YAML معتبر نیست و ویرایش دستی آن را خراب کرده است",
                "فایل را با `draft init` از نو بسازید یا از مدیر بخواهید آن را بررسی کند",
            ),
            code="DRAFT_INVALID",
            details={"path": str(path), "error": str(exc)},
        ) from exc
    metadata = document.metadata if isinstance(document.metadata, dict) else {}
    if not metadata:
        raise TaskError(
            language.failure(
                "پیش‌نویس frontmatter ندارد",
                "فایل را با `draft init` از نو بسازید یا از مدیر بخواهید آن را بررسی کند",
            ),
            code="DRAFT_INVALID",
            details={"path": str(path)},
        )
    return model.jsonable(metadata), document.content


def _document_text(metadata: Mapping[str, Any], body: str) -> str:
    front = yaml.safe_dump(
        dict(metadata), sort_keys=False, allow_unicode=True, default_flow_style=False
    )
    return f"---\n{front}---\n\n{body}"


def _audit_length(path: Path) -> int:
    if not path.is_file():
        return 0
    try:
        document = frontmatter.loads(path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError):
        return 0
    audit = document.metadata.get("audit") if isinstance(document.metadata, dict) else None
    return len(audit) if isinstance(audit, list) else 0


def save_draft(path: Path, metadata: Mapping[str, Any]) -> str:
    """Render the body from frontmatter and replace the Draft atomically.

    Every mutation command goes through this one writer, so the generated body
    can never drift from the canonical frontmatter. After the transition is
    committed, the new audit entries are turned into metrics events. A metrics
    failure is swallowed: the Draft is already saved and ``metrics sync``
    replays the event from the audit.
    """
    body = model.render_body(metadata)
    previous_audit = _audit_length(path)
    atomic.atomic_write_text(path, _document_text(metadata, body))
    try:
        from .. import metrics as metrics_engine

        metrics_engine.emit_for_draft(path.parents[3], metadata, from_seq=previous_audit + 1)
    except Exception:  # noqa: BLE001 - metrics never rolls back the transition
        pass
    return body


def build_draft(
    identity: Identity,
    sprint: SprintRef,
    template: TemplateRef,
    *,
    at: str,
) -> dict[str, Any]:
    state, reason = model.derive_state([])
    return {
        "schema_version": template.schema_version,
        "template_version": template.template_version,
        "sprint": sprint.name,
        "sprint_number": sprint.number,
        "sprint_registered": sprint.registered,
        "developer": identity.developer.username,
        "display_name": identity.developer.display_name,
        "state": state,
        "state_reason": reason,
        "capacity_hours": None,
        "capacity_status": "pending",
        "capacity_basis": {
            "workdays": None,
            "ceremony_days": None,
            "hours_per_day": None,
            "estimate_hours_per_day": None,
            "declared_off_hours": None,
            "holiday_hours": None,
            "formula": (
                "hours_per_day * (workdays - ceremony_days) "
                "- declared_off_hours - holiday_hours"
            ),
        },
        "planned_hours": 0,
        "utilization_pct": None,
        "declared_days_off": [],
        "overload_consent": {
            "consented": False,
            "consented_by": None,
            "consented_at": None,
            "gap_hours": 0,
            "plan_version": None,
            "note": None,
        },
        "review": {
            "round": 1,
            "refinement_rounds": 0,
            "plan_version": None,
            "open_batch": [],
            "last_decision": None,
            "last_reviewed_by": None,
            "last_reviewed_at": None,
            "escalated": False,
            "escalation_reason": None,
            "late_consent": False,
            "consent_at": None,
            "sprint_started_at": None,
            "report_sent_at": None,
        },
        "pending": {
            "action": None,
            "task_id": None,
            "field": None,
            "question": None,
            "proposal": {
                "title": None,
                "cause": None,
                "proposed_solution": None,
                "acceptance_criteria": [],
                "hours_needed": None,
            },
            "attempts": 0,
            "asked_at": None,
            "expires_at": None,
        },
        "deferred": [],
        "requests": [],
        "peer_declines": [],
        "tasks": [],
        "audit": [
            {
                "seq": 1,
                "at": at,
                "by": identity.actor.username,
                "role": identity.actor_role,
                "action": "intake.started",
                "task_id": None,
                "detail": f"draft created for {sprint.name}",
            }
        ],
        "created_at": at,
        "updated_at": at,
        "updated_by": identity.actor.username,
        "revision": 1,
    }


def _draft_data(
    path: Path,
    metadata: Mapping[str, Any],
    *,
    created: bool | None = None,
    body: str | None = None,
) -> dict[str, Any]:
    stored_state = metadata.get("state")
    derived_state, derived_reason = model.derive_state(metadata.get("tasks") or [])
    gate = plan_engine.review_gate(metadata)
    data: dict[str, Any] = {
        "path": str(path),
        "schema_version": metadata.get("schema_version"),
        "template_version": metadata.get("template_version"),
        "sprint": metadata.get("sprint"),
        "sprint_number": metadata.get("sprint_number"),
        "sprint_registered": metadata.get("sprint_registered"),
        "developer": metadata.get("developer"),
        "revision": metadata.get("revision"),
        "state": stored_state,
        "derived_state": derived_state,
        "derived_reason": derived_reason,
        "capacity": capacity_engine.draft_view(metadata),
        "tasks": intake_engine.task_summaries(metadata),
        "missing_fields": intake_engine.draft_missing_fields(metadata),
        "pending": intake_engine.pending_view(metadata),
        "intake_submitted": intake_engine.last_submission(metadata),
        "plan_version": gate.plan_version,
        "plan": {
            "version": gate.plan_version,
            "task_count": gate.task_count,
            "overload_consent": plan_engine.consent_status(metadata),
            "gate": gate.to_dict(),
        },
        "draft": dict(metadata),
    }
    if created is not None:
        data["created"] = created
    if body is not None:
        data["body_matches"] = model.body_matches(metadata, body)
    return data


# ── Commands ────────────────────────────────────────────────────────────────


def init(
    vault: Path,
    *,
    sprint: str,
    actor: str,
    developer: str | None = None,
    display_name: str | None = None,
    provisional: bool = False,
    base_revision: int | None = None,
    dry_run: bool = False,
    env: dict[str, str] | None = None,
) -> envelope.Envelope:
    identity = resolve_identity(vault, actor, developer, env=env)
    state, effective_dry_run = feature.gate(vault, dry_run)
    sprint_ref = resolve_sprint(vault, sprint, provisional=provisional)
    template = read_template(vault)
    path = draft_path(vault, sprint_ref.name, identity.developer.username)
    warnings = list(state.warnings)
    if not template.found:
        warnings.append(
            language.failure(
                f"the Draft template contract is missing at {model.TEMPLATE_RELATIVE}; "
                f"using the installed version {model.TEMPLATE_VERSION}",
                "این وضعیت را به مدیر سیستم بگویید تا قالب پیش‌نویس را برگرداند",
                reader="operator",
            )
        )
    elif template.warning:
        warnings.append(template.warning)

    if effective_dry_run:
        exists = path.is_file()
        return envelope.ok(
            "اجرای آزمایشی: "
            + ("پیش‌نویس از قبل وجود دارد" if exists else "پیش‌نویس ساخته می‌شود"),
            code="DRY_RUN",
            dry_run=True,
            details={
                "planned": [
                    {
                        "action": "return_existing" if exists else "create",
                        "path": str(path),
                        "sprint": sprint_ref.name,
                        "developer": identity.developer.username,
                        "next_revision": None
                        if exists
                        else 1,
                    }
                ]
            },
            data={
                "mode": state.mode,
                "path": str(path),
                "developer": identity.developer.username,
                "sprint": sprint_ref.name,
            },
            warnings=warnings,
        )

    with locking.lock_for(path):
        # Re-check identity under the record lock: the skill's guard is UX, the
        # helper's check is enforcement.
        identity = resolve_identity(vault, actor, developer, env=env)
        target = draft_path(vault, sprint_ref.name, identity.developer.username)
        if target.is_file():
            metadata, body = load_draft(target)
            current = metadata.get("revision")
            if base_revision is not None and base_revision != current:
                raise TaskError(
                    language.failure(
                        "پیش‌نویس پس از خواندن شما تغییر کرده است",
                        "آن را دوباره بخوانید و همین درخواست را تکرار کنید",
                    ),
                    code="STALE_REVISION",
                    details={
                        "path": str(target),
                        "base_revision": base_revision,
                        "current_revision": current,
                    },
                )
            if metadata.get("template_version") != template.template_version:
                warnings.append(
                    language.failure(
                        "the stored Draft uses template_version "
                        f"{metadata.get('template_version')!r}, the installed contract is "
                        f"{template.template_version}",
                        "این وضعیت را به مدیر سیستم بگویید تا قالب را بررسی کند",
                        reader="operator",
                    )
                )
            if not model.body_matches(metadata, body):
                warnings.append(
                    "بدنه پیش‌نویس با frontmatter هم‌خوان نیست؛ نوشتن بعدی آن را بازسازی می‌کند"
                )
            diagnostics.log(
                "draft.init.existing",
                path=str(target),
                revision=current,
                actor=identity.actor.username,
            )
            return envelope.ok(
                "پیش‌نویس از قبل وجود دارد؛ بدون تغییر برگردانده شد",
                data=_draft_data(target, metadata, created=False, body=body),
                warnings=warnings,
            )

        if base_revision is not None and base_revision != 0:
            raise TaskError(
                language.failure(
                    "پیش‌نویس وجود ندارد، پس این `base-revision` نمی‌تواند هم‌خوان باشد",
                    "`base-revision` را بردارید یا اول `draft init` را بزنید",
                ),
                code="STALE_REVISION",
                details={
                    "path": str(target),
                    "base_revision": base_revision,
                    "current_revision": None,
                },
            )

        at = model.now_iso()
        metadata = build_draft(identity, sprint_ref, template, at=at)
        if display_name and display_name.strip():
            metadata["display_name"] = display_name.strip()
        report = model.validate_draft(metadata)
        if not report.valid:
            raise TaskError(
                language.failure(
                    f"ساخت پیش‌نویس با قرارداد خودش هم‌خوان نبود و چیزی نوشته نشد: {report.errors[0].message}",
                    "این خطا را به مدیر سیستم بگویید تا بررسی کند",
                ),
                code="DRAFT_INVALID",
                details=report.to_data(),
            )
        body = model.render_body(metadata)
        atomic.atomic_write_text(target, _document_text(metadata, body))
        try:
            from .. import metrics as metrics_engine

            metrics_engine.emit_for_draft(vault, metadata, from_seq=1)
        except Exception:  # noqa: BLE001 - metrics never rolls back the transition
            pass

    diagnostics.log(
        "draft.init.created",
        path=str(target),
        sprint=sprint_ref.name,
        developer=identity.developer.username,
        actor=identity.actor.username,
    )
    return envelope.ok(
        f"پیش‌نویس {identity.developer.username} · {sprint_ref.name} ساخته شد",
        data=_draft_data(target, metadata, created=True, body=body),
        warnings=warnings,
    )


def show(
    vault: Path,
    *,
    sprint: str,
    actor: str,
    developer: str | None = None,
    env: dict[str, str] | None = None,
) -> envelope.Envelope:
    identity = resolve_identity(vault, actor, developer, env=env)
    sprint_name = _safe_sprint_name(sprint)
    path = draft_path(vault, sprint_name, identity.developer.username)
    metadata, body = load_draft(path)
    return envelope.ok(
        f"پیش‌نویس {identity.developer.username} · {sprint_name}، نسخه "
        f"{metadata.get('revision')}، وضعیت {metadata.get('state')}",
        data=_draft_data(path, metadata, body=body),
    )


def validate(
    vault: Path,
    *,
    sprint: str,
    actor: str,
    developer: str | None = None,
    env: dict[str, str] | None = None,
) -> envelope.Envelope:
    identity = resolve_identity(vault, actor, developer, env=env)
    sprint_name = _safe_sprint_name(sprint)
    path = draft_path(vault, sprint_name, identity.developer.username)
    metadata, body = load_draft(path)
    template = read_template(vault)

    report = model.validate_draft(metadata)
    if not template.found:
        report.warn(
            "TEMPLATE_MISSING",
            "template_version",
            language.failure(
                f"the Draft template contract is missing at {model.TEMPLATE_RELATIVE}; "
                f"validated against the installed version {model.TEMPLATE_VERSION}",
                "این وضعیت را به مدیر سیستم بگویید تا قالب پیش‌نویس را برگرداند",
                reader="operator",
            ),
        )
    elif template.warning:
        report.warn("TEMPLATE_VERSION_DRIFT", "template_version", template.warning)
    if not model.body_matches(metadata, body):
        report.warn(
            "BODY_OUTDATED",
            "body",
            "بدنه Markdown با frontmatter هم‌خوان نیست؛ نوشتن بعدی آن را بازسازی می‌کند",
        )

    data = report.to_data()
    derived_state, derived_reason = model.derive_state(metadata.get("tasks") or [])
    data.update(
        {
            "path": str(path),
            "state": metadata.get("state"),
            "derived_state": derived_state,
            "derived_reason": derived_reason,
            "revision": metadata.get("revision"),
            "schema_version": metadata.get("schema_version"),
            "template_version": metadata.get("template_version"),
            "installed_template_version": template.template_version,
        }
    )
    warnings = [issue.message for issue in report.warnings]

    if report.errors:
        first = report.errors[0]
        code = first.code if first.code in ("TEMPLATE_OUTDATED", "TEMPLATE_TOO_NEW") else "DRAFT_INVALID"
        if code in ("TEMPLATE_OUTDATED", "TEMPLATE_TOO_NEW"):
            message = language.failure(
                first.message,
                "از مدیر بخواهید قالب پیش‌نویس را با نسخه نصب‌شده هم‌تراز کند",
                reader="operator",
            )
        else:
            message = language.failure(
                f"پیش‌نویس معتبر نیست: {first.message}",
                "فیلد نامعتبر را اصلاح کنید و `draft validate` را دوباره بزنید",
            )
        raise TaskError(
            message,
            code=code,
            details={"path": str(path), **report.to_data()},
            warnings=warnings,
        )

    diagnostics.log(
        "draft.validated",
        path=str(path),
        revision=metadata.get("revision"),
        state=metadata.get("state"),
    )
    return envelope.ok(
        f"پیش‌نویس {identity.developer.username} · {sprint_name} معتبر است",
        data=data,
        warnings=warnings,
    )
