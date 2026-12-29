"""GitHub Action: check live branches for merge conflicts and keep one comment per PR."""

from __future__ import annotations

from itertools import combinations

from crewlane import gh
from crewlane.board import fetch_board
from crewlane.findings import upsert_comment
from crewlane.gitops import branch_exists, fetch_all_heads, merge_tree_conflicts
from crewlane.workspace import Workspace


MARKER = "<!-- crewlane:conflicts -->"


def _comment(rows: list[tuple[str, list[str]]], base: str) -> str:
    if not rows:
        return f"✅ No merge conflicts with {base} or other live agent PRs."
    table = [f"| {other} | {', '.join(f'`{name}`' for name in files)} |" for other, files in rows]
    return "\n".join(["| with | files |", "|---|---|", *table])


def run_ci() -> int:
    ws = Workspace.open()
    client = gh.GhCli()
    board = fetch_board(ws, client)
    fetch_all_heads(ws.root)
    # A branch that is not on origin, as in a PR from a fork, cannot be compared.
    board = [entry for entry in board if branch_exists(entry.head, ws.root, remote=True)]

    conflicts: dict[int, list[tuple[str, list[str]]]] = {entry.number: [] for entry in board}
    for entry in board:
        files = merge_tree_conflicts(f"origin/{ws.cfg.base}", f"origin/{entry.head}", ws.root)
        if files:
            conflicts[entry.number].append((f"`{ws.cfg.base}`", files))
    for left, right in combinations(board, 2):
        files = merge_tree_conflicts(f"origin/{left.head}", f"origin/{right.head}", ws.root)
        if files:
            conflicts[left.number].append((f"#{right.number} @{right.status.login}", files))
            conflicts[right.number].append((f"#{left.number} @{left.status.login}", files))

    for number, rows in conflicts.items():
        upsert_comment(client, number, MARKER, _comment(rows, ws.cfg.base), by="the crewlane workflow", create=bool(rows))
    return 0
