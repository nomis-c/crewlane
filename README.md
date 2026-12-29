# `crewlane`

`crewlane` lets several people work on one GitHub repo, each with their own coding agent (Claude Code or Grok Build). It shows on GitHub what each agent is doing, warns before an edit that overlaps another agent, another person's module, or the shared contract, and reports real merge conflicts.

It never commits or pushes the agent's work. The only commit it makes is an empty start commit when a branch goes live.

## Setup for the team

One person runs `crewlane init` in the project repo and gets the generated files onto `main`. Each person does this once:

1. Install the [GitHub CLI](https://cli.github.com) `gh` (Windows: `winget install GitHub.cli`, macOS: `brew install gh`). Run `gh auth login` (a token with `repo` scope), then check with `gh auth status`.
2. Run `uv tool install git+https://github.com/nomis-c/crewlane` (or `pipx install git+https://github.com/nomis-c/crewlane`), then check `which crewlane` (PowerShell: `Get-Command crewlane`) and `crewlane --help`. The hooks need `crewlane` on the PATH.
3. Claude Code: start it in the repo and accept the workspace trust question. Grok Build: trust the repo's hooks once with `/hooks-trust`, or start with `grok --trust`.
4. Fill in your login under `[people]` in `.crewlane.toml`. One person can do it for everyone, in one commit.

`crewlane` skips every file that git ignores, so personal files stay out of it: use `.gitignore` for the team and `.git/info/exclude` for just yourself. `ignore` in `.crewlane.toml` is for tracked files that never need a check. It starts with lock files only.

To switch it off: start your agent with `CREWLANE_OFF=1`, for example `CREWLANE_OFF=1 claude`. For everyone at once, remove the `crewlane` hooks from `.claude/settings.json` and `.grok/hooks/crewlane.json`.

`crewlane init` keeps everything else in an existing `.claude/settings.json`. Claude Code reads `AGENTS.md` only if the repo has no `CLAUDE.md`; if it has one, add a line with `@AGENTS.md` to it.

## How updates stay quiet

- The PR description is the live status. It is rewritten at most every 60 seconds.
- The local board cache refreshes in the background about every 10 seconds, so the edit gate can see recent work without waiting on the network.
- Comments are reserved for interesting events:
  - one findings comment per PR when `crewlane` sees a WARNING (overlapping lines, another person's module, or the shared contract);
  - one conflict comment per PR from the GitHub Action.
- Those comments are updated in place. Routine heartbeats do not create new comments.

## Commands

| Command | Purpose |
|---|---|
| `crewlane init [--force]` | Write hooks, config, workflow, and the AGENTS.md section |
| `crewlane claim "<goal>" [--files PATH ...]` | Go live: branch, empty start commit, draft PR, status block |
| `crewlane board [--json]` | List live agent PRs |
| `crewlane check PATH... [--json]` | Show findings for paths |
| `crewlane ack PATH...` | Acknowledge current findings so the gate lets the edit through |
| `crewlane sync [--if-due] [--quiet]` | Rewrite the PR status block |
| `crewlane release [--pause\|--done]` | Mark the session paused or done |
| `crewlane hook <event>` | Hook entry for Claude Code and Grok Build |
| `crewlane ci conflicts` | Used by the GitHub Action |

`CREWLANE_OFF=1` makes every hook allow at once. The commands still work.

## Known limits of the MVP

- Line ranges are approximations. Before an edit, `crewlane` works out which lines it would change. For tools whose input does not show that, such as notebook edits, it only knows the lines changed so far.
- Edits made through shell commands are not stopped, only recorded afterwards.
- Status edits: the last writer wins.
- Subagents that work in their own worktrees count as separate working copies and are asked to claim. If that gets noisy, run them with `CREWLANE_OFF=1`.
- The agent sees why an edit was refused. The AGENTS.md section still tells the agent to run `crewlane check` if an edit is refused.



The conflict check, and its tests, need Git 2.38 or newer.
