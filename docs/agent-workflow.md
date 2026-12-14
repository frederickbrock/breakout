# Agent workflow — code team + art team

How work moves from an idea to something playable in the game, who does what,
and where **you** step in. Everything runs on one shared beads (`br`) queue;
each agent only picks up issues carrying its `stage:*` label, does its step,
and moves the label on.

- The launcher ships in the repo: `tools/agent-team/agent-team`. Run it by that path from any
  checkout, or put `tools/agent-team` on your `PATH` (e.g.
  `ln -s "$PWD/tools/agent-team/agent-team" ~/.local/bin/agent-team`) to type `agent-team`
- Start the code team: `agent-team up` (or `agent-team up pm coder` to start small)
- Start the art team: `agent-team up art` (needs `OPENROUTER_API_KEY`: exported, or a line
  `OPENROUTER_API_KEY=...` in `~/.config/openrouter.env`, or the file `$OPENROUTER_ENV_FILE` names)
- Watch them: `agent-team attach` (Ctrl-b n / p to switch windows) · queue counts: `agent-team status`
- Per-repo settings (gates, budgets, model, sizes): `.claude/workflow.yaml`
- The agents and skills (code and art team): `.claude/agents/` and `.claude/skills/` (see *Where the agents live*)

---

## 1. The big picture

Two teams, one queue. The art team **makes the files**; the code team
**wires them into the game**. They meet at two points: the asset PR goes
through the same pr-manager, and the asset-producer files a coder issue that
stays blocked until the art is merged.

```mermaid
flowchart LR
    you(["👤 You"])

    subgraph ART["🎨 Art team"]
        direction TB
        AD["art-director<br/><i>brief + style guide</i>"]
        CA["concept-artist<br/><i>generates rounds on local ComfyUI<br/>(tiles via OpenRouter)</i>"]
        AP["asset-producer<br/><i>cut-out, resize, recolour, pack</i>"]
    end

    subgraph CODE["💻 Code team"]
        direction TB
        PM["pm<br/><i>spec + acceptance criteria</i>"]
        CO["coder<br/><i>branch, implement, draft PR</i>"]
        RV["reviewer<br/><i>stack-specific review</i>"]
        TE["tester<br/><i>runs the game, checks criteria</i>"]
    end

    PR["pr-manager<br/><i>finalize + merge / hand to you</i>"]
    GAME[("🕹️ Game on master")]

    you -- "idea for art" --> AD
    you -- "idea for a feature" --> PM
    AD --> CA --> AD
    AD --> AP
    AP -- "asset-only PR" --> PR
    AP -. "files coder issue<br/>(blocked until art merges)" .-> PM
    PM --> CO --> RV --> TE --> PR
    RV -. "bounce" .-> CO
    TE -. "bounce" .-> CO
    PR --> GAME
```

---

## 2. Your touchpoints (the only places you have to act)

| # | When | Who asks you | What you do |
|---|---|---|---|
| 1 | New art idea | art-director | Answer a few questions, **approve the brief** (what it is, sizes, variants) |
| 2 | Each concept round is ready | art-director | Open the contact sheet, **pick** `rN/vK`, **refine** with feedback, or **drop** |
| 3 | Asset PR ready | pr-manager | **Merge** it (if `gates.merge: human`) |
| 4 | Coder issue for wiring the art | pm | **Approve the spec** (always required) |
| 5 | Code PR green | pr-manager | **Merge** it |
| 6 | Polish or feel work | you → pm | Write or edit a **feel brief** in [`docs/vision/`](vision/README.md), then ask the pm to spec it |
| 7 | Code you want to write yourself | you → pm, then coder | **Human-code lane**: the coder writes failing tests, you implement them (see below) |
| — | Anything escalated (`needs-human`) | pm / art-director | Decide: raise a limit, clarify, or drop |

Everything between those points runs on its own.

---

## 3. Art pipeline in detail

### 3a. Stages

```mermaid
stateDiagram-v2
    direction TB
    [*] --> brief: you describe the asset
    brief: stage brief — art-director writes brief + asset contract
    concept: stage concept — concept-artist generates a round (4 images)
    pick: stage pick — you review the contact sheet
    produce: stage produce — asset-producer makes game-ready files
    prstage: stage pr — asset-only PR
    done: merged — assets on master
    human: needs-human — round or budget limit hit

    brief --> concept: ✅ you approve the brief
    brief --> [*]: you drop it
    concept --> pick: round ready
    concept --> human: over max_rounds or budget_usd
    human --> concept: you raise the limit / change model
    pick --> concept: 🔁 you "Refine" + feedback (rework)
    pick --> produce: ✅ you pick rN/vK
    pick --> [*]: you drop it
    produce --> pick: pick can't meet the contract (e.g. cropped)
    produce --> prstage: files verified + PR opened + coder issue filed
    prstage --> done: merged (you, or auto)
    done --> [*]
```

