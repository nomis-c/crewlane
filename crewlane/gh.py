"""The GitHub calls crewlane makes, all through the gh CLI."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from subprocess import TimeoutExpired
from typing import Any
from urllib.parse import quote

from crewlane.proc import run


class GitHubError(RuntimeError):
    pass


BOARD_QUERY = """
query($owner: String!, $name: String!, $label: String!) {
  repository(owner: $owner, name: $name) {
    pullRequests(states: OPEN, labels: [$label], first: 50, orderBy: {field: UPDATED_AT, direction: DESC}) {
      nodes { number headRefName authorAssociation body }
    }
  }
}
"""


@dataclass
class LivePR:
    """An open PR with the crewlane label."""

    number: int
    head: str
    author_association: str
    body: str


@dataclass
class BranchPR:
    """The PR of a branch in this repo."""

    number: int
    url: str
    open: bool = True
    labels: list[str] = field(default_factory=list)


@dataclass
class Comment:
    id: int
    body: str


def _run_gh(*args: str, stdin: str | None = None) -> str:
    try:
        proc = run(["gh", *args], stdin=stdin, timeout=60)
    except FileNotFoundError as exc:
        raise GitHubError("gh is missing or not logged in") from exc
    except TimeoutExpired as exc:
        raise GitHubError("gh got no answer from GitHub within a minute") from exc
    if proc.returncode == 0:
        return proc.stdout
    err = (proc.stderr or proc.stdout).strip()
    if proc.returncode == 4 or "HTTP 401" in err:  # gh exits with 4 when it has no login
        raise GitHubError("gh is missing or not logged in")
    raise GitHubError(err.splitlines()[0] if err else "gh failed")


class GhCli:
    def _rest(self, path: str, *args: str, **fields: Any) -> Any:
        """Call the REST API of this repo; gh fills in {owner} and {repo}."""
        if fields:
            args += ("--input", "-")
        raw = _run_gh("api", f"repos/{{owner}}/{{repo}}/{path}", *args, stdin=json.dumps(fields) if fields else None)
        return json.loads(raw)

    def me(self) -> str:
        return _run_gh("api", "user", "-q", ".login").strip()

    def repo(self) -> str:
        return _run_gh("repo", "view", "--json", "nameWithOwner", "-q", ".nameWithOwner").strip()

    def list_live_prs(self, label: str) -> list[LivePR]:
        raw = _run_gh(
            "api", "graphql", "-F", "owner={owner}", "-F", "name={repo}", "-f", f"label={label}", "-f", f"query={BOARD_QUERY}"
        )
        return [
            LivePR(node["number"], node["headRefName"], node["authorAssociation"], node["body"])
            for node in json.loads(raw)["data"]["repository"]["pullRequests"]["nodes"]
        ]

    def pr_for_branch(self, branch: str) -> BranchPR | None:
        """The newest PR of a branch in this repo, an open one first. A fork's branch of that name is no match."""
        prs = self._rest(f"pulls?state=all&head={{owner}}%3A{quote(branch, safe='')}")
        pr = min(prs, key=lambda pr: pr["state"] != "open", default=None)
        return pr and BranchPR(pr["number"], pr["html_url"], pr["state"] == "open", [label["name"] for label in pr["labels"]])

    def create_pr(self, *, base: str, head: str, title: str, label: str, draft: bool) -> BranchPR:
        url = _run_gh(
            "pr", "create", "--base", base, "--head", head, "--title", title, "--body", "", "--label", label,
            *(["--draft"] if draft else []),
        ).strip()
        return BranchPR(int(url.rsplit("/", 1)[-1]), url, labels=[label])

    # `gh pr edit` queries classic Projects and fails on repos that still have them.
    def pr_body(self, number: int) -> str:
        return self._rest(f"pulls/{number}")["body"] or ""

    def edit_pr_body(self, number: int, body: str) -> None:
        self._rest(f"pulls/{number}", "--method", "PATCH", body=body)

    def add_label(self, number: int, label: str) -> None:
        self._rest(f"issues/{number}/labels", labels=[label])

    def ensure_label(self, label: str) -> None:
        _run_gh(
            "label", "create", label, "--color", "0E8A16", "--description", "crewlane: an agent is working on this", "--force"
        )

    def mark_ready(self, number: int) -> None:
        try:
            _run_gh("pr", "ready", str(number))
        except GitHubError:
            return

    def list_comments(self, number: int) -> list[Comment]:
        return [Comment(item["id"], item["body"]) for item in self._rest(f"issues/{number}/comments", "--paginate")]

    def create_comment(self, number: int, body: str) -> None:
        self._rest(f"issues/{number}/comments", body=body)

    def update_comment(self, comment_id: int, body: str) -> None:
        self._rest(f"issues/comments/{comment_id}", "--method", "PATCH", body=body)
