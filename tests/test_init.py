from pathlib import Path

import pytest

from crewlane.cli import main
from crewlane.config import load_config
from conftest import git


@pytest.mark.parametrize("branch", ["main", "master", "develop"])
def test_init_uses_the_default_branch_of_the_repo(repo: Path, fake_gh, monkeypatch, branch):
    if branch != "main":
        git(repo, "checkout", "-b", branch)
        git(repo, "push", "-u", "origin", branch)
    git(repo, "symbolic-ref", "refs/remotes/origin/HEAD", f"refs/remotes/origin/{branch}")
    monkeypatch.chdir(repo)
    assert main(["init"]) == 0
    assert load_config(repo).base == branch
    assert f'branches: ["{branch}"]' in (repo / ".github/workflows/crewlane.yml").read_text(encoding="utf-8")


def test_init_follows_the_base_of_an_existing_config(repo: Path, fake_gh, monkeypatch):
    (repo / ".crewlane.toml").write_text('base = "release"\n', encoding="utf-8")
    monkeypatch.chdir(repo)
    assert main(["init"]) == 0
    assert 'branches: ["release"]' in (repo / ".github/workflows/crewlane.yml").read_text(encoding="utf-8")


def test_init_before_the_first_commit(tmp_path: Path, fake_gh, monkeypatch):
    git(tmp_path, "init")
    monkeypatch.chdir(tmp_path)
    assert main(["init"]) == 0
    assert (tmp_path / ".crewlane.toml").is_file()
