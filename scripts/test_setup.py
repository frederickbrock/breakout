"""Tests for scripts/setup.sh against a fake HOME and stub tools (no network, no installs).

Run from the repo root: python3 -m unittest discover -s scripts -p 'test_setup.py'
"""
from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
SCRIPT = REPO / "scripts" / "setup.sh"


def main_checkout() -> Path:
    """Where the agent-team link must point: the main checkout, even from a linked worktree."""
    common = subprocess.run(
        ["git", "-C", str(REPO), "rev-parse", "--path-format=absolute", "--git-common-dir"],
        capture_output=True, text=True,
    ).stdout.strip()
    main = Path(common).parent
    if common and Path(common).name == ".git" and (main / "tools/agent-team/agent-team").exists():
        return main
    return REPO


LAUNCHER = str(main_checkout() / "tools" / "agent-team" / "agent-team")
REQUIRED = ["git", "gh", "br", "bv", "tmux", "claude", "rustup", "cargo", "trunk", "uv", "python3"]

# A stub `rustup`: reports the wasm target installed iff $FAKE_DIR/wasm exists; `target add`
# records itself there.
FAKE_RUSTUP = """#!/bin/sh
if [ "$1 $2" = "target list" ]; then
  [ -e "$FAKE_DIR/wasm" ] && echo wasm32-unknown-unknown
  exit 0
fi
if [ "$1 $2" = "target add" ]; then touch "$FAKE_DIR/wasm"; exit 0; fi
exit 0
"""


def snapshot(root: Path) -> list[tuple[str, str]]:
    """Every path under root with its kind and, for symlinks, the target."""
    out = []
    for dirpath, dirnames, filenames in os.walk(root):
        for n in dirnames + filenames:
            p = Path(dirpath) / n
            kind = "l:" + os.readlink(p) if p.is_symlink() else ("d" if p.is_dir() else "f")
            out.append((str(p.relative_to(root)), kind))
    return sorted(out)


class SetupTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        t = Path(self.tmp.name)
        self.home = t / "home"
        self.home.mkdir()
        self.fake = t / "fake"
        self.fake.mkdir()
        self.stubs = t / "stubs"
        self.stubs.mkdir()
        for tool in REQUIRED:
            self.stub(tool, "#!/bin/sh\nexit 0\n")
        self.stub("rustup", FAKE_RUSTUP)
        # setup.sh asks git for the main checkout; hand that to the real git.
        self.stub("git", f'#!/bin/sh\nexec "{shutil.which("git")}" "$@"\n')

    def tearDown(self):
        self.tmp.cleanup()

    def stub(self, name: str, body: str):
        p = self.stubs / name
        p.write_text(body)
        p.chmod(0o755)

    def shadowing_copies(self):
        """~/.claude with two repo-shipped names (and a .bak sibling) plus a personal skill."""
        c = self.home / ".claude"
        (c / "skills" / "beads-queue").mkdir(parents=True)
        (c / "skills" / "beads-queue" / "SKILL.md").write_text("old")
        (c / "skills" / "omarchy").mkdir()
        (c / "agents").mkdir()
        (c / "agents" / "pm.md").write_text("old")
        (c / "agents" / "pm.md.bak-x").write_text("older")

    def run_setup(self, *args, path_extra: str = "", env_extra: dict | None = None):
        env = {
            "HOME": str(self.home),
            "PATH": f"{self.stubs}:{path_extra}/usr/bin:/bin",
            "FAKE_DIR": str(self.fake),
        }
        env.update(env_extra or {})
        return subprocess.run(
            ["bash", str(SCRIPT), *args], env=env, capture_output=True, text=True, timeout=30
        )

    def backups(self) -> list[Path]:
        return sorted((self.home / ".claude").glob("backup-*"))

    # --check ---------------------------------------------------------------

    def test_check_all_present_exits_0_and_changes_nothing(self):
        self.shadowing_copies()
        before = snapshot(self.home)
        r = self.run_setup("--check")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        for tool in REQUIRED:
            self.assertRegex(r.stdout, rf"✓ {tool}\b")
        self.assertEqual(snapshot(self.home), before)
        self.assertNotIn("wasm", r.stdout)  # step 1 only

    def test_check_missing_required_tool_exits_1_with_hint(self):
        (self.stubs / "br").unlink()
        before = snapshot(self.home)
        r = self.run_setup("--check")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        line = next(l for l in r.stdout.splitlines() if "✗ br" in l)
        self.assertIn("required", line)
        self.assertIn("install:", line)
        self.assertIn("http", line)
        self.assertEqual(snapshot(self.home), before)

    def test_every_missing_tool_gets_a_hint(self):
        for tool in REQUIRED:
            (self.stubs / tool).unlink()
        r = subprocess.run(
            ["/bin/bash", str(SCRIPT), "--check"],
            env={"HOME": str(self.home), "PATH": str(self.stubs)},
            capture_output=True, text=True, timeout=30,
        )
        self.assertEqual(r.returncode, 1)
        for line in r.stdout.splitlines():
            if "✗" in line:
                self.assertRegex(line, r"install: \S")

    # --dry-run -------------------------------------------------------------

    def test_dry_run_reports_plan_and_changes_nothing(self):
        self.shadowing_copies()
        before = snapshot(self.home)
        r = self.run_setup("--dry-run")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(snapshot(self.home), before)
        self.assertFalse((self.fake / "wasm").exists())
        self.assertIn("✓ git", r.stdout)  # the tool table
        self.assertIn("would: rustup target add wasm32-unknown-unknown", r.stdout)
        self.assertIn("would: ln -sfn", r.stdout)
        self.assertIn("would: mv", r.stdout)
        self.assertIn("beads-queue", r.stdout)
        self.assertIn("pm.md.bak-x", r.stdout)
        self.assertNotIn("omarchy", r.stdout)

    # apply -----------------------------------------------------------------

    def test_moves_shadowing_copies_and_their_bak_siblings_only(self):
        self.shadowing_copies()
        r = self.run_setup()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        [backup] = self.backups()
        self.assertRegex(backup.name, r"^backup-\d{8}-\d{6}$")
        self.assertTrue((backup / "skills" / "beads-queue" / "SKILL.md").exists())
        self.assertTrue((backup / "agents" / "pm.md").exists())
        self.assertTrue((backup / "agents" / "pm.md.bak-x").exists())
        c = self.home / ".claude"
        self.assertFalse((c / "skills" / "beads-queue").exists())
        self.assertFalse((c / "agents" / "pm.md").exists())
        self.assertFalse((c / "agents" / "pm.md.bak-x").exists())
        self.assertTrue((c / "skills" / "omarchy").is_dir())
        self.assertTrue((self.fake / "wasm").exists())  # wasm target added

    def test_second_run_moves_nothing(self):
        self.shadowing_copies()
        self.assertEqual(self.run_setup().returncode, 0)
        before = snapshot(self.home)
        r = self.run_setup()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(snapshot(self.home), before)
        self.assertEqual(len(self.backups()), 1)
        self.assertIn("none shadow the repo", r.stdout)
        self.assertIn("✓ wasm32-unknown-unknown already installed", r.stdout)

    def test_links_agent_team_and_warns_when_bin_not_on_path(self):
        r = self.run_setup()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        link = self.home / ".local" / "bin" / "agent-team"
        self.assertEqual(os.readlink(link), LAUNCHER)
        self.assertIn("is not on PATH", r.stdout)

    def test_no_path_warning_when_bin_on_path(self):
        r = self.run_setup(path_extra=f"{self.home}/.local/bin:")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertNotIn("is not on PATH", r.stdout)

    def test_replaces_stale_symlink_and_says_what_it_was(self):
        bin_dir = self.home / ".local" / "bin"
        bin_dir.mkdir(parents=True)
        (bin_dir / "agent-team").symlink_to("/old/agent-team")
        r = self.run_setup()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("was -> /old/agent-team", r.stdout)
        self.assertEqual(
            os.readlink(bin_dir / "agent-team"), LAUNCHER
        )

    def test_cargo_bin_tool_off_path_says_where_it_is(self):
        (self.stubs / "trunk").unlink()
        cargo_bin = self.home / ".cargo" / "bin"
        cargo_bin.mkdir(parents=True)
        (cargo_bin / "trunk").write_text("#!/bin/sh\n")
        (cargo_bin / "trunk").chmod(0o755)
        r = self.run_setup("--check")
        self.assertEqual(r.returncode, 1)
        self.assertIn("found at ~/.cargo/bin/trunk: add ~/.cargo/bin to PATH", r.stdout)

    def test_dry_run_with_stale_symlink_says_would_replace(self):
        bin_dir = self.home / ".local" / "bin"
        bin_dir.mkdir(parents=True)
        (bin_dir / "agent-team").symlink_to("/old/agent-team")
        r = self.run_setup("--dry-run")
        self.assertIn("would replace", r.stdout)
        self.assertEqual(os.readlink(bin_dir / "agent-team"), "/old/agent-team")

    def test_no_key_explains_env_file_and_writes_nothing(self):
        (self.home / ".config").mkdir()
        before = sorted(os.listdir(self.home / ".config"))
        r = self.run_setup()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(sorted(os.listdir(self.home / ".config")), before)
        self.assertIn("openrouter.env", r.stdout)
        self.assertIn("OPENROUTER_API_KEY=", r.stdout)

    def test_key_in_env_is_reported_set(self):
        r = self.run_setup(env_extra={"OPENROUTER_API_KEY": "sk-or-secret-123"})
        self.assertIn("✓ OPENROUTER_API_KEY is set", r.stdout)
        self.assertNotIn("sk-or-secret-123", r.stdout + r.stderr)


if __name__ == "__main__":
    unittest.main()
