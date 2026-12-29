"""Status dataclass and the PR-body block: render, parse, splice."""

from __future__ import annotations

import html
import json
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any


BEGIN = "<!-- crewlane:begin -->"
END = "<!-- crewlane:end -->"
DATA_RE = re.compile(r"<!-- crewlane:data (.*?) -->", re.DOTALL)

STATE_ICONS = {
    "active": "🟢 active",
    "paused": "⏸ paused",
    "done": "✅ done",
    "inactive": "💤 inactive",
}


def utc_now() -> datetime:
    return datetime.now(timezone.utc).replace(microsecond=0)


def format_heartbeat(value: str) -> str:
    dt = parse_heartbeat(value) if value else utc_now()
    return dt.strftime("%Y-%m-%d %H:%M UTC")


def parse_heartbeat(value: str) -> datetime:
    dt = datetime.fromisoformat(value.strip())
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def clean_goal(goal: str) -> str:
    cleaned = "".join(ch for ch in goal if ch.isprintable() or ch in " \t")
    cleaned = " ".join(cleaned.split())
    return cleaned[:200]


def visible_goal(goal: str) -> str:
    return html.escape(clean_goal(goal), quote=False)


def clean_path(path: str) -> str | None:
    text = path.replace("\\", "/").strip()
    if not text or text.startswith("/") or ".." in text.split("/"):
        return None
    return text


def escape_json_text(payload: str) -> str:
    return payload.replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")


@dataclass
class FileEntry:
    path: str
    status: str = "touched"
    ranges: list[list[int]] = field(default_factory=list)
    count: int | None = None

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {"path": self.path, "status": self.status, "ranges": self.ranges}
        if self.count is not None:
            data["count"] = self.count
        return data

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> FileEntry:
        return cls(
            path=str(data["path"]),
            status=str(data.get("status", "touched")),
            ranges=data.get("ranges") or [],
            count=data.get("count"),
        )


@dataclass
class Status:
    login: str
    goal: str
    state: str = "active"
    heartbeat: str = ""
    role: str | None = None
    tool: str = "agent"
    base: str = "main"
    session: str = ""
    files: list[FileEntry] = field(default_factory=list)

    def computed_state(self, stale_minutes: int) -> str:
        if self.state != "active":
            return self.state
        if not self.heartbeat:
            return "inactive"
        age = (utc_now() - parse_heartbeat(self.heartbeat)).total_seconds()
        if age > stale_minutes * 60:
            return "inactive"
        return "active"

    def to_data(self, max_files: int = 50) -> dict[str, Any]:
        kept: list[FileEntry] = []
        for entry in self.files:
            if entry.status == "more":
                kept.append(entry)
                continue
            path = clean_path(entry.path)
            if not path:
                continue
            kept.append(FileEntry(path=path, status=entry.status, ranges=entry.ranges, count=entry.count))
        files = [entry.to_dict() for entry in kept[:max_files]]
        if len(kept) > max_files:
            files.append({"path": "...", "status": "more", "count": len(kept) - max_files, "ranges": []})
        return {
            "schema": 1,
            "tool": self.tool,
            "login": self.login,
            "role": self.role,
            "goal": clean_goal(self.goal),
            "state": self.state if self.state in {"active", "paused", "done"} else "active",
            "heartbeat": self.heartbeat or utc_now().strftime("%Y-%m-%dT%H:%M:%SZ"),
            "base": self.base,
            "session": self.session,
            "files": files,
        }

    @classmethod
    def from_data(cls, data: dict[str, Any]) -> Status:
        return cls(
            login=str(data.get("login") or ""),
            goal=clean_goal(str(data.get("goal") or "")),
            state=str(data.get("state") or "active"),
            heartbeat=str(data.get("heartbeat") or ""),
            role=data.get("role"),
            tool=str(data.get("tool") or "agent"),
            base=str(data.get("base") or "main"),
            session=str(data.get("session") or ""),
            files=[
                FileEntry.from_dict(item)
                for item in data.get("files") or []
                if isinstance(item, dict) and "path" in item
            ],
        )


def render_files(files: list[FileEntry]) -> str:
    parts = []
    for entry in files:
        if entry.status == "more":
            parts.append(f"… {entry.count} more")
        elif entry.status == "planned":
            parts.append(f"`{entry.path}` (planned)")
        elif entry.ranges:
            ranges = ", ".join(f"L{a}" if a == b else f"L{a}–{b}" for a, b in entry.ranges)
            parts.append(f"`{entry.path}` {ranges}")
        else:
            parts.append(f"`{entry.path}`")
    return " · ".join(parts) if parts else "—"


def render_block(status: Status, max_files: int = 50, stale_minutes: int = 20) -> str:
    data = status.to_data(max_files=max_files)
    shown_state = status.computed_state(stale_minutes)
    who = f"@{status.login}"
    if status.role:
        who += f" ({status.role})"
    who += f" · {status.tool}"
    icon = STATE_ICONS.get(shown_state, shown_state)
    files = [FileEntry.from_dict(item) for item in data["files"]]
    payload = escape_json_text(json.dumps(data, ensure_ascii=False, separators=(",", ":")))
    lines = [
        BEGIN,
        "### 🤖 Agent live",
        "| | |",
        "|---|---|",
        f"| **Who** | {who} |",
        f"| **Goal** | {visible_goal(status.goal)} |",
        f"| **State** | {icon} · heartbeat {format_heartbeat(status.heartbeat)} |",
        f"| **Files** | {render_files(files)} |",
        f"<!-- crewlane:data {payload} -->",
        END,
    ]
    return "\n".join(lines)


def parse_block(body: str) -> Status | None:
    if BEGIN not in body or END not in body:
        return None
    match = DATA_RE.search(body)
    if not match:
        return None
    try:
        data = json.loads(match.group(1))
    except json.JSONDecodeError:
        return None
    if not isinstance(data, dict) or data.get("schema") != 1:
        return None
    return Status.from_data(data)


def splice_body(existing: str, block: str) -> str:
    if BEGIN in existing and END in existing:
        start = existing.index(BEGIN)
        stop = existing.index(END) + len(END)
        return existing[:start] + block + existing[stop:]
    if not existing:
        return block + "\n"
    return block + "\n\n" + existing
