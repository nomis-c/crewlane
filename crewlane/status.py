"""The status block in a PR description: render, parse, splice."""

from __future__ import annotations

import html
import json
import re
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from typing import Any


BEGIN = "<!-- crewlane:begin -->"
END = "<!-- crewlane:end -->"
DATA_RE = re.compile(r"<!-- crewlane:data (.*?) -->", re.DOTALL)

STATE_ICONS = {"active": "🟢 active", "paused": "⏸ paused", "done": "✅ done"}


def utc_now() -> datetime:
    return datetime.now(timezone.utc).replace(microsecond=0)


def _one_line(text: str) -> str:
    return " ".join("".join(ch for ch in text if ch.isprintable() or ch in " \t").split())


@dataclass
class FileEntry:
    path: str
    status: str = "touched"
    ranges: list[list[int]] = field(default_factory=list)


@dataclass
class Status:
    login: str
    goal: str
    heartbeat: datetime
    state: str = "active"
    role: str | None = None
    tool: str = "agent"
    base: str = "main"
    session: str = ""
    files: list[FileEntry] = field(default_factory=list)
    hidden: int = 0  # files that did not fit into the block

    def __post_init__(self) -> None:
        self.goal = _one_line(self.goal)[:200]

    @property
    def age(self) -> int:
        """Seconds since the last heartbeat."""
        return max(0, int((utc_now() - self.heartbeat).total_seconds()))

    def shown_state(self, stale_minutes: int) -> str:
        return "inactive" if self.state == "active" and self.age > stale_minutes * 60 else self.state


def _render_files(files: list[FileEntry], hidden: int) -> str:
    parts = []
    for entry in files:
        ranges = ", ".join(f"L{a}" if a == b else f"L{a}–{b}" for a, b in entry.ranges)
        parts.append(f"`{entry.path}` {'(planned)' if entry.status == 'planned' else ranges}".rstrip())
    if hidden:
        parts.append(f"… {hidden} more")
    return " · ".join(parts) or "—"


def render_block(status: Status, max_files: int = 50) -> str:
    files = status.files[:max_files]
    hidden = len(status.files) - len(files)
    data = asdict(status) | {
        "schema": 1,
        "heartbeat": f"{status.heartbeat:%Y-%m-%dT%H:%M:%SZ}",
        "files": [asdict(entry) for entry in files],
        "hidden": hidden,
    }
    payload = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    payload = payload.replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")
    role = f" ({status.role})" if status.role else ""
    return "\n".join(
        [
            BEGIN,
            "### 🤖 Agent live",
            "| | |",
            "|---|---|",
            f"| **Who** | @{status.login}{role} · {status.tool} |",
            f"| **Goal** | {html.escape(status.goal, quote=False)} |",
            f"| **State** | {STATE_ICONS[status.state]} · heartbeat {status.heartbeat:%Y-%m-%d %H:%M} UTC |",
            f"| **Files** | {_render_files(files, hidden)} |",
            f"<!-- crewlane:data {payload} -->",
            END,
        ]
    )


def _from_data(data: dict[str, Any]) -> Status:
    return Status(
        login=_one_line(data["login"]),
        goal=data["goal"],
        heartbeat=datetime.fromisoformat(data["heartbeat"]).astimezone(timezone.utc),
        state=_one_line(data["state"]),
        role=_one_line(data["role"]) if data["role"] else None,
        tool=data["tool"],
        base=data["base"],
        session=data["session"],
        files=[
            FileEntry(_one_line(item["path"]), item["status"], [[int(a), int(b)] for a, b in item["ranges"]])
            for item in data["files"]
        ],
        hidden=int(data.get("hidden", 0)),
    )


def parse_block(body: str) -> Status | None:
    """The status in a PR description. Anyone can edit a description, so a block that does not add up is no block."""
    match = DATA_RE.search(body)
    if match is None or BEGIN not in body or END not in body:
        return None
    try:
        data = json.loads(match[1])
        return _from_data(data) if data["schema"] == 1 else None
    except (AttributeError, KeyError, OverflowError, TypeError, ValueError):
        return None


def splice_body(existing: str, block: str) -> str:
    if BEGIN in existing and END in existing:
        return existing[: existing.index(BEGIN)] + block + existing[existing.index(END) + len(END) :]
    return f"{block}\n\n{existing}" if existing else f"{block}\n"
