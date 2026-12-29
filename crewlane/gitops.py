"""Git helpers: root, branch, merge-base, touched files and ranges, empty commit, merge-tree."""

from __future__ import annotations

import re
import subprocess
import tempfile
from pathlib import Path


class GitError(RuntimeError):
    pass


def run_git(
    args: list[str],
    cwd: Path | str | None = None,
    check: bool = True,
) -> subprocess.CompletedProcess[str]:
    proc = subprocess.run(
        ["git", *args],
        cwd=str(cwd) if cwd else None,
        text=True,
        capture_output=True,
    )
    if check and proc.returncode != 0:
        err = (proc.stderr or proc.stdout or "git failed").strip()
        raise GitError(err)
    return proc


def repo_root(cwd: Path | str | None = None) -> Path:
    proc = run_git(["rev-parse", "--show-toplevel"], cwd=cwd)
    return Path(proc.stdout.strip())


def _rev_parse_dir(flag: str, cwd: Path | str | None) -> Path:
    path = Path(rev_parse(flag, cwd=cwd))
    if not path.is_absolute():
        base = Path(cwd) if cwd else Path.cwd()
        path = (base / path).resolve()
    return path


def git_dir(cwd: Path | str | None = None) -> Path:
    return _rev_parse_dir("--git-dir", cwd)


def git_common_dir(cwd: Path | str | None = None) -> Path:
    return _rev_parse_dir("--git-common-dir", cwd)


def current_branch(cwd: Path | str | None = None) -> str:
    proc = run_git(["rev-parse", "--abbrev-ref", "HEAD"], cwd=cwd)
    return proc.stdout.strip()


def origin_url(cwd: Path | str | None = None) -> str:
    proc = run_git(["remote", "get-url", "origin"], cwd=cwd, check=False)
    if proc.returncode != 0:
        raise GitError("not inside a git repo with a GitHub origin")
    return proc.stdout.strip()


def rev_parse(ref: str, cwd: Path | str | None = None) -> str:
    return run_git(["rev-parse", ref], cwd=cwd).stdout.strip()


def merge_base(base_ref: str, cwd: Path | str | None = None) -> str:
    return run_git(["merge-base", "HEAD", base_ref], cwd=cwd).stdout.strip()


def commits_ahead(base_ref: str, cwd: Path | str | None = None) -> int:
    proc = run_git(["rev-list", "--count", f"{base_ref}..HEAD"], cwd=cwd)
    return int(proc.stdout)


def has_upstream(cwd: Path | str | None = None) -> bool:
    proc = run_git(["rev-parse", "--abbrev-ref", "@{upstream}"], cwd=cwd, check=False)
    return proc.returncode == 0


def fetch_base(base: str, cwd: Path | str | None = None) -> None:
    run_git(["fetch", "origin", base], cwd=cwd)


def fetch_all_heads(cwd: Path | str | None = None) -> None:
    run_git(["fetch", "origin", "+refs/heads/*:refs/remotes/origin/*"], cwd=cwd)


def branch_exists(name: str, cwd: Path | str | None = None, remote: bool = False) -> bool:
    ref = f"refs/remotes/origin/{name}" if remote else f"refs/heads/{name}"
    proc = run_git(["show-ref", "--verify", "--quiet", ref], cwd=cwd, check=False)
    return proc.returncode == 0


def switch_new_branch(name: str, cwd: Path | str | None = None) -> None:
    run_git(["switch", "-c", name], cwd=cwd)


def push_branch(branch: str, cwd: Path | str | None = None) -> None:
    run_git(["push", "-u", "origin", branch], cwd=cwd)


def empty_start_commit(branch: str, goal: str, cwd: Path | str | None = None) -> str:
    """Create an empty commit without touching the index."""
    tree = rev_parse("HEAD^{tree}", cwd=cwd)
    parent = rev_parse("HEAD", cwd=cwd)
    message = f"crewlane: start – {goal}"
    new = run_git(["commit-tree", tree, "-p", parent, "-m", message], cwd=cwd).stdout.strip()
    run_git(["update-ref", f"refs/heads/{branch}", new, parent], cwd=cwd)
    return new


def glob_match(path: str, pattern: str) -> bool:
    """Match repo-relative paths against simple globs, including **."""
    path = path.replace("\\", "/").removeprefix("./")
    pattern = pattern.replace("\\", "/")
    regex = ["^"]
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
    regex.append("$")
    if re.match("".join(regex), path):
        return True
    # A trailing /** also matches the directory itself.
    return pattern.endswith("/**") and path == pattern[:-3]


def path_ignored(path: str, patterns: list[str]) -> bool:
    """Like .gitignore: a pattern without a slash matches the file name in every folder."""
    norm = path.replace("\\", "/").removeprefix("./")
    name = norm.rsplit("/", 1)[-1]
    return any(glob_match(norm if "/" in pat else name, pat) for pat in patterns)


