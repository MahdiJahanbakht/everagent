#!/usr/bin/env python3
"""Thin entry point for the shared task helper runtime.

Parses arguments, calls one command module, prints exactly one JSON envelope on
stdout, and exits with the manifest's code. Run it directly, as
``python3 -m tasklib``, or import :func:`main` from a per-skill entry point.

Every command name and code lives in ``manifest.json``; this module invents
neither.
"""

from __future__ import annotations

import argparse
import importlib
import os
import sys
import traceback
from pathlib import Path
from types import ModuleType

if __package__ in (None, ""):  # executed as a script: make the package importable
    _skills = str(Path(__file__).resolve().parent.parent)
    if _skills not in sys.path:
        sys.path.insert(0, _skills)

from tasklib import diagnostics, envelope, manifest, paths, rbac
from tasklib.errors import TaskError, UsageError

PROG = "tasklib"


class _LazyCommandModule:
    """Import a command module the first time dispatch touches it.

    Every CLI invocation is a fresh process — the agent shells out to this file
    at runtime and the unit suite spawns one subprocess per assertion. Importing
    all twenty command modules eagerly charged each start for modules the
    command never used: about 65ms of a 125ms run, mostly requests/urllib3
    pulled in through the Jira transport. Dispatch still reads these names
    exactly as if they were modules, so call sites are unchanged.
    """

    __slots__ = ("_name", "_module")

    def __init__(self, name: str) -> None:
        self._name = name
        self._module: ModuleType | None = None

    def __getattr__(self, item: str):
        module = self._module
        if module is None:
            module = importlib.import_module(f"tasklib.commands.{self._name}")
            self._module = module
        return getattr(module, item)

    def __repr__(self) -> str:  # keep tracebacks readable
        return f"<lazy tasklib.commands.{self._name}>"


adhoc_commands = _LazyCommandModule("adhoc")
capacity_commands = _LazyCommandModule("capacity")
carry_commands = _LazyCommandModule("carry")
config_commands = _LazyCommandModule("config")
consent_commands = _LazyCommandModule("consent")
cron_commands = _LazyCommandModule("cron")
dedup_commands = _LazyCommandModule("dedup")
draft_commands = _LazyCommandModule("draft")
feature_commands = _LazyCommandModule("feature")
identity_commands = _LazyCommandModule("identity")
metrics_commands = _LazyCommandModule("metrics")
faults_commands = _LazyCommandModule("faults")
peer_commands = _LazyCommandModule("peer")
pending_commands = _LazyCommandModule("pending")
plan_commands = _LazyCommandModule("plan")
review_commands = _LazyCommandModule("review")
scheduler_commands = _LazyCommandModule("scheduler")
tick_commands = _LazyCommandModule("tick")
submit_commands = _LazyCommandModule("submit")
task_commands = _LazyCommandModule("task")
template_commands = _LazyCommandModule("template_ingest")
templates_commands = _LazyCommandModule("template_verify")
write_commands = _LazyCommandModule("write")


class Parser(argparse.ArgumentParser):
    """An argparse parser whose failures become usage envelopes, not exits."""

    def error(self, message: str) -> None:  # type: ignore[override]
        raise UsageError(message, details={"usage": self.format_usage().strip()})


def _subparsers(parser: Parser):
    import argparse

    for action in parser._actions:
        if isinstance(action, argparse._SubParsersAction):
            return action
    return None


def _prune_help(action, keep: set[str]) -> None:
    """Keep argparse's --help listing in step with the pruned choices."""
    choices = getattr(action, "_choices_actions", None)
    if choices is None:
        return
    action._choices_actions[:] = [entry for entry in choices if entry.dest in keep]


def _restrict_parser(parser: Parser, allowed: set[str]) -> None:
    """Remove every command the owning skill does not register.

    A skill entry point must not be able to dispatch a verb another skill owns;
    argparse then rejects it as an unknown command before ``dispatch`` runs. A
    nested group (``capacity holiday add``) is pruned level by level, keeping
    the parent only while one of its leaves survives.
    """

    def prune(node: Parser, prefix: str) -> bool:
        action = _subparsers(node)
        if action is None:
            return prefix in allowed
        for name in list(action.choices):
            full = f"{prefix} {name}".strip()
            if not prune(action.choices[name], full):
                del action.choices[name]
        _prune_help(action, set(action.choices))
        return bool(action.choices)

    prune(parser, "")


