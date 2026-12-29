from pathlib import Path

import pytest

from crewlane.board import current_board
from crewlane.cli import main
from crewlane.gh import GitHubError
from crewlane.status import parse_block
from crewlane.workspace import Workspace
from conftest import current_branch, git, live_pr
from fake_github import FakePR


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
    pr.open = False
    code = run_cli(repo, monkeypatch, "claim", "again")
    assert code == 1
    err = capsys.readouterr().err
    assert f"PR #{pr.number} of this branch is already merged/closed" in err


def test_claiming_a_merged_goal_again_opens_a_new_pr(repo: Path, fake_gh, monkeypatch):
    assert run_cli(repo, monkeypatch, "claim", "Web search") == 0
    branch = current_branch(repo)
    fake_gh.pr_for_branch(branch).open = False
    git(repo, "checkout", "main")
    git(repo, "push", "origin", "--delete", branch)
    git(repo, "branch", "-D", branch)

    assert run_cli(repo, monkeypatch, "claim", "Web search") == 0
    assert current_branch(repo) == branch
    assert fake_gh.pr_for_branch(branch).open


def test_release_pause_stays_paused(repo: Path, fake_gh, monkeypatch):
    assert run_cli(repo, monkeypatch, "claim", "pause me") == 0
    assert run_cli(repo, monkeypatch, "release", "--pause") == 0
    state = Workspace.open(repo).session()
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
    session = Workspace.open(repo).session()
    assert session.live is False
    assert session.goal == ""
    assert session.planned == []


def test_help_works():
    with pytest.raises(SystemExit) as exc:
        main(["--help"])
    assert exc.value.code == 0


def test_a_merged_pr_from_main_does_not_block_claiming(repo: Path, fake_gh, monkeypatch):
    fake_gh.seed_pr(FakePR(5, "main", open=False))
    assert run_cli(repo, monkeypatch, "claim", "my task") == 0


def test_a_fork_branch_of_the_same_name_is_left_alone(repo: Path, fake_gh, monkeypatch):
    git(repo, "checkout", "-b", "patch-1")
    fake_gh.seed_pr(FakePR(6, "patch-1", body="Fixes a typo.", from_fork=True))
    assert run_cli(repo, monkeypatch, "claim", "my task") == 0
    assert (fake_gh.prs[6].body, fake_gh.prs[6].labels) == ("Fixes a typo.", [])
    assert parse_block(fake_gh.prs[7].body).goal == "my task"


def test_a_branch_started_from_origin_main_is_pushed(repo: Path, fake_gh, monkeypatch):
    git(repo, "checkout", "-b", "feature", "--track", "origin/main")
    git(repo, "commit", "--allow-empty", "-m", "work")
    assert run_cli(repo, monkeypatch, "claim", "my task") == 0
    assert "refs/heads/feature" in git(repo, "ls-remote", "origin")


def test_state_files_of_an_older_version(repo: Path, fake_gh):
    (repo / ".git/crewlane").mkdir()
    (repo / ".git/crewlane/me.json").write_text('{"login": "alice", "repo": "acme/demo", "label_ok": true}', encoding="utf-8")
    (repo / ".git/crewlane/board.json").write_text('{"fetched_at": 9e9, "entries": []}', encoding="utf-8")
    fake_gh.seed_pr(live_pr("README.md", [[1, 1]]))
    ws = Workspace.open(repo)
    assert (ws.login, ws.repo) == ("alice", "acme/demo")
    assert [entry.number for entry in current_board(ws, fake_gh, max_age=10)] == [12]


def test_a_new_label_in_the_config_is_created(repo: Path, fake_gh, monkeypatch):
    assert run_cli(repo, monkeypatch, "init") == 0
    (repo / ".crewlane.toml").write_text('label = "live-now"\n', encoding="utf-8")
    assert run_cli(repo, monkeypatch, "claim", "g") == 0
    assert "live-now" in fake_gh.labels


@pytest.mark.parametrize("spelling", ["app/http.py", "./app/http.py", "app\\http.py", "{repo}/app/http.py"])
def test_every_spelling_of_a_path_is_the_same_file(repo: Path, fake_gh, monkeypatch, spelling):
    path = spelling.format(repo=repo)
    fake_gh.seed_pr(live_pr("app/http.py", [[40, 50]]))
    assert run_cli(repo, monkeypatch, "claim", "g", "--files", path) == 10
    assert run_cli(repo, monkeypatch, "check", path) == 10
    assert run_cli(repo, monkeypatch, "ack", path) == 0
    assert Workspace.open(repo).session().acks == ["app/http.py|file|12"]


@pytest.mark.parametrize("path", ["http.py", "app/http.py"])
def test_paths_work_from_a_subfolder(repo: Path, fake_gh, monkeypatch, path):
    fake_gh.seed_pr(live_pr("app/http.py", [[40, 50]]))
    assert run_cli(repo, monkeypatch, "claim", "g") == 0
    assert run_cli(repo / "app", monkeypatch, "check", path) == 10


def test_a_path_outside_the_repo_is_an_error(repo: Path, fake_gh, monkeypatch, capsys):
    assert run_cli(repo, monkeypatch, "claim", "g") == 0
    assert run_cli(repo, monkeypatch, "check", "/etc/hosts") == 1
    assert "outside this repo" in capsys.readouterr().err
