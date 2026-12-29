"""What the commands and the background worker share: publish the status, collect the findings."""

from __future__ import annotations

import time

from crewlane.agents import current_agent
from crewlane.board import BoardEntry
from crewlane.gh import GhCli
from crewlane.gitops import merge_ranges
from crewlane.overlap import Finding, findings_for_path
from crewlane.status import FileEntry, Status, render_block, splice_body, utc_now
from crewlane.workspace import Session, Workspace


def _status(ws: Workspace, session: Session) -> Status:
    tool, session_id = current_agent()
    return Status(
        login=ws.login,
        role=ws.role,
        goal=session.goal,
        state=session.published,
        heartbeat=utc_now(),
        base=ws.cfg.base,
        session=session_id,
        tool=tool,
        files=[FileEntry(path, ranges=ranges) for path, ranges in ws.touched.items()]
        + [FileEntry(path, status="planned") for path in session.planned if path not in ws.touched],
    )


def publish(ws: Workspace, client: GhCli) -> None:
    """Write the session into its PR description."""
    with ws.publishing():
        session = ws.session()
        block = render_block(_status(ws, session), ws.cfg.max_files)
        client.edit_pr_body(session.pr, splice_body(client.pr_body(session.pr), block))
        with ws.edit_session() as stored:
            stored.last_sync = time.time()


def current_findings(ws: Workspace, board: list[BoardEntry], paths: list[str] | None = None) -> list[Finding]:
    """Findings for these paths, or for all of the session's: planned, changed, or refused by the gate."""
    session = ws.session()
    if paths is None:
        paths = list(dict.fromkeys([*session.planned, *ws.touched, *session.refused]))
    return [
        finding
        for path in paths
        for finding in findings_for_path(
            path,
            ws.cfg,
            board,
            own_pr=session.pr,
            own_role=ws.role,
            own_ranges=merge_ranges([*ws.touched.get(path, []), *session.refused.get(path, [])]),
        )
    ]
