import time
from dataclasses import replace
from datetime import timedelta
from threading import Thread

import pytest

from crewlane.bg import run_bg
from crewlane.board import fetch_board
from crewlane.cli import main
from crewlane.findings import MARKER, publish_findings
from crewlane.overlap import Finding, Level
from crewlane.status import FileEntry, parse_block, render_block, utc_now
from crewlane.workspace import Workspace
from conftest import current_branch, git, live_pr
from fake_github import FakePR


def test_warning_posts_one_findings_comment(repo, fake_gh, monkeypatch, capsys):
    (repo / ".crewlane.toml").write_text('contract = ["app/schema.py"]\n', encoding="utf-8")
    monkeypatch.chdir(repo)
    assert main(["claim", "edit schema", "--files", "app/schema.py"]) == 20
    capsys.readouterr()
    fake_gh.seed_pr(live_pr("app/schema.py", [[1, 1]]))
    code = main(["check", "app/schema.py"])
    assert code == 20
    own = fake_gh.pr_for_branch(current_branch(repo))
    comments = fake_gh.comments[own.number]
    assert len(comments) == 1
    assert MARKER in comments[0].body
    assert "WARNING" in comments[0].body

    # A second check updates the same comment instead of adding another one.
    main(["check", "app/schema.py"])
    assert len(fake_gh.comments[own.number]) == 1


def test_line_warning_notifies_without_replacing_their_findings(repo, fake_gh, monkeypatch, capsys):
    monkeypatch.chdir(repo)
    assert main(["claim", "edit readme", "--files", "README.md"]) == 0
    capsys.readouterr()
    readme = repo / "README.md"
    readme.write_text("changed by alice\n", encoding="utf-8")
    git(repo, "add", "README.md")
    git(repo, "commit", "-m", "touch readme")
    other = live_pr("README.md", [[1, 1]])
    fake_gh.seed_pr(other)
    fake_gh.create_comment(other.number, f"{MARKER}\n### crewlane findings\n\nkept\n")
    fetch_board(Workspace.open(repo), fake_gh)
    assert main(["check", "README.md"]) == 20
    bodies = [comment.body for comment in fake_gh.comments[other.number]]
    assert any(body.startswith(MARKER) and "kept" in body for body in bodies)
    assert any("crewlane:notice" in body for body in bodies)
    main(["check", "README.md"])
    notices = [comment for comment in fake_gh.comments[other.number] if "crewlane:notice" in comment.body]
    assert len(notices) == 1


def warnings(body: str) -> list[str]:
    return [line.split("`")[1] for line in body.splitlines() if line.startswith("- **WARNING**")]


@pytest.fixture
def overlap(repo, fake_gh, monkeypatch, capsys):
    """Alice (PR 1) changed two files that Bob's PR 12 also changes. Returns a function that runs the worker."""
    monkeypatch.chdir(repo)
    assert main(["claim", "edit two files", "--files", "README.md"]) == 0
    (repo / "README.md").write_text("alice\n", encoding="utf-8")
    (repo / "app/schema.py").write_text("alice\n", encoding="utf-8")
    bob = live_pr("README.md", [[1, 1]])
    both = parse_block(bob.body)
    both.heartbeat = utc_now()
    both.files.append(FileEntry("app/schema.py", ranges=[[1, 1]]))
    bob.body = render_block(both)
    fake_gh.seed_pr(bob)

    def work():
        fetch_board(Workspace.open(repo), fake_gh)
        assert run_bg() == 0

    work()
    return work


def test_a_notice_names_every_overlapping_file(fake_gh, overlap):
    assert warnings(fake_gh.comments[12][0].body) == ["README.md", "app/schema.py"]


def test_checking_another_file_keeps_the_findings(fake_gh, overlap):
    assert main(["check", "app/http.py"]) == 0
    assert warnings(fake_gh.comments[1][0].body) == ["README.md", "app/schema.py"]


def test_comments_are_cleared_once_the_overlap_is_gone(fake_gh, overlap):
    fake_gh.prs[12].body = render_block(parse_block(live_pr("app/http.py", []).body))
    overlap()
    for number in (1, 12):
        assert "No current WARNINGs." in fake_gh.comments[number][0].body


@pytest.fixture
def dave(repo, fake_gh) -> Workspace:
    ws = replace(Workspace.open(repo), branch="agent/dave/x", login="dave", repo="acme/demo")
    with ws.edit_session() as session:
        session.pr, session.published = 30, "active"
    fake_gh.seed_pr(FakePR(30, "agent/dave/x"))
    return ws


def test_two_agents_do_not_overwrite_each_others_notice(fake_gh, overlap, dave):
    publish_findings(dave, fake_gh, [Finding("README.md", "lines", Level.WARNING, "", "", pr_number=12)])
    assert len(fake_gh.comments[12]) == 2


def test_two_commands_at_once_create_one_comment(fake_gh, dave):
    real = fake_gh.list_comments

    def slow(number):
        comments = real(number)
        time.sleep(0.2)
        return comments

    fake_gh.list_comments = slow
    finding = Finding("README.md", "owner", Level.WARNING, "", "")
    threads = [Thread(target=publish_findings, args=(dave, fake_gh, [finding])) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert len(fake_gh.comments[30]) == 1


def test_an_unchanged_finding_costs_no_request(fake_gh, overlap, monkeypatch):
    later = utc_now() + timedelta(seconds=30)  # "0s ago" becomes "30s ago"
    monkeypatch.setattr("crewlane.status.utc_now", lambda: later)
    fake_gh.calls.clear()
    assert run_bg() == 0
    assert fake_gh.calls == []


def test_text_from_other_prs_is_escaped(repo, fake_gh, overlap):
    status = parse_block(fake_gh.prs[12].body)
    status.login = status.goal = "<img src=x>"
    fake_gh.prs[12].body = render_block(status)
    overlap()
    assert "<img" not in fake_gh.comments[1][0].body