### 3b. One asset end to end (example: the paddle as an ancient warship)

```mermaid
sequenceDiagram
    autonumber
    actor You
    participant AD as art-director
    participant CA as concept-artist
    participant AP as asset-producer
    participant PR as pr-manager
    participant PM as pm
    participant CO as coder team

    You->>AD: "The paddle should be an ancient warship"
    AD->>AD: checks art/style.md + real paddle size in src/
    AD->>You: questions (view angle? variants? exact size?)
    You->>AD: answers
    AD->>You: brief + contract (e.g. 128x24 RGBA, transparent)
    You->>AD: ✅ approve
    Note over AD,CA: stage:brief → stage:concept

    loop until you pick (max_rounds, budget_usd)
        CA->>CA: prompt = style preamble + brief + constraints (+ your feedback)
        CA->>CA: artgen gen → round-N/v1..v4.png + contact sheet
        Note over CA,AD: stage:concept → stage:pick
        AD->>You: contact sheet link + suggested picks
        alt you like one
            You->>AD: pick r2/v3 (+ notes)
        else close but not right
            You->>AD: Refine: "keep r2/v3's hull, fewer oars, more gold trim"
            Note over AD,CA: back to stage:concept (rework)
        end
    end

    Note over AD,AP: stage:pick → stage:produce
    AP->>AP: artgen process (remove bg, trim, exact size) / recolor / pack
    AP->>AP: artgen verify against the contract
    AP->>PR: draft PR: assets/ + art/manifest.toml + art/prompts/
    AP->>PM: new issue "Use warship sprite for paddle" (stage:spec, blocked by art)
    PR->>You: asset PR ready to merge
    You->>PR: merge
    PM->>You: spec for wiring it in — approve?
    You->>PM: ✅ approve
    PM->>CO: stage:ready → coder → reviewer → tester → pr-manager
    CO->>You: code PR ready → you merge → paddle is a warship in-game
```

### 3c. Where the files end up

| What | Where | In git? |
|---|---|---|
| Every concept round (all variations, prompts, costs) | `art/concepts/<issue>/round-N/` + `index.html` contact sheet | No (gitignored — scratch) |
| Style guide | `art/style.md` | Yes |
| Final game-ready files | `assets/sprites/…`, `assets/ui/…`, `assets/backgrounds/…` | Yes (asset PR) |
| How each asset was made (source pick, model, processing) | `art/manifest.toml` | Yes |
| The exact prompt of the picked round | `art/prompts/<issue>-rN.txt` | Yes — lets you regenerate later |

Contact sheet from Windows (auto-refreshes every 30 s):
`\\wsl.localhost\Ubuntu-24.04\home\frede\projects\breakout\art\concepts\<issue>\index.html`

---

## 4. Code pipeline (for completeness)

```mermaid
stateDiagram-v2
    direction LR
    [*] --> spec: you describe a feature
    spec: stage spec — pm writes spec + acceptance criteria
    ready: stage ready — coder (task-start checks, branch, implement, draft PR)
    review: stage review — reviewer
    test: stage test — tester
    prstage: stage pr — pr-manager
    human: needs-human

    spec --> ready: ✅ you approve
    ready --> review: checks green, draft PR open
    review --> test: no blocking findings
    review --> ready: bounce (rework)
    test --> prstage: all criteria observed passing
    test --> ready: bounce (rework)
    ready --> human: too many bounces / ambiguous spec
    prstage --> [*]: merged (you, or auto)
```

When an issue requires Linux desktop QA, the tester builds with `cargo build`
and runs `scripts/native-run.sh --label <issue-id> --smoke` on the required
Linux backends. The same command exercises the menu and level startup on
X11 and Wayland. To launch the game on macOS, use `cargo run` from a graphical
login session. For docs-only changes, the tester verifies the issue's
acceptance criteria without launching the game. See
[scripts/README.md](../scripts/README.md) for interactive Linux QA.

**Fewer bounces** (sim-ikx.4). On 2026-10-04, 23 of 30 bounces were master
conflicts that appeared while a PR waited in review, test or pr. Four rules
keep them rare and cheap:

1. **Rebase before hand-off.** Before moving an issue to `stage:review`, the
   coder rebases onto `origin/<base>` and re-runs the checks if anything came
   in. A conflict it can't resolve cleanly is escalated and never pushed broken.
   An already-pushed task branch is updated with `--force-with-lease`; the guard
   hook allows that on task branches only, never plain `--force` and never on
   master.
