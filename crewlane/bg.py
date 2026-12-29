"""Detached background work: refresh the board, sync if due, post WARNING comments."""

from __future__ import annotations

import time
from pathlib import Path

from crewlane.board import board_age, fetch_board, load_cached_board
from crewlane.config import load_config
from crewlane.findings import publish_findings
from crewlane.gh import get_client
from crewlane.gitops import GitError, current_branch, repo_root
from crewlane.identity import resolve_identity
from crewlane.session import collect_files, current_findings, publish, tracked_paths
from crewlane.state import append_bg_log, file_lock, load_state, save_state, shared_dir


def run_bg() -> int:
    try:
        root = repo_root()
    except GitError:
        return 0
    with file_lock(shared_dir(root) / "lock") as acquired:
        if not acquired:
            return 0
        try:
            _run_bg_locked(root)
        except Exception as exc:
            append_bg_log(f"error: {exc}", root)
    return 0


def _run_bg_locked(root: Path) -> None:
    cfg = load_config(root)
    client = get_client()
    ident = resolve_identity(client, cfg, cwd=root)
    if board_age(root) > cfg.board_ttl:
        fetch_board(client, cfg, cwd=root)
        append_bg_log("board refreshed", root)
    else:
        append_bg_log("board cache still fresh", root)

    session = load_state(root, branch=current_branch(root))
    if not session.live:
        return

    collect_files(cfg, session, root)
    if time.time() - session.last_sync >= cfg.sync_interval:
        publish(client, cfg, ident, session, root)
        append_bg_log("status synced", root)

    findings = current_findings(cfg, ident, session, load_cached_board(root), tracked_paths(session))
    warnings = [f for f in findings if f.level == "WARNING"]
    if warnings and session.pr:
        keys, action = publish_findings(
            client,
            own_pr=session.pr,
            own_login=ident["login"],
            findings=warnings,
            commented_keys=session.commented_keys,
        )
        session.commented_keys = keys
        if action in {"created", "updated"}:
            append_bg_log(f"findings comment {action}", root)

    # This ran next to the agent's own commands. Write back only what this worker
    # owns, so an ack or a release made in the meantime is kept.
    latest = load_state(root, branch=session.branch)
    latest.touched = session.touched
    latest.last_sync = session.last_sync
    latest.commented_keys = list(dict.fromkeys([*latest.commented_keys, *session.commented_keys]))
    save_state(latest, root)