def build_parser(skill: str | None = None) -> Parser:
    parser = Parser(prog=PROG, description="Deterministic helper runtime for the task flow.")
    root = parser.add_subparsers(dest="group", required=True)

    whoami = root.add_parser(
        "whoami", help="report the authenticated sender and their team mapping"
    )
    whoami.add_argument("--vault", default=None, help="vault root (default: $VAULT_PATH)")

    admin = root.add_parser("admin", help="admin identity helpers")
    admin_verbs = admin.add_subparsers(dest="verb", required=True)
    admin_whoami = admin_verbs.add_parser(
        "whoami", help="report the authenticated admin sender and their team mapping"
    )
    admin_whoami.add_argument("--vault", default=None, help="vault root (default: $VAULT_PATH)")

    feature = root.add_parser("feature", help="read or change the feature switch")
    feature_verbs = feature.add_subparsers(dest="verb", required=True)

    show = feature_verbs.add_parser("show", help="report the effective feature mode")
    show.add_argument("--vault", default=None, help="vault root (default: $VAULT_PATH)")

    guard = feature_verbs.add_parser(
        "guard", help="name the path that owns one sprint (task flow, legacy, or none)"
    )
    guard.add_argument("--vault", default=None, help="vault root (default: $VAULT_PATH)")
    guard.add_argument("--sprint", required=True, help="registry sprint name or number")

    mode = feature_verbs.add_parser("mode", help="admin-only change of the feature mode")
    mode.add_argument("--vault", default=None, help="vault root (default: $VAULT_PATH)")
    mode.add_argument("--mode", required=True, help="off | dry_run | live")
    mode.add_argument("--actor", required=True, help="Mattermost username of the admin")
    mode.add_argument("--reason", default="", help="why the mode changed")
    mode.add_argument(
        "--cutover-sprint-number",
        type=int,
        default=None,
        help="first sprint number owned by the new flow",
    )
    mode.add_argument("--dry-run", action="store_true", help="report the planned change only")

    config = root.add_parser("config", help="validate config.yaml and print its effective values")
    config_verbs = config.add_subparsers(dest="verb", required=True)
    config_check = config_verbs.add_parser(
        "check", help="validate every nabat: key and print the effective value and reload class"
    )
    config_check.add_argument("--vault", default=None, help="vault root (default: $VAULT_PATH)")
    config_check.add_argument("--config", dest="config_path", default=None, help="path to config.yaml")
    config_check.add_argument("--json", dest="as_json", action="store_true",
                              help="include the raw nabat: document")

    cron = root.add_parser("cron", help="reconcile the managed Hermes cron jobs")
    cron_verbs = cron.add_subparsers(dest="verb", required=True)
    cron_reconcile = cron_verbs.add_parser(
        "reconcile", help="create, edit in place, or remove jobs to match nabat.schedules"
    )
    cron_reconcile.add_argument("--vault", default=None, help="vault root (default: $VAULT_PATH)")
    cron_reconcile.add_argument("--config", dest="config_path", default=None, help="path to config.yaml")
    cron_reconcile.add_argument("--dry-run", action="store_true", help="report the plan only")
    cron_reconcile.add_argument(
        "--model", default=None,
        help="pin every managed job to this model and the resolved provider "
             "(default: leave the per-job pin untouched)",
    )

    draft = root.add_parser("draft", help="create, read, or validate a developer Draft")
    draft_verbs = draft.add_subparsers(dest="verb", required=True)

    draft_init = draft_verbs.add_parser("init", help="create the Draft or return the existing one")
    draft_init.add_argument("--vault", default=None, help="vault root (default: $VAULT_PATH)")
    draft_init.add_argument("--sprint", required=True, help="registry sprint name or provisional name")
    draft_init.add_argument("--actor", required=True, help="Mattermost username of the sender")
    draft_init.add_argument("--developer", default=None, help="developer whose Draft to open (admin only)")
    draft_init.add_argument("--display-name", default=None, help="display name override")
    draft_init.add_argument(
        "--provisional",
        action="store_true",
        help="allow a Draft for a sprint that is not in the registry yet",
    )
    draft_init.add_argument(
        "--base-revision",
        type=int,
        default=None,
        help="compare-and-swap token; a mismatch returns STALE_REVISION",
    )
    draft_init.add_argument("--dry-run", action="store_true", help="plan only; write nothing")

    draft_show = draft_verbs.add_parser("show", help="read the parsed Draft and its derived state")
    draft_show.add_argument("--vault", default=None, help="vault root (default: $VAULT_PATH)")
    draft_show.add_argument("--sprint", required=True, help="sprint name")
    draft_show.add_argument("--actor", required=True, help="Mattermost username of the reader")
    draft_show.add_argument("--developer", default=None, help="developer whose Draft to read (admin only)")

    draft_validate = draft_verbs.add_parser("validate", help="validate the Draft schema and invariants")
    draft_validate.add_argument("--vault", default=None, help="vault root (default: $VAULT_PATH)")
    draft_validate.add_argument("--sprint", required=True, help="sprint name")
    draft_validate.add_argument("--actor", required=True, help="Mattermost username of the reader")
    draft_validate.add_argument("--developer", default=None, help="developer whose Draft to validate (admin only)")

    capacity = root.add_parser("capacity", help="compute a developer's sprint capacity and declarations")
    capacity_verbs = capacity.add_subparsers(dest="verb", required=True)

    capacity_compute = capacity_verbs.add_parser(
        "compute", help="compute and persist the capacity snapshot for one Draft"
    )
    capacity_compute.add_argument("--vault", default=None, help="vault root (default: $VAULT_PATH)")
    capacity_compute.add_argument("--sprint", required=True, help="registry sprint name or number")
    capacity_compute.add_argument("--developer", required=True, help="developer whose Draft to compute")
    capacity_compute.add_argument("--actor", default=None, help="Mattermost username of the sender")
    capacity_compute.add_argument(
        "--today",
        default=None,
        help="today as YYYY-MM-DD or a Jalali date, e.g. 1405/09/17 (fixed clock)",
    )
    capacity_compute.add_argument("--timezone", dest="timezone_name", default=None, help="IANA sprint timezone")
    capacity_compute.add_argument("--config", dest="config_path", default=None, help="path to config.yaml")
    capacity_compute.add_argument("--base-revision", type=int, default=None, help="compare-and-swap token")
    capacity_compute.add_argument("--dry-run", action="store_true", help="plan only; write nothing")

    capacity_declare = capacity_verbs.add_parser(
        "declare", help="add or replace one declared day off"
    )
    capacity_declare.add_argument("--vault", default=None, help="vault root (default: $VAULT_PATH)")
    capacity_declare.add_argument("--sprint", required=True, help="registry sprint name or number")
    capacity_declare.add_argument("--developer", required=True, help="developer whose Draft to change")
    capacity_declare.add_argument(
        "--date",
        dest="date_value",
        required=True,
        help="YYYY-MM-DD or a Jalali date, e.g. 1405/09/17 or ۱۹ آذر",
    )
    capacity_declare.add_argument(
        "--hours",
        default=None,
        help="off hours (default: the full capacity day); a day form uses the capacity day",
    )
    capacity_declare.add_argument("--kind", default=None, help="full | partial")
    capacity_declare.add_argument("--reason", default=None, help="why the day is off")
    capacity_declare.add_argument("--actor", default=None, help="Mattermost username of the sender")
    capacity_declare.add_argument("--config", dest="config_path", default=None, help="path to config.yaml")
    capacity_declare.add_argument("--base-revision", type=int, default=None, help="compare-and-swap token")
    capacity_declare.add_argument("--dry-run", action="store_true", help="plan only; write nothing")

    capacity_remove = capacity_verbs.add_parser(
        "remove", help="remove one declared day off"
    )
    capacity_remove.add_argument("--vault", default=None, help="vault root (default: $VAULT_PATH)")
    capacity_remove.add_argument("--sprint", required=True, help="registry sprint name or number")
    capacity_remove.add_argument("--developer", required=True, help="developer whose Draft to change")
    capacity_remove.add_argument(
        "--date",
        dest="date_value",
        required=True,
        help="YYYY-MM-DD or a Jalali date, e.g. 1405/09/17 or ۱۹ آذر",
    )
    capacity_remove.add_argument("--actor", default=None, help="Mattermost username of the sender")
    capacity_remove.add_argument("--config", dest="config_path", default=None, help="path to config.yaml")
    capacity_remove.add_argument("--base-revision", type=int, default=None, help="compare-and-swap token")
    capacity_remove.add_argument("--dry-run", action="store_true", help="plan only; write nothing")

    capacity_holiday = capacity_verbs.add_parser(
        "holiday", help="declare a team off day into the sprint calendar"
    )
    capacity_holiday_verbs = capacity_holiday.add_subparsers(
        dest="holiday_verb", required=True
    )
    capacity_holiday_add = capacity_holiday_verbs.add_parser(
        "add", help="declare one team off day for today or later"
    )
    capacity_holiday_add.add_argument("--vault", default=None, help="vault root (default: $VAULT_PATH)")
    capacity_holiday_add.add_argument("--sprint", required=True, help="registry sprint name or number")
    capacity_holiday_add.add_argument("--actor", required=True, help="admin username of the declarer")
    capacity_holiday_add.add_argument(
        "--date",
        dest="date_value",
        required=True,
        help="YYYY-MM-DD or a Jalali date, e.g. 1405/09/17 or ۱۹ آذر",
    )
    capacity_holiday_add.add_argument(
        "--hours",
        required=True,
        help="off hours on that day (default capacity day; a day form converts at the capacity day)",
    )
    capacity_holiday_add.add_argument("--reason", required=True, help="why the team is off")
    capacity_holiday_add.add_argument("--today", default=None, help="fixed clock date for the past-date guard")
    capacity_holiday_add.add_argument("--config", dest="config_path", default=None, help="path to config.yaml")
    capacity_holiday_add.add_argument("--dry-run", action="store_true", help="plan only; write nothing")

    consent = root.add_parser("consent", help="record a developer's consent for one plan version")
    consent_verbs = consent.add_subparsers(dest="verb", required=True)

    consent_overload = consent_verbs.add_parser(
        "overload", help="consent to the current plan's over-capacity gap"
    )
    consent_overload.add_argument("--vault", default=None, help="vault root (default: $VAULT_PATH)")
    consent_overload.add_argument("--sprint", required=True, help="registry sprint name or number")
    consent_overload.add_argument("--developer", required=True, help="developer whose Draft to change")
    consent_overload.add_argument("--actor", default=None, help="Mattermost username of the sender")
    consent_overload.add_argument("--note", default=None, help="why the gap is accepted")
    consent_overload.add_argument("--base-revision", type=int, default=None, help="compare-and-swap token")
    consent_overload.add_argument("--dry-run", action="store_true", help="plan only; write nothing")

    plan = root.add_parser("plan", help="read the plan version, consent bundle, and review gate")
    plan_verbs = plan.add_subparsers(dest="verb", required=True)

    plan_show = plan_verbs.add_parser("show", help="show the plan version, bundle, and gate")
    plan_show.add_argument("--vault", default=None, help="vault root (default: $VAULT_PATH)")
    plan_show.add_argument("--sprint", required=True, help="sprint name")
    plan_show.add_argument("--developer", required=True, help="developer whose Draft to read")
    plan_show.add_argument("--actor", required=True, help="Mattermost username of the reader")

    plan_check = plan_verbs.add_parser("check", help="report only the review gate")
    plan_check.add_argument("--vault", default=None, help="vault root (default: $VAULT_PATH)")
    plan_check.add_argument("--sprint", required=True, help="sprint name")
    plan_check.add_argument("--developer", required=True, help="developer whose Draft to read")
    plan_check.add_argument("--actor", required=True, help="Mattermost username of the reader")

    dedup_group = root.add_parser("dedup", help="search, resolve, escalate, or decide duplicates")
    dedup_verbs = dedup_group.add_subparsers(dest="verb", required=True)

    dedup_search = dedup_verbs.add_parser(
        "search", help="search Jira and current-sprint Drafts for one task"
    )
    dedup_search.add_argument("--vault", default=None, help="vault root (default: $VAULT_PATH)")
    dedup_search.add_argument("--sprint", required=True, help="sprint name")
    dedup_search.add_argument("--developer", required=True, help="developer whose Draft to search")
    dedup_search.add_argument("--task-id", required=True, help="task id, e.g. jane.doe-T1")
    dedup_search.add_argument("--actor", default=None, help="Mattermost username of the sender")
    dedup_search.add_argument("--config", dest="config_path", default=None, help="path to config.yaml")
    dedup_search.add_argument("--base-revision", type=int, default=None, help="compare-and-swap token")
    dedup_search.add_argument("--dry-run", action="store_true", help="plan only; write nothing")

    dedup_resolve = dedup_verbs.add_parser(
        "resolve", help="record new, update, or cancel for one candidate question"
    )
    dedup_resolve.add_argument("--vault", default=None, help="vault root (default: $VAULT_PATH)")
    dedup_resolve.add_argument("--sprint", required=True, help="sprint name")
    dedup_resolve.add_argument("--developer", required=True, help="developer whose Draft to change")
    dedup_resolve.add_argument("--task-id", required=True, help="task id, e.g. jane.doe-T1")
    dedup_resolve.add_argument("--choice", required=True, help="new | update | cancel")
    dedup_resolve.add_argument("--key", default=None, help="Jira key or own task id for update")
    dedup_resolve.add_argument("--rationale", default=None, help="why this is the right decision")
    dedup_resolve.add_argument("--actor", default=None, help="Mattermost username of the sender")
    dedup_resolve.add_argument("--config", dest="config_path", default=None, help="path to config.yaml")
    dedup_resolve.add_argument("--base-revision", type=int, default=None, help="compare-and-swap token")
    dedup_resolve.add_argument("--dry-run", action="store_true", help="plan only; write nothing")

    dedup_escalate = dedup_verbs.add_parser(
        "escalate", help="send one task to the admins for a private dedup decision"
    )
    dedup_escalate.add_argument("--vault", default=None, help="vault root (default: $VAULT_PATH)")
    dedup_escalate.add_argument("--sprint", required=True, help="sprint name")
    dedup_escalate.add_argument("--developer", required=True, help="developer whose Draft to change")
    dedup_escalate.add_argument("--task-id", required=True, help="task id, e.g. jane.doe-T1")
    dedup_escalate.add_argument("--reason", default=None, help="why a manager is needed")
    dedup_escalate.add_argument("--actor", default=None, help="Mattermost username of the sender")
    dedup_escalate.add_argument("--base-revision", type=int, default=None, help="compare-and-swap token")
    dedup_escalate.add_argument("--dry-run", action="store_true", help="plan only; write nothing")

    dedup_decide = dedup_verbs.add_parser(
        "decide", help="admin-only decision for an escalated or candidate task"
    )
    dedup_decide.add_argument("--vault", default=None, help="vault root (default: $VAULT_PATH)")
    dedup_decide.add_argument("--sprint", required=True, help="sprint name")
    dedup_decide.add_argument("--admin", required=True, help="Mattermost username of the admin")
    dedup_decide.add_argument("--task-id", required=True, help="task id, e.g. jane.doe-T1")
    dedup_decide.add_argument("--choice", required=True, help="new | update | cancel")
    dedup_decide.add_argument("--key", default=None, help="Jira key for update")
    dedup_decide.add_argument("--override", action="store_true", help="accept a hard collision as new")
    dedup_decide.add_argument("--rationale", default=None, help="why the manager decided this")
    dedup_decide.add_argument("--config", dest="config_path", default=None, help="path to config.yaml")
    dedup_decide.add_argument("--base-revision", type=int, default=None, help="compare-and-swap token")
    dedup_decide.add_argument("--dry-run", action="store_true", help="plan only; write nothing")

    dedup_show = dedup_verbs.add_parser(
        "show", help="read a task's dedup state and log entries without writing"
    )
    dedup_show.add_argument("--vault", default=None, help="vault root (default: $VAULT_PATH)")
    dedup_show.add_argument("--sprint", required=True, help="sprint name")
    dedup_show.add_argument("--developer", required=True, help="developer whose Draft to read")
    dedup_show.add_argument("--task-id", required=True, help="task id, e.g. jane.doe-T1")
    dedup_show.add_argument("--actor", default=None, help="Mattermost username of the reader")

    task = root.add_parser("task", help="capture, list, edit, or cancel one developer task")
    task_verbs = task.add_subparsers(dest="verb", required=True)

    task_add = task_verbs.add_parser("add", help="add a drafting task and ask the first question")
    task_add.add_argument("--vault", default=None, help="vault root (default: $VAULT_PATH)")
    task_add.add_argument("--sprint", required=True, help="registry sprint name or provisional name")
    task_add.add_argument("--developer", required=True, help="developer whose Draft to change")
    task_add.add_argument("--actor", default=None, help="Mattermost username of the sender")
    task_add.add_argument("--title", default=None, help="task title (1–255 characters)")
    task_add.add_argument("--cause", default=None, help="why the work matters")
    task_add.add_argument("--proposed-solution", default=None, help="how the work is done")
    task_add.add_argument(
        "--criterion",
        dest="criteria",
        action="append",
        default=None,
        help="one acceptance criterion (repeatable)",
    )
    task_add.add_argument(
        "--hours", default=None, help="hours needed in steps of 0.5, or a day form"
    )
    task_add.add_argument("--assignee", default=None, help="mapped owner (default: the developer)")
    task_add.add_argument(
        "--provisional",
        action="store_true",
        help="allow a Draft for a sprint that is not in the registry yet",
    )
    task_add.add_argument("--base-revision", type=int, default=None, help="compare-and-swap token")
    task_add.add_argument("--dry-run", action="store_true", help="plan only; write nothing")

    task_assign = task_verbs.add_parser(
        "assign", help="an admin assigns complete work to a mapped developer"
    )
    task_assign.add_argument("--vault", default=None, help="vault root (default: $VAULT_PATH)")
    task_assign.add_argument("--sprint", required=True, help="registry sprint name or number")
    task_assign.add_argument("--admin", required=True, help="Mattermost username of the creating admin")
    task_assign.add_argument("--assignee", required=True, help="mapped developer who owns the task")
    task_assign.add_argument("--title", default=None, help="task title (1–255 characters)")
    task_assign.add_argument("--cause", default=None, help="why the work matters")
    task_assign.add_argument("--proposed-solution", default=None, help="how the work is done")
    task_assign.add_argument(
        "--criterion",
        dest="criteria",
        action="append",
        default=None,
        help="one acceptance criterion (repeatable)",
    )
    task_assign.add_argument(
        "--hours", default=None, help="hours needed in steps of 0.5, or a day form"
    )
    task_assign.add_argument("--now", default=None, help="ISO 8601 moment for the DM window")
    task_assign.add_argument("--no-send", dest="send", action="store_false", help="record without DMs")
    task_assign.add_argument("--base-revision", type=int, default=None, help="compare-and-swap token")
    task_assign.add_argument("--dry-run", action="store_true", help="plan only; write nothing")

    task_list = task_verbs.add_parser("list", help="read tasks, states, and missing fields")
    task_list.add_argument("--vault", default=None, help="vault root (default: $VAULT_PATH)")
    task_list.add_argument("--sprint", required=True, help="sprint name")
    task_list.add_argument("--developer", required=True, help="developer whose Draft to read")
    task_list.add_argument("--actor", default=None, help="Mattermost username of the sender")

    task_edit = task_verbs.add_parser("edit", help="change one field of a task before review")
    task_edit.add_argument("--vault", default=None, help="vault root (default: $VAULT_PATH)")
    task_edit.add_argument("--sprint", required=True, help="sprint name")
    task_edit.add_argument("--developer", required=True, help="developer whose Draft to change")
    task_edit.add_argument("--actor", default=None, help="Mattermost username of the sender")
    task_edit.add_argument("--task-id", required=True, help="task id, e.g. jane.doe-T1")
    task_edit.add_argument("--field", required=True, help="title | assignee | cause | proposed_solution | acceptance_criteria | hours_needed")
    task_edit.add_argument("--value", required=True, help="the new value")
    task_edit.add_argument("--base-revision", type=int, default=None, help="compare-and-swap token")
    task_edit.add_argument("--dry-run", action="store_true", help="plan only; write nothing")

    task_cancel = task_verbs.add_parser("cancel", help="cancel a task before review")
    task_cancel.add_argument("--vault", default=None, help="vault root (default: $VAULT_PATH)")
    task_cancel.add_argument("--sprint", required=True, help="sprint name")
    task_cancel.add_argument("--developer", required=True, help="developer whose Draft to change")
    task_cancel.add_argument("--actor", default=None, help="Mattermost username of the sender")
    task_cancel.add_argument("--task-id", required=True, help="task id, e.g. jane.doe-T1")
    task_cancel.add_argument("--reason", required=True, help="why the task is cancelled")
    task_cancel.add_argument("--base-revision", type=int, default=None, help="compare-and-swap token")
    task_cancel.add_argument("--dry-run", action="store_true", help="plan only; write nothing")

    task_confirm = task_verbs.add_parser(
        "confirm", help="the assignee confirms a manager-seeded task"
    )
    task_confirm.add_argument("--vault", default=None, help="vault root (default: $VAULT_PATH)")
    task_confirm.add_argument("--sprint", required=True, help="sprint name")
    task_confirm.add_argument("--developer", required=True, help="assignee whose task is confirmed")
    task_confirm.add_argument("--task-id", required=True, help="task id, e.g. jane.doe-T1")
    task_confirm.add_argument("--actor", default=None, help="Mattermost username of the assignee")
    task_confirm.add_argument("--base-revision", type=int, default=None, help="compare-and-swap token")
    task_confirm.add_argument("--dry-run", action="store_true", help="plan only; write nothing")

    task_request_change = task_verbs.add_parser(
        "request-change", help="the assignee asks for a correction to a manager-seeded task"
    )
    task_request_change.add_argument("--vault", default=None, help="vault root (default: $VAULT_PATH)")
    task_request_change.add_argument("--sprint", required=True, help="sprint name")
    task_request_change.add_argument("--developer", required=True, help="assignee requesting the change")
    task_request_change.add_argument("--task-id", required=True, help="task id, e.g. jane.doe-T1")
    task_request_change.add_argument("--note", required=True, help="what should change")
    task_request_change.add_argument("--actor", default=None, help="Mattermost username of the assignee")
    task_request_change.add_argument("--base-revision", type=int, default=None, help="compare-and-swap token")
    task_request_change.add_argument("--dry-run", action="store_true", help="plan only; write nothing")

    task_decline = task_verbs.add_parser(
        "decline", help="the assignee declines a manager-assigned task"
    )
    task_decline.add_argument("--vault", default=None, help="vault root (default: $VAULT_PATH)")
    task_decline.add_argument("--sprint", required=True, help="sprint name")
    task_decline.add_argument("--developer", required=True, help="assignee declining the task")
    task_decline.add_argument("--task-id", required=True, help="task id, e.g. jane.doe-T1")
    task_decline.add_argument("--reason", required=True, help="why the task is declined")
    task_decline.add_argument("--actor", default=None, help="Mattermost username of the assignee")
    task_decline.add_argument("--base-revision", type=int, default=None, help="compare-and-swap token")
    task_decline.add_argument("--dry-run", action="store_true", help="plan only; write nothing")

    adhoc = root.add_parser(
        "adhoc", help="add mid-sprint work and open its per-developer ad-hoc review"
    )
    adhoc_verbs = adhoc.add_subparsers(dest="verb", required=True)
    adhoc_request = adhoc_verbs.add_parser(
        "request", help="create a mid-sprint task, compute capacity, and open its ad-hoc review"
    )
    adhoc_request.add_argument("--vault", default=None, help="vault root (default: $VAULT_PATH)")
    adhoc_request.add_argument("--sprint", required=True, help="registry sprint name or number")
    adhoc_request.add_argument("--developer", required=True, help="developer adding their own work")
    adhoc_request.add_argument("--actor", default=None, help="Mattermost username of the sender")
    adhoc_request.add_argument("--title", default=None, help="task title (1–255 characters)")
    adhoc_request.add_argument("--cause", default=None, help="why the work matters")
    adhoc_request.add_argument("--proposed-solution", default=None, help="how the work is done")
    adhoc_request.add_argument(
        "--criterion",
        dest="criteria",
        action="append",
        default=None,
        help="one acceptance criterion (repeatable)",
    )
    adhoc_request.add_argument(
        "--hours", default=None, help="hours needed in steps of 0.5, or a day form"
    )
    adhoc_request.add_argument("--now", default=None, help="fixed clock as an ISO date-time")
    adhoc_request.add_argument(
        "--send", dest="send", action="store_true", default=True, help="post the ad-hoc report (default)"
    )
    adhoc_request.add_argument(
        "--no-send", dest="send", action="store_false", help="store the batch without posting"
    )
    adhoc_request.add_argument("--base-revision", type=int, default=None, help="compare-and-swap token")
    adhoc_request.add_argument("--config", dest="config_path", default=None, help="path to config.yaml")
    adhoc_request.add_argument("--dry-run", action="store_true", help="plan only; write and send nothing")

    request = root.add_parser("request", help="peer requests: propose, accept, counter, decline, withdraw")
    request_verbs = request.add_subparsers(dest="verb", required=True)

    request_create = request_verbs.add_parser(
        "create", help="propose work to a mapped peer; it never counts against your plan"
    )
    request_create.add_argument("--vault", default=None, help="vault root (default: $VAULT_PATH)")
    request_create.add_argument("--sprint", required=True, help="sprint name")
    request_create.add_argument("--developer", required=True, help="creator whose Draft holds the request")
    request_create.add_argument("--target", required=True, help="mapped peer who would own the task")
    request_create.add_argument("--actor", default=None, help="Mattermost username of the creator")
    request_create.add_argument("--title", default=None, help="task title (1–255 characters)")
    request_create.add_argument("--cause", default=None, help="why the work matters")
    request_create.add_argument("--proposed-solution", default=None, help="how the work is done")
    request_create.add_argument(
        "--criterion", dest="criteria", action="append", default=None,
        help="one acceptance criterion (repeatable)",
    )
    request_create.add_argument(
        "--hours", default=None, help="hours needed in steps of 0.5, or a day form"
    )
    request_create.add_argument(
        "--dedup", dest="dedup_choice", default=None, help="new | cancel for a candidate question"
    )
    request_create.add_argument("--now", default=None, help="fixed clock as an ISO date-time")
    request_create.add_argument("--config", dest="config_path", default=None, help="path to config.yaml")
    request_create.add_argument("--base-revision", type=int, default=None, help="compare-and-swap token")
    request_create.add_argument("--dry-run", action="store_true", help="plan only; write and send nothing")

    request_accept = request_verbs.add_parser(
        "accept", help="the target accepts; a ready peer-assigned task appears in their Draft"
    )
    request_accept.add_argument("--vault", default=None, help="vault root (default: $VAULT_PATH)")
    request_accept.add_argument("--sprint", required=True, help="sprint name")
    request_accept.add_argument("--request-id", required=True, help="request id, e.g. jane.doe-R1")
    request_accept.add_argument("--actor", default=None, help="Mattermost username of the target")
    request_accept.add_argument("--now", default=None, help="fixed clock as an ISO date-time")
    request_accept.add_argument("--config", dest="config_path", default=None, help="path to config.yaml")
    request_accept.add_argument("--base-revision", type=int, default=None, help="compare-and-swap token")
    request_accept.add_argument("--dry-run", action="store_true", help="plan only; write nothing")

    request_counter = request_verbs.add_parser(
        "counter", help="the target proposes changed hours and/or scope, once"
    )
    request_counter.add_argument("--vault", default=None, help="vault root (default: $VAULT_PATH)")
    request_counter.add_argument("--sprint", required=True, help="sprint name")
    request_counter.add_argument("--request-id", required=True, help="request id, e.g. jane.doe-R1")
    request_counter.add_argument("--actor", default=None, help="Mattermost username of the target")
    request_counter.add_argument(
        "--hours", default=None, help="countered hours in steps of 0.5, or a day form"
    )
    request_counter.add_argument("--scope-note", default=None, help="what the scope should say")
    request_counter.add_argument("--now", default=None, help="fixed clock as an ISO date-time")
    request_counter.add_argument("--config", dest="config_path", default=None, help="path to config.yaml")
    request_counter.add_argument("--base-revision", type=int, default=None, help="compare-and-swap token")
    request_counter.add_argument("--dry-run", action="store_true", help="plan only; write nothing")

    request_accept_counter = request_verbs.add_parser(
        "accept-counter", help="the creator accepts the one counter and the task is created"
    )
    request_accept_counter.add_argument("--vault", default=None, help="vault root (default: $VAULT_PATH)")
    request_accept_counter.add_argument("--sprint", required=True, help="sprint name")
    request_accept_counter.add_argument("--request-id", required=True, help="request id, e.g. jane.doe-R1")
    request_accept_counter.add_argument("--actor", default=None, help="Mattermost username of the creator")
    request_accept_counter.add_argument("--now", default=None, help="fixed clock as an ISO date-time")
    request_accept_counter.add_argument("--config", dest="config_path", default=None, help="path to config.yaml")
    request_accept_counter.add_argument("--base-revision", type=int, default=None, help="compare-and-swap token")
    request_accept_counter.add_argument("--dry-run", action="store_true", help="plan only; write nothing")

    request_decline = request_verbs.add_parser(
        "decline", help="the target declines; terminal, with no reason revealed"
    )
    request_decline.add_argument("--vault", default=None, help="vault root (default: $VAULT_PATH)")
    request_decline.add_argument("--sprint", required=True, help="sprint name")
    request_decline.add_argument("--request-id", required=True, help="request id, e.g. jane.doe-R1")
    request_decline.add_argument(
        "--reason-code",
        default=None,
        help="required: capacity | conflict | skills | scope_unclear | other",
    )
    request_decline.add_argument("--note", default=None, help="optional private note")
    request_decline.add_argument("--actor", default=None, help="Mattermost username of the target")
    request_decline.add_argument("--now", default=None, help="fixed clock as an ISO date-time")
    request_decline.add_argument("--config", dest="config_path", default=None, help="path to config.yaml")
    request_decline.add_argument("--base-revision", type=int, default=None, help="compare-and-swap token")
    request_decline.add_argument("--dry-run", action="store_true", help="plan only; write nothing")

    request_contest = request_verbs.add_parser(
        "contest", help="the creator or any admin contests a decline inside its one-day window"
    )
    request_contest.add_argument("--vault", default=None, help="vault root (default: $VAULT_PATH)")
    request_contest.add_argument("--sprint", required=True, help="sprint name")
    request_contest.add_argument("--request-id", required=True, help="request id, e.g. jane.doe-R1")
    request_contest.add_argument("--reason", required=True, help="why the decline is contested")
    request_contest.add_argument("--actor", default=None, help="Mattermost username of the contestant")
    request_contest.add_argument("--now", default=None, help="fixed clock as an ISO date-time")
    request_contest.add_argument("--config", dest="config_path", default=None, help="path to config.yaml")
    request_contest.add_argument("--base-revision", type=int, default=None, help="compare-and-swap token")
    request_contest.add_argument("--dry-run", action="store_true", help="plan only; write nothing")

    request_uphold = request_verbs.add_parser(
        "uphold", help="an admin agrees with a contested decline; it becomes final"
    )
    request_uphold.add_argument("--vault", default=None, help="vault root (default: $VAULT_PATH)")
    request_uphold.add_argument("--sprint", required=True, help="sprint name")
    request_uphold.add_argument("--request-id", required=True, help="request id, e.g. jane.doe-R1")
    request_uphold.add_argument("--admin", required=True, help="Mattermost username of the admin")
    request_uphold.add_argument("--reason", required=True, help="why the decline stands")
    request_uphold.add_argument("--now", default=None, help="fixed clock as an ISO date-time")
    request_uphold.add_argument("--config", dest="config_path", default=None, help="path to config.yaml")
    request_uphold.add_argument("--base-revision", type=int, default=None, help="compare-and-swap token")
    request_uphold.add_argument("--dry-run", action="store_true", help="plan only; write nothing")

    request_withdraw = request_verbs.add_parser(
        "withdraw", help="the creator withdraws a request that has no task yet"
    )
    request_withdraw.add_argument("--vault", default=None, help="vault root (default: $VAULT_PATH)")
    request_withdraw.add_argument("--sprint", required=True, help="sprint name")
    request_withdraw.add_argument("--request-id", required=True, help="request id, e.g. jane.doe-R1")
    request_withdraw.add_argument("--actor", default=None, help="Mattermost username of the creator")
    request_withdraw.add_argument("--reason", default=None, help="why the request is withdrawn")
    request_withdraw.add_argument("--now", default=None, help="fixed clock as an ISO date-time")
    request_withdraw.add_argument("--config", dest="config_path", default=None, help="path to config.yaml")
    request_withdraw.add_argument("--base-revision", type=int, default=None, help="compare-and-swap token")
    request_withdraw.add_argument("--dry-run", action="store_true", help="plan only; write nothing")

    request_override = request_verbs.add_parser(
        "override", help="an admin creates the task after a missed target deadline"
    )
    request_override.add_argument("--vault", default=None, help="vault root (default: $VAULT_PATH)")
    request_override.add_argument("--sprint", required=True, help="sprint name")
    request_override.add_argument("--request-id", required=True, help="request id, e.g. jane.doe-R1")
    request_override.add_argument("--admin", required=True, help="Mattermost username of the admin")
    request_override.add_argument("--reason", required=True, help="why the manager overrides")
    request_override.add_argument("--now", default=None, help="fixed clock as an ISO date-time")
    request_override.add_argument("--config", dest="config_path", default=None, help="path to config.yaml")
    request_override.add_argument("--base-revision", type=int, default=None, help="compare-and-swap token")
    request_override.add_argument("--dry-run", action="store_true", help="plan only; write and send nothing")

    request_extend = request_verbs.add_parser(
        "extend", help="an admin moves an escalated deadline one working day, once"
    )
    request_extend.add_argument("--vault", default=None, help="vault root (default: $VAULT_PATH)")
    request_extend.add_argument("--sprint", required=True, help="sprint name")
    request_extend.add_argument("--request-id", required=True, help="request id, e.g. jane.doe-R1")
    request_extend.add_argument("--admin", required=True, help="Mattermost username of the admin")
    request_extend.add_argument("--now", default=None, help="fixed clock as an ISO date-time")
    request_extend.add_argument("--config", dest="config_path", default=None, help="path to config.yaml")
    request_extend.add_argument("--base-revision", type=int, default=None, help="compare-and-swap token")
    request_extend.add_argument("--dry-run", action="store_true", help="plan only; write nothing")

    request_cancel = request_verbs.add_parser(
        "cancel", help="an admin closes an escalated request with a reason"
    )
    request_cancel.add_argument("--vault", default=None, help="vault root (default: $VAULT_PATH)")
    request_cancel.add_argument("--sprint", required=True, help="sprint name")
    request_cancel.add_argument("--request-id", required=True, help="request id, e.g. jane.doe-R1")
    request_cancel.add_argument("--admin", required=True, help="Mattermost username of the admin")
    request_cancel.add_argument("--reason", required=True, help="why the request is closed")
    request_cancel.add_argument("--now", default=None, help="fixed clock as an ISO date-time")
    request_cancel.add_argument("--config", dest="config_path", default=None, help="path to config.yaml")
    request_cancel.add_argument("--base-revision", type=int, default=None, help="compare-and-swap token")
    request_cancel.add_argument("--dry-run", action="store_true", help="plan only; write nothing")

    request_question = request_verbs.add_parser(
        "question", help="the target asks a question; it is relayed and moves no deadline"
    )
    request_question.add_argument("--vault", default=None, help="vault root (default: $VAULT_PATH)")
    request_question.add_argument("--sprint", required=True, help="sprint name")
    request_question.add_argument("--request-id", required=True, help="request id, e.g. jane.doe-R1")
    request_question.add_argument("--question", required=True, help="the question text")
    request_question.add_argument("--actor", default=None, help="Mattermost username of the target")
    request_question.add_argument("--now", default=None, help="fixed clock as an ISO date-time")
    request_question.add_argument("--config", dest="config_path", default=None, help="path to config.yaml")
    request_question.add_argument("--base-revision", type=int, default=None, help="compare-and-swap token")
    request_question.add_argument("--dry-run", action="store_true", help="plan only; send nothing")

    request_status = request_verbs.add_parser(
        "status", help="read one request; cancels the ones the sprint or target invalidated"
    )
    request_status.add_argument("--vault", default=None, help="vault root (default: $VAULT_PATH)")
    request_status.add_argument("--sprint", required=True, help="sprint name")
    request_status.add_argument("--request-id", required=True, help="request id, e.g. jane.doe-R1")
    request_status.add_argument("--actor", default=None, help="Mattermost username of the reader")
    request_status.add_argument("--now", default=None, help="fixed clock as an ISO date-time")
    request_status.add_argument("--config", dest="config_path", default=None, help="path to config.yaml")
    request_status.add_argument("--base-revision", type=int, default=None, help="compare-and-swap token")
    request_status.add_argument("--dry-run", action="store_true", help="plan only; write nothing")

    tasks_group = root.add_parser(
        "tasks", help="scheduler-owned Jira writer for approved Draft tasks"
    )
    tasks_verbs = tasks_group.add_subparsers(dest="verb", required=True)

    tasks_write = tasks_verbs.add_parser(
        "write", help="create, attach, and verify approved tasks exactly once"
    )
    tasks_write.add_argument("--vault", default=None, help="vault root (default: $VAULT_PATH)")
    tasks_write.add_argument(
        "--sprint", default=None, help="registry sprint name or number (or use --all)"
    )
    tasks_write.add_argument(
        "--all",
        dest="all_sprints",
        action="store_true",
        help="one read-only pass over every registered sprint (dry-run smoke)",
    )
    tasks_write.add_argument("--task", dest="task_id", default=None, help="one task id only")
    tasks_write.add_argument(
        "--late", action="store_true", help="flag the write as late manager consent"
    )
    tasks_write.add_argument(
        "--retries",
        type=int,
        default=1,
        help="in-run retries for a transient or unknown failure (default: 1)",
    )
    tasks_write.add_argument(
        "--config", dest="config_path", default=None, help="path to config.yaml"
    )
    tasks_write.add_argument("--dry-run", action="store_true", help="read and plan only; write nothing")

    tasks_post_approve = tasks_verbs.add_parser(
        "post-approve",
        help="admin-only post-approval edit of the summary and the managed block",
    )
    tasks_post_approve.add_argument("--vault", default=None, help="vault root (default: $VAULT_PATH)")
    tasks_post_approve.add_argument("--sprint", required=True, help="registry sprint name or number")
    tasks_post_approve.add_argument("--admin", required=True, help="Mattermost username of the admin")
    tasks_post_approve.add_argument("--task-id", required=True, help="task id, e.g. jane.doe-T1")
    tasks_post_approve.add_argument(
        "--field",
        required=True,
        help="title | cause | proposed_solution | acceptance_criteria | hours_needed",
    )
    tasks_post_approve.add_argument("--value", required=True, help="the new value")
    tasks_post_approve.add_argument("--base-revision", type=int, default=None, help="compare-and-swap token")
    tasks_post_approve.add_argument(
        "--config", dest="config_path", default=None, help="path to config.yaml"
    )
    tasks_post_approve.add_argument("--dry-run", action="store_true", help="plan only; write nothing")

    tasks_cancel = tasks_verbs.add_parser(
        "cancel", help="admin-only post-approval cancellation of a written task"
    )
    tasks_cancel.add_argument("--vault", default=None, help="vault root (default: $VAULT_PATH)")
    tasks_cancel.add_argument("--sprint", required=True, help="registry sprint name or number")
    tasks_cancel.add_argument("--admin", required=True, help="Mattermost username of the admin")
    tasks_cancel.add_argument("--task-id", required=True, help="task id, e.g. jane.doe-T1")
    tasks_cancel.add_argument("--reason", required=True, help="why the task is cancelled")
    tasks_cancel.add_argument("--base-revision", type=int, default=None, help="compare-and-swap token")
    tasks_cancel.add_argument(
        "--config", dest="config_path", default=None, help="path to config.yaml"
    )
    tasks_cancel.add_argument("--dry-run", action="store_true", help="plan only; write nothing")

    tasks_show = tasks_verbs.add_parser(
        "show", help="read every task's Jira write state without writing"
    )
    tasks_show.add_argument("--vault", default=None, help="vault root (default: $VAULT_PATH)")
    tasks_show.add_argument("--sprint", required=True, help="registry sprint name or number")
    tasks_show.add_argument("--actor", default=None, help="Mattermost username of the reader")

    tasks_audit = tasks_verbs.add_parser(
        "audit",
        help="read-only reconciliation of consent, Jira markers, and write state",
    )
    tasks_audit.add_argument("--vault", default=None, help="vault root (default: $VAULT_PATH)")
    tasks_audit.add_argument("--sprint", required=True, help="registry sprint name or number")
    tasks_audit.add_argument("--actor", required=True, help="Mattermost username of the admin")
    tasks_audit.add_argument(
        "--since",
        default=None,
        help="only tasks touched at/after this ISO date or date-time, a Jalali date, or a month-name date",
    )
    tasks_audit.add_argument(
        "--config", dest="config_path", default=None, help="path to config.yaml"
    )

    template = root.add_parser("template", help="admin bulk intake from a pasted sprint template")
    template_verbs = template.add_subparsers(dest="verb", required=True)
    template_ingest = template_verbs.add_parser(
        "ingest", help="acknowledge one template chunk; parse only on the end marker"
    )
    template_ingest.add_argument("--vault", default=None, help="vault root (default: $VAULT_PATH)")
    template_ingest.add_argument("--sprint", required=True, help="sprint name (provisional allowed)")
    template_ingest.add_argument("--admin", required=True, help="Mattermost username of the admin")
    template_ingest.add_argument("--chunk", required=True, help="one chunk of the pasted template")
    template_ingest.add_argument("--dry-run", action="store_true", help="plan only; write nothing")

    template_status = template_verbs.add_parser(
        "status", help="read the buffer and its parsed result without writing"
    )
    template_status.add_argument("--vault", default=None, help="vault root (default: $VAULT_PATH)")
    template_status.add_argument("--sprint", required=True, help="sprint name")

    template_reset = template_verbs.add_parser(
        "reset", help="admin-only discard of a collecting buffer"
    )
    template_reset.add_argument("--vault", default=None, help="vault root (default: $VAULT_PATH)")
    template_reset.add_argument("--sprint", required=True, help="sprint name")
    template_reset.add_argument("--admin", required=True, help="Mattermost username of the admin")
    template_reset.add_argument("--dry-run", action="store_true", help="plan only; write nothing")

    templates_group = root.add_parser(
        "templates", help="validate or migrate the vault artifact contracts (offline)"
    )
    templates_verbs = templates_group.add_subparsers(dest="verb", required=True)

    templates_verify = templates_verbs.add_parser(
        "verify", help="strictly validate the five contracts and every live artifact"
    )
    templates_verify.add_argument("--vault", default=None, help="vault root (default: $VAULT_PATH)")
    templates_verify.add_argument(
        "--all",
        dest="all_artifacts",
        action="store_true",
        help="also validate every live Draft, review, carry, dedup, metrics, snapshot, ledger",
    )
    templates_verify.add_argument(
        "--strict", action="store_true", help="treat every warning as a failure"
    )
    templates_verify.add_argument(
        "--template-dir", default=None, help="the contract directory (default: <vault>/99_Templates)"
    )

    templates_migrate = templates_verbs.add_parser(
        "migrate", help="admin-only explicit migration of an older template_version"
    )
    templates_migrate.add_argument("--vault", default=None, help="vault root (default: $VAULT_PATH)")
    templates_migrate.add_argument(
        "--all",
        dest="all_artifacts",
        action="store_true",
        help="re-verify every live artifact after the migration (default)",
    )
    templates_migrate.add_argument("--actor", required=True, help="Mattermost username of the admin")
    templates_migrate.add_argument(
        "--template-dir", default=None, help="the contract directory (default: <vault>/99_Templates)"
    )
    templates_migrate.add_argument("--dry-run", action="store_true", help="plan only; write nothing")

    pending = root.add_parser("pending", help="read or answer the one open intake question")
    pending_verbs = pending.add_subparsers(dest="verb", required=True)

    pending_show = pending_verbs.add_parser("show", help="read the open question without writing")
    pending_show.add_argument("--vault", default=None, help="vault root (default: $VAULT_PATH)")
    pending_show.add_argument("--sprint", required=True, help="sprint name")
    pending_show.add_argument("--developer", required=True, help="developer whose Draft to read")
    pending_show.add_argument("--actor", default=None, help="Mattermost username of the sender")

    pending_answer = pending_verbs.add_parser("answer", help="answer, propose, or confirm the open question")
    pending_answer.add_argument("--vault", default=None, help="vault root (default: $VAULT_PATH)")
    pending_answer.add_argument("--sprint", required=True, help="sprint name")
    pending_answer.add_argument("--developer", required=True, help="developer whose Draft to change")
    pending_answer.add_argument("--actor", default=None, help="Mattermost username of the sender")
    pending_answer.add_argument("--value", default=None, help="the answer or proposed value")
    pending_answer.add_argument(
        "--confirm",
        action="store_true",
        help="write the value (or the stored proposal) into the task",
    )
    pending_answer.add_argument("--task-id", default=None, help="only answer this task's question")
    pending_answer.add_argument("--base-revision", type=int, default=None, help="compare-and-swap token")
    pending_answer.add_argument("--dry-run", action="store_true", help="plan only; write nothing")

    submit = root.add_parser("submit", help="record readiness; never opens a review batch")
    submit.add_argument("--vault", default=None, help="vault root (default: $VAULT_PATH)")
    submit.add_argument("--sprint", required=True, help="sprint name")
    submit.add_argument("--developer", required=True, help="developer who is submitting")
    submit.add_argument("--actor", default=None, help="Mattermost username of the sender")
    submit.add_argument("--base-revision", type=int, default=None, help="compare-and-swap token")
    submit.add_argument("--dry-run", action="store_true", help="plan only; write nothing")

    review = root.add_parser("review", help="manager review batches, the report, and consent")
    review_verbs = review.add_subparsers(dest="verb", required=True)

    review_open = review_verbs.add_parser(
        "open", help="evaluate the readiness gate and send the primary or supplemental report"
    )
    review_open.add_argument("--vault", default=None, help="vault root (default: $VAULT_PATH)")
    review_open.add_argument("--sprint", required=True, help="sprint name or number")
    review_open.add_argument(
        "--actor", "--admin", dest="actor", default=None, help="Mattermost username of the admin"
    )
    review_open.add_argument(
        "--developer", default=None, help="open a supplemental batch for one developer"
    )
    review_open.add_argument(
        "--kind",
        default="primary",
        help="primary (the sprint-start report) or adhoc (one developer's mid-sprint batch)",
    )
    review_open.add_argument("--now", default=None, help="fixed clock as an ISO date-time")
    review_open.add_argument(
        "--send", dest="send", action="store_true", default=True, help="post the report (default)"
    )
    review_open.add_argument(
        "--no-send", dest="send", action="store_false", help="store the report without posting"
    )
    review_open.add_argument("--config", dest="config_path", default=None, help="path to config.yaml")
    review_open.add_argument("--dry-run", action="store_true", help="plan only; write and send nothing")

    review_accept = review_verbs.add_parser(
        "accept", help="admin-only consent for one developer's open batch"
    )
    review_accept.add_argument("--vault", default=None, help="vault root (default: $VAULT_PATH)")
    review_accept.add_argument("--sprint", required=True, help="sprint name or number")
    review_accept.add_argument("--admin", required=True, help="Mattermost username of the admin")
    review_accept.add_argument("--developer", required=True, help="developer whose batch is accepted")
    review_accept.add_argument("--base-revision", type=int, default=None, help="compare-and-swap token")
    review_accept.add_argument("--now", default=None, help="fixed clock as an ISO date-time")
    review_accept.add_argument("--config", dest="config_path", default=None, help="path to config.yaml")
    review_accept.add_argument("--dry-run", action="store_true", help="plan only; write nothing")

    review_edit = review_verbs.add_parser(
        "edit", help="admin-only content edit with a re-hash and a developer diff"
    )
    review_edit.add_argument("--vault", default=None, help="vault root (default: $VAULT_PATH)")
    review_edit.add_argument("--sprint", required=True, help="sprint name or number")
    review_edit.add_argument("--admin", required=True, help="Mattermost username of the admin")
    review_edit.add_argument("--task-id", required=True, help="task id, e.g. jane.doe-T1")
    review_edit.add_argument(
        "--field",
        required=True,
        help="title | cause | proposed_solution | acceptance_criteria | hours_needed",
    )
    review_edit.add_argument("--value", required=True, help="the new value")
    review_edit.add_argument("--base-revision", type=int, default=None, help="compare-and-swap token")
    review_edit.add_argument("--now", default=None, help="fixed clock as an ISO date-time")
    review_edit.add_argument("--config", dest="config_path", default=None, help="path to config.yaml")
    review_edit.add_argument("--dry-run", action="store_true", help="plan only; write nothing")

    review_send_back = review_verbs.add_parser(
        "send-back", help="admin-only whole-batch refinement with a note and round"
    )
    review_send_back.add_argument("--vault", default=None, help="vault root (default: $VAULT_PATH)")
    review_send_back.add_argument("--sprint", required=True, help="sprint name or number")
    review_send_back.add_argument("--admin", required=True, help="Mattermost username of the admin")
    review_send_back.add_argument("--developer", required=True, help="developer whose batch is sent back")
    review_send_back.add_argument("--note", required=True, help="what the developer must refine")
    review_send_back.add_argument("--base-revision", type=int, default=None, help="compare-and-swap token")
    review_send_back.add_argument("--now", default=None, help="fixed clock as an ISO date-time")
    review_send_back.add_argument("--config", dest="config_path", default=None, help="path to config.yaml")
    review_send_back.add_argument("--dry-run", action="store_true", help="plan only; write nothing")

    review_cancel_task = review_verbs.add_parser(
        "cancel-task", help="admin-only withdrawal of one task from the open batch"
    )
    review_cancel_task.add_argument("--vault", default=None, help="vault root (default: $VAULT_PATH)")
    review_cancel_task.add_argument("--sprint", required=True, help="sprint name or number")
    review_cancel_task.add_argument("--admin", required=True, help="Mattermost username of the admin")
    review_cancel_task.add_argument("--task-id", required=True, help="task id, e.g. jane.doe-T1")
    review_cancel_task.add_argument("--reason", required=True, help="why the task is withdrawn")
    review_cancel_task.add_argument("--base-revision", type=int, default=None, help="compare-and-swap token")
    review_cancel_task.add_argument("--now", default=None, help="fixed clock as an ISO date-time")
    review_cancel_task.add_argument("--config", dest="config_path", default=None, help="path to config.yaml")
    review_cancel_task.add_argument("--dry-run", action="store_true", help="plan only; write nothing")

    review_expire = review_verbs.add_parser(
        "expire", help="scheduler-owned close-time expiry of every undecided batch"
    )
    review_expire.add_argument("--vault", default=None, help="vault root (default: $VAULT_PATH)")
    review_expire.add_argument("--sprint", required=True, help="sprint name or number")
    review_expire.add_argument("--now", default=None, help="fixed clock as an ISO date-time")
    review_expire.add_argument("--config", dest="config_path", default=None, help="path to config.yaml")
    review_expire.add_argument("--dry-run", action="store_true", help="plan only; write nothing")

    review_accept_all = review_verbs.add_parser(
        "accept-all", help="admin-only consent for every open batch in the sprint"
    )
    review_accept_all.add_argument("--vault", default=None, help="vault root (default: $VAULT_PATH)")
    review_accept_all.add_argument("--sprint", required=True, help="sprint name or number")
    review_accept_all.add_argument("--admin", required=True, help="Mattermost username of the admin")
    review_accept_all.add_argument("--now", default=None, help="fixed clock as an ISO date-time")
    review_accept_all.add_argument("--config", dest="config_path", default=None, help="path to config.yaml")
    review_accept_all.add_argument("--dry-run", action="store_true", help="plan only; write nothing")

    review_show = review_verbs.add_parser("show", help="read the review record and readiness")
    review_show.add_argument("--vault", default=None, help="vault root (default: $VAULT_PATH)")
    review_show.add_argument("--sprint", required=True, help="sprint name or number")
    review_show.add_argument("--developer", default=None, help="show one developer only")
    review_show.add_argument("--actor", default=None, help="Mattermost username of the reader")
    review_show.add_argument("--now", default=None, help="fixed clock as an ISO date-time")

    review_status = review_verbs.add_parser("status", help="read batch and exception counts")
    review_status.add_argument("--vault", default=None, help="vault root (default: $VAULT_PATH)")
    review_status.add_argument("--sprint", required=True, help="sprint name or number")
    review_status.add_argument("--actor", default=None, help="Mattermost username of the reader")
    review_status.add_argument("--now", default=None, help="fixed clock as an ISO date-time")

    review_exempt = review_verbs.add_parser(
        "exempt", help="admin-only exemption from the review gate, with a reason"
    )
    review_exempt.add_argument("--vault", default=None, help="vault root (default: $VAULT_PATH)")
    review_exempt.add_argument("--sprint", required=True, help="sprint name or number")
    review_exempt.add_argument("--admin", required=True, help="Mattermost username of the admin")
    review_exempt.add_argument("--developer", required=True, help="developer to exempt")
    review_exempt.add_argument("--reason", required=True, help="why the developer is exempt")
    review_exempt.add_argument("--dry-run", action="store_true", help="plan only; write nothing")

    scheduler = root.add_parser(
        "scheduler", help="the global reminder sweep and its notification ledger"
    )
    scheduler_verbs = scheduler.add_subparsers(dest="verb", required=True)

    scheduler_sweep = scheduler_verbs.add_parser(
        "sweep", help="send due reminders and record them in the per-sprint ledger"
    )
    scheduler_sweep.add_argument("--vault", default=None, help="vault root (default: $VAULT_PATH)")
    scheduler_sweep.add_argument("--now", default=None, help="fixed clock as an ISO date-time")
    scheduler_sweep.add_argument("--config", dest="config_path", default=None, help="path to config.yaml")
    scheduler_sweep.add_argument("--dry-run", action="store_true", help="plan only; send and write nothing")

    scheduler_tick = scheduler_verbs.add_parser(
        "tick", help="run the 00:05 lifecycle tick: registry, carry, Jira, writer, import, announcement, commit"
    )
    scheduler_tick.add_argument("--vault", default=None, help="vault root (default: $VAULT_PATH)")
    scheduler_tick.add_argument("--now", default=None, help="fixed clock as an ISO date-time")
    scheduler_tick.add_argument("--config", dest="config_path", default=None, help="path to config.yaml")
    scheduler_tick.add_argument("--registry", default=None, help="path to sprint-registry.yaml")
    scheduler_tick.add_argument("--dry-run", action="store_true", help="plan only; write and send nothing")

    scheduler_catch_up = scheduler_verbs.add_parser(
        "catch-up", help="run one tick when the last tick is over 25 hours old"
    )
    scheduler_catch_up.add_argument("--vault", default=None, help="vault root (default: $VAULT_PATH)")
    scheduler_catch_up.add_argument("--now", default=None, help="fixed clock as an ISO date-time")
    scheduler_catch_up.add_argument("--config", dest="config_path", default=None, help="path to config.yaml")
    scheduler_catch_up.add_argument("--registry", default=None, help="path to sprint-registry.yaml")
    scheduler_catch_up.add_argument(
        "--reason", default=None, help="startup | sweep (sweep only catches up a due planned sprint)"
    )
    scheduler_catch_up.add_argument("--dry-run", action="store_true", help="plan only; write and send nothing")

    scheduler_status = scheduler_verbs.add_parser(
        "status", help="read the feature mode, tick state, and every notification ledger"
    )
    scheduler_status.add_argument("--vault", default=None, help="vault root (default: $VAULT_PATH)")
    scheduler_status.add_argument("--config", dest="config_path", default=None, help="path to config.yaml")

    carry = root.add_parser(
        "carry", help="open the carry-over review, collect replies, and record proposals"
    )
    carry_verbs = carry.add_subparsers(dest="verb", required=True)

    carry_open = carry_verbs.add_parser(
        "open", help="open the closing sprint review and send the management report"
    )
    carry_open.add_argument("--vault", default=None, help="vault root (default: $VAULT_PATH)")
    carry_open.add_argument("--sprint", required=True, help="registry sprint name or number")
    carry_open.add_argument(
        "--actor", "--admin", dest="actor", default=None, help="Mattermost username of the actor"
    )
    carry_open.add_argument("--now", default=None, help="fixed clock as an ISO date-time")
    carry_open.add_argument(
        "--send", dest="send", action="store_true", default=True, help="post the report (default)"
    )
    carry_open.add_argument(
        "--no-send", dest="send", action="store_false", help="store the report without posting"
    )
    carry_open.add_argument("--config", dest="config_path", default=None, help="path to config.yaml")
    carry_open.add_argument("--dry-run", action="store_true", help="plan only; write and send nothing")

    carry_collect = carry_verbs.add_parser(
        "collect", help="parse and record one developer's carry-over reply"
    )
    carry_collect.add_argument("--vault", default=None, help="vault root (default: $VAULT_PATH)")
    carry_collect.add_argument("--sprint", required=True, help="registry sprint name or number")
    carry_collect.add_argument("--developer", required=True, help="developer answering the review")
    carry_collect.add_argument("--reply", required=True, help="the developer's reply text")
    carry_collect.add_argument(
        "--confirm",
        action="store_true",
        help="confirm a parsed reduced or extend proposal (required before recording)",
    )
    carry_collect.add_argument("--actor", default=None, help="Mattermost username of the sender")
    carry_collect.add_argument("--now", default=None, help="fixed clock as an ISO date-time")
    carry_collect.add_argument("--config", dest="config_path", default=None, help="path to config.yaml")
    carry_collect.add_argument("--dry-run", action="store_true", help="plan only; write nothing")

    carry_propose = carry_verbs.add_parser(
        "propose", help="admin-only proposal for an absent developer"
    )
    carry_propose.add_argument("--vault", default=None, help="vault root (default: $VAULT_PATH)")
    carry_propose.add_argument("--sprint", required=True, help="registry sprint name or number")
    carry_propose.add_argument("--admin", required=True, help="Mattermost username of the admin")
    carry_propose.add_argument("--developer", required=True, help="developer the proposal is for")
    carry_propose.add_argument("--task-id", required=True, help="task id, e.g. jane.doe-T3")
    carry_propose.add_argument(
        "--kind", required=True, help="valid | reduced | extend | blocked | scope_changed"
    )
    carry_propose.add_argument(
        "--hours", default=None, help="hours (or a day form) for reduced or extend"
    )
    carry_propose.add_argument(
        "--note", default=None, help="the blocked reason or the scope note"
    )
    carry_propose.add_argument("--now", default=None, help="fixed clock as an ISO date-time")
    carry_propose.add_argument("--config", dest="config_path", default=None, help="path to config.yaml")
    carry_propose.add_argument("--dry-run", action="store_true", help="plan only; write nothing")

    carry_status = carry_verbs.add_parser(
        "status", help="read the carry-over record, proposals, and unclarified tasks"
    )
    carry_status.add_argument("--vault", default=None, help="vault root (default: $VAULT_PATH)")
    carry_status.add_argument("--sprint", required=True, help="registry sprint name or number")
    carry_status.add_argument("--actor", default=None, help="Mattermost username of the reader")
    carry_status.add_argument("--now", default=None, help="fixed clock as an ISO date-time")
    carry_status.add_argument("--config", dest="config_path", default=None, help="path to config.yaml")

    carry_decide = carry_verbs.add_parser(
        "decide", help="admin-only per-task carry-over decision"
    )
    carry_decide.add_argument("--vault", default=None, help="vault root (default: $VAULT_PATH)")
    carry_decide.add_argument("--sprint", required=True, help="registry sprint name or number")
    carry_decide.add_argument("--admin", required=True, help="Mattermost username of the admin")
    carry_decide.add_argument("--task-id", required=True, help="task id, e.g. jane.doe-T3")
    carry_decide.add_argument(
        "--decision", required=True, help="approve | modify | reject | cancel"
    )
    carry_decide.add_argument(
        "--hours", default=None, help="hours (or a day form) for modify"
    )
    carry_decide.add_argument("--reason", default=None, help="the reject or cancel reason")
    carry_decide.add_argument(
        "--base-revision", default=None, help="the proposal_version this decision is based on"
    )
    carry_decide.add_argument("--now", default=None, help="fixed clock as an ISO date-time")
    carry_decide.add_argument("--config", dest="config_path", default=None, help="path to config.yaml")
    carry_decide.add_argument("--dry-run", action="store_true", help="plan only; write nothing")

    carry_apply = carry_verbs.add_parser(
        "apply", help="apply approved carry-over estimates to Jira"
    )
    carry_apply.add_argument("--vault", default=None, help="vault root (default: $VAULT_PATH)")
    carry_apply.add_argument("--sprint", required=True, help="registry sprint name or number")
    carry_apply.add_argument("--actor", required=True, help="Mattermost username of the admin")
    carry_apply.add_argument("--task-id", default=None, help="apply only this task")
    carry_apply.add_argument("--now", default=None, help="fixed clock as an ISO date-time")
    carry_apply.add_argument("--config", dest="config_path", default=None, help="path to config.yaml")
    carry_apply.add_argument("--dry-run", action="store_true", help="plan only; write nothing")

    carry_import = carry_verbs.add_parser(
        "import", help="import carried tasks into the successor sprint's Drafts"
    )
    carry_import.add_argument("--vault", default=None, help="vault root (default: $VAULT_PATH)")
    carry_import.add_argument("--sprint", required=True, help="registry sprint name or number")
    carry_import.add_argument("--successor", default=None, help="successor sprint name or number")
    carry_import.add_argument("--actor", default="agent", help="Mattermost username of the actor")
    carry_import.add_argument("--now", default=None, help="fixed clock as an ISO date-time")
    carry_import.add_argument("--config", dest="config_path", default=None, help="path to config.yaml")
    carry_import.add_argument("--dry-run", action="store_true", help="plan only; write nothing")

    my = root.add_parser("my", help="read your own private process record")
    my_verbs = my.add_subparsers(dest="verb", required=True)

    my_metrics = my_verbs.add_parser(
        "metrics", help="your own counters, recent sprints, and recorded faults"
    )
    my_metrics.add_argument("--vault", default=None, help="vault root (default: $VAULT_PATH)")
    my_metrics.add_argument("--actor", required=True, help="Mattermost username of the caller")
    my_metrics.add_argument(
        "--developer", default=None, help="must be the caller; another user needs metrics show"
    )
    my_metrics.add_argument(
        "--last", type=int, default=3, help="how many previous sprints to include (default: 3)"
    )
    my_metrics.add_argument("--sprint", default=None, help="read one specific sprint")
    my_metrics.add_argument(
        "--json", dest="as_json", action="store_true", help="include the raw event list"
    )

    metrics_group = root.add_parser(
        "metrics", help="scheduler-owned replay and admin-only per-user view"
    )
    metrics_verbs = metrics_group.add_subparsers(dest="verb", required=True)

    metrics_sync = metrics_verbs.add_parser(
        "sync", help="replay missing metrics events from audits and records exactly once"
    )
    metrics_sync.add_argument("--vault", default=None, help="vault root (default: $VAULT_PATH)")
    metrics_sync.add_argument("--sprint", default=None, help="one sprint name; default all")
    metrics_sync.add_argument(
        "--actor", default="scheduler", help="scheduler or an admin (default: scheduler)"
    )
    metrics_sync.add_argument("--dry-run", action="store_true", help="plan only; write nothing")

    metrics_show = metrics_verbs.add_parser(
        "show", help="admin-only view of one developer's metrics log"
    )
    metrics_show.add_argument("--vault", default=None, help="vault root (default: $VAULT_PATH)")
    metrics_show.add_argument("--user", required=True, help="Mattermost username to read")
    metrics_show.add_argument("--actor", required=True, help="Mattermost username of the admin")
    metrics_show.add_argument("--sprint", default=None, help="read one sprint")
    metrics_show.add_argument(
        "--last", type=int, default=3, help="how many recent sprints to include (default: 3)"
    )
    metrics_show.add_argument(
        "--json", dest="as_json", action="store_true", help="include the raw event list"
    )

    metrics_snapshot = metrics_verbs.add_parser(
        "snapshot", help="write the immutable close snapshot once (scheduler-owned)"
    )
    metrics_snapshot.add_argument("--vault", default=None, help="vault root (default: $VAULT_PATH)")
    metrics_snapshot.add_argument("--sprint", required=True, help="sprint name or number")
    metrics_snapshot.add_argument(
        "--actor", default="scheduler", help="scheduler or an admin (default: scheduler)"
    )
    metrics_snapshot.add_argument("--now", default=None, help="fixed clock as an ISO date-time")
    metrics_snapshot.add_argument("--dry-run", action="store_true", help="plan only; write nothing")

    metrics_user = metrics_verbs.add_parser(
        "user", help="admin-only view of one developer's snapshot-backed counters"
    )
    metrics_user.add_argument("--vault", default=None, help="vault root (default: $VAULT_PATH)")
    metrics_user.add_argument("--user", required=True, help="Mattermost username to read")
    metrics_user.add_argument("--actor", required=True, help="Mattermost username of the admin")
    metrics_user.add_argument("--sprint", default=None, help="read one sprint")
    metrics_user.add_argument(
        "--last", type=int, default=3, help="how many recent sprints to include (default: 3)"
    )
    metrics_user.add_argument(
        "--json", dest="as_json", action="store_true", help="include the raw event list"
    )

    metrics_sprint = metrics_verbs.add_parser(
        "sprint", help="admin-only team counters for one sprint"
    )
    metrics_sprint.add_argument("--vault", default=None, help="vault root (default: $VAULT_PATH)")
    metrics_sprint.add_argument("--sprint", default=None, help="sprint name or number")
    metrics_sprint.add_argument("--actor", required=True, help="Mattermost username of the admin")

    metrics_team = metrics_verbs.add_parser(
        "team", help="admin-only team totals and developer rows for one sprint"
    )
    metrics_team.add_argument("--vault", default=None, help="vault root (default: $VAULT_PATH)")
    metrics_team.add_argument("--sprint", default=None, help="sprint name or number")
    metrics_team.add_argument("--actor", required=True, help="Mattermost username of the admin")

    metrics_daily = metrics_verbs.add_parser(
        "daily", help="admin-only daily-report section: totals, 48h deltas, crossed rows"
    )
    metrics_daily.add_argument("--vault", default=None, help="vault root (default: $VAULT_PATH)")
    metrics_daily.add_argument("--sprint", default=None, help="sprint name or number")
    metrics_daily.add_argument("--actor", required=True, help="Mattermost username of the admin")
    metrics_daily.add_argument("--now", default=None, help="fixed clock as an ISO date-time")

    metrics_prune = metrics_verbs.add_parser(
        "prune", help="retention: keep the current plus the last N closed sprints"
    )
    metrics_prune.add_argument("--vault", default=None, help="vault root (default: $VAULT_PATH)")
    metrics_prune.add_argument(
        "--actor", default="scheduler", help="scheduler or an admin (default: scheduler)"
    )
    metrics_prune.add_argument("--now", default=None, help="fixed clock as an ISO date-time")
    metrics_prune.add_argument(
        "--apply", action="store_true", help="write the prune; without it this is a dry run"
    )
    metrics_prune.add_argument(
        "--retention", type=int, default=None, help="closed sprints to keep (default: config 12)"
    )
    metrics_prune.add_argument("--dry-run", action="store_true", help="plan only; write nothing")

    metrics_digest = metrics_verbs.add_parser(
        "digest", help="publish the town-square team-totals digest; loud on failure"
    )
    metrics_digest.add_argument("--vault", default=None, help="vault root (default: $VAULT_PATH)")
    metrics_digest.add_argument("--sprint", default=None, help="sprint name or number")
    metrics_digest.add_argument(
        "--actor", default="scheduler", help="scheduler or an admin (default: scheduler)"
    )
    metrics_digest.add_argument("--now", default=None, help="fixed clock as an ISO date-time")
    metrics_digest.add_argument("--dry-run", action="store_true", help="plan only; send nothing")

    faults_group = root.add_parser(
        "faults", help="admin-only fault proposals, consent, and correction"
    )
    faults_verbs = faults_group.add_subparsers(dest="verb", required=True)

    faults_propose = faults_verbs.add_parser(
        "propose", help="detect repeated patterns and propose them privately to admins"
    )
    faults_propose.add_argument("--vault", default=None, help="vault root (default: $VAULT_PATH)")
    faults_propose.add_argument("--sprint", required=True, help="reporting sprint name or number")
    faults_propose.add_argument(
        "--actor", default="scheduler", help="scheduler, agent, or an admin (default: scheduler)"
    )
    faults_propose.add_argument("--now", default=None, help="fixed clock as an ISO date-time")
    faults_propose.add_argument("--dry-run", action="store_true", help="plan only; write nothing")

    faults_pending = faults_verbs.add_parser(
        "pending", help="admin-only list of open proposal, severity, evidence count, deadline"
    )
    faults_pending.add_argument("--vault", default=None, help="vault root (default: $VAULT_PATH)")
    faults_pending.add_argument("--actor", required=True, help="Mattermost username of the admin")
    faults_pending.add_argument("--now", default=None, help="fixed clock as an ISO date-time")

    faults_decide = faults_verbs.add_parser(
        "decide", help="admin-only record or dismiss decision; first decision wins"
    )
    faults_decide.add_argument("--vault", default=None, help="vault root (default: $VAULT_PATH)")
    faults_decide.add_argument("--proposal", required=True, help="proposal id")
    faults_decide.add_argument(
        "--decision", required=True, choices=("record", "dismiss"), help="record or dismiss"
    )
    faults_decide.add_argument("--severity", default=None, help="low | medium | high (default: derived)")
    faults_decide.add_argument(
        "--reason-code",
        dest="reason_code",
        default=None,
        help="not_a_fault | insufficient_evidence | already_addressed | manager_discretion",
    )
    faults_decide.add_argument("--actor", required=True, help="Mattermost username of the admin")
    faults_decide.add_argument("--now", default=None, help="fixed clock as an ISO date-time")
    faults_decide.add_argument("--dry-run", action="store_true", help="plan only; write nothing")

    faults_correct = faults_verbs.add_parser(
        "correct", help="admin-only appeal decision: correct the severity or retract"
    )
    faults_correct.add_argument("--vault", default=None, help="vault root (default: $VAULT_PATH)")
    faults_correct.add_argument("--proposal", required=True, help="proposal id")
    faults_correct.add_argument("--severity", default=None, help="low | medium | high")
    faults_correct.add_argument("--retract", action="store_true", help="void the recorded fault")
    faults_correct.add_argument(
        "--reason-code",
        dest="reason_code",
        default=None,
        help="not_a_fault | insufficient_evidence | already_addressed | manager_discretion",
    )
    faults_correct.add_argument("--actor", required=True, help="Mattermost username of the admin")
    faults_correct.add_argument("--now", default=None, help="fixed clock as an ISO date-time")
    faults_correct.add_argument("--dry-run", action="store_true", help="plan only; write nothing")

    if skill is not None:
        _restrict_parser(parser, _allowed_commands(skill))
    return parser


