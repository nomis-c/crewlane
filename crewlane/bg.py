"""Detached background work: refresh the board, sync if due, keep the comments current."""

from __future__ import annotations

import time

from crewlane import gh
from crewlane.board import current_board
from crewlane.findings import publish_findings
from crewlane.gitops import GitError
from crewlane.session import current_findings, publish
from crewlane.workspace import Workspace, file_lock


def run_bg() -> int:
    try:
        ws = Workspace.open()
    except GitError:
        return 0
    with file_lock(ws.shared / "lock", wait=False) as acquired:
        if acquired:
            try:
                _work(ws, gh.GhCli())
            except Exception as exc:
                ws.log(f"background work failed: {exc!r}")
    return 0


def _work(ws: Workspace, client: gh.GhCli) -> None:
    ws = ws.identified(client)
    board = current_board(ws, client, max_age=ws.cfg.board_ttl)
    session = ws.session()
    if not session.live:
        return
    if time.time() - session.last_sync >= ws.cfg.sync_interval:
        publish(ws, client)
    publish_findings(ws, client, current_findings(ws, board))
