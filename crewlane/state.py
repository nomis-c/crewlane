"""Local state files, atomic writes, and locking. Everything lives inside .git/."""

from __future__ import annotations

import json
import os
import time
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path
from typing import Any, Iterator

from crewlane.gitops import git_common_dir, git_dir


def shared_dir(cwd: Path | str | None = None) -> Path:
    path = git_common_dir(cwd) / "crewlane"
    path.mkdir(parents=True, exist_ok=True)
    return path


def local_dir(cwd: Path | str | None = None) -> Path:
    path = git_dir(cwd) / "crewlane"
    path.mkdir(parents=True, exist_ok=True)
    return path


def atomic_write(path: Path, text: str) -> None:
    tmp = path.with_name(path.name + f".{os.getpid()}.tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def read_json(path: Path, default: Any) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return default


def write_json(path: Path, data: Any) -> None:
    atomic_write(path, json.dumps(data, indent=2, sort_keys=True) + "\n")


@contextmanager
def file_lock(path: Path) -> Iterator[bool]:
    """Yield whether the lock could be taken. Never waits; closing the file releases it."""
    if os.name == "nt":
        yield True
        return
    import fcntl

    with open(path, "a+", encoding="utf-8") as fh:
        try:
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            yield False
            return
        yield True


@dataclass
class Session:
    """One working copy's live session. `live` is true only while the published state is active."""

    branch: str = ""
    pr: int | None = None
    goal: str = ""
    planned: list[str] = field(default_factory=list)
    touched: dict[str, list] = field(default_factory=dict)
    acks: list[str] = field(default_factory=list)
    last_sync: float = 0
    last_fetch: float = 0
    commented_keys: list[str] = field(default_factory=list)
    pending_ranges: dict[str, list] = field(default_factory=dict)  # lines of refused edits
    published: str = "paused"

    @property
    def live(self) -> bool:
        return self.published == "active"

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> Session:
        return cls(**{f.name: raw[f.name] for f in fields(cls) if f.name in raw})


def load_state(cwd: Path | str | None = None, branch: str | None = None) -> Session:
    session = Session.from_dict(read_json(local_dir(cwd) / "state.json", {}))
    if branch is not None and session.branch and session.branch != branch:
        return Session(branch=branch)
    return session


def save_state(session: Session, cwd: Path | str | None = None) -> None:
    write_json(local_dir(cwd) / "state.json", asdict(session))


def load_me(cwd: Path | str | None = None) -> dict[str, Any]:
    return read_json(shared_dir(cwd) / "me.json", {})


def save_me(data: dict[str, Any], cwd: Path | str | None = None) -> None:
    write_json(shared_dir(cwd) / "me.json", data)


def load_board_cache(cwd: Path | str | None = None) -> dict[str, Any]:
    return read_json(shared_dir(cwd) / "board.json", {"fetched_at": 0, "entries": []})


def save_board_cache(data: dict[str, Any], cwd: Path | str | None = None) -> None:
    write_json(shared_dir(cwd) / "board.json", data)


def append_bg_log(message: str, cwd: Path | str | None = None) -> None:
    path = shared_dir(cwd) / "bg.log"
    try:
        if path.exists() and path.stat().st_size > 1_000_000:
            path.write_text("", encoding="utf-8")
        with path.open("a", encoding="utf-8") as fh:
            fh.write(f"{time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())} {message}\n")
    except OSError:
        return
