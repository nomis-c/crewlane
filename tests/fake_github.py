"""GitHub in memory, as far as crewlane can tell the difference."""

from __future__ import annotations

from dataclasses import dataclass, field

from crewlane.gh import Comment, GitHubError, LivePR


@dataclass
class FakePR:
    """Has everything a BranchPR has, plus what the tests look at."""

    number: int
    head: str
    body: str = ""
    title: str = ""
    is_draft: bool = True
    author_association: str = "COLLABORATOR"
    open: bool = True
    labels: list[str] = field(default_factory=list)
    from_fork: bool = False

    @property
    def url(self) -> str:
        return f"https://github.com/acme/demo/pull/{self.number}"


class FakeGitHub:
    def __init__(self, login: str = "alice"):
        self.login = login
        self.prs: dict[int, FakePR] = {}
        self.comments: dict[int, list[Comment]] = {}
        self.labels: set[str] = set()
        self.next_comment = 1
        self.fail_draft = False
        self.created_drafts: list[bool] = []
        self.calls: list[str] = []

    def __getattribute__(self, name: str):
        value = object.__getattribute__(self, name)
        if callable(value) and name not in {"seed_pr", "pr_for_branch"}:
            self.calls.append(name)
        return value

    def seed_pr(self, pr: FakePR) -> None:
        self.prs[pr.number] = pr
        self.comments.setdefault(pr.number, [])

    def pr_for_branch(self, branch: str) -> FakePR | None:
        own = [pr for pr in self.prs.values() if pr.head == branch and not pr.from_fork]
        return max(own, key=lambda pr: (pr.open, pr.number), default=None)

    def me(self) -> str:
        return self.login

    def repo(self) -> str:
        return "acme/demo"

    def list_live_prs(self, label: str) -> list[LivePR]:
        return [
            LivePR(pr.number, pr.head, pr.author_association, pr.body)
            for pr in self.prs.values()
            if pr.open and label in pr.labels
        ]

    def create_pr(self, *, base: str, head: str, title: str, label: str, draft: bool) -> FakePR:
        self.created_drafts.append(draft)
        if draft and self.fail_draft:
            raise GitHubError("draft pull requests are not supported")
        pr = FakePR(max(self.prs, default=0) + 1, head, title=title, is_draft=draft, labels=[label])
        self.seed_pr(pr)
        return pr

    def pr_body(self, number: int) -> str:
        return self.prs[number].body

    def edit_pr_body(self, number: int, body: str) -> None:
        self.prs[number].body = body

    def add_label(self, number: int, label: str) -> None:
        self.prs[number].labels.append(label)

    def ensure_label(self, label: str) -> None:
        self.labels.add(label)

    def mark_ready(self, number: int) -> None:
        self.prs[number].is_draft = False

    def list_comments(self, number: int) -> list[Comment]:
        return list(self.comments.get(number, []))

    def create_comment(self, number: int, body: str) -> None:
        self.comments.setdefault(number, []).append(Comment(self.next_comment, body))
        self.next_comment += 1

    def update_comment(self, comment_id: int, body: str) -> None:
        for comments in self.comments.values():
            for comment in comments:
                if comment.id == comment_id:
                    comment.body = body
