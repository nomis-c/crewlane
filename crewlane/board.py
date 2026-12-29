"""The live PRs of the team: fetch, cache, print."""

from __future__ import annotations

import time
from dataclasses import asdict, dataclass
from typing import Any, Iterable

from crewlane.gh import GhCli, LivePR
from crewlane.status import Status, parse_block
from crewlane.workspace import Workspace, read_json, write_json


ALLOWED_ASSOCIATIONS = {"OWNER", "MEMBER", "COLLABORATOR"}


@dataclass
class BoardEntry:
    number: int
    head: str
    status: Status


def _entries(prs: Iterable[LivePR]) -> list[BoardEntry]:
    return [
        BoardEntry(pr.number, pr.head, status)
        for pr in prs
        if pr.author_association in ALLOWED_ASSOCIATIONS and (status := parse_block(pr.body))
    ]


def _cache(ws: Workspace) -> dict[str, Any]:
    cache = read_json(ws.shared / "board.json", {})
    return cache if "prs" in cache else {"fetched_at": 0, "prs": []}


def fetch_board(ws: Workspace, client: GhCli) -> list[BoardEntry]:
    prs = client.list_live_prs(ws.cfg.label)
    write_json(ws.shared / "board.json", {"fetched_at": time.time(), "prs": [asdict(pr) for pr in prs]})
    return _entries(prs)


def cached_board(ws: Workspace) -> list[BoardEntry]:
    return _entries(LivePR(**pr) for pr in _cache(ws)["prs"])


def current_board(ws: Workspace, client: GhCli, max_age: float) -> list[BoardEntry]:
    if time.time() - _cache(ws)["fetched_at"] <= max_age:
        return cached_board(ws)
    return fetch_board(ws, client)


def format_age(seconds: int) -> str:
    if seconds < 60:
        return f"{seconds}s ago"
    minutes = seconds // 60
    if minutes < 60:
        return f"{minutes} min ago"
    hours = minutes // 60
    if hours < 48:
        return f"{hours} h ago"
    return f"{hours // 24} d ago"


def format_ranges(ranges: list[list[int]]) -> str:
    return ", ".join(f"{a}-{b}" for a, b in ranges)


def format_board_lines(entries: list[BoardEntry], stale_minutes: int, own_pr: int = 0) -> list[str]:
    lines = []
    for entry in entries:
        status = entry.status
        role = f" ({status.role})" if status.role else ""
        mine = " (you)" if entry.number == own_pr else ""
        lines.append(
            f"#{entry.number} @{status.login}{role} {status.shown_state(stale_minutes)} "
            f'{format_age(status.age)} "{status.goal}"{mine}'
        )
        files = [
            f"{item.path} {'(planned)' if item.status == 'planned' else format_ranges(item.ranges)}".rstrip()
            for item in status.files
        ]
        if status.hidden:
            files.append(f"... {status.hidden} more")
        if files:
            lines.append("  " + " · ".join(files))
    return lines