def _allowed_commands(skill: str) -> set[str]:
    from .entrypoint import commands_for_skill

    return set(commands_for_skill(skill))


def dispatch(args: argparse.Namespace) -> envelope.Envelope:
    vault = paths.resolve_vault(args.vault)
    if hasattr(args, "actor"):
        # Bind the command's actor to the gateway-authenticated sender before
        # any command sees it. Hermes sets HERMES_SESSION_USER_NAME for every
        # chat turn; a scheduled run has none and keeps its explicit actor.
        args.actor = rbac.bind_actor(args.actor)
    from tasklib import feature as feature_engine

    feature_engine.install_transport_guard(vault)

    if args.group == "whoami":
        return identity_commands.whoami(vault)
    if args.group == "admin" and args.verb == "whoami":
        return identity_commands.whoami(vault)

    if args.group == "config" and args.verb == "check":
        return config_commands.check(
            vault,
            config_path=args.config_path,
            as_json=args.as_json,
        )

    if args.group == "cron" and args.verb == "reconcile":
        return cron_commands.reconcile(
            vault,
            config_path=args.config_path,
            dry_run=args.dry_run,
            model=args.model,
        )

    if args.group == "feature" and args.verb == "show":
        return feature_commands.show(vault)

    if args.group == "feature" and args.verb == "guard":
        return feature_commands.guard(vault, sprint=args.sprint)

    if args.group == "feature" and args.verb == "mode":
        return feature_commands.mode(
            vault,
            mode=args.mode,
            actor=args.actor,
            reason=args.reason,
            cutover_sprint_number=args.cutover_sprint_number,
            dry_run=args.dry_run,
        )

    if args.group == "draft" and args.verb == "init":
        return draft_commands.init(
            vault,
            sprint=args.sprint,
            actor=args.actor,
            developer=args.developer,
            display_name=args.display_name,
            provisional=args.provisional,
            base_revision=args.base_revision,
            dry_run=args.dry_run,
        )

    if args.group == "draft" and args.verb == "show":
        return draft_commands.show(
            vault,
            sprint=args.sprint,
            actor=args.actor,
            developer=args.developer,
        )

    if args.group == "draft" and args.verb == "validate":
        return draft_commands.validate(
            vault,
            sprint=args.sprint,
            actor=args.actor,
            developer=args.developer,
        )

    if args.group == "capacity" and args.verb == "compute":
        return capacity_commands.compute(
            vault,
            sprint=args.sprint,
            developer=args.developer,
            actor=args.actor,
            today=args.today,
            timezone_name=args.timezone_name,
            config_path=args.config_path,
            base_revision=args.base_revision,
            dry_run=args.dry_run,
        )

    if args.group == "capacity" and args.verb == "declare":
        return capacity_commands.declare(
            vault,
            sprint=args.sprint,
            developer=args.developer,
            date_value=args.date_value,
            actor=args.actor,
            hours=args.hours,
            kind=args.kind,
            reason=args.reason,
            config_path=args.config_path,
            base_revision=args.base_revision,
            dry_run=args.dry_run,
        )

    if args.group == "capacity" and args.verb == "remove":
        return capacity_commands.remove(
            vault,
            sprint=args.sprint,
            developer=args.developer,
            date_value=args.date_value,
            actor=args.actor,
            config_path=args.config_path,
            base_revision=args.base_revision,
            dry_run=args.dry_run,
        )

    if args.group == "capacity" and args.verb == "holiday":
        return capacity_commands.holiday_add(
            vault,
            sprint=args.sprint,
            actor=args.actor,
            date_value=args.date_value,
            hours=args.hours,
            reason=args.reason,
            today=args.today,
            config_path=args.config_path,
            dry_run=args.dry_run,
        )

    if args.group == "consent" and args.verb == "overload":
        return consent_commands.overload(
            vault,
            sprint=args.sprint,
            developer=args.developer,
            actor=args.actor,
            note=args.note,
            base_revision=args.base_revision,
            dry_run=args.dry_run,
        )

    if args.group == "plan" and args.verb == "show":
        return plan_commands.show(
            vault,
            sprint=args.sprint,
            actor=args.actor,
            developer=args.developer,
        )

    if args.group == "plan" and args.verb == "check":
        return plan_commands.check(
            vault,
            sprint=args.sprint,
            actor=args.actor,
            developer=args.developer,
        )

    if args.group == "dedup" and args.verb == "search":
        return dedup_commands.search(
            vault,
            sprint=args.sprint,
            developer=args.developer,
            task_id=args.task_id,
            actor=args.actor,
            base_revision=args.base_revision,
            dry_run=args.dry_run,
            config_path=args.config_path,
        )

    if args.group == "dedup" and args.verb == "resolve":
        return dedup_commands.resolve(
            vault,
            sprint=args.sprint,
            developer=args.developer,
            task_id=args.task_id,
            choice=args.choice,
            key=args.key,
            rationale=args.rationale,
            actor=args.actor,
            base_revision=args.base_revision,
            dry_run=args.dry_run,
            config_path=args.config_path,
        )

    if args.group == "dedup" and args.verb == "escalate":
        return dedup_commands.escalate(
            vault,
            sprint=args.sprint,
            developer=args.developer,
            task_id=args.task_id,
            reason=args.reason,
            actor=args.actor,
            base_revision=args.base_revision,
            dry_run=args.dry_run,
        )

    if args.group == "dedup" and args.verb == "decide":
        return dedup_commands.decide(
            vault,
            sprint=args.sprint,
            admin=args.admin,
            task_id=args.task_id,
            choice=args.choice,
            key=args.key,
            override=args.override,
            rationale=args.rationale,
            base_revision=args.base_revision,
            dry_run=args.dry_run,
            config_path=args.config_path,
        )

    if args.group == "dedup" and args.verb == "show":
        return dedup_commands.show(
            vault,
            sprint=args.sprint,
            developer=args.developer,
            task_id=args.task_id,
            actor=args.actor,
        )

    if args.group == "task" and args.verb == "add":
        return task_commands.add(
            vault,
            sprint=args.sprint,
            developer=args.developer,
            actor=args.actor,
            title=args.title,
            cause=args.cause,
            proposed_solution=args.proposed_solution,
            criteria=args.criteria,
            hours=args.hours,
            assignee=args.assignee,
            provisional=args.provisional,
            base_revision=args.base_revision,
            dry_run=args.dry_run,
        )

    if args.group == "task" and args.verb == "assign":
        return task_commands.assign(
            vault,
            sprint=args.sprint,
            admin=args.admin,
            assignee=args.assignee,
            title=args.title,
            cause=args.cause,
            proposed_solution=args.proposed_solution,
            criteria=args.criteria,
            hours=args.hours,
            now_value=args.now,
            send=args.send,
            base_revision=args.base_revision,
            dry_run=args.dry_run,
        )

    if args.group == "task" and args.verb == "list":
        return task_commands.list_tasks(
            vault,
            sprint=args.sprint,
            developer=args.developer,
            actor=args.actor,
        )

    if args.group == "task" and args.verb == "edit":
        return task_commands.edit(
            vault,
            sprint=args.sprint,
            developer=args.developer,
            task_id=args.task_id,
            field=args.field,
            value=args.value,
            actor=args.actor,
            base_revision=args.base_revision,
            dry_run=args.dry_run,
        )

    if args.group == "task" and args.verb == "cancel":
        return task_commands.cancel(
            vault,
            sprint=args.sprint,
            developer=args.developer,
            task_id=args.task_id,
            reason=args.reason,
            actor=args.actor,
            base_revision=args.base_revision,
            dry_run=args.dry_run,
        )

    if args.group == "task" and args.verb == "confirm":
        return task_commands.confirm(
            vault,
            sprint=args.sprint,
            developer=args.developer,
            task_id=args.task_id,
            actor=args.actor,
            base_revision=args.base_revision,
            dry_run=args.dry_run,
        )

    if args.group == "task" and args.verb == "request-change":
        return task_commands.request_change(
            vault,
            sprint=args.sprint,
            developer=args.developer,
            task_id=args.task_id,
            note=args.note,
            actor=args.actor,
            base_revision=args.base_revision,
            dry_run=args.dry_run,
        )

    if args.group == "task" and args.verb == "decline":
        return task_commands.decline(
            vault,
            sprint=args.sprint,
            developer=args.developer,
            task_id=args.task_id,
            reason=args.reason,
            actor=args.actor,
            base_revision=args.base_revision,
            dry_run=args.dry_run,
        )

    if args.group == "adhoc" and args.verb == "request":
        return adhoc_commands.request(
            vault,
            sprint=args.sprint,
            developer=args.developer,
            actor=args.actor,
            title=args.title,
            cause=args.cause,
            proposed_solution=args.proposed_solution,
            criteria=args.criteria,
            hours=args.hours,
            now_value=args.now,
            send=args.send,
            base_revision=args.base_revision,
            dry_run=args.dry_run,
            config_path=args.config_path,
        )

    if args.group == "request" and args.verb == "create":
        return peer_commands.create(
            vault,
            sprint=args.sprint,
            developer=args.developer,
            target=args.target,
            actor=args.actor,
            title=args.title,
            cause=args.cause,
            proposed_solution=args.proposed_solution,
            criteria=args.criteria,
            hours=args.hours,
            dedup_choice=args.dedup_choice,
            now_value=args.now,
            config_path=args.config_path,
            base_revision=args.base_revision,
            dry_run=args.dry_run,
        )

    if args.group == "request" and args.verb == "accept":
        return peer_commands.accept(
            vault,
            sprint=args.sprint,
            request_id=args.request_id,
            actor=args.actor,
            now_value=args.now,
            config_path=args.config_path,
            base_revision=args.base_revision,
            dry_run=args.dry_run,
        )

    if args.group == "request" and args.verb == "counter":
        return peer_commands.counter(
            vault,
            sprint=args.sprint,
            request_id=args.request_id,
            actor=args.actor,
            hours=args.hours,
            scope_note=args.scope_note,
            now_value=args.now,
            config_path=args.config_path,
            base_revision=args.base_revision,
            dry_run=args.dry_run,
        )

    if args.group == "request" and args.verb == "accept-counter":
        return peer_commands.accept_counter(
            vault,
            sprint=args.sprint,
            request_id=args.request_id,
            actor=args.actor,
            now_value=args.now,
            config_path=args.config_path,
            base_revision=args.base_revision,
            dry_run=args.dry_run,
        )

    if args.group == "request" and args.verb == "decline":
        return peer_commands.decline(
            vault,
            sprint=args.sprint,
            request_id=args.request_id,
            actor=args.actor,
            reason_code=args.reason_code,
            note=args.note,
            now_value=args.now,
            config_path=args.config_path,
            base_revision=args.base_revision,
            dry_run=args.dry_run,
        )

    if args.group == "request" and args.verb == "contest":
        return peer_commands.contest(
            vault,
            sprint=args.sprint,
            request_id=args.request_id,
            actor=args.actor,
            reason=args.reason,
            now_value=args.now,
            config_path=args.config_path,
            base_revision=args.base_revision,
            dry_run=args.dry_run,
        )

    if args.group == "request" and args.verb == "uphold":
        return peer_commands.uphold(
            vault,
            sprint=args.sprint,
            admin=args.admin,
            request_id=args.request_id,
            reason=args.reason,
            now_value=args.now,
            config_path=args.config_path,
            base_revision=args.base_revision,
            dry_run=args.dry_run,
        )

    if args.group == "request" and args.verb == "withdraw":
        return peer_commands.withdraw(
            vault,
            sprint=args.sprint,
            request_id=args.request_id,
            actor=args.actor,
            reason=args.reason,
            now_value=args.now,
            config_path=args.config_path,
            base_revision=args.base_revision,
            dry_run=args.dry_run,
        )

    if args.group == "request" and args.verb == "override":
        return peer_commands.override(
            vault,
            sprint=args.sprint,
            admin=args.admin,
            request_id=args.request_id,
            reason=args.reason,
            now_value=args.now,
            config_path=args.config_path,
            base_revision=args.base_revision,
            dry_run=args.dry_run,
        )

    if args.group == "request" and args.verb == "extend":
        return peer_commands.extend(
            vault,
            sprint=args.sprint,
            admin=args.admin,
            request_id=args.request_id,
            now_value=args.now,
            config_path=args.config_path,
            base_revision=args.base_revision,
            dry_run=args.dry_run,
        )

    if args.group == "request" and args.verb == "cancel":
        return peer_commands.cancel(
            vault,
            sprint=args.sprint,
            admin=args.admin,
            request_id=args.request_id,
            reason=args.reason,
            now_value=args.now,
            config_path=args.config_path,
            base_revision=args.base_revision,
            dry_run=args.dry_run,
        )

    if args.group == "request" and args.verb == "question":
        return peer_commands.question(
            vault,
            sprint=args.sprint,
            request_id=args.request_id,
            text=args.question,
            actor=args.actor,
            now_value=args.now,
            config_path=args.config_path,
            base_revision=args.base_revision,
            dry_run=args.dry_run,
        )

    if args.group == "request" and args.verb == "status":
        return peer_commands.status(
            vault,
            sprint=args.sprint,
            request_id=args.request_id,
            actor=args.actor,
            now_value=args.now,
            config_path=args.config_path,
            base_revision=args.base_revision,
            dry_run=args.dry_run,
        )

    if args.group == "tasks" and args.verb == "write":
        if getattr(args, "all_sprints", False):
            return write_commands.write_all(
                vault,
                dry_run=args.dry_run,
                config_path=args.config_path,
            )
        if not args.sprint:
            raise UsageError("tasks write needs --sprint, or --all for the dry-run smoke")
        return write_commands.write(
            vault,
            sprint=args.sprint,
            task_id=args.task_id,
            late=args.late,
            retries=args.retries,
            dry_run=args.dry_run,
            config_path=args.config_path,
        )

    if args.group == "tasks" and args.verb == "post-approve":
        return write_commands.post_approve(
            vault,
            sprint=args.sprint,
            admin=args.admin,
            task_id=args.task_id,
            field=args.field,
            value=args.value,
            base_revision=args.base_revision,
            dry_run=args.dry_run,
            config_path=args.config_path,
        )

    if args.group == "tasks" and args.verb == "cancel":
        return write_commands.cancel(
            vault,
            sprint=args.sprint,
            admin=args.admin,
            task_id=args.task_id,
            reason=args.reason,
            base_revision=args.base_revision,
            dry_run=args.dry_run,
            config_path=args.config_path,
        )

    if args.group == "tasks" and args.verb == "show":
        return write_commands.show(
            vault,
            sprint=args.sprint,
            actor=args.actor,
        )

    if args.group == "tasks" and args.verb == "audit":
        return write_commands.audit(
            vault,
            sprint=args.sprint,
            actor=args.actor,
            since=args.since,
            config_path=args.config_path,
            env=dict(os.environ),
        )

    if args.group == "template" and args.verb == "ingest":
        return template_commands.ingest(
            vault,
            sprint=args.sprint,
            admin=args.admin,
            chunk=args.chunk,
            dry_run=args.dry_run,
        )

    if args.group == "template" and args.verb == "status":
        return template_commands.status(vault, sprint=args.sprint)

    if args.group == "template" and args.verb == "reset":
        return template_commands.reset(
            vault,
            sprint=args.sprint,
            admin=args.admin,
            dry_run=args.dry_run,
        )

    if args.group == "templates" and args.verb == "verify":
        return templates_commands.verify(
            vault,
            all_artifacts=args.all_artifacts,
            strict=args.strict,
            template_dir=args.template_dir,
        )

    if args.group == "templates" and args.verb == "migrate":
        return templates_commands.migrate(
            vault,
            actor=args.actor,
            all_artifacts=args.all_artifacts,
            dry_run=args.dry_run,
            template_dir=args.template_dir,
        )

    if args.group == "pending" and args.verb == "show":
        return pending_commands.show(
            vault,
            sprint=args.sprint,
            developer=args.developer,
            actor=args.actor,
        )

    if args.group == "pending" and args.verb == "answer":
        return pending_commands.answer(
            vault,
            sprint=args.sprint,
            developer=args.developer,
            value=args.value,
            confirm=args.confirm,
            task_id=args.task_id,
            actor=args.actor,
            base_revision=args.base_revision,
            dry_run=args.dry_run,
        )

    if args.group == "submit":
        return submit_commands.submit(
            vault,
            sprint=args.sprint,
            developer=args.developer,
            actor=args.actor,
            base_revision=args.base_revision,
            dry_run=args.dry_run,
        )

    if args.group == "review" and args.verb == "open":
        return review_commands.open_review(
            vault,
            sprint=args.sprint,
            actor=args.actor,
            developer=args.developer,
            now_value=args.now,
            send=args.send,
            dry_run=args.dry_run,
            config_path=args.config_path,
            kind=args.kind,
        )

    if args.group == "review" and args.verb == "accept":
        return review_commands.accept(
            vault,
            sprint=args.sprint,
            admin=args.admin,
            developer=args.developer,
            base_revision=args.base_revision,
            now_value=args.now,
            dry_run=args.dry_run,
            config_path=args.config_path,
        )

    if args.group == "review" and args.verb == "edit":
        return review_commands.edit(
            vault,
            sprint=args.sprint,
            admin=args.admin,
            task_id=args.task_id,
            field=args.field,
            value=args.value,
            base_revision=args.base_revision,
            now_value=args.now,
            dry_run=args.dry_run,
            config_path=args.config_path,
        )

    if args.group == "review" and args.verb == "send-back":
        return review_commands.send_back(
            vault,
            sprint=args.sprint,
            admin=args.admin,
            developer=args.developer,
            note=args.note,
            base_revision=args.base_revision,
            now_value=args.now,
            dry_run=args.dry_run,
            config_path=args.config_path,
        )

    if args.group == "review" and args.verb == "cancel-task":
        return review_commands.cancel_task(
            vault,
            sprint=args.sprint,
            admin=args.admin,
            task_id=args.task_id,
            reason=args.reason,
            base_revision=args.base_revision,
            now_value=args.now,
            dry_run=args.dry_run,
            config_path=args.config_path,
        )

    if args.group == "review" and args.verb == "expire":
        return review_commands.expire(
            vault,
            sprint=args.sprint,
            now_value=args.now,
            dry_run=args.dry_run,
            config_path=args.config_path,
        )

    if args.group == "review" and args.verb == "accept-all":
        return review_commands.accept_all(
            vault,
            sprint=args.sprint,
            admin=args.admin,
            now_value=args.now,
            dry_run=args.dry_run,
            config_path=args.config_path,
        )

    if args.group == "review" and args.verb == "show":
        return review_commands.show(
            vault,
            sprint=args.sprint,
            developer=args.developer,
            actor=args.actor,
            now_value=args.now,
        )

    if args.group == "review" and args.verb == "status":
        return review_commands.status(
            vault,
            sprint=args.sprint,
            actor=args.actor,
            now_value=args.now,
        )

    if args.group == "review" and args.verb == "exempt":
        return review_commands.exempt(
            vault,
            sprint=args.sprint,
            admin=args.admin,
            developer=args.developer,
            reason=args.reason,
            dry_run=args.dry_run,
        )

    if args.group == "scheduler" and args.verb == "sweep":
        return scheduler_commands.sweep(
            vault,
            now_value=args.now,
            dry_run=args.dry_run,
            config_path=args.config_path,
        )

    if args.group == "scheduler" and args.verb == "tick":
        return tick_commands.run(
            vault,
            now_value=args.now,
            dry_run=args.dry_run,
            config_path=args.config_path,
            registry=args.registry,
        )

    if args.group == "scheduler" and args.verb == "catch-up":
        return tick_commands.catch_up(
            vault,
            now_value=args.now,
            dry_run=args.dry_run,
            config_path=args.config_path,
            registry=args.registry,
            reason=args.reason,
        )

    if args.group == "scheduler" and args.verb == "status":
        return tick_commands.status(vault, config_path=args.config_path)

    if args.group == "carry" and args.verb == "open":
        return carry_commands.open_review(
            vault,
            sprint=args.sprint,
            actor=args.actor,
            now_value=args.now,
            send=args.send,
            dry_run=args.dry_run,
            config_path=args.config_path,
        )

    if args.group == "carry" and args.verb == "collect":
        return carry_commands.collect(
            vault,
            sprint=args.sprint,
            developer=args.developer,
            reply=args.reply,
            confirm=args.confirm,
            now_value=args.now,
            actor=args.actor,
            dry_run=args.dry_run,
            config_path=args.config_path,
        )

    if args.group == "carry" and args.verb == "propose":
        return carry_commands.propose(
            vault,
            sprint=args.sprint,
            admin=args.admin,
            developer=args.developer,
            task_id=args.task_id,
            kind=args.kind,
            hours=args.hours,
            note=args.note,
            now_value=args.now,
            dry_run=args.dry_run,
            config_path=args.config_path,
        )

    if args.group == "carry" and args.verb == "status":
        return carry_commands.status(
            vault,
            sprint=args.sprint,
            now_value=args.now,
            actor=args.actor,
            config_path=args.config_path,
        )

    if args.group == "carry" and args.verb == "decide":
        return carry_commands.decide(
            vault,
            sprint=args.sprint,
            admin=args.admin,
            task_id=args.task_id,
            decision=args.decision,
            hours=args.hours,
            reason=args.reason,
            base_revision=args.base_revision,
            now_value=args.now,
            dry_run=args.dry_run,
            config_path=args.config_path,
        )

    if args.group == "carry" and args.verb == "apply":
        return carry_commands.apply(
            vault,
            sprint=args.sprint,
            actor=args.actor,
            task_id=args.task_id,
            now_value=args.now,
            dry_run=args.dry_run,
            config_path=args.config_path,
        )

    if args.group == "carry" and args.verb == "import":
        return carry_commands.import_carry(
            vault,
            sprint=args.sprint,
            actor=args.actor,
            successor=args.successor,
            now_value=args.now,
            dry_run=args.dry_run,
            config_path=args.config_path,
        )

    if args.group == "my" and args.verb == "metrics":
        return metrics_commands.my_metrics(
            vault,
            actor=args.actor,
            developer=args.developer,
            last=args.last,
            include_events=args.as_json,
            sprint=args.sprint,
        )

    if args.group == "metrics" and args.verb == "sync":
        return metrics_commands.sync(
            vault,
            actor=args.actor,
            sprint=args.sprint,
            dry_run=args.dry_run,
        )

    if args.group == "metrics" and args.verb == "show":
        return metrics_commands.show(
            vault,
            actor=args.actor,
            user=args.user,
            sprint=args.sprint,
            last=args.last,
            include_events=args.as_json,
        )

    if args.group == "metrics" and args.verb == "snapshot":
        return metrics_commands.snapshot(
            vault,
            actor=args.actor,
            sprint=args.sprint,
            now_value=args.now,
            dry_run=args.dry_run,
        )

    if args.group == "metrics" and args.verb == "user":
        return metrics_commands.user_query(
            vault,
            actor=args.actor,
            user=args.user,
            sprint=args.sprint,
            last=args.last,
            include_events=args.as_json,
        )

    if args.group == "metrics" and args.verb == "sprint":
        return metrics_commands.sprint(
            vault,
            actor=args.actor,
            sprint=args.sprint,
        )

    if args.group == "metrics" and args.verb == "team":
        return metrics_commands.team(
            vault,
            actor=args.actor,
            sprint=args.sprint,
        )

    if args.group == "metrics" and args.verb == "daily":
        return metrics_commands.daily(
            vault,
            actor=args.actor,
            sprint=args.sprint,
            now_value=args.now,
        )

    if args.group == "metrics" and args.verb == "prune":
        return metrics_commands.prune(
            vault,
            actor=args.actor,
            now_value=args.now,
            apply=args.apply,
            dry_run=args.dry_run,
            retention=args.retention,
        )

    if args.group == "metrics" and args.verb == "digest":
        return metrics_commands.digest(
            vault,
            actor=args.actor,
            sprint=args.sprint,
            now_value=args.now,
            dry_run=args.dry_run,
        )

    if args.group == "faults" and args.verb == "propose":
        return faults_commands.propose(
            vault,
            sprint=args.sprint,
            actor=args.actor,
            now_value=args.now,
            dry_run=args.dry_run,
        )

    if args.group == "faults" and args.verb == "pending":
        return faults_commands.pending(
            vault,
            actor=args.actor,
            now_value=args.now,
        )

    if args.group == "faults" and args.verb == "decide":
        return faults_commands.decide(
            vault,
            proposal=args.proposal,
            decision=args.decision,
            actor=args.actor,
            severity=args.severity,
            reason_code=args.reason_code,
            now_value=args.now,
            dry_run=args.dry_run,
        )

    if args.group == "faults" and args.verb == "correct":
        return faults_commands.correct(
            vault,
            proposal=args.proposal,
            actor=args.actor,
            severity=args.severity,
            retract=args.retract,
            reason_code=args.reason_code,
            now_value=args.now,
            dry_run=args.dry_run,
        )

    raise UsageError(f"unknown command {args.group!r}")


