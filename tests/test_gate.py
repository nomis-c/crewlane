import io
import json
from pathlib import Path
from threading import Thread

import pytest

from crewlane import bg
from crewlane.board import fetch_board
from crewlane.cli import main
from crewlane.hooks import run_hook
from crewlane.status import FileEntry, parse_block, render_block
from crewlane.workspace import Workspace
from conftest import current_branch, git, live_pr
from fake_github import FakePR


def hook(repo: Path, monkeypatch, event: dict, capsys) -> tuple[int, str]:
    monkeypatch.chdir(repo)
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(event)))
    code = run_hook("pre-tool-use")
    out = capsys.readouterr().out
    return code, out


def edit_event(repo: Path, path: str, tool: str = "search_replace") -> dict:
    return {
        "hookEventName": "pre_tool_use",
        "cwd": str(repo),
        "workspaceRoot": str(repo),
        "toolName": tool,
        "toolInput": {"path": path},
    }


def go_live(repo: Path, fake_gh, monkeypatch, capsys):
    monkeypatch.chdir(repo)
    assert main(["claim", "edit http", "--files", "app/http.py"]) == 0
    capsys.readouterr()


def seed_other(repo: Path, fake_gh, path: str, ranges: list) -> None:
    fake_gh.seed_pr(live_pr(path, ranges))
    fetch_board(Workspace.open(repo), fake_gh)


def test_not_live_denies(repo: Path, fake_gh, monkeypatch, capsys):
    code, out = hook(repo, monkeypatch, edit_event(repo, "app/http.py"), capsys)
    assert code == 2
    payload = json.loads(out)
    assert payload["decision"] == "deny"
    assert "not live" in payload["reason"]


def test_live_without_findings_allows(repo: Path, fake_gh, monkeypatch, capsys):
    go_live(repo, fake_gh, monkeypatch, capsys)
    code, out = hook(repo, monkeypatch, edit_event(repo, "README.md"), capsys)
    assert code == 0
    assert out == ""


def test_unacked_finding_denies_then_ack_allows(repo: Path, fake_gh, monkeypatch, capsys):
    go_live(repo, fake_gh, monkeypatch, capsys)
    seed_other(repo, fake_gh, "README.md", [[1, 1]])

    code, out = hook(repo, monkeypatch, edit_event(repo, "README.md"), capsys)
    assert code == 2
    assert "crewlane check README.md" in json.loads(out)["reason"]

    monkeypatch.chdir(repo)
    assert main(["ack", "README.md"]) == 0
    code, out = hook(repo, monkeypatch, edit_event(repo, "README.md"), capsys)
    assert code == 0


def test_gate_level_lines_lets_hint_through(repo: Path, fake_gh, monkeypatch, capsys):
    go_live(repo, fake_gh, monkeypatch, capsys)
    (repo / ".crewlane.toml").write_text('gate_level = "lines"\nrequire_claim = true\n', encoding="utf-8")
    seed_other(repo, fake_gh, "README.md", [[1, 1]])
    # Own ranges empty vs their 1-1: no line overlap, so HINT only.
    code, out = hook(repo, monkeypatch, edit_event(repo, "README.md"), capsys)
    assert code == 0


def test_crewlane_off_allows(repo: Path, fake_gh, monkeypatch, capsys):
    monkeypatch.setenv("CREWLANE_OFF", "1")
    code, out = hook(repo, monkeypatch, edit_event(repo, "app/http.py"), capsys)
    assert code == 0


def test_malformed_stdin_allows(repo: Path, fake_gh, monkeypatch, capsys):
    monkeypatch.chdir(repo)
    monkeypatch.setattr("sys.stdin", io.StringIO("not-json"))
    assert run_hook("pre-tool-use") == 0


def test_path_outside_repo_allows(repo: Path, fake_gh, monkeypatch, capsys):
    go_live(repo, fake_gh, monkeypatch, capsys)
    code, out = hook(repo, monkeypatch, edit_event(repo, "/tmp/outside.txt"), capsys)
    assert code == 0


def test_absolute_path_inside_repo_is_checked(repo: Path, fake_gh, monkeypatch, capsys):
    code, out = hook(repo, monkeypatch, edit_event(repo, str(repo / "README.md")), capsys)
    assert code == 2
    assert "not live" in json.loads(out)["reason"]


def replace_event(repo: Path, old: str, new: str) -> dict:
    event = edit_event(repo, "app/http.py")
    event["toolInput"].update(old_string=old, new_string=new)
    return event


