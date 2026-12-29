"""argparse subcommands and exit codes."""

from __future__ import annotations

import argparse
import json
import re
import sys
import time
from dataclasses import replace
from pathlib import Path

from crewlane import gh
from crewlane.bg import run_bg
from crewlane.board import current_board, fetch_board, format_board_lines
from crewlane.ci import run_ci
from crewlane.config import ConfigError
from crewlane.findings import exit_code, format_findings, publish_findings
from crewlane.gitops import (
    GitError,
    branch_exists,
    commits_ahead,
    empty_start_commit,
    fetch_base,
    has_origin,
    push_branch,
    switch_new_branch,
)
from crewlane.hooks import run_hook
from crewlane.initcmd import run_init
from crewlane.session import current_findings, publish
from crewlane.workspace import Workspace


class CliError(RuntimeError):
    pass


def _open() -> tuple[Workspace, gh.GhCli]:
    try:
        ws = Workspace.open()
    except GitError:
        ws = None
    if ws is None or not has_origin(ws.root):
        raise CliError("not inside a git repo with a GitHub origin")
    client = gh.GhCli()
    return ws.identified(client), client


def _repo_paths(ws: Workspace, args: list[str]) -> list[str]:
    """Paths as git names them. The gate prints them from the repo root, so that works from every folder."""
    paths = []
    for arg in args:
        path = ws.repo_path(arg, Path.cwd())
        if path is None or not (ws.root / path).exists():
            path = ws.repo_path(arg)
        if path is None:
            raise CliError(f"{arg} is outside this repo")
        paths.append(path)
    return paths


