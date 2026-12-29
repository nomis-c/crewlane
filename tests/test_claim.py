from pathlib import Path

import pytest

from crewlane.cli import main
from crewlane.gh import GitHubError
from crewlane.gitops import current_branch
from crewlane.state import load_state
from crewlane.status import parse_block
from conftest import git


def run_cli(repo: Path, monkeypatch, *args: str) -> int:
    monkeypatch.chdir(repo)
    return main(list(args))


def test_claim_on_main_creates_branch_and_empty_commit(repo: Path, fake_gh, monkeypatch, capsys):
    (repo / "staged.txt").write_text("keep me staged\n", encoding="utf-8")
    git(repo, "add", "staged.txt")
    code = run_cli(repo, monkeypatch, "claim", "Web search", "--files", "app/http.py")
    assert code == 0
    branch = current_branch(repo)
    assert branch.startswith("agent/alice/")
    log = git(repo, "log", "-1", "--pretty=%s").strip()
    assert log.startswith("crewlane: start")
    files = git(repo, "show", "--pretty=", "--name-only", "HEAD").strip()
    assert files == ""
    assert "staged.txt" in git(repo, "diff", "--cached", "--name-only")
    remote_branches = git(repo, "ls-remote", "--heads", "origin")
    assert branch in remote_branches
    assert fake_gh.labels == {"agent-live"}
    pr = fake_gh.pr_for_branch(branch)
    assert pr is not None
    assert "agent-live" in pr.labels
    status = parse_block(pr.body)
    assert status is not None
    assert status.goal == "Web search"
    assert any(f.path == "app/http.py" for f in status.files)
    out = capsys.readouterr().out
    assert pr.url in out


def test_draft_fallback(repo: Path, fake_gh, monkeypatch):
    fake_gh.fail_draft = True
    code = run_cli(repo, monkeypatch, "claim", "fallback draft")
    assert code == 0
    pr = next(iter(fake_gh.prs.values()))
    assert pr.title.startswith("[agent WIP]")
    assert pr.is_draft is False
    assert fake_gh.created_drafts == [True, False]


def test_second_claim_updates_goal(repo: Path, fake_gh, monkeypatch):
    assert run_cli(repo, monkeypatch, "claim", "first goal", "--files", "a.py") == 0
    assert run_cli(repo, monkeypatch, "claim", "second goal", "--files", "b.py") == 0
    assert len(fake_gh.prs) == 1
    pr = next(iter(fake_gh.prs.values()))
    status = parse_block(pr.body)
    assert status is not None
    assert status.goal == "second goal"
    assert any(f.path == "b.py" and f.status == "planned" for f in status.files)


def test_merged_pr_asks_to_restart(repo: Path, fake_gh, monkeypatch, capsys):
    assert run_cli(repo, monkeypatch, "claim", "done work") == 0
    pr = next(iter(fake_gh.prs.values()))
    pr.state = "MERGED"
    code = run_cli(repo, monkeypatch, "claim", "again")
    assert code == 1
    err = capsys.readouterr().err
    assert f"PR #{pr.number} of this branch is already merged/closed" in err


def test_claiming_a_merged_goal_again_opens_a_new_pr(repo: Path, fake_gh, monkeypatch):
    assert run_cli(repo, monkeypatch, "claim", "Web search") == 0
    branch = current_branch(repo)
    fake_gh.pr_for_branch(branch).state = "MERGED"
    git(repo, "checkout", "main")
    git(repo, "push", "origin", "--delete", branch)
    git(repo, "branch", "-D", branch)

    assert run_cli(repo, monkeypatch, "claim", "Web search") == 0
    assert current_branch(repo) == branch
    assert fake_gh.pr_for_branch(branch).state == "OPEN"


def test_release_pause_stays_paused(repo: Path, fake_gh, monkeypatch):
    assert run_cli(repo, monkeypatch, "claim", "pause me") == 0
    assert run_cli(repo, monkeypatch, "release", "--pause") == 0
    state = load_state(repo, branch=current_branch(repo))
    assert state.live is False
    pr = fake_gh.pr_for_branch(current_branch(repo))
    assert pr is not None
    status = parse_block(pr.body)
    assert status is not None
    assert status.state == "paused"
    assert run_cli(repo, monkeypatch, "sync") == 0
    status = parse_block(fake_gh.pr_for_branch(current_branch(repo)).body)
    assert status is not None
    assert status.state == "paused"


def test_unrelated_create_error_is_not_retried(repo: Path, fake_gh, monkeypatch, capsys):
    calls = {"n": 0}

    def create_pr(**kwargs):
        calls["n"] += 1
        raise GitHubError("network down")

    fake_gh.create_pr = create_pr
    code = run_cli(repo, monkeypatch, "claim", "no retry")
    assert code == 1
    assert calls["n"] == 1
    assert "network down" in capsys.readouterr().err


def test_branch_switch_starts_fresh(repo: Path, fake_gh, monkeypatch):
    assert run_cli(repo, monkeypatch, "claim", "first goal", "--files", "a.py") == 0
    git(repo, "checkout", "main")
    session = load_state(repo, branch="main")
    assert session.live is False
    assert session.goal == ""
    assert session.planned == []


def test_help_works():
    with pytest.raises(SystemExit) as exc:
        main(["--help"])
    assert exc.value.code == 0
