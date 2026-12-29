"""What differs between the supported coding agents: tool input keys, deny output, environment."""

from __future__ import annotations

import json
import os


# Keys in a tool input that hold a path.
PATH_KEYS = (
    "path",
    "file_path",
    "target_file",
    "filePath",
    "notebook_path",
    "target_notebook",
)


def is_claude_event(event: dict | None) -> bool:
    """Claude Code sends hook_event_name, Grok Build sends hookEventName."""
    return bool(event) and "hook_event_name" in event


def deny_output(event: dict | None, reason: str) -> str:
    if is_claude_event(event):
        return json.dumps(
            {
                "hookSpecificOutput": {
                    "hookEventName": "PreToolUse",
                    "permissionDecision": "deny",
                    "permissionDecisionReason": reason,
                }
            }
        )
    return json.dumps({"decision": "deny", "reason": reason})


def current_agent() -> tuple[str, str]:
    """Name and session id of the agent this process runs under."""
    if os.environ.get("GROK_SESSION_ID"):
        return "grok-build", os.environ["GROK_SESSION_ID"]
    if os.environ.get("CLAUDECODE"):
        return "claude-code", os.environ.get("CLAUDE_CODE_SESSION_ID", "")
    return "", ""
