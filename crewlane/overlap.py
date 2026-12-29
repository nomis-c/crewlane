"""Findings for a path: contract, owner, file, and line overlap."""

from __future__ import annotations

from dataclasses import dataclass, field

from crewlane.board import BoardEntry, format_age
from crewlane.config import Config
from crewlane.gitops import glob_match, path_ignored


@dataclass
class Finding:
    path: str
    kind: str
    level: str
    summary: str
    message: str
    pr_number: int | None = None
    goal: str = ""
    detail_lines: list[str] = field(default_factory=list)

    @property
    def key(self) -> str:
        return f"{self.path}|{self.kind}|{self.pr_number or ''}"


def ranges_overlap(a: list[list[int]], b: list[list[int]], padding: int) -> bool:
    widened_a = [[max(1, start - padding), end + padding] for start, end in a]
    widened_b = [[max(1, start - padding), end + padding] for start, end in b]
    return any(a0 <= b1 and b0 <= a1 for a0, a1 in widened_a for b0, b1 in widened_b)


def owner_for_path(path: str, cfg: Config) -> list[str]:
    """Roles of the longest pattern that matches."""
    matching = [pattern for pattern in cfg.owners if glob_match(path, pattern) or path == pattern]
    return cfg.owners[max(matching, key=len)] if matching else []


def findings_for_path(
    path: str,
    cfg: Config,
    board: list[BoardEntry],
    *,
    own_pr: int | None,
    own_role: str | None,
    own_ranges: list[list[int]],
) -> list[Finding]:
    path = path.replace("\\", "/")
    if path_ignored(path, cfg.ignore):
        return []

    findings: list[Finding] = []
    if any(glob_match(path, pat) or path == pat for pat in cfg.contract):
        findings.append(
            Finding(
                path=path,
                kind="contract",
                level="WARNING",
                summary="shared contract",
                message=(
                    f"{path} is part of the shared contract. Do not change a shape, "
                    "tool signature or file format on your own; tell your human so the team agrees first."
                ),
            )
        )

    if own_role:
        roles = owner_for_path(path, cfg)
        if roles and own_role not in roles:
            other = roles[0]
            login = cfg.login_for_role(other)
            who = f"{other} (@{login})" if login else other
            findings.append(
                Finding(
                    path=path,
                    kind="owner",
                    level="WARNING",
                    summary=f"owned by {who}",
                    message=(
                        f"{path} belongs to {who}; you are {own_role}. "
                        "Change another person's module only when your human asked for exactly this."
                    ),
                )
            )

    for entry in board:
        if entry.number == own_pr:
            continue
        match = next((item for item in entry.status.files if item.path == path), None)
        if match is None:
            continue
        state = entry.computed_state(cfg.stale_minutes)
        age = format_age(entry.age_seconds())
        if ranges_overlap(match.ranges, own_ranges, cfg.padding):
            role = f" ({entry.status.role})" if entry.status.role else ""
            their = ", ".join(f"{a}-{b}" for a, b in match.ranges)
            yours = ", ".join(f"{a}-{b}" for a, b in own_ranges)
            findings.append(
                Finding(
                    path=path,
                    kind="lines",
                    level="WARNING",
                    pr_number=entry.number,
                    summary=f"lines overlap with PR #{entry.number}",
                    goal=entry.status.goal,
                    message=f"lines: PR #{entry.number} by @{entry.status.login}{role}, {state}, {age}",
                    detail_lines=[
                        f"their lines: {their} | your lines: {yours}",
                        f'their goal: "{entry.status.goal}"',
                    ],
                )
            )
        else:
            findings.append(
                Finding(
                    path=path,
                    kind="file",
                    level="HINT",
                    pr_number=entry.number,
                    summary=f"also in PR #{entry.number}",
                    goal=entry.status.goal,
                    message=(
                        f"also in PR #{entry.number} (@{entry.status.login}, {state}): "
                        f'their goal "{entry.status.goal}"'
                    ),
                )
            )
    return findings


def worst_level(findings: list[Finding]) -> str | None:
    if any(f.level == "WARNING" for f in findings):
        return "WARNING"
    if any(f.level == "HINT" for f in findings):
        return "HINT"
    return None


def format_findings(path: str, findings: list[Finding]) -> list[str]:
    lines = [f"crewlane check: {path}"]
    if not findings:
        lines.append("  nothing to report")
        return lines
    for finding in findings:
        lines.append(f"  {finding.level} {finding.message}")
        for detail in finding.detail_lines:
            lines.append(f"    {detail}")
        if finding.kind == "owner":
            lines.append(
                "    AGENTS.md: change another person's module only when your human asked for exactly this."
            )
    level = worst_level(findings)
    if level == "WARNING":
        lines.append("  -> Stop. Tell your human what crewlane reported and ask how to proceed.")
        lines.append(f"     If they say continue: crewlane ack {path}")
    elif level == "HINT":
        lines.append(f"  -> HINT only. If you continue: crewlane ack {path}")
    return lines
