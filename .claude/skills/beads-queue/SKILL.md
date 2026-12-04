---
name: beads-queue
description: >
  The shared beads_rust (br) work-queue protocol for the agent team: stage
  labels, finding work for a role, atomic claim, handing an issue to the next
  stage, bouncing it back for rework, and escalating. Used by the pm, coder,
  reviewer, tester and pr-manager agents on every /loop tick. Load it before
  touching any stage:* label.
---

# Beads queue protocol

Verified against `br 0.7.0`. If `br --version` reports something else, skim
`br update --help` / `br ready --help` once and adapt.

## Shared database

Every role runs in its own git worktree. `br` resolves a linked worktree to the
**main checkout's** `.beads/beads.db` on its own (`br where` shows which), so
all instances share one DB and one claim lock. The `agent-team` launcher also
exports `BEADS_DIR=<main>/.beads` as a belt-and-braces override — keep it if set.

Every `br` write auto-exports to the main checkout's `.beads/issues.jsonl`.
Only the **pm** commits that file (per `beads.sync_commit` in
`.claude/workflow.yaml`). Workers never `git add .beads/` — parallel PRs
would conflict on it.
With `trunk-direct` that is a direct `chore(beads): sync ...` commit on trunk
(CI ignores `.beads/**`-only pushes); there is no sync PR for the
pr-manager to merge.

Always pass `--actor "<role>@<worktree-name>"` on writes (the launcher sets
`AGENT_ACTOR`; otherwise use e.g. `coder@coder`).

## Stages (labels)

| Label | Owner | Meaning |
|---|---|---|
| `stage:spec` | pm | being specified; waiting for user approval |
| `stage:ready` | coder | approved and implementable (+ `rework` if bounced) |
| `stage:review` | reviewer | draft PR open, needs code review |
| `stage:test` | tester | review passed, needs functional testing |
| `stage:pr` | pr-manager | all green; finalize PR, merge or hand to human |
| `stage:done` | — | merged; issue closed |
| `needs-human` | user | escalated; no role picks it up |

Art issues (label `art`, protocol in the `art-pipeline` skill) use their own
stages before joining at `stage:pr`: `stage:brief` (art-director) →
`stage:concept` (concept-artist) → `stage:pick` (art-director + user) →
`stage:produce` (asset-producer) → `stage:pr`. Code-team roles ignore the
first four; they never carry `stage:ready`.

Other labels: `rework`; `base:<branch>` (PR targets an experiment branch —
set on the epic, inherited by children); `human-code` and `owner-wip` (the
owner implements it; see *Human-code lane*). Exactly one `stage:*` at a time.
Epics carry no stage label, except an experiment epic being promoted.

## Where things live on an issue

| Field | Holds | Set by |
|---|---|---|
| `description` | spec (problem, behaviour, out of scope, notes) | pm |
| `acceptance_criteria` | `- [ ] ...` checklist — the tester's contract | pm |
| `external_ref` | PR URL | coder |
| comments | hand-off log, tagged (below) | every role |

Comment tags (first token on the line) — this is the audit trail, replacing the
old `agenticloop/metrics/*.yaml` files:

```
[claim] <role>                    [meta] branch=<b> pr=<url> base=<base>
[checks] pass|fail attempt=<n> — <summary>
[polish] found=<n> fixed=<m> — <summary>            (pm, spec-reviewer pass before approval)
[self-review] found=<n> fixed=<m> skipped=<k> — <summary; reason per skip>   (coder, before push)
[review] pass|changes-requested — <summary; detail on the PR>
[test] pass|fail sha=<sha> — <summary>
[bounce] <role> -> coder (#<n>) — <reason>
[handoff] [rebase-only] old=<base>..<head> new=<base>..<head> — <conflict files>
[escalate] <role> — <reason>
[merged] <sha> into <base>
[lesson] <story id> | +1 <story id> — <evidence>     (any role; points at a lesson story)
[lesson-promoted] <pr url>                           (pm, on the lesson story)
```

### Lessons (shared memory)

The project memory every role loads is the repo's `CLAUDE.md` and the files it imports
(e.g. `CONVENTIONS.md`). Changes to it are curated by the user and the pm:

1. Any role files a **lesson story**: an issue with labels `lesson` + `stage:spec`, titled
   `Lesson: <rule>`. The description says what happened, the proposed rule and why. Check
   `br list -l lesson --status open` first and `+1` an existing story instead of filing a duplicate.
2. The pm reviews the story with the user: promote (and to which file), edit, or drop.
3. Promoted lessons land through a pm docs PR. The story is closed after it merges.

Lesson stories never reach `stage:ready`; no worker picks them up. Never record task
status, secrets or guesses as lessons.

## Find work

```bash
# coder — dependency-aware; rework first, then priority; never human-code
br ready -l stage:ready -l rework --exclude-label human-code --json --brief
br ready -l stage:ready --exclude-label human-code --json --brief --sort priority
# reviewer / tester / pr-manager — these stages are already unblocked;
# never an issue the owner is still implementing
br list -l stage:review --exclude-label owner-wip --status open --unassigned --json --sort priority
```

Output shapes: `br ready --json` → `[ {...} ]`; `br list --json` →
`{"issues":[ {...} ]}`. Skip anything labelled `needs-human`.
Nothing found → one line "queue empty for <role>", end the tick.

### Human-code lane

Small, isolated behaviours the **owner implements by hand**, to keep their
coding skills sharp. The agents write the tests; the owner writes the code.

