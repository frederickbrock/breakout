---
name: experiment-branch
description: >
  Create and manage a long-lived experiment/integration branch off trunk for
  trying out an idea: tasks under an experiment epic PR into that branch instead
  of trunk, other branches can be merged in while evaluating, and the whole
  experiment is later promoted to trunk (or abandoned). Use when the user says
  "experiment", "spike", "try out an idea on a branch", "merge X into my
  experiment", "promote the experiment", or "abandon the experiment".
---

# Experiment branches

Trunk-based is the default. An experiment is the one sanctioned exception: a
shared branch `exp/<prefix>-<id>-<slug>` that collects PRs until the user
decides its fate. It is tied to a beads **epic**; every child task inherits the
base via the epic's `base:` label, so the coder, reviewer and pr-manager target
it automatically (see `task-start`).

## Start

1. Ask for the idea in one or two sentences if not given, then create the epic:
   ```bash
   br create "Experiment: <idea>" --type epic --priority 2 \
     --description "<hypothesis, what 'worth promoting' looks like, time box>" --json
   ```
2. Create and push the branch from latest trunk:
   ```bash
   git fetch origin
   git branch exp/<id>-<slug> origin/<trunk>
   git push -u origin exp/<id>-<slug>
   br label add <epic-id> "base:exp/<id>-<slug>"
   br comments add <epic-id> "[meta] branch=exp/<id>-<slug> base=<trunk>"
   ```
3. Child tasks: `br create ... --parent <epic-id>` — the pm agent does this when
   speccing. They flow through the normal stages but PR into the exp branch.

## Merge other branches in

When the user wants to combine work (another feature branch, another
experiment, a teammate's branch):

```bash
git switch exp/<id>-<slug> && git pull --ff-only
git merge --no-ff <other-branch> -m "merge(<id>): bring in <other-branch> for evaluation"
```

Merge, don't rebase — experiment branches are shared and their history is part
of the evaluation record. On conflicts, show them and ask. Push after the user
confirms the result builds (run the `checks` from workflow.yaml).
Comment on the epic: `[meta] merged <other-branch> @ <sha>`.

## Keep it fresh

Periodically (or when asked) merge `origin/<trunk>` into the experiment so the
eventual promotion is small. Same merge rules.

## Promote

1. Confirm all child issues are closed or explicitly dropped.
2. Run the full `checks` and `functional` set from workflow.yaml on the exp
   branch.
3. Open a PR `exp/... → <trunk>` titled `feat(<epic-id>): promote experiment
   <slug>` summarising the hypothesis, what was learned, and the child PRs.
   It goes through `stage:review` → `stage:test` → `stage:pr` like any task
   (label the epic with `stage:review` and add the `[meta] pr=` comment).
4. After merge: `br close <epic-id> --reason "promoted"`, delete the remote
   branch only when the user says so.

## Abandon

Ask for a one-line "what we learned", record it as a comment on the epic,
close the epic and children with `--reason "experiment abandoned: <why>"`,
and leave the branch (tag it `archive/exp-<id>` if the user wants it gone).
