# Agent scripts

## Running the native game

Agents launch the desktop build through `scripts/native-run.sh`. It requires
Python 3 and a graphical login session on macOS or Linux (Wayland or X11).
Build first so the smoke timeout covers game startup with a warm Cargo build.

```bash
cargo build
scripts/native-run.sh --label <issue-id> --smoke
```

Smoke mode waits for the main menu, activates its Start button, and exits
after the game reports that a level started. It works with `DISPLAY` unset on
macOS and on Wayland without XWayland. The launcher prints a pass line when
all milestones are reached and the game exits successfully. A failure reports
the phase and exits nonzero. A timeout exits 124. The default smoke timeout
is 120 seconds from Cargo launch, configurable with `--timeout <seconds>`.

Omit `--smoke` to drive the game interactively.

```bash
scripts/native-run.sh --label <issue-id>
scripts/native-run.sh --label <issue-id> --wait 120
scripts/native-run.sh --label <issue-id> -- --release
```

- The launcher locks the graphical session for the run. X11 uses `DISPLAY`
  across runtime directories, so separate displays can run concurrently.
  Wayland uses the compositor socket, and macOS uses the graphical login
  session. If Linux cannot identify the compositor behind an inherited
  `WAYLAND_SOCKET`, the launcher exits before starting Cargo. In that case,
  unset `WAYLAND_SOCKET` and use a reachable compositor with `WAYLAND_DISPLAY`.
  A busy session exits 75 and names its holder. `--wait` bounds how long the
  launcher waits for that lock.
- The window title is `Breakout [<actor> <label>]`, using `AGENT_ACTOR` or
  `user@worktree`. In interactive X11 sessions, the launcher also prints
  `native-run: window id: <id>` when `xdotool` finds that window.
- The launcher puts Cargo and the game in their own process group. It stops
  the group before releasing the session lock on success, failure, terminal
  hangup (129), Ctrl-C (130), or SIGTERM (143).

## Driving and screenshotting on X11

Always target the **printed window id**. Never search for a window named plain "Breakout": another agent's window may match.

```bash
WID=8388610                                     # from "native-run: window id:"
xdotool key --window "$WID" Return              # e.g. Start on the main menu
xdotool key --window "$WID" p                   # pause
xdotool mousemove --window "$WID" 450 300       # cursor to window coords
xdotool click --window "$WID" 1                 # left click
import -window "$WID" shot.png                  # screenshot (ImageMagick); or: xwd -id "$WID" -out shot.xwd
scripts/window-close.py "$WID"                  # close like the title-bar button (clean exit 0)
```

WSLg has no EWMH window manager, so `wmctrl -l` / `wmctrl -c` don't work there, and `xdotool windowclose` destroys the window rather than asking it to close. Use `scripts/window-close.py` to test "closing the window".

## Who launches the game

The **tester** runs native smoke checks when the issue calls for native
behavior and checks docs-only changes against their acceptance criteria.
The **coder** runs `cargo build`, `cargo clippy`, `cargo test` and
`trunk build`, and uses the launcher to verify changes to the launcher itself.

## Merging a finished PR: `pr-merge`

`scripts/pr-merge <pr-number>` is the only way an agent (the **pr-manager**) merges a code PR;
plain `gh pr merge` stays denied. It squash-merges with `--delete-branch` and prints the merge
commit SHA, or refuses with `pr-merge: refusing #N — <reason>` (exit 1) unless **all** of these hold:

- `gates.merge: auto` in `.claude/workflow.yaml`
- the PR is open, not a draft, and its base is the trunk
- the required checks `native`, `web` and `test` passed, and nothing else is pending or failing
- GitHub reports it mergeable
- no review requests changes, and no unresolved review thread starts with `blocking:` (`nit:` threads
  stay open by design and don't block)
- the beads issue in the title (`<type>(<id>): ...`) is open, at `stage:pr`, not `needs-human`,
  and its `external_ref` is this PR

It merges with `--match-head-commit` set to the head it checked, so a push in between is refused
by GitHub. Any API error is a refusal. Install: `ln -s <main>/scripts/pr-merge ~/.local/bin/pr-merge`.
Tests (fake `gh`/`br`, no network): `python3 -m unittest discover -s scripts -p 'test_*.py'`.

## Web smoke test: `web-smoke.sh`

`scripts/web-smoke.sh [dist-dir]` loads the wasm build in headless Chromium (software WebGL2)
and fails on anything that would break the web version:
- **Phase 1, menu:** waits for the game's `steelbreak-ready` (splash `.done`), or fails on
  `.failed` or a 90 s timeout. Screenshot `menu.png`.
- **Phase 2, level:** presses Enter on the focused Start button, waits for the wasm-only
  `steelbreak-level-started` event, runs 5 s. Screenshot `level.png`.
- **Throughout:** any console error, any message containing "panic", uncaught exceptions or
  rejections, and failed requests (HTTP >= 400) fail the run. The exception is entries in
  `scripts/web-smoke.allow`: one narrow regex per known-harmless message, each commented.

Without a dist dir it first runs `trunk build --release --public-url /breakout/` (like CI). Output
goes to `$WEB_SMOKE_OUT` or a temp dir and is printed at the end. It uses `/usr/bin/chromium` and
gets Playwright through `uv run` (nothing installed globally); `CHROMIUM=<path>` or
`CHROMIUM=bundled` picks another browser. CI runs it as the `web-smoke` job after `web`, and
`deploy-pages` waits for it.
