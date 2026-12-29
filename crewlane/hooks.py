"""Hook handlers and the edit gate. The synchronous path never uses the network."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

from crewlane.agents import deny_output, edited_paths, event_cwd, text_after_edit
from crewlane.board import cached_board
from crewlane.gitops import git_ignored, path_ignored, ranges_after_edit
from crewlane.overlap import Level, findings_for_path
from crewlane.workspace import Workspace


NOT_LIVE = (
    'crewlane: you are not live yet. Run: crewlane claim "<one sentence goal>" '
    "--files <files you plan to change>  (see AGENTS.md)"
)


def _event_paths(ws: Workspace, event: dict) -> list[str]:
    cwd = Path(event_cwd(event) or ws.root)
    return edited_paths(event, lambda raw: ws.repo_path(raw, cwd))


def _ranges_with_edit(ws: Workspace, event: dict, path: str) -> list[list[int]]:
    """Our line ranges in this file as they would be after the edit."""
    target = ws.root / path
    text = target.read_text(encoding="utf-8", errors="surrogateescape") if target.is_file() else ""
    return ranges_after_edit(ws.cfg.base, path, text_after_edit(event, text), ws.root)


def gate(ws: Workspace, event: dict) -> str | None:
    """Why this edit has to wait, or None."""
    cfg = ws.cfg
    paths = [
        path
        for path in _event_paths(ws, event)
        if not path_ignored(path, cfg.ignore) and not git_ignored(path, ws.root)
    ]
    if not paths:
        return None
    session = ws.session()
    if cfg.require_claim and not session.live:
        return NOT_LIVE
    if cfg.gate_level == "off":
        return None

    board = cached_board(ws)
    on_board = {item.path for entry in board for item in entry.status.files}
    refused: dict[str, list] = {}
    reasons: list[str] = []
    for path in paths:
        own_ranges = _ranges_with_edit(ws, event, path) if path in on_board else []
        findings = findings_for_path(
            path, cfg, board, own_pr=session.pr, own_role=ws.role, own_ranges=own_ranges
        )
        blocking = [
            f.summary
            for f in findings
            if f.key not in session.acks and (f.level is Level.WARNING or cfg.gate_level == "file")
        ]
        if blocking:
            refused[path] = own_ranges
            reasons += blocking
    if not refused:
        return None
    with ws.edit_session() as stored:
        stored.refused.update(refused)
    first = next(iter(refused))
    return (
        f"crewlane: {first} needs a check before editing ({'; '.join(dict.fromkeys(reasons))}). "
        f"Run: crewlane check {first}"
    )


def _forget_refused(ws: Workspace, event: dict) -> None:
    """The edit went through, so the working copy now has the lines the gate had only heard of."""
    done = set(_event_paths(ws, event))
    if done & ws.session().refused.keys():
        with ws.edit_session() as stored:
            stored.refused = {path: ranges for path, ranges in stored.refused.items() if path not in done}


def spawn_detached(args: list[str], cwd: Path) -> None:
    detached: dict[str, Any]
    if sys.platform == "win32":
        detached = {"creationflags": subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP}
    else:
        detached = {"start_new_session": True}
    quiet = subprocess.DEVNULL
    subprocess.Popen(
        [sys.executable, "-m", "crewlane", *args], cwd=cwd, stdin=quiet, stdout=quiet, stderr=quiet, **detached
    )


def _read_event() -> dict:
    try:
        event = json.loads(sys.stdin.read())
    except ValueError:
        return {}
    return event if isinstance(event, dict) else {}


def _handle(event_name: str, ws: Workspace, event: dict) -> int:
    code = 0
    if event_name == "pre-tool-use" and (reason := gate(ws, event)):
        print(deny_output(event, reason))
        print(reason, file=sys.stderr)
        code = 2
    elif event_name == "post-tool-use":
        _forget_refused(ws, event)
    return code


def run_hook(event_name: str) -> int:
    """A broken crewlane must never stop the agent, so every failure is logged and lets the edit through."""
    if os.environ.get("CREWLANE_OFF"):
        return 0
    event = _read_event()
    try:
        ws = Workspace.open(event_cwd(event))
    except Exception:
        return 0  # not a git repo, or nowhere to log to
    code = 0
    try:
        code = _handle(event_name, ws, event)
    except Exception as exc:
        ws.log(f"{event_name} hook failed: {exc!r}")
    try:
        if event_name in {"session-start", "pre-tool-use", "post-tool-use", "stop"}:
            spawn_detached(["bg"], ws.root)
        elif event_name == "session-end" and ws.session().live:
            spawn_detached(["release", "--pause", "--quiet"], ws.root)
    except OSError as exc:
        ws.log(f"cannot start the background worker: {exc}")
    return code
