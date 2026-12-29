import io
import json
from pathlib import Path

import pytest

from crewlane.board import fetch_board
from crewlane.cli import main
from crewlane.config import load_config
from crewlane.gh import PullRequest
from crewlane.hooks import run_hook
from crewlane.status import FileEntry, Status, render_block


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
    other = PullRequest(
        number=12,
        title="[agent] other",
        url="https://github.com/acme/demo/pull/12",
        is_draft=True,
        head="agent/bob/work",
        base="main",
        body=render_block(
            Status(
                login="bob",
                role="B",
                goal="Web search",
                heartbeat="2026-12-18T13:04:00Z",
                files=[FileEntry(path="README.md", status="touched", ranges=[[1, 1]])],
            )
        ),
        author="bob",
        labels=["agent-live"],
    )
    fake_gh.seed_pr(other)
    cfg = load_config(repo)
    fetch_board(fake_gh, cfg, cwd=repo)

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
    other = PullRequest(
        number=12,
        title="[agent] other",
        url="https://github.com/acme/demo/pull/12",
        is_draft=True,
        head="agent/bob/work",
        base="main",
        body=render_block(
            Status(
                login="bob",
                goal="other lines",
                heartbeat="2026-12-18T13:04:00Z",
                files=[FileEntry(path="README.md", status="touched", ranges=[[1, 1]])],
            )
        ),
        author="bob",
        labels=["agent-live"],
    )
    fake_gh.seed_pr(other)
    fetch_board(fake_gh, load_config(repo), cwd=repo)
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


def seed_other(repo: Path, fake_gh, path: str, ranges: list) -> None:
    fake_gh.seed_pr(
        PullRequest(
            number=12,
            title="[agent] other",
            url="https://github.com/acme/demo/pull/12",
            is_draft=True,
            head="agent/bob/work",
            base="main",
            body=render_block(
                Status(
                    login="bob",
                    goal="Web search",
                    heartbeat="2026-12-18T13:04:00Z",
                    files=[FileEntry(path=path, status="touched", ranges=ranges)],
                )
            ),
            author="bob",
            labels=["agent-live"],
        )
    )
    fetch_board(fake_gh, load_config(repo), cwd=repo)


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

    monkeypatch.setattr("crewlane.hooks.spawn_detached", lambda *a, **k: None)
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

    monkeypatch.setattr("crewlane.hooks.spawn_detached", lambda *a, **k: None)
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(edit_event(repo, "app/http.py"))))
    assert run_hook("post-tool-use") == 0
    assert main(["check", "app/http.py"]) == 10


def test_background_sync_keeps_an_ack_made_meanwhile(repo: Path, fake_gh, monkeypatch, capsys):
    from crewlane import bg
    from crewlane.gitops import current_branch
    from crewlane.state import load_state

    go_live(repo, fake_gh, monkeypatch, capsys)
    seed_other(repo, fake_gh, "app/http.py", [[40, 50]])
    real = bg.current_findings

    def ack_in_between(*args, **kwargs):
        assert main(["ack", "app/http.py"]) == 0
        return real(*args, **kwargs)

    monkeypatch.setattr(bg, "current_findings", ack_in_between)
    assert bg.run_bg() == 0
    assert "app/http.py|file|12" in load_state(repo, branch=current_branch(repo)).acks


@pytest.mark.parametrize("ignore_file", [".gitignore", ".git/info/exclude"])
def test_files_git_ignores_need_no_claim(repo: Path, fake_gh, monkeypatch, capsys, ignore_file):
    (repo / ignore_file).write_text(".env\nmy-editor/\n", encoding="utf-8")
    for path in (".env", "my-editor/settings.json"):
        assert hook(repo, monkeypatch, edit_event(repo, path), capsys)[0] == 0
    assert hook(repo, monkeypatch, edit_event(repo, "README.md"), capsys)[0] == 2
