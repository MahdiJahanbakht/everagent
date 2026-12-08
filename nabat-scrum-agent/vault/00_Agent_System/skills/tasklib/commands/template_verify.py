"""``templates verify`` and the explicit ``templates migrate`` path.

Verify is read-only and offline. Migrate is the only writer in this module: it
bumps a live artifact's older ``template_version`` to the installed one,
preserving every other byte, then reports what it changed. A newer artifact is
never touched.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Mapping

from .. import atomic, envelope, rbac
from .. import template_verify as templates_engine

SKILL_VERIFY = "sprint-lifecycle"
SKILL_MIGRATE = "task-approval"


def _failure_code(errors: list[Mapping[str, Any]]) -> str:
    codes = {str(issue.get("code")) for issue in errors}
    if codes and codes <= {"TEMPLATE_TOO_NEW"}:
        return "TEMPLATE_TOO_NEW"
    if codes and codes <= {"TEMPLATE_OUTDATED", "TEMPLATE_MIGRATION_REQUIRED", "SNAPSHOT_FROZEN"}:
        return "TEMPLATE_MIGRATION_REQUIRED"
    return "TEMPLATE_INVALID"


def verify(
    vault: Path,
    *,
    all_artifacts: bool = False,
    strict: bool = False,
    template_dir: str | None = None,
) -> envelope.Envelope:
    report = templates_engine.verify(
        Path(vault),
        check_live=all_artifacts,
        strict=strict,
        template_dir=Path(template_dir) if template_dir else None,
    )
    data = dict(report)
    errors = list(report["errors"])
    warnings = list(report["warnings"])
    if errors:
        code = _failure_code(errors)
        return envelope.failure(
            code,
            f"templates verify found {len(errors)} error(s) and {len(warnings)} warning(s)",
            data=data,
            details={"issues": errors, "warnings": warnings},
            warnings=[f"{issue.get('artifact')}: {issue.get('message')}" for issue in errors[:20]],
        )
    message = (
        f"templates verify passed: {report['contracts_checked']} contract(s), "
        f"{report['live_checked']} live artifact(s)"
    )
    return envelope.ok(message, data=data)


def migrate(
    vault: Path,
    *,
    actor: str,
    all_artifacts: bool = True,
    dry_run: bool = False,
    template_dir: str | None = None,
    env: dict[str, str] | None = None,
) -> envelope.Envelope:
    rbac.require_admin(actor, env)
    report = templates_engine.migrate_live(Path(vault), dry_run=dry_run)
    changed = [row for row in report["migrated"]]
    if dry_run:
        return envelope.ok(
            f"dry run: would migrate {len(changed)} artifact(s)",
            code="DRY_RUN",
            dry_run=True,
            details={"planned": changed},
            data=report,
        )
    verified = templates_engine.verify(
        Path(vault),
        check_live=bool(all_artifacts),
        strict=False,
        template_dir=Path(template_dir) if template_dir else None,
    )
    return envelope.ok(
        f"templates migrate: {len(changed)} artifact(s) migrated",
        data={**report, "verify": verified},
        warnings=[str(row) for row in report["skipped"]],
    )
