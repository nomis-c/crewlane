"""Git helpers: branches, touched files and ranges, path globs, merge checks."""

from __future__ import annotations

import re
import subprocess
import tempfile
from pathlib import Path

from crewlane.proc import run


class GitError(RuntimeError):
    pass


def run_git(args: list[str], cwd: Path | str | None, check: bool = True) -> subprocess.CompletedProcess[str]:
    proc = run(["git", *args], cwd=cwd)
    if check and proc.returncode != 0:
        raise GitError((proc.stderr or proc.stdout or "git failed").strip())
    return proc


def rev_parse(ref: str, cwd: Path) -> str:
    return run_git(["rev-parse", ref], cwd).stdout.strip()


def has_origin(cwd: Path) -> bool:
    return run_git(["remote", "get-url", "origin"], cwd, check=False).returncode == 0


def commits_ahead(base_ref: str, cwd: Path) -> int:
    return int(run_git(["rev-list", "--count", f"{base_ref}..HEAD"], cwd).stdout)


def fetch_base(base: str, cwd: Path) -> None:
    run_git(["fetch", "origin", base], cwd)


def fetch_all_heads(cwd: Path) -> None:
    run_git(["fetch", "origin", "+refs/heads/*:refs/remotes/origin/*"], cwd)


def branch_exists(name: str, cwd: Path, remote: bool = False) -> bool:
    ref = f"refs/remotes/origin/{name}" if remote else f"refs/heads/{name}"
    return run_git(["show-ref", "--verify", "--quiet", ref], cwd, check=False).returncode == 0


def switch_new_branch(name: str, cwd: Path) -> None:
    run_git(["switch", "-c", name], cwd)


def push_branch(branch: str, cwd: Path) -> None:
    run_git(["push", "-u", "origin", branch], cwd)


def empty_start_commit(branch: str, goal: str, cwd: Path) -> None:
    """Create an empty commit without touching the index."""
    parent = rev_parse("HEAD", cwd)
    message = f"crewlane: start – {goal}"
    new = run_git(["commit-tree", "HEAD^{tree}", "-p", parent, "-m", message], cwd).stdout.strip()
    run_git(["update-ref", f"refs/heads/{branch}", new, parent], cwd)


def default_branch(cwd: Path) -> str:
    proc = run_git(["symbolic-ref", "--short", "refs/remotes/origin/HEAD"], cwd, check=False)
    if proc.returncode == 0:
        return proc.stdout.strip().removeprefix("origin/")
    return "master" if branch_exists("master", cwd, remote=True) and not branch_exists("main", cwd, remote=True) else "main"


def glob_match(path: str, pattern: str) -> bool:
    """Match repo-relative paths against simple globs, including **."""
    regex = []
    i = 0
    while i < len(pattern):
        if pattern[i : i + 3] == "**/":
            regex.append("(?:.*/)?")
            i += 3
        elif pattern[i : i + 2] == "**":
            regex.append(".*")
            i += 2
        elif pattern[i] == "*":
            regex.append("[^/]*")
            i += 1
        elif pattern[i] == "?":
            regex.append("[^/]")
            i += 1
        else:
            regex.append(re.escape(pattern[i]))
            i += 1
    if re.fullmatch("".join(regex), path):
        return True
    # A trailing /** also matches the directory itself.
    return pattern.endswith("/**") and path == pattern[:-3]


def path_ignored(path: str, patterns: list[str]) -> bool:
    """Like .gitignore: a pattern without a slash matches the file name in every folder."""
    name = path.rsplit("/", 1)[-1]
    return any(glob_match(path if "/" in pat else name, pat) for pat in patterns)


def git_ignored(path: str, cwd: Path) -> bool:
    """True if git ignores this untracked path, through .gitignore or a personal exclude file."""
    return run_git(["check-ignore", "-q", "--", path], cwd, check=False).returncode == 0


def merge_ranges(ranges: list[list[int]]) -> list[list[int]]:
    merged: list[list[int]] = []
    for start, end in sorted(ranges):
        if merged and start <= merged[-1][1] + 2:  # touch or lie within 1 line
            merged[-1][1] = max(merged[-1][1], end)
        else:
            merged.append([start, end])
    return merged


# Spelled out, because a user's git config can change each of these.
_DIFF = ["-c", "core.quotePath=false", "diff", "-U0", "--inter-hunk-context=0", "--no-color", "--no-ext-diff"]
_DIFF += ["--no-textconv", "--submodule=short", "--src-prefix=a/", "--dst-prefix=b/"]
_DIFF_GIT = re.compile(r"diff --git a/(.*) b/(.*)")
_HUNK = re.compile(r"@@ -(\d+)(?:,(\d+))? ")


def parse_diff_ranges(diff_text: str) -> dict[str, list[list[int]]]:
    """Changed line ranges of the old version, by old path."""
    files: dict[str, list[list[int]]] = {}
    ranges: list[list[int]] = []
    for line in diff_text.splitlines():
        if line.startswith("diff --git "):
            header = _DIFF_GIT.fullmatch(line)  # git still quotes names with control characters
            ranges = files.setdefault(header[1], []) if header else []
        elif hunk := _HUNK.match(line):
            start, count = int(hunk[1]), int(hunk[2] or 1)
            ranges.append([start, start + max(count, 1) - 1])
    return {path: merge_ranges(ranges) for path, ranges in files.items()}


def _merge_base(base: str, cwd: Path) -> str:
    proc = run_git(["merge-base", "HEAD", f"origin/{base}"], cwd, check=False)
    return (proc if proc.returncode == 0 else run_git(["merge-base", "HEAD", base], cwd)).stdout.strip()


def touched_files(base: str, ignore: list[str], cwd: Path) -> dict[str, list[list[int]]]:
    """Files that differ from the base, with the base lines that changed. Untracked files have none."""
    touched = parse_diff_ranges(run_git([*_DIFF, "-M", _merge_base(base, cwd)], cwd).stdout)
    untracked = run_git(["ls-files", "--others", "--exclude-standard", "-z"], cwd).stdout.split("\0")[:-1]
    return {
        path: touched.get(path, []) for path in dict.fromkeys([*touched, *untracked]) if not path_ignored(path, ignore)
    }


def ranges_after_edit(base: str, path: str, text: str, cwd: Path) -> list[list[int]]:
    """Base line ranges that would differ if `path` held `text`. Empty for a file the base does not have."""
    shown = run_git(["show", f"{_merge_base(base, cwd)}:{path}"], cwd, check=False)
    if shown.returncode != 0:
        return []
    with tempfile.TemporaryDirectory() as tmp:
        for name, content in (("old", shown.stdout), ("new", text)):
            (Path(tmp) / name).write_text(content, encoding="utf-8", errors="surrogateescape", newline="\n")
        diff = run_git([*_DIFF, "--no-index", "old", "new"], tmp, check=False)
    return next(iter(parse_diff_ranges(diff.stdout).values()), [])


def merge_tree_conflicts(ref_a: str, ref_b: str, cwd: Path) -> list[str]:
    """Files that would conflict. Needs git 2.38."""
    proc = run_git(["merge-tree", "--write-tree", "--name-only", "--no-messages", ref_a, ref_b], cwd, check=False)
    if proc.returncode > 1 or (proc.returncode == 1 and not proc.stdout):
        raise GitError(f"cannot compare {ref_a} with {ref_b}: {proc.stderr.strip().splitlines()[0]}")
    return proc.stdout.splitlines()[1:]  # the first line is the tree id
