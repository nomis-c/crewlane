"""Publish one session's status. Commands and the background worker all use this."""

from __future__ import annotations

import time
from pathlib import Path

from crewlane.agents import current_agent
from crewlane.config import Config
from crewlane.gitops import current_branch, merge_ranges, touched_files
from crewlane.gh import GitHubClient, GitHubError, PullRequest
from crewlane.overlap import Finding, findings_for_path
from crewlane.state import Session
from crewlane.status import FileEntry, Status, render_block, splice_body, utc_now


def heartbeat() -> str:
    return utc_now().strftime("%Y-%m-%dT%H:%M:%SZ")


def collect_files(cfg: Config, session: Session, root: Path) -> list[FileEntry]:
    touched = touched_files(cfg.base, cfg.ignore, cwd=root)
    session.touched = {path: ranges for path, ranges in touched.items()}
    entries: list[FileEntry] = []
    seen = set()
    for path, ranges in touched.items():
        entries.append(FileEntry(path=path, status="touched", ranges=ranges))
        seen.add(path)
    for path in session.planned:
        if path not in seen:
            entries.append(FileEntry(path=path, status="planned", ranges=[]))
    return entries


def make_status(cfg: Config, ident: dict, session: Session, files: list[FileEntry]) -> Status:
    agent, session_id = current_agent()
    return Status(
        login=ident["login"],
        role=ident["role"],
        goal=session.goal,
        state=session.published,
        heartbeat=heartbeat(),
        base=cfg.base,
        session=session_id,
        tool=agent or "agent",
        files=files,
    )


def render_status(cfg: Config, ident: dict, session: Session, files: list[FileEntry]) -> str:
    return render_block(
        make_status(cfg, ident, session, files),
        max_files=cfg.max_files,
        stale_minutes=cfg.stale_minutes,
    )


def publish(
    client: GitHubClient,
    cfg: Config,
    ident: dict,
    session: Session,
    root: Path,
    *,
    published: str | None = None,
    goal: str | None = None,
) -> Status:
    """Write the session's status block. This is the only place a PR body is updated."""
    if goal is not None:
        session.goal = goal
    if published is not None:
        session.set_published(published)
    elif session.live:
        session.set_published("active")
    files = collect_files(cfg, session, root)
    status = make_status(cfg, ident, session, files)
    if not session.pr:
        return status
    pr = client.pr_for_branch(session.branch or current_branch(root))
    body = pr.body if pr else ""
    client.edit_pr_body(
        int(session.pr),
        splice_body(body, render_block(status, max_files=cfg.max_files, stale_minutes=cfg.stale_minutes)),
    )
    session.last_sync = time.time()
    return status


def current_findings(
    cfg: Config,
    ident: dict,
    session: Session,
    board,
    paths: list[str],
    *,
    include_pending: bool = False,
) -> list[Finding]:
    """Findings for the lines already changed, and with include_pending also for an edit the gate refused."""
    found: list[Finding] = []
    for path in paths:
        own_ranges = session.touched.get(path) or []
        if include_pending:
            own_ranges = merge_ranges([*own_ranges, *(session.pending_ranges.get(path) or [])])
        found.extend(
            findings_for_path(
                path,
                cfg,
                board,
                own_pr=session.pr,
                own_role=ident.get("role"),
                own_ranges=own_ranges,
            )
        )
    return found


def tracked_paths(session: Session) -> list[str]:
    return list(dict.fromkeys([*session.planned, *session.touched.keys()]))


def create_agent_pr(
    client: GitHubClient,
    *,
    base: str,
    head: str,
    goal: str,
    body: str,
    label: str,
) -> PullRequest:
    """Open a draft PR. If drafts are refused, reuse a PR for this branch or open a non-draft."""
    title = f"[agent] {goal[:60]}"
    try:
        return client.create_pr(base=base, head=head, title=title, body=body, label=label, draft=True)
    except GitHubError as exc:
        if "draft" not in str(exc).lower():
            raise
    existing = client.pr_for_branch(head)
    if existing is not None and existing.state not in {"MERGED", "CLOSED"}:
        return existing
    return client.create_pr(
        base=base,
        head=head,
        title=f"[agent WIP] {goal[:60]}",
        body=body,
        label=label,
        draft=False,
    )