def test_first_edit_on_their_lines_warns_before_the_edit(repo: Path, fake_gh, monkeypatch, capsys):
    go_live(repo, fake_gh, monkeypatch, capsys)
    seed_other(repo, fake_gh, "app/http.py", [[40, 50]])
    code, out = hook(repo, monkeypatch, replace_event(repo, "line 45\n", "mine\n"), capsys)
    assert code == 2
    assert "lines overlap with PR #12" in json.loads(out)["reason"]


def test_first_edit_on_other_lines_is_only_a_hint(repo: Path, fake_gh, monkeypatch, capsys):
    go_live(repo, fake_gh, monkeypatch, capsys)
    seed_other(repo, fake_gh, "app/http.py", [[40, 50]])
    code, out = hook(repo, monkeypatch, replace_event(repo, "line 100\n", "mine\n"), capsys)
    assert code == 2
    assert "also in PR #12" in json.loads(out)["reason"]


def test_edits_list_and_whole_file_write_are_compared(repo: Path, fake_gh, monkeypatch, capsys):
    go_live(repo, fake_gh, monkeypatch, capsys)
    seed_other(repo, fake_gh, "app/http.py", [[40, 50]])
    multi = edit_event(repo, "app/http.py")
    multi["toolInput"]["edits"] = [
        {"old_string": "line 100\n", "new_string": "a\n"},
        {"old_string": "line 45\n", "new_string": "b\n"},
    ]
    write = edit_event(repo, "app/http.py", tool="write")
    write["toolInput"]["content"] = (repo / "app/http.py").read_text(encoding="utf-8").replace("line 45\n", "b\n")
    for event in (multi, write):
        _, out = hook(repo, monkeypatch, event, capsys)
        assert "lines overlap" in json.loads(out)["reason"]


def test_check_shows_and_ack_clears_the_refused_edit(repo: Path, fake_gh, monkeypatch, capsys):
    go_live(repo, fake_gh, monkeypatch, capsys)
    seed_other(repo, fake_gh, "app/http.py", [[40, 50]])
    event = replace_event(repo, "line 45\n", "mine\n")
    assert hook(repo, monkeypatch, event, capsys)[0] == 2

    assert main(["check", "app/http.py"]) == 20
    assert "your lines: 45-45" in capsys.readouterr().out
    assert main(["ack", "app/http.py"]) == 0
    capsys.readouterr()
    assert hook(repo, monkeypatch, event, capsys)[0] == 0


def test_shell_commands_keep_the_refused_edit(repo: Path, fake_gh, monkeypatch, capsys):
    """check and ack run in the shell, and the hook fires after each of them."""
    go_live(repo, fake_gh, monkeypatch, capsys)
    seed_other(repo, fake_gh, "app/http.py", [[40, 50]])
    event = replace_event(repo, "line 45\n", "mine\n")
    assert hook(repo, monkeypatch, event, capsys)[0] == 2

    assert main(["check", "app/http.py"]) == 20
    shell = {"cwd": str(repo), "toolName": "Bash", "toolInput": {"command": "crewlane check app/http.py"}}
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(shell)))
    assert run_hook("post-tool-use") == 0
    assert main(["ack", "app/http.py"]) == 0
    capsys.readouterr()
    assert hook(repo, monkeypatch, event, capsys)[0] == 0


def test_refused_edit_is_forgotten_once_the_file_is_edited(repo: Path, fake_gh, monkeypatch, capsys):
    go_live(repo, fake_gh, monkeypatch, capsys)
    seed_other(repo, fake_gh, "app/http.py", [[40, 50]])
    hook(repo, monkeypatch, replace_event(repo, "line 45\n", "mine\n"), capsys)

    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(edit_event(repo, "app/http.py"))))
    assert run_hook("post-tool-use") == 0
    assert main(["check", "app/http.py"]) == 10


def test_background_sync_keeps_an_ack_made_meanwhile(repo: Path, fake_gh, monkeypatch, capsys):
    go_live(repo, fake_gh, monkeypatch, capsys)
    seed_other(repo, fake_gh, "app/http.py", [[40, 50]])
    real = bg.current_findings

    def ack_in_between(*args, **kwargs):
        assert main(["ack", "app/http.py"]) == 0
        return real(*args, **kwargs)

    monkeypatch.setattr(bg, "current_findings", ack_in_between)
    assert bg.run_bg() == 0
    assert "app/http.py|file|12" in Workspace.open(repo).session().acks


