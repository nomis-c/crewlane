"""What differs between the supported coding agents: hook input, deny output, environment."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Callable


# Keys in a tool input that hold a path.
PATH_KEYS = (
    "path",
    "file_path",
    "target_file",
    "filePath",
    "notebook_path",
    "target_notebook",
)


def event_cwd(event: dict) -> str | None:
    return event.get("cwd") or event.get("workspaceRoot")


def _tool_input(event: dict) -> dict:
    value = event.get("toolInput", event.get("tool_input"))
    return value if isinstance(value, dict) else {}


def _list(data: dict, key: str) -> list:
    value = data.get(key)
    return value if isinstance(value, list) else []


def _edits(tool_input: dict) -> list[dict]:
    """The parts of a multi-edit, or the call itself."""
    return [edit for edit in _list(tool_input, "edits") if isinstance(edit, dict)] or [tool_input]


def _looks_like_path(value: str) -> bool:
    if "\n" in value or len(value) > 4096 or value.startswith("-"):
        return False
    return "/" in value or "\\" in value or "." in Path(value).name


def edited_paths(event: dict, resolve: Callable[[str], str | None]) -> list[str]:
    """The files a tool call names, passed through resolve. It returns None for a path that does not count."""
    tool_input = _tool_input(event)
    named = [event.get("resolvedPath") or event.get("resolved_path")]
    named += [tool_input.get(key) for key in PATH_KEYS]
    named += _list(tool_input, "paths") + _list(tool_input, "files")
    named += [edit.get(key) for edit in _edits(tool_input) for key in PATH_KEYS]
    raw = [value for value in named if isinstance(value, str) and value]
    if raw:
        return list(dict.fromkeys(filter(None, map(resolve, raw))))
    # An unknown tool: take the first value that is a path in this repo.
    guesses = (value for value in tool_input.values() if isinstance(value, str) and _looks_like_path(value))
    return list(filter(None, map(resolve, guesses)))[:1]


def _first_str(data: dict, *keys: str) -> str | None:
    return next((data[key] for key in keys if isinstance(data.get(key), str)), None)


def text_after_edit(event: dict, text: str) -> str:
    """The file text once this edit went through. Unchanged if the tool input does not tell."""
    tool_input = _tool_input(event)
    whole = _first_str(tool_input, "content", "contents", "file_text")
    if whole is not None:
        return whole
    after = text
    for edit in _edits(tool_input):
        old = _first_str(edit, "old_string", "old_str")
        new = _first_str(edit, "new_string", "new_str")
        if not old or new is None or old not in after:
            return text
        after = after.replace(old, new) if edit.get("replace_all") else after.replace(old, new, 1)
    return after


def deny_output(event: dict, reason: str) -> str:
    if "hook_event_name" not in event:  # Grok Build sends hookEventName
        return json.dumps({"decision": "deny", "reason": reason})
    return json.dumps(
        {
            "hookSpecificOutput": {
                "hookEventName": "PreToolUse",
                "permissionDecision": "deny",
                "permissionDecisionReason": reason,
            }
        }
    )


def current_agent() -> tuple[str, str]:
    """Name and session id of the agent this process runs under."""
    if os.environ.get("GROK_SESSION_ID"):
        return "grok-build", os.environ["GROK_SESSION_ID"]
    if os.environ.get("CLAUDECODE"):
        return "claude-code", os.environ.get("CLAUDE_CODE_SESSION_ID", "")
    return "agent", ""
