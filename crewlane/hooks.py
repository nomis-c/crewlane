"""Hook handlers and the edit gate. The synchronous path never uses the network."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

from crewlane.agents import PATH_KEYS, deny_output
from crewlane.board import load_cached_board
from crewlane.config import load_config
from crewlane.gitops import GitError, current_branch, git_ignored, path_ignored, ranges_after_edit, repo_root, touched_files
from crewlane.overlap import findings_for_path
from crewlane.state import load_me, load_state, local_dir, save_state


def _read_stdin() -> dict | None:
    try:
        raw = sys.stdin.read()
        if not raw.strip():
            return None
        data = json.loads(raw)
        return data if isinstance(data, dict) else None
    except Exception:
        return None


def _tool_input(event: dict) -> dict:
    value = event.get("toolInput")
    if value is None:
        value = event.get("tool_input")
    return value if isinstance(value, dict) else {}


def _looks_like_path(value: str) -> bool:
    if not value or "\n" in value or len(value) > 4096:
        return False
    if value.startswith("-"):
        return False
    return "/" in value or "\\" in value or "." in Path(value).name


def extract_paths(event: dict, root: Path) -> list[str]:
    paths: list[str] = []
    resolved = event.get("resolvedPath") or event.get("resolved_path")
    if isinstance(resolved, str) and resolved:
        paths.append(resolved)

    tool_input = _tool_input(event)
    for key in PATH_KEYS:
        value = tool_input.get(key)
        if isinstance(value, str) and value:
            paths.append(value)
    for key in ("paths", "files"):
        value = tool_input.get(key)
        if isinstance(value, list):
            paths.extend(str(item) for item in value if isinstance(item, str))
    edits = tool_input.get("edits")
    if isinstance(edits, list):
        for item in edits:
            if isinstance(item, dict):
                for key in PATH_KEYS:
                    value = item.get(key)
                    if isinstance(value, str) and value:
                        paths.append(value)

    if not paths:
        for value in tool_input.values():
            if isinstance(value, str) and _looks_like_path(value):
                candidate = normalize_path(value, event, root)
                if candidate:
                    paths.append(value)
                    break

    normalised = []
    for raw in paths:
        path = normalize_path(raw, event, root)
        if path and path not in normalised:
            normalised.append(path)
    return normalised


def normalize_path(raw: str, event: dict, root: Path) -> str | None:
    text = raw.strip()
    if text.startswith("file://"):
        text = text[7:]
    path = Path(text)
    cwd = Path(event.get("cwd") or event.get("workspaceRoot") or root)
    if not path.is_absolute():
        path = cwd / path
    try:
        resolved = path.resolve()
        rel = resolved.relative_to(root.resolve())
    except Exception:
        return None
    rel_text = rel.as_posix()
    if rel_text.startswith("../") or rel_text == "..":
        return None
    return rel_text


def _first_str(data: dict, *keys: str) -> str | None:
    return next((data[key] for key in keys if isinstance(data.get(key), str)), None)


def text_after_edit(tool_input: dict, text: str) -> str | None:
    """The file text once this edit went through, or None if the input does not tell."""
    whole = _first_str(tool_input, "content", "contents", "file_text")
    if whole is not None:
        return whole
    edits = tool_input.get("edits")
    known = False
    for edit in edits if isinstance(edits, list) else [tool_input]:
        if not isinstance(edit, dict):
            return None
        old = _first_str(edit, "old_string", "old_str")
        new = _first_str(edit, "new_string", "new_str")
        if not old or new is None or old not in text:
            return None
        text = text.replace(old, new) if edit.get("replace_all") else text.replace(old, new, 1)
        known = True
    return text if known else None


def ranges_with_edit(event: dict, path: str, base: str, root: Path) -> list[list[int]] | None:
    """Own line ranges as they would be after the pending edit, or None if unknown."""
    try:
        target = root / path
        text = target.read_text(encoding="utf-8") if target.is_file() else ""
        after = text_after_edit(_tool_input(event), text)
        return None if after is None else ranges_after_edit(base, path, after, cwd=root)
    except Exception:
        return None


def _allow() -> int:
    return 0


def _deny(event: dict, reason: str) -> int:
    sys.stdout.write(deny_output(event, reason) + "\n")
    sys.stderr.write(reason + "\n")
    return 2


def spawn_detached(args: list[str], cwd: Path) -> None:
    import subprocess

    kwargs = {
        "cwd": str(cwd),
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
        "close_fds": True,
    }
    if os.name != "nt":
        kwargs["start_new_session"] = True
    else:
        kwargs["creationflags"] = 0x00000008 | 0x00000200  # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
    subprocess.Popen(args, **kwargs)


def _crewlane_cmd(*parts: str) -> list[str]:
    return [sys.executable, "-m", "crewlane", *parts]


def run_gate(event: dict | None) -> int:
    if os.environ.get("CREWLANE_OFF"):
        return _allow()
    if event is None:
        return _allow()
    try:
        root = repo_root(event.get("cwd") or event.get("workspaceRoot") or None)
    except GitError:
        return _allow()
    try:
        cfg = load_config(root)
        paths = extract_paths(event, root)
        if not paths:
            return _allow()
        paths = [p for p in paths if not path_ignored(p, cfg.ignore) and not git_ignored(p, cwd=root)]
        if not paths:
            return _allow()

        session = load_state(root, branch=current_branch(root))
        if cfg.require_claim and not session.live:
            return _deny(
                event,
                'crewlane: you are not live yet. Run: crewlane claim "<one sentence goal>" '
                "--files <files you plan to change>  (see AGENTS.md)"
            )

        board, _ = load_cached_board(root)
        role = cfg.role_for_login(load_me(root).get("login"))

        acks = set(session.acks)
        pending = []
        deny_bits = []
        deny_path = None
        for path in paths:
            if cfg.gate_level == "off":
                continue
            own_ranges = session.touched.get(path) or []
            if any(item.path == path for entry in board for item in entry.status.files):
                planned = ranges_with_edit(event, path, cfg.base, root)
                own_ranges = own_ranges if planned is None else planned
            findings = findings_for_path(
                path,
                cfg,
                board,
                own_pr=session.pr,
                own_role=role,
                own_ranges=own_ranges,
            )
            unacked = [f for f in findings if f.key not in acks]
            blocking = []
            for finding in unacked:
                if finding.level == "WARNING":
                    blocking.append(finding)
                elif cfg.gate_level == "file" and finding.level == "HINT":
                    blocking.append(finding)
            if blocking:
                deny_path = deny_path or path
                session.pending_ranges[path] = own_ranges
                for finding in blocking:
                    pending.append(
                        {
                            "path": finding.path,
                            "kind": finding.kind,
                            "level": finding.level,
                            "message": finding.message,
                            "pr": finding.pr_number,
                            "key": finding.key,
                        }
                    )
                    if finding.summary:
                        deny_bits.append(finding.summary)
        if pending:
            session.pending_findings = pending
            save_state(session, root)
            short = "; ".join(dict.fromkeys(deny_bits)) or "needs a check"
            return _deny(
                event,
                f"crewlane: {deny_path} needs a check before editing ({short}). Run: crewlane check {deny_path}"
            )
        return _allow()
    except Exception:
        return _allow()


def run_hook(event_name: str) -> int:
    if os.environ.get("CREWLANE_OFF"):
        return 0
    event = _read_stdin()
    try:
        cwd = None
        if event:
            cwd = event.get("cwd") or event.get("workspaceRoot")
        try:
            root = repo_root(cwd)
        except GitError:
            return 0

        if event_name == "session-start":
            local_dir(root)
            spawn_detached(_crewlane_cmd("bg"), root)
            return 0

        if event_name == "pre-tool-use":
            code = run_gate(event)
            try:
                spawn_detached(_crewlane_cmd("bg"), root)
            except Exception:
                pass
            return code

        if event_name == "post-tool-use":
            try:
                cfg = load_config(root)
                session = load_state(root, branch=current_branch(root))
                session.touched = touched_files(cfg.base, cfg.ignore, cwd=root)
                for path in extract_paths(event or {}, root):
                    session.pending_ranges.pop(path, None)
                save_state(session, root)
            except Exception:
                pass
            spawn_detached(_crewlane_cmd("bg"), root)
            return 0

        if event_name == "stop":
            spawn_detached(_crewlane_cmd("bg"), root)
            return 0

        if event_name == "session-end":
            try:
                session = load_state(root, branch=current_branch(root))
                if session.live:
                    spawn_detached(_crewlane_cmd("release", "--pause", "--quiet"), root)
            except Exception:
                pass
            return 0

        return 0
    except Exception:
        return 0