2. **`Touched:` in every spec.** The pm lists the files or modules a task is
   expected to change in *Notes for the coder*. For older specs, the coder
   writes its own estimate into the `[claim]` comment.
3. **No overlapping work.** The coder doesn't claim a ready issue whose
   `Touched:` set intersects the changed files of an open PR at review, test
   or pr. It takes the next non-overlapping issue. If every one overlaps it
   waits, and its tick report says so: `waiting: sim-x overlaps PR #N
   (src/main.rs)`. Rework is exempt and is always taken first.
4. **Light re-check for rebase-only reworks.** A rework that only resolves a
   master conflict is handed off as `[rebase-only]`, with a `git range-diff`.
   - **Reviewer:** reviews just the conflict resolution; any other change gets
     a full review.
   - **Tester:** skips the re-test when CI is green and no resolved file is in
     an area an acceptance criterion covers; otherwise re-tests only those
     criteria.

The pm counts bounces and their causes over the next ~15 closed issues and
compares them against the 30/116 (23 conflicts) baseline.

**Vision and feel briefs** (sim-w60.1). Your taste lives in
[`docs/vision/`](vision/README.md): [`vision.md`](vision/vision.md) (pillars,
target feel, references, anti-goals) and one brief per moment, written from
[`feel-brief-template.md`](vision/feel-brief-template.md). There are stubs to
rewrite: [paddle hit](vision/briefs/paddle-hit.md),
[brick break](vision/briefs/brick-break.md),
[ball trail](vision/briefs/ball-trail.md). For polish or feel work the pm
reads that folder first and turns a brief into a small epic whose acceptance
criteria use the brief's concrete levers (numbers, not adjectives). Where the
docs are silent it asks you instead of inventing taste.

**Human-code lane** (sim-w60.2). For small, isolated behaviours you want to
code yourself to keep your skills sharp. The agents write the tests and you
write the implementation. Think of it as a kata the team sets for you.

1. **Pick a behaviour.** Tell the pm, or point it at your design notes. It
   files a spec labelled `human-code` (module, behaviour, the API the tests
   will call) and you approve it as usual.
2. **Ask the coder for the tests.** "Write the human-code tests for sim-x."
   The coder never picks these up by itself: its queue skips `human-code`.
   It opens a **tests-only draft PR**:
   - Failing tests that compile against `todo!()` stubs.
   - A brief at the top of the PR: what to build, where, the API, how to run
     it.
   It then hands the issue to you with the label `owner-wip`.
3. **Implement it** on that PR's branch in your own clone, until
   `cargo test` and `cargo clippy --all-targets -- -D warnings` pass. Push.
4. **Hand it to the reviewer** from your clone. The shared beads DB lives in
   the main checkout, so point `BEADS_DIR` at it:
   ```bash
   export BEADS_DIR=~/Projects/breakout/.beads
   br update sim-x --remove-label owner-wip --remove-label stage:ready --remove-label rework \
     --add-label stage:review --assignee "" --actor owner
   ```
5. From there it's an ordinary PR: reviewer → tester → pr-manager. A bounce
   comes back to you (`owner-wip` again), not to the coder; fix it and run
   the same command (it also clears the bounce's `stage:ready` and `rework`).

While an issue carries `owner-wip`, no agent touches it. The full protocol is
in the `beads-queue` skill (*Human-code lane*).

---

## 5. Getting good results from AI art (new-to-this guide)

**Nail the style guide before anything else.** `art/style.md` has a *Prompt
preamble* that is prepended to every prompt — that single paragraph is what
keeps the paddle, the bricks and the backgrounds looking like one game. When
results drift, fix the preamble (with the art-director), not each brief.

**Concepts are cheap; be decisive.** A round is 4 images for a few cents.
Defaults: 4 variations, max 5 rounds, $2 per issue — then it escalates to you.
Pick "good enough to produce" rather than chasing perfection; the producer
cleans up edges and sizing.

**Write feedback like a director, referencing images.** The concept-artist
passes your picks back as reference images, so name them:
- 👍 "Keep **r2/v3**'s silhouette, make the prow taller, drop the sail."
- 👍 "Like **r1/v2**'s colours with **r2/v4**'s shape."
- 👎 "Make it better" / "more epic" — gives the model nothing to change.

**Why the concepts have a magenta background.** Prompts ask for a single
object on flat `#FF00FF` (or green for pink subjects). That makes background
removal reliable — the producer keys it out to transparency. It's expected;
don't pick against it.

**Generate one base, derive the variants.** For the titan-rank bricks, brief
*one* brick design and list the colours as variants. The producer makes the
colour versions with `artgen recolor` from the palette — they'll match
exactly, which separate generations never will.

**Know the weak spots.** Current image models are poor at: legible text
(put text in the game UI, not the art), exact pixel sizes (the producer
resizes), and consistent animation frames (brief frames one at a time using
the previous frame as a reference, or keep animation in code: bob, tilt,
tint). Big painted backgrounds and single objects are their strength.

**Your earlier experiments are useful.** The `enoch_*` and `steelbreak_*`
images already in `art/` can be fed back as references — mention them in a
brief ("match the lighting of `art/enoch_concept/enoch_keyart_hero.png`").

**One-time groundwork.** The first art brief also files a pm task "Load
sprite assets" (assets dir, trunk `copy-dir` for the web build, hot reload
on native). Approve that early so asset PRs have somewhere to land.

