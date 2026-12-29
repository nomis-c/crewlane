"""One working copy: where it is, its config, and what crewlane keeps about it inside .git/."""

from __future__ import annotations

import json
import os
import sys
import time
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field, fields, replace
from functools import cached_property
from pathlib import Path
from typing import Any, ContextManager, Iterator
from urllib.parse import quote

from crewlane.config import Config, load_config
from crewlane.gh import GhCli
from crewlane.gitops import run_git, touched_files

if sys.platform == "win32":
    import msvcrt

    def _flock(fd: int, wait: bool) -> None:
        while True:
            try:
                return msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            except PermissionError:  # someone else has it; LK_LOCK would give up after 10 seconds
                if not wait:
                    raise
                time.sleep(0.05)

else:
    import fcntl

    def _flock(fd: int, wait: bool) -> None:
        fcntl.flock(fd, fcntl.LOCK_EX if wait else fcntl.LOCK_EX | fcntl.LOCK_NB)


@contextmanager
def file_lock(path: Path, *, wait: bool) -> Iterator[bool]:
    """Hold a lock until the block ends. Without wait, yield False if someone else has it."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "ab") as fh:
        try:
            _flock(fh.fileno(), wait)
        except OSError:
            yield False
        else:
            yield True


def read_json(path: Path, default: Any) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    os.replace(tmp, path)


@dataclass
class Session:
    """What one branch has claimed. Stored per branch, so it survives switching away and back."""

    pr: int = 0  # 0 before the first claim
    goal: str = ""
    planned: list[str] = field(default_factory=list)
    published: str = "paused"
    acks: list[str] = field(default_factory=list)
    refused: dict[str, list] = field(default_factory=dict)  # path: lines of an edit the gate refused
    comments: dict[str, str] = field(default_factory=dict)  # PR number: findings we last wrote there
    last_sync: float = 0
    last_fetch: float = 0

    @property
    def live(self) -> bool:
        return self.published == "active"


@dataclass(frozen=True)
class Workspace:
    root: Path
    branch: str
    shared: Path  # for the whole clone: board, login, log
    local: Path  # for this worktree: sessions
    login: str
    repo: str

    @classmethod
    def open(cls, cwd: str | None = None) -> Workspace:
        root, common_dir, git_dir, branch = run_git(
            ["rev-parse", "--path-format=absolute", "--show-toplevel", "--git-common-dir", "--git-dir", "--abbrev-ref", "HEAD"],
            cwd,
        ).stdout.splitlines()
        shared = Path(common_dir) / "crewlane"
        me = read_json(shared / "me.json", {})
        return cls(Path(root), branch, shared, Path(git_dir) / "crewlane", me.get("login", ""), me.get("repo", ""))

    def identified(self, client: GhCli) -> Workspace:
        """With login and repo filled in. GitHub is asked once per clone."""
        if self.login:
            return self
        login, repo = client.me(), client.repo()
        write_json(self.shared / "me.json", {"login": login, "repo": repo})
        return replace(self, login=login, repo=repo)

    @cached_property
    def cfg(self) -> Config:
        return load_config(self.root)

    @property
    def role(self) -> str | None:
        return self.cfg.role_for_login(self.login)

    @cached_property
    def touched(self) -> dict[str, list[list[int]]]:
        return touched_files(self.cfg.base, self.cfg.ignore, self.root)

    def repo_path(self, raw: str, cwd: Path | None = None) -> str | None:
        """The path as git names it, or None if it lies outside this repo."""
        path = (cwd or self.root) / raw.strip().removeprefix("file://").replace("\\", "/")
        try:
            return path.resolve().relative_to(self.root.resolve()).as_posix()
        except ValueError:
            return None

    @property
    def _session_file(self) -> Path:
        return self.local / "sessions" / f"{quote(self.branch, safe='')}.json"

    def session(self) -> Session:
        raw = read_json(self._session_file, {})
        return Session(**{f.name: raw[f.name] for f in fields(Session) if f.name in raw})

    @contextmanager
    def edit_session(self) -> Iterator[Session]:
        """Change the stored session. Commands, hooks and the worker overlap, so each writes only its own fields."""
        with file_lock(self.local / "session.lock", wait=True):
            session = self.session()
            yield session
            write_json(self._session_file, asdict(session))

    def publishing(self) -> ContextManager[bool]:
        """One writer to GitHub at a time: no older state lands on a newer one, no comment is created twice."""
        return file_lock(self.local / "publish.lock", wait=True)

    def log(self, message: str) -> None:
        path = self.shared / "bg.log"
        path.parent.mkdir(parents=True, exist_ok=True)
        mode = "w" if path.exists() and path.stat().st_size > 1_000_000 else "a"
        with path.open(mode, encoding="utf-8") as fh:
            fh.write(f"{time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())} {message}\n")
