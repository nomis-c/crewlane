"""Claude Code: hook input and output, status label, and the settings written by init."""

import io
import json
from pathlib import Path

import pytest

from crewlane.cli import main
from crewlane.hooks import run_hook
from crewlane.status import parse_block


def claude_event(repo: Path, tool: str, **tool_input) -> dict:
    return {
        "session_id": "abc123",
        "cwd": str(repo),
        "permission_mode": "default",
        "hook_event_name": "PreToolUse",
        "tool_name": tool,
        "tool_input": tool_input,
        "tool_use_id": "toolu_01",
    }


@pytest.fixture
def gate(repo: Path, fake_gh, monkeypatch, capsys):
    monkeypatch.chdir(repo)
    monkeypatch.setattr("crewlane.hooks.spawn_detached", lambda *a, **k: None)

    def run(event: dict):
        capsys.readouterr()
        monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(event)))
        code = run_hook("pre-tool-use")
        return code, capsys.readouterr()

    return run


def test_deny_uses_the_claude_code_format(repo: Path, gate):
    code, printed = gate(claude_event(repo, "Edit", file_path=str(repo / "README.md"), old_string="hello", new_string="x"))
    assert code == 2
    output = json.loads(printed.out)
    assert set(output) == {"hookSpecificOutput"}
    assert output["hookSpecificOutput"]["hookEventName"] == "PreToolUse"
    assert output["hookSpecificOutput"]["permissionDecision"] == "deny"
    assert "not live" in output["hookSpecificOutput"]["permissionDecisionReason"]
    assert "not live" in printed.err


def test_notebook_edits_are_checked(repo: Path, gate):
    code, _ = gate(claude_event(repo, "NotebookEdit", new_source="a/b", notebook_path=str(repo / "a.ipynb")))
    assert code == 2


def test_claim_from_claude_code_is_labelled(repo: Path, fake_gh, monkeypatch):
    monkeypatch.chdir(repo)
    monkeypatch.setenv("CLAUDECODE", "1")
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "abc123")
    assert main(["claim", "edit http"]) == 0
    status = parse_block(fake_gh.prs[1].body)
    assert (status.tool, status.session) == ("claude-code", "abc123")


def test_claim_from_grok_is_labelled(repo: Path, fake_gh, monkeypatch):
    monkeypatch.chdir(repo)
    monkeypatch.setenv("GROK_SESSION_ID", "g1")
    assert main(["claim", "edit http"]) == 0
    status = parse_block(fake_gh.prs[1].body)
    assert (status.tool, status.session) == ("grok-build", "g1")


def init(repo: Path, monkeypatch, *args: str) -> dict:
    monkeypatch.chdir(repo)
    assert main(["init", *args]) == 0
    return json.loads((repo / ".claude" / "settings.json").read_text(encoding="utf-8"))


def test_init_writes_claude_hooks(repo: Path, fake_gh, monkeypatch):
    hooks = init(repo, monkeypatch)["hooks"]
    gate_group = hooks["PreToolUse"][0]
    assert {"Edit", "Write", "NotebookEdit"} <= set(gate_group["matcher"].split("|"))
    assert gate_group["hooks"][0]["command"] == "crewlane hook pre-tool-use"
    assert {"SessionStart", "PostToolUse", "Stop", "SessionEnd"} <= set(hooks)


@pytest.mark.parametrize("args", [[], ["--force"]])
def test_init_keeps_existing_claude_settings(repo: Path, fake_gh, monkeypatch, args):
    own = {"matcher": "Bash", "hooks": [{"type": "command", "command": "my-check"}]}
    path = repo / ".claude" / "settings.json"
    path.parent.mkdir()
    path.write_text(json.dumps({"model": "opus", "hooks": {"PreToolUse": [own]}}), encoding="utf-8")
    first = init(repo, monkeypatch, *args)
    assert first["model"] == "opus"
    assert first["hooks"]["PreToolUse"][0] == own
    assert len(first["hooks"]["PreToolUse"]) == 2
    assert init(repo, monkeypatch, *args) == first


def test_init_leaves_unreadable_claude_settings_alone(repo: Path, fake_gh, monkeypatch, capsys):
    path = repo / ".claude" / "settings.json"
    path.parent.mkdir()
    path.write_text("{ // comment\n}", encoding="utf-8")
    monkeypatch.chdir(repo)
    assert main(["init", "--force"]) == 0
    assert path.read_text(encoding="utf-8") == "{ // comment\n}"
    assert "add the hooks yourself" in capsys.readouterr().out


@pytest.mark.parametrize(("text", "hinted"), [("rules\n", True), ("see AGENTS.md\n", True), ("@AGENTS.md\n", False)])
def test_init_says_when_claude_md_hides_agents_md(repo: Path, fake_gh, monkeypatch, capsys, text, hinted):
    (repo / "CLAUDE.md").write_text(text, encoding="utf-8")
    init(repo, monkeypatch)
    assert ("add a line with @AGENTS.md" in capsys.readouterr().out) is hinted
    assert (repo / "CLAUDE.md").read_text(encoding="utf-8") == text
