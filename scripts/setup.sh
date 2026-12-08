#!/usr/bin/env bash
# One-time (and re-runnable) machine setup for working on breakout with the agent team.
#
# Usage: scripts/setup.sh [--check | --dry-run]
#   (no flag)  check the tools, then set up what's safe:
#                - add the wasm32-unknown-unknown rust target (if rustup is there)
#                - link tools/agent-team/agent-team into ~/.local/bin
#                - move personal ~/.claude agents/skills that shadow the repo's copies
#                  into ~/.claude/backup-<YYYYMMDD-HHMMSS>/
#   --check    only print the tool table; change nothing
#   --dry-run  print the tool table and what setup would do; change nothing
#
# Exit 1 if a required tool is missing, 0 otherwise. Never installs system packages and
# never writes secrets. Bash 3.2 compatible (macOS /bin/bash).
set -euo pipefail

mode=apply
case "${1:-}" in
  "") ;;
  --check) mode=check ;;
  --dry-run) mode=dry-run ;;
  -h|--help) sed -n '2,14p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
  *) echo "setup: unknown option '$1' (try --help)" >&2; exit 2 ;;
esac

repo="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
# The main checkout, when this runs from a linked worktree (worktrees come and go; the
# agent-team link must outlive them). Falls back to this checkout.
main_checkout="$repo"
if common="$(git -C "$repo" rev-parse --path-format=absolute --git-common-dir 2>/dev/null)" \
    && [[ "$(basename "$common")" == .git && -x "$(dirname "$common")/tools/agent-team/agent-team" ]]; then
  main_checkout="$(dirname "$common")"
fi

# ---------------------------------------------------------------- 1. tools
# name|required|install hint
tools="
git|req|https://git-scm.com/downloads (or: brew install git / apt install git)
gh|req|https://cli.github.com (or: brew install gh), then: gh auth login
br|req|beads_rust: https://github.com/Dicklesworthstone/beads_rust
bv|req|beads_viewer: https://github.com/Dicklesworthstone/beads_viewer
tmux|req|brew install tmux / apt install tmux
claude|req|https://docs.claude.com/en/docs/claude-code (npm install -g @anthropic-ai/claude-code)
rustup|req|https://rustup.rs
cargo|req|https://rustup.rs (Homebrew rustup: put \$(brew --prefix rustup)/bin on PATH)
trunk|req|cargo install --locked trunk
uv|req|https://docs.astral.sh/uv/ (curl -LsSf https://astral.sh/uv/install.sh | sh)
python3|req|https://www.python.org/downloads/ (or: brew install python / apt install python3)
xdotool|opt|tester, native window driving (Linux/X11): apt install xdotool
import|opt|tester screenshots, ImageMagick: brew install imagemagick / apt install imagemagick
shellcheck|opt|linting the shell scripts: brew install shellcheck / apt install shellcheck
"

missing_required=0
echo "Tools:"
while IFS='|' read -r name kind hint; do
  [[ -n "$name" ]] || continue
  if command -v "$name" >/dev/null 2>&1; then
    printf '  ✓ %-10s %s\n' "$name" "$(command -v "$name")"
  else
    if [[ "$kind" == req ]]; then
      label="required"
      missing_required=1
    else
      label="optional"
    fi
    if [[ -x "$HOME/.cargo/bin/$name" ]]; then
      hint="found at ~/.cargo/bin/$name: add ~/.cargo/bin to PATH"
    fi
    printf '  ✗ %-10s (%s) install: %s\n' "$name" "$label" "$hint"
  fi
done <<EOF
$tools
EOF

if [[ "$mode" == check ]]; then
  exit "$missing_required"
fi

# In dry-run mode `act` only prints; otherwise it prints and runs.
act() {
  if [[ "$mode" == dry-run ]]; then
    echo "  would: $*"
  else
    echo "  $*"
    "$@"
  fi
}

echo
# --------------------------------------------------------- 2. wasm target
echo "Rust wasm target:"
if command -v rustup >/dev/null 2>&1; then
  if rustup target list --installed 2>/dev/null | grep -qx wasm32-unknown-unknown; then
    echo "  ✓ wasm32-unknown-unknown already installed"
  else
    act rustup target add wasm32-unknown-unknown
  fi
else
  echo "  skipped: rustup not found"
fi

echo
# ------------------------------------------------------ 3. agent-team on PATH
echo "agent-team on PATH:"
bin_dir="$HOME/.local/bin"
link="$bin_dir/agent-team"
target="$main_checkout/tools/agent-team/agent-team"
if [[ -L "$link" && "$(readlink "$link")" == "$target" ]]; then
  echo "  ✓ $link -> $target"
elif [[ -e "$link" && ! -L "$link" ]]; then
  echo "  ✗ $link exists and is not a symlink; left alone (remove it and re-run)"
else
  if [[ -L "$link" ]]; then
    if [[ "$mode" == dry-run ]]; then verb="would replace"; else verb="replacing"; fi
    echo "  $verb $link (was -> $(readlink "$link"))"
  fi
  [[ -d "$bin_dir" ]] || act mkdir -p "$bin_dir"
  act ln -sfn "$target" "$link"
fi
case ":$PATH:" in
  *":$bin_dir:"*) ;;
  *) echo "  warning: $bin_dir is not on PATH; add it to your shell profile, e.g." \
          "export PATH=\"\$HOME/.local/bin:\$PATH\"" ;;
esac

echo
# ------------------------------------- 4. personal copies shadowing the repo's
echo "Personal ~/.claude copies of the repo's agents and skills:"
backup="$HOME/.claude/backup-$(date +%Y%m%d-%H%M%S)"
moved=0
# move_to_backup <kind> <path>: kind is agents or skills
move_to_backup() {
  local kind="$1" src="$2"
  if [[ "$mode" != dry-run ]]; then
    mkdir -p "$backup/$kind"
  fi
  moved=$((moved + 1))
  act mv "$src" "$backup/$kind/"
}
for kind in agents skills; do
  [[ -d "$repo/.claude/$kind" && -d "$HOME/.claude/$kind" ]] || continue
  for shipped in "$repo/.claude/$kind"/*; do
    [[ -e "$shipped" ]] || continue
    name="$(basename "$shipped")"
    # The copy itself plus its .bak* siblings (e.g. pm.md.bak-sim-x, beads-queue.bak).
    for personal in "$HOME/.claude/$kind/$name" "$HOME/.claude/$kind/$name".bak*; do
      if [[ -e "$personal" || -L "$personal" ]]; then
        move_to_backup "$kind" "$personal"
      fi
    done
  done
done
if [[ "$moved" == 0 ]]; then
  echo "  ✓ none shadow the repo"
elif [[ "$mode" == dry-run ]]; then
  echo "  ($moved would move to $backup/)"
else
  echo "  moved $moved to $backup/"
fi

echo
# -------------------------------------------------------- 5. OpenRouter key
echo "OpenRouter key (art team only):"
env_file="${OPENROUTER_ENV_FILE:-$HOME/.config/openrouter.env}"
if [[ -n "${OPENROUTER_API_KEY:-}" ]]; then
  echo "  ✓ OPENROUTER_API_KEY is set"
elif [[ -e "$env_file" ]]; then
  echo "  ✓ $env_file exists"
else
  echo "  not set. The art team's concept rounds on OpenRouter need it. Create it yourself:"
  echo "    mkdir -p \"$(dirname "$env_file")\" && touch \"$env_file\" && chmod 600 \"$env_file\""
  echo "    then add the line OPENROUTER_API_KEY=<your key> to $env_file"
fi

exit "$missing_required"
