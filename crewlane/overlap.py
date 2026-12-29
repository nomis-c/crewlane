"""What is known against editing a path: contract, owner, and the other live PRs."""

from __future__ import annotations

from dataclasses import dataclass
from enum import IntEnum

from crewlane.board import BoardEntry, format_age, format_ranges
from crewlane.config import Config
from crewlane.gitops import glob_match, path_ignored


class Level(IntEnum):
    """How serious a finding is. The value is also the exit code of check and claim."""

    HINT = 10
    WARNING = 20


@dataclass
class Finding:
    path: str
    kind: str
    level: Level
    summary: str
    message: str
    details: tuple[str, ...] = ()
    seen: str = ""  # how the other session looks right now; changes by the second
    pr_number: int = 0  # 0 if it is not about another PR

    @property
    def text(self) -> str:
        return f"{self.message}, {self.seen}" if self.seen else self.message

    @property
    def key(self) -> str:
        return f"{self.path}|{self.kind}|{self.pr_number or ''}"


def ranges_overlap(a: list[list[int]], b: list[list[int]], padding: int) -> bool:
    """True if two ranges meet once both are widened by padding."""
    return any(a0 <= b1 + 2 * padding and b0 <= a1 + 2 * padding for a0, a1 in a for b0, b1 in b)


def owner_for_path(path: str, cfg: Config) -> list[str]:
    """Roles of the longest pattern that matches."""
    matching = [pattern for pattern in cfg.owners if glob_match(path, pattern)]
    return cfg.owners[max(matching, key=len)] if matching else []


def _contract_finding(path: str) -> Finding:
    return Finding(
        path,
        "contract",
        Level.WARNING,
        summary="shared contract",
        message=(
            f"{path} is part of the shared contract. Do not change a shape, "
            "tool signature or file format on your own; tell your human so the team agrees first."
        ),
    )


def _owner_finding(path: str, cfg: Config, owner: str, own_role: str) -> Finding:
    login = cfg.login_for_role(owner)
    who = f"{owner} (@{login})" if login else owner
    return Finding(
        path,
        "owner",
        Level.WARNING,
        summary=f"owned by {who}",
        message=(
            f"{path} belongs to {who}; you are {own_role}. "
            "Change another person's module only when your human asked for exactly this."
        ),
    )


def _pr_finding(path: str, cfg: Config, entry: BoardEntry, theirs: list[list[int]], own: list[list[int]]) -> Finding:
    status, number = entry.status, entry.number
    state = status.shown_state(cfg.stale_minutes)
    role = f" ({status.role})" if status.role else ""
    if ranges_overlap(theirs, own, cfg.padding):
        return Finding(
            path,
            "lines",
            Level.WARNING,
            summary=f"lines overlap with PR #{number}",
            message=f"lines: PR #{number} by @{status.login}{role}",
            details=(
                f"their lines: {format_ranges(theirs)} | your lines: {format_ranges(own)}",
                f'their goal: "{status.goal}"',
            ),
            seen=f"{state}, {format_age(status.age)}",
            pr_number=number,
        )
    return Finding(
        path,
        "file",
        Level.HINT,
        summary=f"also in PR #{number}",
        message=f'also in PR #{number} (@{status.login}, {state}): their goal "{status.goal}"',
        pr_number=number,
    )


def findings_for_path(
    path: str,
    cfg: Config,
    board: list[BoardEntry],
    *,
    own_pr: int,
    own_role: str | None,
    own_ranges: list[list[int]],
) -> list[Finding]:
    if path_ignored(path, cfg.ignore):
        return []
    findings = []
    if any(glob_match(path, pattern) for pattern in cfg.contract):
        findings.append(_contract_finding(path))
    owners = owner_for_path(path, cfg)
    if own_role and owners and own_role not in owners:
        findings.append(_owner_finding(path, cfg, owners[0], own_role))
    for entry in board:
        theirs = next((item.ranges for item in entry.status.files if item.path == path), None)
        if theirs is not None and entry.number != own_pr:
            findings.append(_pr_finding(path, cfg, entry, theirs, own_ranges))
    return findings
