"""Publish one session's status. Commands and the background worker all use this."""

from __future__ import annotations

import time
from pathlib import Path

from crewlane.agents import current_agent
from crewlane.config import Config
from crewlane.gh import GitHubClient, GitHubError, PullRequest
from crewlane.gitops import merge_ranges, touched_files
from crewlane.overlap import Finding, findings_for_path
from crewlane.state import Session
from crewlane.status import FileEntry, Status, render_block, splice_body, utc_now


def heartbeat() -> str:
    return utc_now().strftime("%Y-%m-%dT%H:%M:%SZ")


def collect_files(cfg: Config, session: Session, root: Path) -> list[FileEntry]:
    session.touched = touched_files(cfg.base, cfg.ignore, cwd=root)
    touched = [FileEntry(path=path, ranges=ranges) for path, ranges in session.touched.items()]
    planned = [FileEntry(path=path, status="planned") for path in session.planned if path not in session.touched]
    return touched + planned


def render_status(cfg: Config, ident: dict, session: Session, files: list[FileEntry]) -> str:
    agent, session_id = current_agent()
    status = Status(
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
    return render_block(status, max_files=cfg.max_files, stale_minutes=cfg.stale_minutes)


def publish(client: GitHubClient, cfg: Config, ident: dict, session: Session, root: Path) -> None:
    """Write the session's status block. This is the only place a PR body is updated."""
    files = collect_files(cfg, session, root)
    if not session.pr:
        return
    pr = client.pr_for_branch(session.branch)
    body = pr.body if pr else ""
    client.edit_pr_body(session.pr, splice_body(body, render_status(cfg, ident, session, files)))
    session.last_sync = time.time()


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
        own_ranges = session.touched.get(path, [])
        if include_pending:
            own_ranges = merge_ranges([*own_ranges, *session.pending_ranges.get(path, [])])
        found.extend(
            findings_for_path(
                path,
                cfg,
                board,
                own_pr=session.pr,
                own_role=ident["role"],
                own_ranges=own_ranges,
            )
        )
    return found


def tracked_paths(session: Session) -> list[str]:
    return list(dict.fromkeys([*session.planned, *session.touched]))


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
