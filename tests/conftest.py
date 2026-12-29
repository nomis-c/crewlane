"""Temp git repo with a bare origin, plus a FakeGitHub fixture."""

from __future__ import annotations

import subprocess
from datetime import datetime, timezone
from pathlib import Path

import pytest

from crewlane.status import FileEntry, Status, render_block
from fake_github import FakeGitHub, FakePR


def git(cwd: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", *args],
        cwd=cwd,
        text=True,
        capture_output=True,
        check=True,
    )
    return proc.stdout


def current_branch(cwd: Path) -> str:
    return git(cwd, "branch", "--show-current").strip()


def live_pr(
    path: str,
    ranges: list,
    *,
    number: int = 12,
    login: str = "bob",
    head: str = "agent/bob/work",
) -> FakePR:
    """Another person's live PR, as their crewlane publishes it."""
    status = Status(
        login=login,
        goal=f"{login} work",
        heartbeat=datetime(2026, 12, 18, 13, 4, tzinfo=timezone.utc),
        files=[FileEntry(path=path, status="touched", ranges=ranges)],
    )
    return FakePR(number, head, render_block(status), title=f"[agent] {login}", labels=["agent-live"])


@pytest.fixture(autouse=True)
def clean_agent_env(monkeypatch):
    """The tests may run inside a coding agent; its variables must not leak in."""
    for name in ("CLAUDECODE", "CLAUDE_CODE_SESSION_ID", "GROK_SESSION_ID", "CREWLANE_OFF"):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture(autouse=True)
def no_background_workers(monkeypatch):
    """A spawned worker is a separate process, so it would call the real gh."""
    monkeypatch.setattr("crewlane.hooks.spawn_detached", lambda *args, **kwargs: None)


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    origin = tmp_path / "origin.git"
    work = tmp_path / "work"
    subprocess.run(["git", "init", "--bare", str(origin)], check=True, capture_output=True)
    subprocess.run(["git", "init", str(work)], check=True, capture_output=True)
    git(work, "config", "user.name", "Test User")
    git(work, "config", "user.email", "test@example.com")
    git(work, "checkout", "-b", "main")
    (work / "README.md").write_text("hello\n", encoding="utf-8")
    (work / "app").mkdir()
    (work / "app" / "http.py").write_text(
        "\n".join(f"line {i}" for i in range(1, 121)) + "\n", encoding="utf-8"
    )
    (work / "app" / "schema.py").write_text("schema\n", encoding="utf-8")
    git(work, "add", "README.md", "app/http.py", "app/schema.py")
    git(work, "commit", "-m", "init")
    git(work, "remote", "add", "origin", str(origin))
    git(work, "push", "-u", "origin", "main")
    return work


@pytest.fixture
def fake_gh(monkeypatch):
    client = FakeGitHub()
    monkeypatch.setattr("crewlane.gh.GhCli", lambda: client)
    return client
