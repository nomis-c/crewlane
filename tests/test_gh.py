"""GhCli against a stand-in for the gh process."""

from subprocess import CompletedProcess, TimeoutExpired

import pytest

from crewlane.gh import BranchPR, GhCli, GitHubError


def answer(monkeypatch, code: int, stderr: str) -> None:
    monkeypatch.setattr("crewlane.gh.run", lambda command, **kwargs: CompletedProcess(command, code, "", stderr))


def test_an_error_about_an_auth_branch_is_not_a_login_problem(monkeypatch):
    message = "GraphQL: No commits between main and agent/alice/refactor-auth (createPullRequest)"
    answer(monkeypatch, 1, message)
    with pytest.raises(GitHubError, match="No commits between"):
        GhCli().me()


@pytest.mark.parametrize(("code", "stderr"), [(4, "To get started with GitHub CLI, please run: gh auth login"), (1, "gh: Bad credentials (HTTP 401)")])
def test_a_missing_or_expired_login_is_named(monkeypatch, code, stderr):
    answer(monkeypatch, code, stderr)
    with pytest.raises(GitHubError, match="not logged in"):
        GhCli().me()


def test_a_hanging_gh_is_an_error(monkeypatch):
    """Other processes wait for the one that writes to GitHub, so it must not wait forever."""

    def hang(command, stdin, timeout):
        raise TimeoutExpired(command, timeout)

    monkeypatch.setattr("crewlane.gh.run", hang)
    with pytest.raises(GitHubError, match="no answer"):
        GhCli().me()


def test_the_pr_of_a_branch(monkeypatch):
    paths = []

    def rest(self, path):
        paths.append(path)
        return prs

    monkeypatch.setattr(GhCli, "_rest", rest)
    prs = [{"number": n, "html_url": f"u{n}", "state": state, "labels": [{"name": "l"}]} for n, state in ((9, "closed"), (8, "open"), (7, "open"))]
    assert GhCli().pr_for_branch("agent/alice/x&y") == BranchPR(8, "u8", True, ["l"])
    assert paths == ["pulls?state=all&head={owner}%3Aagent%2Falice%2Fx%26y"]
    prs = prs[:1]
    assert GhCli().pr_for_branch("x") == BranchPR(9, "u9", False, ["l"])
    prs = []
    assert GhCli().pr_for_branch("x") is None
