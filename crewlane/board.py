"""Fetch live PRs, validate status blocks, cache, and compute staleness."""

from __future__ import annotations

import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from crewlane.config import Config
from crewlane.gh import GitHubClient, PullRequest
from crewlane.state import load_board_cache, save_board_cache
from crewlane.status import Status, parse_block, parse_heartbeat


ALLOWED_ASSOCIATIONS = {"OWNER", "MEMBER", "COLLABORATOR"}


@dataclass
class BoardEntry:
    number: int
    title: str
    url: str
    head: str
    author: str
    status: Status

    def computed_state(self, stale_minutes: int) -> str:
        return self.status.computed_state(stale_minutes)

    def age_seconds(self) -> int:
        if not self.status.heartbeat:
            return 0
        age = datetime.now(timezone.utc) - parse_heartbeat(self.status.heartbeat)
        return max(0, int(age.total_seconds()))


def _clean_entry(pr: PullRequest) -> BoardEntry | None:
    if pr.author_association not in ALLOWED_ASSOCIATIONS:
        return None
    status = parse_block(pr.body)
    if status is None:
        return None
    return BoardEntry(
        number=pr.number,
        title=pr.title,
        url=pr.url,
        head=pr.head,
        author=pr.author or status.login,
        status=status,
    )


def fetch_board(client: GitHubClient, cfg: Config, cwd: Path | None = None) -> list[BoardEntry]:
    entries: list[BoardEntry] = []
    for pr in client.list_live_prs(cfg.label):
        cleaned = _clean_entry(pr)
        if cleaned:
            entries.append(cleaned)
    save_board_cache(
        {
            "fetched_at": time.time(),
            "entries": [_entry_to_cache(e) for e in entries],
        },
        cwd=cwd,
    )
    return entries


def _entry_to_cache(entry: BoardEntry) -> dict[str, Any]:
    return {
        "number": entry.number,
        "title": entry.title,
        "url": entry.url,
        "head": entry.head,
        "author": entry.author,
        "status": entry.status.to_data(),
    }


def _entry_from_cache(raw: dict[str, Any]) -> BoardEntry:
    return BoardEntry(
        number=raw["number"],
        title=raw["title"],
        url=raw["url"],
        head=raw["head"],
        author=raw["author"],
        status=Status.from_data(raw["status"]),
    )


def load_cached_board(cwd: Path | None = None) -> list[BoardEntry]:
    return [_entry_from_cache(raw) for raw in load_board_cache(cwd)["entries"]]


def board_age(cwd: Path | None = None) -> float:
    return time.time() - load_board_cache(cwd)["fetched_at"]


def refresh_if_stale(
    client: GitHubClient,
    cfg: Config,
    max_age: float,
    cwd: Path | None = None,
) -> list[BoardEntry]:
    if board_age(cwd) <= max_age:
        return load_cached_board(cwd)
    return fetch_board(client, cfg, cwd=cwd)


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


def format_board_lines(
    entries: list[BoardEntry],
    cfg: Config,
    own_pr: int | None = None,
) -> list[str]:
    lines = []
    for entry in entries:
        state = entry.computed_state(cfg.stale_minutes)
        role = f" ({entry.status.role})" if entry.status.role else ""
        mine = " (you)" if entry.number == own_pr else ""
        lines.append(
            f'#{entry.number} @{entry.status.login}{role} {state} {format_age(entry.age_seconds())} "{entry.status.goal}"{mine}'
        )
        files = []
        for item in entry.status.files:
            if item.status == "more":
                files.append(f"... {item.count} more")
            elif item.ranges:
                ranges = ", ".join(f"{a}-{b}" for a, b in item.ranges)
                files.append(f"{item.path} {ranges}")
            elif item.status == "planned":
                files.append(f"{item.path} (planned)")
            else:
                files.append(item.path)
        if files:
            lines.append("  " + " · ".join(files))
    return lines