- **Labels.** `human-code` marks the lane for the issue's whole life.
  `owner-wip` marks "the owner is implementing it". The coder's find-work
  queries exclude `human-code`. The reviewer, tester and pr-manager queries
  exclude `owner-wip`.
- **1. Spec (pm).** The pm files the issue with `human-code` + `stage:spec`
  from the owner's design notes, and moves it to `stage:ready` after approval.
  The spec names the module, the behaviour and the public API the tests will
  call.
- **2. Tests (coder, only when named).** The coder never picks a
  `human-code` issue from the queue; the owner or pm names it ("write the
  tests for sim-x"). The coder runs `task-start`, then writes:
  - **failing tests** that compile against the expected API, with `todo!()`
    stubs where needed (the stubs carry `#[allow(dead_code)]` only if clippy
    insists), so they fail on an assertion or a `todo!()` panic, never on a
    missing file or symbol;
  - a **brief** at the top of the PR body: what to build, where, the API the
    tests expect, how to run them, and hints the owner may skip.
  It runs `cargo build` and clippy (both must pass; the tests are expected to
  fail), pushes, opens a **tests-only draft PR**, records `[meta]`, and hands
  the issue to the owner:
  ```bash
  br update <id> --remove-label stage:ready --add-label owner-wip \
    --status open --assignee owner --actor "$ACTOR"
  br comments add <id> "[handoff] [human-code] tests ready: <pr url>" --actor "$ACTOR"
  ```
- **3. Implement (owner).** On that PR's branch, in their own clone, until
  `cargo test` and clippy pass. Then they move it into the normal flow, with
  `BEADS_DIR` pointing at the shared DB (removing `stage:ready`/`rework` is a
  no-op the first time and clears a bounce after one):
  ```bash
  export BEADS_DIR=~/Projects/breakout/.beads
  br update <id> --remove-label owner-wip --remove-label stage:ready --remove-label rework \
    --add-label stage:review --assignee "" --actor owner
  ```
- **4. Review → test → pr.** It's an ordinary PR from here: reviewer,
  tester and pr-manager run as usual. A bounce goes back to
  `stage:ready` + `rework` with `owner-wip` re-added. The owner fixes it, not
  the coder (the coder's queue still excludes `human-code`).

### Overlap rule (coder)

Most bounces are master conflicts that appear while a PR waits downstream.
So the coder doesn't start new work that touches the same files as an open PR:

1. A candidate's set is its spec's `Touched:` line (in *Notes for the coder*).
   With no line, use your own estimate and write it into the `[claim]` comment.
2. An open PR's set is `gh pr diff <n> --name-only`, for every issue at
   `stage:review`, `stage:test` or `stage:pr` (its `external_ref`).
3. If they intersect (path or glob match), skip the candidate and take the
   next one. If all candidates overlap, claim nothing and report
   `waiting: <id> overlaps PR #<n> (<files>)`.
4. **Rework is exempt.** Bounced items are always taken first.

## Pacing (`/loop`)

Roles run under a self-paced `/loop`. Don't sit idle while work is claimable:

- **After a hand-off** (or a bounce/escalate), run your find-work query again
  right away. Something claimable → claim it and carry it through in the same
  tick. Repeat until nothing is claimable.
- **Nothing claimable** (queue empty, everything overlaps an open PR, or only
  `needs-human` left) → report in one line and schedule the next wakeup in
  **300 s** (5 min), never longer. Pass `noop: true` when nothing changed.
- **Waiting on CI or a human** for an item you hold → also 300 s.
- Roles with their own per-tick limit (concept-artist: one round per tick, for
  budget) keep it, but schedule the next tick in 60 s while more is waiting.

## Claim (atomic)

```bash
br update <id> --claim --actor "$ACTOR" --json
```

Exit 0 → it's yours (status `in_progress`, assignee you). Non-zero with
`already assigned to <other>` → another instance won; take the next candidate.
Then `br comments add <id> "[claim] <role>" --actor "$ACTOR"`.

## Hand off to the next stage

```bash
br update <id> --remove-label stage:<cur> --add-label stage:<next> \
  --status open --assignee "" --actor "$ACTOR"
br comments add <id> "<tagged comment>" --actor "$ACTOR"
```

`--status open` + `--assignee ""` returns it to the pool (a claim hides it
behind `in_progress`).

## Bounce back to the coder

`n` = number of existing `[bounce]` comments (`br comments <id> --json`).

- `n + 1 > max_bounces` → escalate instead.
- `gates.findings_to_human: true` → first ask the user (bounce / accept anyway
  / escalate) with `AskUserQuestion`, findings summarised in the question.
- Otherwise hand off to `stage:ready` with `--add-label rework`, comment
  `[bounce] <role> -> coder (#n+1) — <reason>`. The detailed findings belong on
  the PR (review comments / test report), not only in beads.
- A `human-code` issue goes back to the **owner**, not the coder: also
  `--add-label owner-wip --assignee owner`, and tag it `[bounce] <role> -> owner`.

## Escalate

```bash
br update <id> --add-label needs-human --status open --assignee "" --actor "$ACTOR"
br comments add <id> "[escalate] <role> — <what's wrong, what was tried, what's needed>" --actor "$ACTOR"
```

Then tell the user in one short paragraph. The user (or pm) removes
`needs-human` to re-queue it.

## Stale claims

`br list --status in_progress --json`: a claim whose `updated_at` is > 2h old
with no newer comment is probably a crashed instance. Never steal it; mention
the id + assignee to the user on your next tick.
