from pathlib import Path

from crewlane.ci import MARKER, run_ci
from crewlane.gitops import merge_tree_conflicts
from conftest import git, live_pr


def test_merge_tree_reports_conflict(repo: Path):
    git(repo, "checkout", "-b", "agent/alice/one")
    (repo / "README.md").write_text("alice\n", encoding="utf-8")
    git(repo, "add", "README.md")
    git(repo, "commit", "-m", "alice")
    git(repo, "push", "-u", "origin", "agent/alice/one")

    git(repo, "checkout", "main")
    git(repo, "checkout", "-b", "agent/bob/two")
    (repo / "README.md").write_text("bob\n", encoding="utf-8")
    git(repo, "add", "README.md")
    git(repo, "commit", "-m", "bob")
    git(repo, "push", "-u", "origin", "agent/bob/two")
    git(repo, "fetch", "origin")

    files = merge_tree_conflicts("origin/agent/alice/one", "origin/agent/bob/two", cwd=repo)
    assert files is not None
    assert "README.md" in files


def test_conflict_comment_created_once_and_updated_only_on_change(repo: Path, fake_gh, monkeypatch):
    git(repo, "checkout", "-b", "agent/alice/one")
    (repo / "README.md").write_text("alice\n", encoding="utf-8")
    git(repo, "add", "README.md")
    git(repo, "commit", "-m", "alice")
    git(repo, "push", "-u", "origin", "agent/alice/one")

    git(repo, "checkout", "main")
    git(repo, "checkout", "-b", "agent/bob/two")
    (repo / "README.md").write_text("bob\n", encoding="utf-8")
    git(repo, "add", "README.md")
    git(repo, "commit", "-m", "bob")
    git(repo, "push", "-u", "origin", "agent/bob/two")

    fake_gh.seed_pr(live_pr("README.md", [[1, 1]], number=1, login="alice", head="agent/alice/one"))
    fake_gh.seed_pr(live_pr("README.md", [[1, 1]], number=2, login="bob", head="agent/bob/two"))
    monkeypatch.chdir(repo)

    assert run_ci() == 0
    assert len(fake_gh.comments[1]) == 1
    assert MARKER in fake_gh.comments[1][0].body
    first = fake_gh.comments[1][0].body

    assert run_ci() == 0
    assert len(fake_gh.comments[1]) == 1
    assert fake_gh.comments[1][0].body == first


def test_no_comment_when_clean(repo: Path, fake_gh, monkeypatch):
    git(repo, "checkout", "-b", "agent/alice/clean")
    (repo / "alice.txt").write_text("a\n", encoding="utf-8")
    git(repo, "add", "alice.txt")
    git(repo, "commit", "-m", "alice")
    git(repo, "push", "-u", "origin", "agent/alice/clean")

    fake_gh.seed_pr(live_pr("README.md", [[1, 1]], number=3, login="alice", head="agent/alice/clean"))
    monkeypatch.chdir(repo)
    assert run_ci() == 0
    assert fake_gh.comments.get(3, []) == []