---

## 6. Quick reference

```bash
# start / stop (agent-team = tools/agent-team/agent-team, or on your PATH)
export OPENROUTER_API_KEY=...          # art team only; or keep it in ~/.config/openrouter.env
agent-team up art                      # art-director + concept-artist + asset-producer
agent-team up pm coder reviewer tester pr-manager
agent-team status                      # counts per stage, who's holding what
agent-team down

# talk to the teams (in their tmux windows)
#   art-director: "I want the paddle to be an ancient warship"
#   pm:           "Add a pause menu"

# artgen by hand (the agents use these)
ARTGEN="python3 .claude/skills/art-pipeline/scripts/artgen.py"
$ARTGEN models                         # image models + prices
$ARTGEN cost --issue <id>              # spend so far on an issue
$ARTGEN process in.png out.png --bg key --trim --size 128x24
$ARTGEN verify out.png --size 128x24 --alpha

# beads
br list -l art                         # all art issues
br list -l needs-human                 # things waiting on you
```

**Web smoke test.** CI's `web-smoke` job loads the built site in headless
Chromium. It checks that the game reaches the menu and starts a level with no
console errors, panics or failed requests, and Pages only deploys if it
passes. The `master` branch requires `web-smoke` alongside `native` and
`web`. The tester runs the same check locally with `scripts/web-smoke.sh`
(see `scripts/README.md`).

**Where the agents live.** The code team's agents (pm, coder, reviewer,
tester, pr-manager, analyst, planner, executor, spec-reviewer, orchestrator,
initializer) and the art team's (art-director, concept-artist,
asset-producer) are in `.claude/agents/`, and the skills they load
(beads-queue, task-start, workflow-onboard, experiment-branch,
stack-rust-bevy, art-pipeline with its `artgen.py` / `asset_web.py`
scripts) are in `.claude/skills/`, so every clone and worktree has them.
Paths inside them are relative to the checkout root (e.g.
`.claude/skills/task-start/git-fetch-safe.sh`). The art-pipeline tests run in
CI ("art-pipeline tests"); locally: `uv run --no-project --with 'pillow>=10'
python3 -m unittest discover -s .claude/skills/art-pipeline/scripts -p
'test_*.py'`. The OpenRouter key stays out of the repo: artgen reads
`OPENROUTER_API_KEY` from the environment. Change them through a PR like
any other code. Claude Code resolves the two differently when the same name
exists in `~/.claude/` too:

- **Agents: the repo copy wins.** A session in a breakout checkout runs
  `.claude/agents/<name>.md` from the commit that worktree has checked out.
  Editing `~/.claude/agents/` has no effect here, so change agents only
  through a PR.
- **Skills: the `~/.claude` copy wins** (personal skills rank above project
  skills). Until the setup task removes the personal copies, a merged change
  to `.claude/skills/` doesn't take effect on the owner's machine.

**Agent permissions.** `.claude/settings.json` is committed, so every
worktree gets the same allowlist (cargo, trunk, br, git, `gh pr` without
merge, the native-run scripts, xdotool, the asset server). It denies
`gh pr merge` and registers `.claude/hooks/guard-bash.py`, which blocks force
pushes (`--force-with-lease` is allowed on task branches, never to
master/main), `git reset --hard`, `git clean -f`, whole-tree discards,
`rm -r` outside the repo and /tmp (and on .git, .beads, / or ~), and
`br delete`, with a one-line reason. Per-worktree `.claude/settings.local.json`
keeps only role or machine rules, e.g. `pr-merge *` for the pr-manager.
`gh api` is left to prompt: a glob can't restrict it to GET requests.

**Beads sync.** Only the pm commits `.beads/issues.jsonl`, and with
`beads.sync_commit: trunk-direct` it does so straight to master as
`chore(beads): sync ...` (no sync PR). If the push is rejected because master
moved, it merges with `br sync --merge`, rebases and retries once. A push
that touches only `.beads/**` doesn't start CI or redeploy Pages
(`paths-ignore` in `.github/workflows/build.yml`). PRs always run the
required checks.
