---
name: task-start
description: >
  Pre-flight before starting ANY task on a beads issue: verifies the worktree is
  clean, there are no lingering/unpushed commits or stale branches from a prior
  task, resolves the correct base (trunk or an experiment branch), and creates
  or resumes the task branch. Stops and asks the user when anything is off.
  Use whenever a task is picked up — by the coder agent, /orchestrator, or a
  human saying "start <issue-id>" / "pick up <issue-id>".
---

# Task start pre-flight

Goal: never build a task on top of another task's leftovers, and never on the
wrong base. Run every check; collect all problems, then ask once.

Inputs: the beads issue id. Config: `.claude/workflow.yaml` (run
`workflow-onboard` if missing).

## 1. Resolve names

```bash
br show <id> --json      # title, type, labels, parent, comments
```

- **Base branch** = the `base:<branch>` label on the issue, else on its parent
  epic (walk up parents), else `trunk` from workflow.yaml.
- **Branch name** = `<type>/<id>-<2-4-word-kebab-slug>` where type maps
  feature→`feat`, bug→`fix`, task→`feat` unless the title says refactor/test/
  docs/infra/chore; issues labelled `art` use `art/`. If a `[meta] branch=` comment already exists (rework),
  **reuse that branch** — never create a second branch for one issue.

## 2. Checks

```bash
.claude/skills/task-start/git-fetch-safe.sh --prune origin   # self-healing fetch; use instead of bare `git fetch`
git status --porcelain                          # A. uncommitted/untracked changes
git branch --show-current                       # B. where am I
git stash list                                  # C. stashes left behind
git rev-parse --abbrev-ref @{u} 2>/dev/null     # D. upstream of current branch
git log --oneline @{u}..HEAD 2>/dev/null        # E. unpushed commits here
git log --oneline origin/<base>..HEAD           # F. commits not on base
git branch --format='%(refname:short) %(upstream:track)' | grep -v '^\s*$'
git ls-remote --exit-code --heads origin <base> # G. base exists on remote
```

Classify:

| Finding | Severity | Action |
|---|---|---|
| A. dirty tree | **stop** | ask: commit to its task / stash with a named message / discard (show `git status` + `git diff --stat`) |
| B/F. on another task's branch with commits not on base | **stop** | ask: that task's work is unmerged — push it and hand off, or leave it and switch |
| E. unpushed commits on any `*/<prefix>-*` task branch | warn | list them; ask whether to push before switching |
| C. stashes | warn | list; don't touch without asking |
| on base itself with commits not on origin/base | **stop** | someone committed to trunk locally — never build on that |
| G. base missing on remote | **stop** | experiment branch not pushed yet — ask |
| rework: task branch behind origin/<base> | info | rebase onto `origin/<base>` (or merge if the branch is shared/experimental); ask only on conflicts |

If everything is clean, **do not ask anything** — just proceed and report one
line. When something needs a decision, use a single `AskUserQuestion` with the
evidence in the question text. Never run `git reset --hard`, `git clean`,
`git stash drop`, `git branch -D` or force-push without an explicit yes for that
specific command.

## 3. Create or resume the branch

```bash
# new task
git switch -c <branch> origin/<base>
# rework: resume existing
git switch <branch> && git pull --ff-only
```

Worker worktrees can't `git switch` to a branch checked out in another worktree;
if that happens, report which worktree holds it (`git worktree list`) instead of
forcing.

## 4. Record

```bash
br comments add <id> "[meta] branch=<branch> base=<base>"
```

(The coder adds `pr=<url>` to a new `[meta]` comment once the draft PR exists.)

Report: `✓ <id> on <branch> (base <base>, <n> commits behind/ahead) — clean`.
