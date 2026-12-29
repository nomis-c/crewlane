"""Write crewlane templates into the current repo."""

from __future__ import annotations

import json
import re
from pathlib import Path

from crewlane.config import load_config
from crewlane.gh import GitHubError, get_client
from crewlane.gitops import default_branch, repo_root
from crewlane.identity import mark_label_ok


TEMPLATES = Path(__file__).resolve().parent / "templates"

SETUP = """
After these files are on the base branch, each person does this once:
1. Run `gh auth login` (a token with `repo` scope), then check with `gh auth status`.
2. Run `uv tool install git+https://github.com/nomis-c/crewlane` (or `pipx install git+https://github.com/nomis-c/crewlane`), then check `which crewlane` and `crewlane --help`. The hooks need `crewlane` on the PATH.
3. Claude Code: start it in the repo and accept the workspace trust question. Grok Build: trust the repo's hooks once with `/hooks-trust`, or start with `grok --trust`.
4. Fill in your login under `[people]` in `.crewlane.toml`. One person can do it for everyone, in one commit.

To switch it off: start your agent with `CREWLANE_OFF=1`, for example `CREWLANE_OFF=1 claude`. For everyone at once, remove the crewlane hooks from `.claude/settings.json` and `.grok/hooks/crewlane.json`.
""".strip()


def _write_if_needed(path: Path, text: str, force: bool) -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists() and not force:
        return f"kept {path}"
    path.write_text(text, encoding="utf-8")
    return f"wrote {path}"


def _is_own_group(group: object) -> bool:
    hooks = group.get("hooks") if isinstance(group, dict) else None
    return bool(hooks) and all(
        isinstance(hook, dict) and str(hook.get("command", "")).startswith("crewlane hook ") for hook in hooks
    )


def _merge_claude_settings(path: Path) -> str:
    """Put the crewlane hooks into .claude/settings.json and keep everything else in it."""
    template = json.loads((TEMPLATES / "claude_settings.json").read_text(encoding="utf-8"))
    settings: dict = {}
    if path.exists():
        try:
            settings = json.loads(path.read_text(encoding="utf-8"))
            hooks = settings.setdefault("hooks", {})
            if not all(isinstance(groups, list) for groups in hooks.values()):
                raise ValueError("unexpected hooks")
        except (ValueError, AttributeError):
            return f"kept {path}: could not read it, add the hooks yourself from {TEMPLATES / 'claude_settings.json'}"
    hooks = settings.setdefault("hooks", {})
    for event, groups in template["hooks"].items():
        hooks[event] = [group for group in hooks.get(event, []) if not _is_own_group(group)] + groups
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(settings, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return f"updated {path}"


def _claude_md_hint(root: Path) -> str | None:
    """Claude Code reads AGENTS.md only if there is no CLAUDE.md, or if CLAUDE.md imports it."""
    found = [path for path in (root / "CLAUDE.md", root / ".claude" / "CLAUDE.md") if path.is_file()]
    if not found or any(re.search(r"@\S*AGENTS\.md", p.read_text(encoding="utf-8", errors="replace")) for p in found):
        return None
    target = "@AGENTS.md" if found[0].parent == root else "@../AGENTS.md"
    return f"{found[0]} hides AGENTS.md from Claude Code: add a line with {target} to it"


def _splice_agents(path: Path, section: str) -> str:
    begin = "<!-- crewlane:begin -->"
    end = "<!-- crewlane:end -->"
    if not path.exists():
        path.write_text(section.rstrip() + "\n", encoding="utf-8")
        return f"created {path} with the crewlane section"
    text = path.read_text(encoding="utf-8")
    if begin in text and end in text:
        start = text.index(begin)
        stop = text.index(end) + len(end)
        new = text[:start] + section.strip() + text[stop:]
    else:
        new = text.rstrip() + "\n\n" + section.strip() + "\n"
    path.write_text(new, encoding="utf-8")
    return f"updated {path}"


def run_init(force: bool = False) -> int:
    root = repo_root()
    toml_text = (TEMPLATES / "crewlane.toml").read_text(encoding="utf-8")
    toml_text = toml_text.replace('base = "main"', f'base = "{default_branch(root)}"', 1)
    print(_write_if_needed(root / ".crewlane.toml", toml_text, force))
    cfg = load_config(root)
    print(_write_if_needed(root / ".grok" / "hooks" / "crewlane.json", (TEMPLATES / "grok_hooks.json").read_text(encoding="utf-8"), force))
    print(_merge_claude_settings(root / ".claude" / "settings.json"))
    workflow = (TEMPLATES / "workflow.yml").read_text(encoding="utf-8").replace('["main"]', f'["{cfg.base}"]', 1)
    print(_write_if_needed(root / ".github" / "workflows" / "crewlane.yml", workflow, force))
    print(_splice_agents(root / "AGENTS.md", (TEMPLATES / "agents_section.md").read_text(encoding="utf-8")))
    hint = _claude_md_hint(root)
    if hint:
        print(hint)
    try:
        client = get_client()
        client.ensure_label(cfg.label)
        mark_label_ok(root)
        print(f"label {cfg.label} is ready")
    except GitHubError as exc:
        print(f"label not created: {exc}")
    print()
    print(SETUP)
    return 0
