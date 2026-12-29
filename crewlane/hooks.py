"""Hook handlers and the edit gate. The synchronous path never uses the network."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

from crewlane.agents import PATH_KEYS, deny_output
from crewlane.board import load_cached_board
from crewlane.config import load_config
from crewlane.gitops import current_branch, git_ignored, path_ignored, ranges_after_edit, repo_root, touched_files
from crewlane.overlap import findings_for_path
from crewlane.state import load_me, load_state, save_state


def _read_stdin() -> dict:
    try:
        event = json.loads(sys.stdin.read())
    except ValueError:
        return {}
    return event if isinstance(event, dict) else {}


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


def _path_values(data: dict) -> list[str]:
    return [data[key] for key in PATH_KEYS if isinstance(data.get(key), str) and data[key]]


def extract_paths(event: dict, root: Path) -> list[str]:
    paths: list[str] = []
    resolved = event.get("resolvedPath") or event.get("resolved_path")
    if isinstance(resolved, str) and resolved:
        paths.append(resolved)

    tool_input = _tool_input(event)
    paths.extend(_path_values(tool_input))
    for key in ("paths", "files"):
        value = tool_input.get(key)
        if isinstance(value, list):
            paths.extend(item for item in value if isinstance(item, str))
    edits = tool_input.get("edits")
    if isinstance(edits, list):
        for edit in edits:
            if isinstance(edit, dict):
                paths.extend(_path_values(edit))

    if not paths:
        for value in tool_input.values():
            if isinstance(value, str) and _looks_like_path(value) and normalize_path(value, event, root):
                paths.append(value)
                break

    normalised = []
    for raw in paths:
        path = normalize_path(raw, event, root)
        if path and path not in normalised:
            normalised.append(path)
    return normalised


def normalize_path(raw: str, event: dict, root: Path) -> str | None:
    cwd = Path(event.get("cwd") or event.get("workspaceRoot") or root)
    path = cwd / raw.strip().removeprefix("file://")
    try:
        return path.resolve().relative_to(root.resolve()).as_posix()
    except ValueError:
        return None


def _first_str(data: dict, *keys: str) -> str | None:
    return next((data[key] for key in keys if isinstance(data.get(key), str)), None)


def text_after_edit(tool_input: dict, text: str) -> str | None:
    """The file text once this edit went through, or None if the input does not tell."""
    whole = _first_str(tool_input, "content", "contents", "file_text")
    if whole is not None:
        return whole
    for edit in tool_input.get("edits") or [tool_input]:
        if not isinstance(edit, dict):
            return None
        old = _first_str(edit, "old_string", "old_str")
        new = _first_str(edit, "new_string", "new_str")
        if not old or new is None or old not in text:
            return None
        text = text.replace(old, new) if edit.get("replace_all") else text.replace(old, new, 1)
    return text


def ranges_with_edit(event: dict, path: str, base: str, root: Path) -> list[list[int]] | None:
    """Own line ranges as they would be after the pending edit, or None if unknown."""
    try:
        target = root / path
        text = target.read_text(encoding="utf-8") if target.is_file() else ""
        after = text_after_edit(_tool_input(event), text)
        return None if after is None else ranges_after_edit(base, path, after, cwd=root)
    except Exception:
        return None


def _deny(event: dict, reason: str) -> int:
    sys.stdout.write(deny_output(event, reason) + "\n")
    sys.stderr.write(reason + "\n")
    return 2


def spawn_detached(args: list[str], cwd: Path) -> None:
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


def run_gate(event: dict, root: Path) -> int:
    try:
        cfg = load_config(root)
        paths = [
            path
            for path in extract_paths(event, root)
            if not path_ignored(path, cfg.ignore) and not git_ignored(path, cwd=root)
        ]
        if not paths:
            return 0

        session = load_state(root, branch=current_branch(root))
        if cfg.require_claim and not session.live:
            return _deny(
                event,
                'crewlane: you are not live yet. Run: crewlane claim "<one sentence goal>" '
                "--files <files you plan to change>  (see AGENTS.md)",
            )
        if cfg.gate_level == "off":
            return 0

        board = load_cached_board(root)
        role = cfg.role_for_login(load_me(root).get("login"))

        denied: list[str] = []
        summaries: list[str] = []
        for path in paths:
            own_ranges = session.touched.get(path, [])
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
            blocking = [
                f
                for f in findings
                if f.key not in session.acks and (f.level == "WARNING" or cfg.gate_level == "file")
            ]
            if blocking:
                denied.append(path)
                summaries.extend(f.summary for f in blocking)
                session.pending_ranges[path] = own_ranges
        if not denied:
            return 0
        save_state(session, root)
        short = "; ".join(dict.fromkeys(summaries))
        return _deny(
            event,
            f"crewlane: {denied[0]} needs a check before editing ({short}). Run: crewlane check {denied[0]}",
        )
    except Exception:
        return 0


def run_hook(event_name: str) -> int:
    if os.environ.get("CREWLANE_OFF"):
        return 0
    code = 0
    try:
        event = _read_stdin()
        root = repo_root(event.get("cwd") or event.get("workspaceRoot"))
        if event_name in {"session-start", "stop"}:
            spawn_detached(_crewlane_cmd("bg"), root)
        elif event_name == "pre-tool-use":
            code = run_gate(event, root)
            spawn_detached(_crewlane_cmd("bg"), root)
        elif event_name == "post-tool-use":
            try:
                cfg = load_config(root)
                session = load_state(root, branch=current_branch(root))
                session.touched = touched_files(cfg.base, cfg.ignore, cwd=root)
                for path in extract_paths(event, root):
                    session.pending_ranges.pop(path, None)
                save_state(session, root)
            except Exception:
                pass
            spawn_detached(_crewlane_cmd("bg"), root)
        elif event_name == "session-end":
            if load_state(root, branch=current_branch(root)).live:
                spawn_detached(_crewlane_cmd("release", "--pause", "--quiet"), root)
    except Exception:
        pass
    return code
