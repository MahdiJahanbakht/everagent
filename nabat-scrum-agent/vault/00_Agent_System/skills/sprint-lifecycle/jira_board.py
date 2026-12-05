#!/usr/bin/env python3
"""Resolve the Jira scrum board for sprint rollover.

This module is deliberately pure: it takes the board list returned by the Jira
MCP `getAgileBoards` tool and selects one board. The agent uses the CLI after
fetching the board list, so alias/precedence behavior is testable without Jira.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path


def normalise(value: str) -> str:
    """Lowercase and strip everything except letters and digits."""
    return re.sub(r"[^a-z0-9]", "", str(value).lower())


def parse_aliases(raw: str | None) -> dict[str, str]:
    """Parse comma-separated ``alias=target`` pairs into a normalized map."""
    aliases: dict[str, str] = {}
    for part in (raw or "").split(","):
        if "=" not in part:
            continue
        alias, target = part.split("=", 1)
        alias = alias.strip()
        target = target.strip()
        if alias and target:
            aliases[normalise(alias)] = target
    return aliases


def resolve_board(
    boards: list[dict],
    board_id: str | None = None,
    board_name: str | None = None,
    aliases_raw: str | None = None,
) -> dict | None:
    """Resolve one scrum board.

    Precedence:
    1. ``board_id`` when it matches a scrum board.
    2. ``board_name`` after applying the alias map, matched case/separator-
       insensitively against scrum board names.
    3. Otherwise ``None`` (the caller should ask the admin).
    """
    scrum = [
        board
        for board in boards
        if str(board.get("type", "")).lower() == "scrum"
    ]

    if board_id:
        for board in scrum:
            if str(board.get("id")) == str(board_id):
                return board

    if board_name:
        target = parse_aliases(aliases_raw).get(
            normalise(board_name), board_name
        )
        matches = [
            board
            for board in scrum
            if normalise(board.get("name", "")) == normalise(target)
        ]
        if len(matches) == 1:
            return matches[0]

    return None


def _load_boards(path: str) -> list[dict]:
    if path == "-":
        raw = json.load(sys.stdin)
    else:
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
    if isinstance(raw, dict):
        raw = raw.get("boards") or raw.get("values") or []
    if not isinstance(raw, list):
        raise ValueError("boards JSON must be a list or contain a boards/values list")
    return raw


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Resolve the Jira scrum board for sprint rollover."
    )
    parser.add_argument(
        "--boards",
        required=True,
        help="Path to the getAgileBoards JSON output, or '-' for stdin.",
    )
    parser.add_argument("--board-id", default=None)
    parser.add_argument("--board-name", default=None)
    parser.add_argument("--aliases", default=None)
    args = parser.parse_args(argv)

    try:
        boards = _load_boards(args.boards)
    except Exception as exc:
        print(f"ERROR: could not read boards JSON: {exc}", file=sys.stderr)
        return 2

    board = resolve_board(
        boards,
        board_id=args.board_id,
        board_name=args.board_name,
        aliases_raw=args.aliases,
    )
    if board:
        print(json.dumps({"board": board}, ensure_ascii=False, indent=2))
        return 0

    scrum = [
        item
        for item in boards
        if str(item.get("type", "")).lower() == "scrum"
    ]
    print(
        "ERROR: no unique scrum board matched the configured ID/name; "
        "available scrum boards:",
        file=sys.stderr,
    )
    for item in scrum:
        print(
            f"  {item.get('id')} — {item.get('name')} ({item.get('type')})",
            file=sys.stderr,
        )
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
