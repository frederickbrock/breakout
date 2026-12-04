---
name: workflow-onboard
description: >
  First-run setup for the agent team in a repo. Interviews the user for this
  project's workflow choices (trunk, approval gates, merge policy, stacks,
  build/functional checks, beads sync policy) and writes them to
  `.claude/workflow.yaml`. Every role agent (pm, coder, reviewer, tester,
  pr-manager) runs this automatically when that file is missing. Also use when
  the user says "re-onboard", "change the workflow config", or "update gates".
---

# Workflow onboarding

Produces `<repo>/.claude/workflow.yaml`, the single per-project config every role
agent reads. **Never guess the user's answers to the gate/merge questions** —
they asked to be prompted for these per project. Everything that can be
*detected* (trunk name, stacks, build commands) you detect first and offer as
the recommended default.

## 1. Detect

```bash
git rev-parse --show-toplevel
git remote -v
git symbolic-ref --short refs/remotes/origin/HEAD 2>/dev/null   # trunk (e.g. origin/main)
git branch -a --list 'dev' 'development' 'origin/dev'
ls -a; ls .beads 2>/dev/null
command -v br gh tmux
gh auth status 2>&1 | head -3
```

Detect stacks from manifests and map them to stack skills:

| Signal | Stack skill |
|---|---|
| `Cargo.toml` with `bevy` | `stack-rust-bevy` |
| `pyproject.toml` / FastAPI / pytest | `stack-python-fastapi` |
| `package.json` with react / vite | `stack-ts-react` |
| `Dockerfile*`, `docker-compose*`, `deploy/helm`, `*.yaml` k8s manifests | `stack-infra` |
| `*.uproject`, `Source/**/*.Build.cs` | `stack-unreal-cpp` |
| `project.godot` | `stack-godot` |

Also include any repo-local context skills in `.claude/skills/*/SKILL.md`
(e.g. `fightcast-platform`) in `stacks:` — every role loads that list.

If `CLAUDE.md`/`CONVENTIONS.md` prescribe a different branching model than the
user picks here (e.g. "merge to dev"), point out the conflict and offer to
update those docs in the config commit.

Read `CLAUDE.md`, `CONVENTIONS.md`, `README.md` and any CI config
(`.github/workflows/*`) to pull the real build/lint/test/functional commands —
do not invent commands the repo doesn't use.

If `br` is missing, `.beads/` is missing, or `gh` is missing/unauthenticated,
list exactly what's needed (`cargo install beads_rust --locked`, `br init
--prefix <p>`, `sudo apt install gh && gh auth login`) and ask the user to fix it
before continuing — the pipeline cannot run without all three.

## 2. Interview

Use `AskUserQuestion` (max 4 questions per call, two calls is typical). Put the
detected value first and mark it "(Recommended)".

Round 1 — flow:
1. **Trunk branch** — detected default vs. other. (Trunk-based is the user's
   default model; a `dev` integration branch is only used if they say so.)
2. **Human gates** (multiSelect) — spec approval is *always on* and not asked.
   Offer: "review findings go to me before bouncing", "I approve before the
   tester runs", "merge requires me" (vs. auto-merge when all green).
3. **Max rework bounces** before escalating to the user — 2 / 3 (Recommended) / 5.
4. **Beads sync commits** — how `.beads/issues.jsonl` reaches git:
   `trunk-direct` (pm commits `chore(beads): sync` straight to trunk — only if
   trunk isn't branch-protected), `pr` (pm opens a small sync PR), `manual`.

Round 2 — checks (confirm the detected commands; free-text "Other" to edit):
1. **Stacks** (multiSelect) — detected stack skills.
2. **Build/lint/unit commands** the coder must pass before opening a PR.
3. **Functional checks** the tester runs, and how acceptance criteria are
   exercised: `browser` (drive the running app), `cli`, or `none`.
4. **PR reviewers** — GitHub handles to request review from at the end.

Round 3 — art team (only if the user wants the art roles, or you were invoked
by an art role; skip otherwise and omit the `art:` block):
1. **Concept model** — run `python3 .claude/skills/art-pipeline/scripts/artgen.py models`
   and offer the 3-4 most relevant image models with their prices; the rest go
   in `alt_models` if the user wants to compare.
2. **Variations per round** — 3 / 4 (Recommended) / 6.
3. **Limits** — max rounds per issue (5 recommended) and budget per issue in
   USD (2.00 recommended).
4. **Paths** — confirm `art/concepts` (gitignored), `assets`, `art/style.md`,
   `art/manifest.toml`.
Check `OPENROUTER_API_KEY` is set (never print it); if not, tell the user to
export it in their shell profile before `agent-team up art`.

## 3. Write `.claude/workflow.yaml`

```yaml
# Agent-team workflow config. Read by pm / coder / reviewer / tester / pr-manager.
# Re-run the workflow-onboard skill to change it.
version: 1
remote: origin
trunk: main                    # default PR base; experiment epics override via base:<branch> label
gates:
  spec_approval: true          # always true
  findings_to_human: false     # reviewer/tester ask the user before bouncing
  approve_before_test: false
  merge: human                 # human | auto
max_bounces: 3
beads:
  sync_commit: trunk-direct    # trunk-direct | pr | manual
stacks: [stack-rust-bevy]
checks:                        # coder must pass all before opening/updating a PR
  - cargo build
  - cargo clippy --all-targets -- -D warnings
  - cargo test
functional:
  setup: []                    # e.g. docker compose up -d
  run:                         # tester runs these, in order
    - trunk build
  teardown: []
  acceptance: browser          # browser | cli | none
pr:
  reviewers: []
  draft_first: true
art:                           # optional; only with the art team (see art-pipeline)
  model: google/gemini-2.5-flash-image
  alt_models: []
  variations: 4
  max_rounds: 5
  budget_usd: 2.00
  concepts_dir: art/concepts
  assets_dir: assets
  style_guide: art/style.md
  manifest: art/manifest.toml
```

Then:

```bash
# Stage labels used as the routing queue (creating them is idempotent enough —
# labels exist once any issue carries them; nothing to pre-create in br).
git add .claude/workflow.yaml
```

Commit it following the repo's own rules (if trunk is protected, on a
`chore/<prefix>-workflow-config` branch + PR; otherwise ask the user whether to
commit to trunk directly). Report the final config back in a short table.