def git_ignored(path: str, cwd: Path | str | None = None) -> bool:
    """True if git ignores this untracked path, through .gitignore or a personal exclude file."""
    return run_git(["check-ignore", "-q", "--", path], cwd=cwd, check=False).returncode == 0


def default_branch(cwd: Path | str | None = None) -> str:
    proc = run_git(["symbolic-ref", "--short", "refs/remotes/origin/HEAD"], cwd=cwd, check=False)
    if proc.returncode == 0:
        return proc.stdout.strip().removeprefix("origin/")
    for name in ("main", "master"):
        if branch_exists(name, cwd=cwd, remote=True):
            return name
    return "main"


def merge_ranges(ranges: list[list[int]]) -> list[list[int]]:
    if not ranges:
        return []
    ordered = sorted([a, b] for a, b in ranges)
    merged = [ordered[0]]
    for start, end in ordered[1:]:
        last = merged[-1]
        if start <= last[1] + 2:  # touch or lie within 1 line
            last[1] = max(last[1], end)
        else:
            merged.append([start, end])
    return merged


_DIFF_GIT = re.compile(r"^diff --git a/(.*) b/(.*)$")
_HUNK = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")


def parse_diff_ranges(diff_text: str) -> dict[str, list[list[int]]]:
    files: dict[str, list[list[int]]] = {}
    current: str | None = None
    deleted = False
    for line in diff_text.splitlines():
        git_line = _DIFF_GIT.match(line)
        if git_line:
            current = git_line.group(1)
            deleted = False
            files.setdefault(current, [])
            continue
        if current is None:
            continue
        if line.startswith("+++ /dev/null"):
            deleted = True
            files[current] = [[1, 999999]]
            continue
        if deleted:
            continue
        hunk = _HUNK.match(line)
        if not hunk:
            continue
        start = int(hunk.group(1))
        count = 1 if hunk.group(2) is None else int(hunk.group(2))
        if count == 0:
            rng = [start, start]
        else:
            rng = [start, start + count - 1]
        files[current].append(rng)
    return {path: merge_ranges(ranges) for path, ranges in files.items()}


def _merge_base_with(base: str, root: Path) -> str:
    try:
        return merge_base(f"origin/{base}", cwd=root)
    except GitError:
        return merge_base(base, cwd=root)


def untracked_files(cwd: Path | str | None = None) -> list[str]:
    return run_git(["ls-files", "--others", "--exclude-standard"], cwd=cwd).stdout.splitlines()


def touched_files(
    base: str,
    ignore: list[str],
    cwd: Path | str | None = None,
) -> dict[str, list[list[int]]]:
    root = Path(cwd) if cwd else repo_root()
    mb = _merge_base_with(base, root)
    proc = run_git(
        ["diff", "-U0", "--no-color", "--no-ext-diff", "-M", mb],
        cwd=root,
    )
    touched = parse_diff_ranges(proc.stdout)
    for path in untracked_files(root):
        touched.setdefault(path, [])
    return {path: ranges for path, ranges in touched.items() if not path_ignored(path, ignore)}


def merge_tree_conflicts(ref_a: str, ref_b: str, cwd: Path | str | None = None) -> list[str] | None:
    """Return conflicting files, empty list if clean, or None if the command failed."""
    proc = run_git(
        ["merge-tree", "--write-tree", "--name-only", "--no-messages", ref_a, ref_b],
        cwd=cwd,
        check=False,
    )
    if proc.returncode == 0:
        return []
    if proc.returncode == 1:
        return proc.stdout.splitlines()[1:]  # the first line is the tree id
    return None


def ranges_after_edit(base: str, path: str, text: str, cwd: Path | str | None = None) -> list[list[int]]:
    """Base line ranges that would differ if `path` held `text`. Empty for a file the base does not have."""
    root = Path(cwd) if cwd else repo_root()
    mb = _merge_base_with(base, root)
    shown = subprocess.run(["git", "show", f"{mb}:{path}"], cwd=str(root), capture_output=True)
    if shown.returncode != 0:
        return []
    with tempfile.TemporaryDirectory() as tmp:
        old, new = Path(tmp) / "old", Path(tmp) / "new"
        old.write_bytes(shown.stdout.replace(b"\r\n", b"\n"))
        new.write_bytes(text.replace("\r\n", "\n").encode("utf-8"))
        diff = run_git(
            ["diff", "--no-index", "-U0", "--no-color", "--no-ext-diff", str(old), str(new)],
            cwd=root,
            check=False,
        )
    return next(iter(parse_diff_ranges(diff.stdout).values()), [])