@pytest.mark.parametrize("ignore_file", [".gitignore", ".git/info/exclude"])
def test_files_git_ignores_need_no_claim(repo: Path, fake_gh, monkeypatch, capsys, ignore_file):
    (repo / ignore_file).write_text(".env\nmy-editor/\n", encoding="utf-8")
    for path in (".env", "my-editor/settings.json"):
        assert hook(repo, monkeypatch, edit_event(repo, path), capsys)[0] == 0
    assert hook(repo, monkeypatch, edit_event(repo, "README.md"), capsys)[0] == 2


@pytest.mark.parametrize(("good", "damaged"), [('"2026-12-18T13:04:00Z"', '"soon"'), ("[[1,1]]", '["x"]')])
def test_one_damaged_pr_does_not_disarm_the_gate(repo: Path, fake_gh, monkeypatch, capsys, good, damaged):
    go_live(repo, fake_gh, monkeypatch, capsys)
    broken = live_pr("README.md", [[1, 1]], number=13, login="eve")
    broken.body = broken.body.replace(good, damaged)
    assert damaged in broken.body
    fake_gh.seed_pr(broken)
    seed_other(repo, fake_gh, "app/http.py", [[40, 50]])
    assert hook(repo, monkeypatch, replace_event(repo, "line 45\n", "mine\n"), capsys)[0] == 2
    assert main(["board"]) == 0


def test_the_gate_knows_every_file_of_a_large_pr(repo: Path, fake_gh, monkeypatch, capsys):
    go_live(repo, fake_gh, monkeypatch, capsys)
    status = parse_block(live_pr("app/http.py", [[40, 50]]).body)
    status.files = [FileEntry(f"f{i}.py") for i in range(70)] + status.files
    fake_gh.seed_pr(FakePR(12, "agent/bob/work", render_block(status, max_files=100), labels=["agent-live"]))
    fetch_board(Workspace.open(repo), fake_gh)
    assert hook(repo, monkeypatch, replace_event(repo, "line 45\n", "mine\n"), capsys)[0] == 2


def test_a_failing_gate_is_logged(repo: Path, fake_gh, monkeypatch, capsys):
    go_live(repo, fake_gh, monkeypatch, capsys)
    monkeypatch.setattr("crewlane.hooks.cached_board", lambda ws: 1 / 0)
    assert hook(repo, monkeypatch, edit_event(repo, "README.md"), capsys)[0] == 0
    assert "ZeroDivisionError" in (repo / ".git/crewlane/bg.log").read_text(encoding="utf-8")


def test_a_broken_config_is_reported(repo: Path, fake_gh, monkeypatch, capsys):
    (repo / ".crewlane.toml").write_text("broken = = toml", encoding="utf-8")
    assert hook(repo, monkeypatch, edit_event(repo, "README.md"), capsys)[0] == 0
    assert bg.run_bg() == 0
    assert (repo / ".git/crewlane/bg.log").read_text(encoding="utf-8").count(".crewlane.toml") == 2
    assert main(["board"]) == 1
    assert ".crewlane.toml" in capsys.readouterr().err


def test_switching_branches_keeps_the_session(repo: Path, fake_gh, monkeypatch, capsys):
    go_live(repo, fake_gh, monkeypatch, capsys)
    first = current_branch(repo)
    git(repo, "checkout", "main")
    assert main(["claim", "something else"]) == 0
    git(repo, "checkout", first)
    session = Workspace.open(repo).session()
    assert (session.live, session.pr, session.goal) == (True, 1, "edit http")


def during_publish(fake_gh, *command: str) -> None:
    """Run a command at the moment another one has read the PR and is about to write it."""
    real = fake_gh.pr_body

    def pr_body(number: int) -> str:
        fake_gh.pr_body = real
        threads.append(Thread(target=main, args=(list(command),)))
        threads[-1].start()
        threads[-1].join(timeout=0.5)
        return real(number)

    threads: list[Thread] = []
    fake_gh.pr_body = pr_body
    assert main(["sync"]) == 0
    threads[0].join()


def test_a_release_during_a_sync_is_not_undone(repo: Path, fake_gh, monkeypatch, capsys):
    go_live(repo, fake_gh, monkeypatch, capsys)
    during_publish(fake_gh, "release", "--pause")
    assert not Workspace.open(repo).session().live
    assert parse_block(fake_gh.prs[1].body).state == "paused"


def test_an_ack_during_a_sync_is_kept(repo: Path, fake_gh, monkeypatch, capsys):
    go_live(repo, fake_gh, monkeypatch, capsys)
    seed_other(repo, fake_gh, "README.md", [[1, 1]])
    during_publish(fake_gh, "ack", "README.md")
    assert Workspace.open(repo).session().acks == ["README.md|file|12"]
