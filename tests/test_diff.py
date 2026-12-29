from pathlib import Path

import pytest

from crewlane.config import Config
from crewlane.gitops import parse_diff_ranges, path_ignored, ranges_after_edit, touched_files
from conftest import git


def test_hunk_with_count():
    diff = """diff --git a/a.py b/a.py
--- a/a.py
+++ b/a.py
@@ -10,3 +10,4 @@
"""
    assert parse_diff_ranges(diff)["a.py"] == [[10, 12]]


def test_hunk_without_count():
    diff = """diff --git a/a.py b/a.py
--- a/a.py
+++ b/a.py
@@ -7 +7 @@
"""
    assert parse_diff_ranges(diff)["a.py"] == [[7, 7]]


def test_insertion_count_zero():
    diff = """diff --git a/a.py b/a.py
--- a/a.py
+++ b/a.py
@@ -5,0 +6,2 @@
"""
    assert parse_diff_ranges(diff)["a.py"] == [[5, 5]]


def test_ranges_merged():
    diff = """diff --git a/a.py b/a.py
--- a/a.py
+++ b/a.py
@@ -10,2 +10,2 @@
@@ -13,1 +13,1 @@
"""
    # 10-11 and 13 lie within 1 line, so they merge.
    assert parse_diff_ranges(diff)["a.py"] == [[10, 13]]


def test_deletion_and_untracked_and_ignore(repo: Path):
    target = repo / "app" / "http.py"
    target.write_text("changed\n", encoding="utf-8")
    (repo / "scratch.txt").write_text("new\n", encoding="utf-8")
    (repo / "pdocs").mkdir()
    (repo / "pdocs" / "secret.md").write_text("nope\n", encoding="utf-8")
    (repo / "README.md").unlink()

    touched = touched_files("main", [".idea/**", "pdocs/**", "data/**", ".env", "uv.lock", "*.lock", ".grok/**"], cwd=repo)
    assert "app/http.py" in touched
    assert touched["scratch.txt"] == []
    assert "pdocs/secret.md" not in touched
    assert touched["README.md"] == [[1, 1]]


def test_rename_uses_old_path(repo: Path):
    git(repo, "mv", "app/http.py", "app/http_client.py")
    touched = touched_files("main", [], cwd=repo)
    assert "app/http.py" in touched


@pytest.mark.parametrize(
    ("path", "pattern"),
    [(".env", ".env"), (".idea/workspace.xml", ".idea/**"), (".grok/hooks/crewlane.json", ".grok/**")],
)
def test_ignore_matches_dot_paths(path, pattern):
    assert path_ignored(path, [pattern])


def test_ignore_does_not_confuse_dot_and_plain_names():
    assert not path_ignored("env", [".env"])


def test_ranges_after_edit_uses_base_line_numbers(repo: Path):
    target = repo / "app" / "http.py"
    lines = target.read_text(encoding="utf-8").splitlines()
    # Ten new lines at the top shift the working copy away from the base.
    target.write_text("\n".join(["new"] * 10 + lines) + "\n", encoding="utf-8")
    after = target.read_text(encoding="utf-8").replace("line 50\n", "changed\n")
    assert [50, 50] in ranges_after_edit("main", "app/http.py", after, cwd=repo)


def test_ranges_after_edit_of_new_file_is_empty(repo: Path):
    assert ranges_after_edit("main", "app/new.py", "x\n", cwd=repo) == []


@pytest.mark.parametrize("path", ["uv.lock", "web/package-lock.json", "services/api/poetry.lock"])
def test_default_ignore_covers_lock_files_at_any_depth(path):
    assert path_ignored(path, Config().ignore)


@pytest.mark.parametrize("path", ["data/input.csv", ".grok/hooks/x.json", ".idea/x.xml", "pdocs/a.md"])
def test_default_ignore_names_no_project_specific_folders(path):
    assert not path_ignored(path, Config().ignore)


def test_pattern_with_a_slash_stays_anchored():
    assert not path_ignored("lib/docs/a.md", ["docs/**"])


@pytest.mark.parametrize(
    "setting",
    [
        "diff.noprefix=true",
        "diff.mnemonicPrefix=true",
        "diff.srcPrefix=x/",
        "diff.interHunkContext=20",
        "diff.renames=copies",
        "diff.external=false",
        "diff.upper.textconv=wc -c",
        "color.ui=always",
    ],
)
def test_git_settings_of_the_user_do_not_matter(repo: Path, setting):
    git(repo, "config", *setting.split("=", 1))
    (repo / ".git/info/attributes").write_text("*.py diff=upper\n", encoding="utf-8")
    http = repo / "app/http.py"
    http.write_text(http.read_text(encoding="utf-8").replace("line 40\n", "x\n").replace("line 50\n", "x\n"), encoding="utf-8")
    assert touched_files("main", [], cwd=repo) == {"app/http.py": [[40, 40], [50, 50]]}


def test_names_and_text_that_are_not_ascii(repo: Path):
    (repo / "bär.py").write_text("1\n2\n3\n", encoding="utf-8")
    git(repo, "add", ".")
    git(repo, "commit", "-m", "umlaut")
    git(repo, "push", "origin", "main")
    (repo / "README.md").write_bytes(b"caf\xe9\n")  # Latin-1, not UTF-8
    (repo / "bär.py").write_text("1\n2\nx\n", encoding="utf-8")
    (repo / "neu ü.py").write_text("n\n", encoding="utf-8")
    assert touched_files("main", [], cwd=repo) == {"README.md": [[1, 1]], "bär.py": [[3, 3]], "neu ü.py": []}
