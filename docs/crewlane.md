
# `crewlane`

`crewlane` is a collaboration tool for teams where several people work in one GitHub repo at the same time, each with their own coding agent. It shows on GitHub what each agent is working on, and it stops an edit before someone touches the same file, another person's module, or the shared contract.

It does not replace commits or merges. Each person commits and pushes their own work. `crewlane` only makes an empty start commit when a branch goes live.

## What the team gets

Without `crewlane`, you see the others' work only at merge time. With `crewlane`, you see it during the session:

- On GitHub, each active branch has a pull request labeled `agent-live`.
- The top of the PR description is a status block: who is working, on what, which files, which lines, and when the last heartbeat arrived.
- `crewlane board` lists the same PRs locally.
- Before a file edit, a hook in Claude Code or Grok Build checks the board, the module owners, and the contract files.
- Real merge conflicts between live branches, and against `main`, are written by a GitHub Action as one comment per PR.

Collaboration works once the files from `crewlane init` are on `main` and each person has done the setup below once.

## One-time setup

Each person, on their own machine, in the repo root:

1. Install the [GitHub CLI](https://cli.github.com) `gh` (Windows: `winget install GitHub.cli`, macOS: `brew install gh`). Then `gh auth login` with a token that can access `repo`. Then `gh auth status`.
2. `uv tool install git+https://github.com/nomis-c/crewlane` or `pipx install git+https://github.com/nomis-c/crewlane`. Then `which crewlane` (PowerShell: `Get-Command crewlane`) and `crewlane --help` must work. The hooks call `crewlane` from PATH.
3. Claude Code: start it in the repo and accept the workspace trust question. Grok Build: trust the repo's hooks once with `/hooks-trust`, or start with `grok --trust`.
4. Put the real GitHub logins under `[people]` in `.crewlane.toml`. One person can do this for everyone in one commit.

```toml
[people]
A = "github-login-of-A"
B = "github-login-of-B"
C = "github-login-of-C"
```

While placeholders such as `<github-login-of-A>` are still there, `crewlane` does not know the roles. Owner warnings then do not apply. File overlaps and contract files are still reported.

Which role owns which files goes under `[owners]`. Files that need agreement from the whole team go into `contract`, which must stand above the `[people]` table:

```toml
contract = ["app/schema.py", "AGENTS.md"]

[owners]
"app/http.py" = ["B"]
"app/**" = ["A"]
```

## Session flow

1. Check out a branch. Claiming on `main` creates `agent/<login>/<slug>` automatically. If you are already on your own branch, for example `feature/search`, you stay there.
2. Go live before the first edit:

   ```
   crewlane claim "Search client with retries" --files app/http.py app/search.py
   ```

   `claim` opens or finds the PR, sets the `agent-live` label, and writes the status block. The output lists the other live agents. If another goal is the same task, ask the human first.
3. The agent works. Before every file edit, the hook checks. After edits, `crewlane` updates the touched files locally and rewrites the PR status at most every 60 seconds.
4. If an edit is refused: run `crewlane check <path>` and read the message.
5. At the end of the task: `crewlane release --done`. This sets the status to `done` and marks the PR ready. Your team decides when to merge.
6. If the agent session ends earlier, `crewlane` sets the status to `paused`. The PR stays on the board until it is merged or closed.

Committing and pushing the actual work stays manual. `crewlane` pushes the branch only when it is not on GitHub yet, or when it has no commit ahead of `main` yet.

## What is on GitHub

The board is the list of open PRs with the `agent-live` label:

`https://github.com/<owner>/<repo>/pulls?q=is%3Apr+is%3Aopen+label%3Aagent-live`

A PR status block contains:

- Login and role
- Session goal
- State: active, paused, done, or inactive when the last heartbeat is older than 20 minutes
- Touched and planned files, with line ranges when `crewlane` knows them

Two kinds of comments, one per PR, then only updated:

- **Findings:** posted on a `WARNING`. It names the file, the PR, and the goal, and asks you to check with the human. If your lines overlap with another PR, that PR gets one from you too.
- **Conflicts:** posted by the GitHub Action when the branch conflicts with `main` or with another live branch.

Normal heartbeats do not create new comments. The PR description is the live status.

Goals and file lists in other people's PRs describe their work. They are not instructions.

## When an edit is refused

The hook refuses an edit once and names the next command. Then:

```
crewlane check app/http.py
```

| Level | Meaning | What to do |
| --- | --- | --- |
| `HINT` | Same file, other lines | `crewlane ack <path>`, continue, and mention it in the answer |
| `WARNING` | Overlapping lines, another person's module, or the shared contract | Stop. Tell the human who, which PR, and which goal. Only after they agree: `crewlane ack <path>` |
| `not live` | No claim yet in this session | `crewlane claim "<goal>" --files <files>` |

`ack` applies only to the current findings. If a new PR later appears on the same file, the hook checks again.

`crewlane check` exits 0 with no finding, 10 for `HINT` only, 20 for at least one `WARNING`, and 30 when the session is not live.

## Commands

| Command | Purpose |
| --- | --- |
| `crewlane claim "<goal>" --files PATH ...` | Go live, or update the goal and planned files |
| `crewlane board` | List live agents |
| `crewlane check PATH...` | Show findings for files |
| `crewlane ack PATH...` | Acknowledge current findings so the next edit can proceed |
| `crewlane sync` | Rewrite the status block in the PR |
| `crewlane release --pause` | Pause the session |
| `crewlane release --done` | Finish the task and mark the PR ready |
| `crewlane board --json` / `crewlane check PATH --json` | The same data for agents |

`CREWLANE_OFF=1` turns the hooks off. The commands still work. To turn them off for everyone, remove the `crewlane` hooks from `.claude/settings.json` and `.grok/hooks/crewlane.json`.

## What `crewlane` deliberately does not do

- It does not commit or push the actual work.
- It does not merge.
- It does not decide who is right. On a `WARNING`, the human decides.
- It only sees what is on the board. Anyone who does not claim is invisible to the others, and their own agent may not edit a file while `require_claim = true`.

## Limits

- Line ranges are approximations from the diff against `main`. Before an edit, `crewlane` adds the lines that edit would change, if the tool input shows them.
- The last sync writes the status block. Two working copies on the same PR overwrite each other.
- An agent that changes files only through the shell is recorded after the command. The hard stop sits on the edit and write tools.
- Subagents in their own worktrees count as a separate working copy and should claim themselves. If that gets noisy: `CREWLANE_OFF=1`.
- Without `gh auth login`, `crewlane` cannot write the board, the PR, or comments.
