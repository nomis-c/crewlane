"""Temp git repo with a bare origin, plus a FakeGitHub fixture."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from crewlane.gh import FakeGitHub, PullRequest, set_client_factory
from crewlane.status import FileEntry, Status, render_block


def git(cwd: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", *args],
        cwd=cwd,
        text=True,
        capture_output=True,
        check=True,
    )
    return proc.stdout


def live_pr(
    path: str,
    ranges: list,
    *,
    number: int = 12,
    login: str = "bob",
    head: str = "agent/bob/work",
) -> PullRequest:
    """Another person's live PR, as their crewlane publishes it."""
    status = Status(
        login=login,
        goal=f"{login} work",
        heartbeat="2026-12-18T13:04:00Z",
        files=[FileEntry(path=path, status="touched", ranges=ranges)],
    )
    return PullRequest(
        number=number,
        title=f"[agent] {login}",
        url=f"https://github.com/acme/demo/pull/{number}",
        is_draft=True,
        head=head,
        base="main",
        body=render_block(status),
        author=login,
        labels=["agent-live"],
    )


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
def fake_gh():
    client = FakeGitHub(login="alice", owner="acme", name="demo")
    set_client_factory(lambda: client)
    yield client
    set_client_factory(None)