def slugify(goal: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", goal.lower()).strip("-")
    return (slug or "work")[:40]


def unique_branch(base: str, ws: Workspace) -> str:
    name = base
    n = 2
    while branch_exists(name, ws.root) or branch_exists(name, ws.root, remote=True):
        suffix = f"-{n}"
        name = base[: 80 - len(suffix)] + suffix
        n += 1
    return name


def _start_branch(ws: Workspace, goal: str) -> Workspace:
    branch = unique_branch(f"{ws.cfg.branch_prefix}{ws.login}/{slugify(goal)}", ws)
    switch_new_branch(branch, ws.root)
    return replace(ws, branch=branch)


def _open_pr(ws: Workspace, client: gh.GhCli, goal: str) -> gh.BranchPR:
    """Open a draft PR, or a normal one where the repo has no drafts. publish() writes the description."""
    client.ensure_label(ws.cfg.label)
    pr = {"base": ws.cfg.base, "head": ws.branch, "label": ws.cfg.label}
    try:
        return client.create_pr(**pr, title=f"[agent] {goal[:60]}", draft=True)
    except gh.GitHubError as exc:
        if "draft" not in str(exc).lower():
            raise
    return client.create_pr(**pr, title=f"[agent WIP] {goal[:60]}", draft=False)


def cmd_claim(args: argparse.Namespace) -> int:
    ws, client = _open()
    planned = _repo_paths(ws, args.files)
    try:
        fetch_base(ws.cfg.base, ws.root)
    except GitError:
        pass

    if ws.branch == ws.cfg.base:
        ws = _start_branch(ws, args.goal)
        pr = None
    else:
        pr = client.pr_for_branch(ws.branch)
    if pr and not pr.open:
        raise CliError(
            f"PR #{pr.number} of this branch is already merged/closed. "
            f"Run: git switch {ws.cfg.base} && git pull, then claim again."
        )

    nothing_yet = commits_ahead(f"origin/{ws.cfg.base}", ws.root) == 0
    if nothing_yet:
        empty_start_commit(ws.branch, args.goal, ws.root)
    if nothing_yet or not branch_exists(ws.branch, ws.root, remote=True):
        push_branch(ws.branch, ws.root)

    if pr is None:
        pr = _open_pr(ws, client, args.goal)
    elif ws.cfg.label not in pr.labels:
        client.ensure_label(ws.cfg.label)
        client.add_label(pr.number, ws.cfg.label)

    with ws.edit_session() as session:
        session.pr = pr.number
        session.goal = args.goal
        session.planned = planned or session.planned
        session.published = "active"
    publish(ws, client)

    board = fetch_board(ws, client)
    print(pr.url)
    others = format_board_lines([entry for entry in board if entry.number != pr.number], ws.cfg.stale_minutes)
    print("\n".join(["other live agents:", *others]) if others else "other live agents: none")

    findings = current_findings(ws, board)
    for path in dict.fromkeys(f.path for f in findings):
        print("\n".join(format_findings(path, [f for f in findings if f.path == path])))
    publish_findings(ws, client, findings)
    return exit_code(findings)


def cmd_board(args: argparse.Namespace) -> int:
    ws, client = _open()
    entries = fetch_board(ws, client)
    own_pr = ws.session().pr
    if args.json:
        payload = [
            {
                "number": entry.number,
                "login": entry.status.login,
                "role": entry.status.role,
                "state": entry.status.shown_state(ws.cfg.stale_minutes),
                "goal": entry.status.goal,
                "files": [vars(item) for item in entry.status.files],
                "you": entry.number == own_pr,
            }
            for entry in entries
        ]
        print(json.dumps(payload, indent=2))
        return 0
    print("\n".join(format_board_lines(entries, ws.cfg.stale_minutes, own_pr)) or "no live agents")
    print(f"https://github.com/{ws.repo}/pulls?q=is%3Apr+is%3Aopen+label%3A{ws.cfg.label}")
    return 0


def cmd_sync(args: argparse.Namespace) -> int:
    ws, client = _open()
    session = ws.session()
    if not session.live:
        if not args.quiet:
            print("not live")
        return 0
    if args.if_due and time.time() - session.last_sync < ws.cfg.sync_interval:
        return 0
    if time.time() - session.last_fetch > 600:
        try:
            fetch_base(ws.cfg.base, ws.root)
            with ws.edit_session() as stored:
                stored.last_fetch = time.time()
        except GitError:
            pass
    publish(ws, client)
    if not args.quiet:
        print(f"synced PR #{session.pr}")
    return 0


def cmd_release(args: argparse.Namespace) -> int:
    ws, client = _open()
    if not ws.session().pr:
        if not args.quiet:
            print("not live")
        return 0
    with ws.edit_session() as session:
        session.published = "done" if args.done else "paused"
    publish(ws, client)
    if args.done:
        client.mark_ready(session.pr)
    if not args.quiet:
        print(f"PR #{session.pr} is {session.published}")
    return 0


def cmd_check(args: argparse.Namespace) -> int:
    ws, client = _open()
    if not ws.session().live:
        print("not live")
        print('Run: crewlane claim "<one sentence goal>" --files <files you plan to change>')
        return 30
    board = current_board(ws, client, max_age=10)
    by_path = {path: current_findings(ws, board, [path]) for path in _repo_paths(ws, args.paths)}
    if args.json:
        payload = [
            {
                "path": path,
                "findings": [
                    {"kind": f.kind, "level": f.level.name, "message": f.text, "pr": f.pr_number or None, "key": f.key}
                    for f in findings
                ],
            }
            for path, findings in by_path.items()
        ]
        print(json.dumps(payload, indent=2))
    else:
        for path, findings in by_path.items():
            print("\n".join(format_findings(path, findings)))
    if publish_findings(ws, client, current_findings(ws, board)) and not args.json:
        print(f"posted findings comment on PR #{ws.session().pr}")
    return exit_code([f for findings in by_path.values() for f in findings])


def cmd_ack(args: argparse.Namespace) -> int:
    ws, client = _open()
    paths = _repo_paths(ws, args.paths)
    findings = current_findings(ws, current_board(ws, client, max_age=10), paths)
    with ws.edit_session() as session:
        session.acks = list(dict.fromkeys([*session.acks, *(f.key for f in findings)]))
    print("acknowledged: " + ", ".join(paths))
    return 0


def cmd_hook(args: argparse.Namespace) -> int:
    return run_hook(args.event)


def cmd_bg(args: argparse.Namespace) -> int:
    return run_bg()


def cmd_init(args: argparse.Namespace) -> int:
    return run_init(force=args.force)


def cmd_ci(args: argparse.Namespace) -> int:
    if args.ci_command != "conflicts":
        raise CliError("usage: crewlane ci conflicts")
    return run_ci()


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="crewlane", description="Coordinate live coding agents on GitHub.")
    sub = parser.add_subparsers(dest="command", required=True)

    claim = sub.add_parser("claim", help="go live or update the goal")
    claim.add_argument("goal")
    claim.add_argument("--files", nargs="*", default=[])
    claim.set_defaults(func=cmd_claim)

    board = sub.add_parser("board", help="list live agent PRs")
    board.add_argument("--json", action="store_true")
    board.set_defaults(func=cmd_board)

    check = sub.add_parser("check", help="show findings for paths")
    check.add_argument("paths", nargs="+")
    check.add_argument("--json", action="store_true")
    check.set_defaults(func=cmd_check)

    ack = sub.add_parser("ack", help="acknowledge current findings")
    ack.add_argument("paths", nargs="+")
    ack.set_defaults(func=cmd_ack)

    sync = sub.add_parser("sync", help="update the PR status block")
    sync.add_argument("--if-due", action="store_true")
    sync.add_argument("--quiet", action="store_true")
    sync.set_defaults(func=cmd_sync)

    release = sub.add_parser("release", help="pause or finish")
    release.add_argument("--pause", action="store_true")
    release.add_argument("--done", action="store_true")
    release.add_argument("--quiet", action="store_true")
    release.set_defaults(func=cmd_release)

    hook = sub.add_parser("hook", help="hook entry for Claude Code and Grok Build")
    hook.add_argument("event")
    hook.set_defaults(func=cmd_hook)

    bg = sub.add_parser("bg", help="detached background refresh")
    bg.set_defaults(func=cmd_bg)

    init = sub.add_parser("init", help="write crewlane files into the repo")
    init.add_argument("--force", action="store_true")
    init.set_defaults(func=cmd_init)

    ci = sub.add_parser("ci", help="GitHub Action helpers")
    ci.add_argument("ci_command")
    ci.set_defaults(func=cmd_ci)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return args.func(args)
    except (CliError, ConfigError, GitError, gh.GitHubError) as exc:
        print(exc, file=sys.stderr)
        return 1
    except BrokenPipeError:
        return 0