def _emit_failure(
    code: str,
    message: str,
    *,
    registry: manifest.Manifest,
    details: dict | None = None,
    warnings: list[str] | None = None,
    reader: str | None = None,
) -> int:
    try:
        exit_code = registry.exit_code(code)
    except KeyError:
        # A helper raised a code the manifest does not know: that is a helper
        # bug, not a new exit code. Report it as an internal error, whose
        # reader is the agent's, not whatever the undeclared code claimed.
        diagnostics.log("command.code_undeclared", level="error", code=code)
        code, exit_code = "INTERNAL_ERROR", registry.exit_code("INTERNAL_ERROR")
        reader = None
    payload = envelope.failure(
        code, message, details=details, warnings=warnings, reader=reader, registry=registry
    )
    diagnostics.log("command.failed", level="error", code=code, message=message)
    envelope.emit(payload)
    return exit_code


def main(argv: list[str] | None = None, *, skill: str | None = None) -> int:
    registry = manifest.api()
    parser = build_parser(skill)

    try:
        args = parser.parse_args(argv)
    except UsageError as exc:
        return _emit_failure(
            exc.code,
            exc.message,
            registry=registry,
            details=exc.details,
            warnings=exc.warnings,
            reader=exc.reader_override,
        )
    except SystemExit as exc:  # --help and friends
        return int(exc.code or 0)

    try:
        payload = dispatch(args)
    except TaskError as exc:
        return _emit_failure(
            exc.code,
            exc.message,
            registry=registry,
            details=exc.details,
            warnings=exc.warnings,
            reader=exc.reader_override,
        )
    except Exception:
        traceback.print_exc()
        return _emit_failure(
            "INTERNAL_ERROR",
            "unexpected failure; the traceback is on stderr and nothing was committed",
            registry=registry,
        )

    try:
        envelope.validate(payload, registry)
    except ValueError:
        traceback.print_exc()
        return _emit_failure(
            "INTERNAL_ERROR",
            "the command produced an invalid envelope; this is a helper bug",
            registry=registry,
        )

    envelope.emit(payload)
    if payload.code is None:
        return 0
    return registry.exit_code(payload.code)


if __name__ == "__main__":
    raise SystemExit(main())
