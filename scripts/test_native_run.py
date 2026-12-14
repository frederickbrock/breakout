"""Exercise launcher supervision with a fake Cargo and no desktop."""

import os
from pathlib import Path
import signal
import socket
import struct
import subprocess
import sys
import tempfile
import textwrap
import time
import unittest
from unittest.mock import MagicMock, patch

import native_run


RUNNER = """
import os
from pathlib import Path
import sys
import native_run

lock = Path(os.environ["TEST_LOCK"])
if os.getenv("DISPLAY") or os.getenv("WAYLAND_DISPLAY") or os.getenv("WAYLAND_SOCKET"):
    # macOS can validate the launcher and its lock with real Unix sockets,
    # while Linux also tests the kernel's resolution of the inherited FD.
    if sys.platform != "linux":
        def fixture_identity(_fd):
            if path := os.getenv("TEST_WAYLAND_SOCKET_PATH"):
                return native_run.wayland_path_identity(Path(path))
            raise OSError("cannot identify the inherited Wayland compositor socket")

        native_run.inherited_wayland_identity = fixture_identity
    native_run.sys.platform = "linux"
    native_run.LINUX_LOCK_DIR = lock.parent
else:
    native_run.graphical_session = lambda: ("Wayland", "test session", lock)
sys.exit(native_run.main())
"""

FAKE_CARGO = r"""
import os
from pathlib import Path
import signal
import socket
import struct
import subprocess
import sys

assert sys.argv[1:] == ["run", "--release", "--", "--test-arg"]
assert os.environ["BREAKOUT_WINDOW_TITLE"] == "Breakout [test@local sim-test]"
if peer := os.getenv("TEST_WAYLAND_PEER"):
    with socket.socket(fileno=int(os.environ["WAYLAND_SOCKET"])) as connection:
        assert connection.getpeername() == peer
progress = Path(os.environ["BREAKOUT_NATIVE_SMOKE"])
mode = os.environ["TEST_MODE"]
if previous := os.getenv("TEST_PREVIOUS_CHILD"):
    try:
        os.kill(int(previous), 0)
    except ProcessLookupError:
        pass
    else:
        sys.exit("the previous game is still running")
if mode == "launch-failure":
    sys.exit(2)
progress.write_text("launch\n")
if mode == "menu-failure":
    sys.exit(3)
if mode == "level-only":
    progress.write_text("launch\nlevel\n")
    sys.exit(0)
with progress.open("a") as output:
    output.write("menu\n")
    if mode == "success":
        output.write("level\n")
        sys.exit(0)
if mode == "early-exit":
    sys.exit(0)

# Let the launcher prove it can kill a child as well as Cargo. Reap that
# child on SIGTERM so the test works even on hosts whose PID 1 won't reap it.
child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
def stop(_signal, _frame):
    child.wait(timeout=2)
    sys.exit(0)
signal.signal(signal.SIGTERM, stop)
Path(os.environ["TEST_READY"]).write_text(str(child.pid))
signal.pause()
"""


class WaylandDiagnosticsTests(unittest.TestCase):
    def test_resolves_accepted_and_pending_clients_to_the_same_socket(self):
        def message(kind, body):
            return struct.pack("=IHHII", 16 + len(body), kind, 0, 1, 0) + body

        def record(inode, *attrs):
            body = struct.pack("=BBBBIII", socket.AF_UNIX, socket.SOCK_STREAM, 1, 0, inode, 0, 0)
            for kind, values in attrs:
                size = 4 + len(values) * 4
                body += struct.pack("=HH" + "I" * len(values), size, kind, *values)
            return message(20, body)

        client, peer = socket.socketpair()
        with client, peer:
            inode = os.fstat(client.fileno()).st_ino & 0xFFFFFFFF
            accepted = inode + 1
            listener = inode + 2
            identity = (97, 42)
            done = message(3, struct.pack("=I", 0))
            accepted_records = record(inode, (2, (accepted,))) + record(accepted, (1, identity))
            pending_records = record(inode, (2, (0,))) + record(listener, (1, identity), (3, (inode,)))

            for records in (accepted_records, pending_records):
                with self.subTest(records=records):
                    netlink = MagicMock()
                    netlink.recvmsg.side_effect = [(records, [], 0, (0, 0)), (done, [], 0, (0, 0))]
                    with (
                        patch.object(socket, "AF_NETLINK", 16, create=True),
                        patch.object(socket, "socket", return_value=netlink),
                    ):
                        netlink.__enter__.return_value = netlink
                        self.assertEqual(native_run.inherited_wayland_identity(client.fileno()), identity)


class LauncherTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.directory = Path(self.temp.name)
        cargo = self.directory / "cargo"
        cargo.write_text(f"#!{sys.executable}\n" + textwrap.dedent(FAKE_CARGO))
        cargo.chmod(0o755)
        self.env = {
            **os.environ,
            "AGENT_ACTOR": "test@local",
            "PATH": f"{self.directory}{os.pathsep}{os.environ.get('PATH', '')}",
            "TEST_LOCK": str(self.directory / "display.lock"),
            "TEST_READY": str(self.directory / "ready"),
            "PYTHONPATH": str(Path(__file__).resolve().parent),
        }
        self.env.pop("WAYLAND_DISPLAY", None)
        self.env.pop("WAYLAND_SOCKET", None)
        self.env.pop("DISPLAY", None)

    def launch(self, mode, *options, env=None, pass_fds=(), cwd=None):
        process = subprocess.Popen(
            [
                sys.executable, "-B", "-c", RUNNER, "--label", "sim-test",
                "--smoke", *options, "--", "--release", "--", "--test-arg",
            ],
            cwd=cwd or Path(__file__).resolve().parent,
            env={**(self.env if env is None else env), "TEST_MODE": mode},
            pass_fds=pass_fds,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
        )
        self.addCleanup(self.stop_launcher, process)
        return process

    @staticmethod
    def stop_launcher(process):
        if process.poll() is None:
            process.terminate()
        process.communicate(timeout=5)

    def assert_result(self, process, status, message):
        output, _ = process.communicate(timeout=6)
        self.assertEqual(process.returncode, status, output)
        self.assertIn(message, output)

    def test_smoke_requires_both_milestones_and_successful_exit(self):
        for mode, status, message in [
            ("launch-failure", 2, "failed during launch"),
            ("menu-failure", 3, "failed during menu startup"),
            ("early-exit", 1, "failed during level startup"),
            ("level-only", 1, "milestones required"),
            ("success", 0, "smoke passed (menu and level started)"),
        ]:
            with self.subTest(mode=mode):
                self.assert_result(self.launch(mode), status, message)

    def test_timeout_cleans_up_the_game_group_and_releases_the_lock(self):
        self.assert_result(self.launch("hold", "--timeout", "2"), 124, "timed out during level startup")
        child = int((self.directory / "ready").read_text())
        with self.assertRaises(ProcessLookupError):
            os.kill(child, 0)
        self.assert_result(self.launch("success"), 0, "smoke passed")

    def wait_for_game(self):
        ready = self.directory / "ready"
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            if ready.exists() and (pid := ready.read_text()):
                return int(pid)
            time.sleep(0.02)
        self.fail("fake game did not start")

    def test_busy_wait_and_interrupt(self):
        active = self.launch("hold")
        child = self.wait_for_game()
        self.assert_result(self.launch("success"), 75, "busy: test@local (sim-test)")

        since = time.monotonic()
        self.assert_result(self.launch("success", "--wait", "1"), 75, "busy")
        self.assertGreaterEqual(time.monotonic() - since, 1)

        waiter = self.launch("success", "--wait", "5")
        active.send_signal(signal.SIGINT)
        self.assert_result(active, 130, "window title")
        with self.assertRaises(ProcessLookupError):
            os.kill(child, 0)
        self.assert_result(waiter, 0, "smoke passed")

    def test_hangup_cleans_up_the_game_before_unlocking(self):
        active = self.launch("hold")
        child = self.wait_for_game()

        def stop_orphan():
            try:
                os.killpg(os.getpgid(child), signal.SIGTERM)
            except ProcessLookupError:
                pass

        self.addCleanup(stop_orphan)
        waiter = self.launch(
            "success", "--wait", "5", env={**self.env, "TEST_PREVIOUS_CHILD": str(child)}
        )
        active.send_signal(signal.SIGHUP)
        self.assertEqual(active.wait(timeout=6), 128 + signal.SIGHUP)
        self.assert_result(waiter, 0, "smoke passed")

    def test_x11_display_shares_lock_across_runtime_directories(self):
        first_runtime = self.directory / "first-runtime"
        second_runtime = self.directory / "second-runtime"
        first_runtime.mkdir()
        second_runtime.mkdir()
        env = {**self.env, "DISPLAY": ":74", "XDG_RUNTIME_DIR": str(first_runtime)}
        active = self.launch("hold", env=env)
        self.wait_for_game()

        contender = {**env, "XDG_RUNTIME_DIR": str(second_runtime)}
        since = time.monotonic()
        self.assert_result(self.launch("success", "--wait", "1", env=contender), 75, "display :74 busy")
        self.assertGreaterEqual(time.monotonic() - since, 1)
        del contender["XDG_RUNTIME_DIR"]
        self.assert_result(self.launch("success", env=contender), 75, "display :74 busy")
        self.assert_result(self.launch("success", env={**env, "DISPLAY": ":75"}), 0, "smoke passed")

        active.terminate()
        self.assert_result(active, 128 + signal.SIGTERM, "window title")
        self.assert_result(self.launch("success", env=contender), 0, "smoke passed")

    def test_absolute_wayland_socket_shares_lock_without_runtime_dir(self):
        runtime = self.directory / "runtime"
        runtime.mkdir()
        env = {**self.env, "WAYLAND_DISPLAY": str(runtime / "wayland-1")}
        for key in ("DISPLAY", "WAYLAND_SOCKET", "XDG_RUNTIME_DIR"):
            env.pop(key, None)
        with socket.socket(socket.AF_UNIX) as listener:
            listener.bind(env["WAYLAND_DISPLAY"])
            listener.listen()
            self.launch("hold", env={**env, "XDG_RUNTIME_DIR": str(runtime)})
            self.wait_for_game()
            self.assert_result(self.launch("success", env=env), 75, "busy")

    def test_preconnected_wayland_sockets_share_the_compositor_lock(self):
        peer = str(self.directory / "wayland-0")
        env = {
            **self.env,
            "XDG_RUNTIME_DIR": str(self.directory),
            "WAYLAND_DISPLAY": "wayland-0",
            "TEST_WAYLAND_SOCKET_PATH": peer,
        }
        env.pop("DISPLAY", None)
        with (
            socket.socket(socket.AF_UNIX) as listener,
            socket.socket(socket.AF_UNIX) as first,
            socket.socket(socket.AF_UNIX) as second,
        ):
            listener.bind(peer)
            listener.listen()
            first.connect(peer)
            second.connect(peer)
            active = self.launch(
                "hold",
                env={**env, "WAYLAND_SOCKET": str(first.fileno()), "TEST_WAYLAND_PEER": peer},
                pass_fds=(first.fileno(),),
            )
            self.wait_for_game()
            for display in ("wayland-1", ""):
                with self.subTest(display=display):
                    contender = self.launch(
                        "success",
                        env={
                            **env,
                            "WAYLAND_DISPLAY": display,
                            "WAYLAND_SOCKET": str(second.fileno()),
                            "TEST_WAYLAND_PEER": peer,
                        },
                        pass_fds=(second.fileno(),),
                    )
                    self.assert_result(contender, 75, "busy")
            self.assert_result(self.launch("success", env=env), 75, "busy")
            active.terminate()
            self.assert_result(active, 128 + signal.SIGTERM, "window title")
            self.assert_result(self.launch("success", env=env), 0, "smoke passed")

    def test_relative_wayland_peer_shares_lock_across_worktrees_and_direct_launches(self):
        runtime = self.directory / "runtime"
        first_checkout = self.directory / "first"
        second_checkout = self.directory / "second"
        for directory in (runtime, first_checkout, second_checkout):
            directory.mkdir()

        peer = "wayland-0"
        socket_path = runtime / peer
        env = {
            **self.env,
            "XDG_RUNTIME_DIR": str(runtime),
            "WAYLAND_DISPLAY": peer,
            "TEST_WAYLAND_SOCKET_PATH": str(socket_path),
        }
        env.pop("DISPLAY", None)
        with (
            socket.socket(socket.AF_UNIX) as listener,
            socket.socket(socket.AF_UNIX) as first,
            socket.socket(socket.AF_UNIX) as second,
        ):
            original_cwd = Path.cwd()
            try:
                os.chdir(runtime)
                listener.bind(peer)
            finally:
                os.chdir(original_cwd)
            listener.listen()
            first.connect(str(socket_path))
            second.connect(str(socket_path))
            # Use an accepted first connection and a queued second connection.
            accepted, _ = listener.accept()
            self.addCleanup(accepted.close)

            active = self.launch(
                "hold",
                env={**env, "WAYLAND_SOCKET": str(first.fileno()), "TEST_WAYLAND_PEER": peer},
                pass_fds=(first.fileno(),),
                cwd=first_checkout,
            )
            self.wait_for_game()
            for runtime_dir in (str(runtime), None, str(second_checkout)):
                with self.subTest(runtime_dir=runtime_dir):
                    contender_env = {
                        **env,
                        "WAYLAND_DISPLAY": "wayland-1",
                        "WAYLAND_SOCKET": str(second.fileno()),
                        "TEST_WAYLAND_PEER": peer,
                    }
                    if runtime_dir is None:
                        del contender_env["XDG_RUNTIME_DIR"]
                    else:
                        contender_env["XDG_RUNTIME_DIR"] = runtime_dir
                    contender = self.launch(
                        "success", env=contender_env, pass_fds=(second.fileno(),), cwd=second_checkout
                    )
                    self.assert_result(contender, 75, "busy")

            for display in (peer, str(socket_path)):
                with self.subTest(direct_display=display):
                    direct = self.launch(
                        "success", env={**env, "WAYLAND_DISPLAY": display}, cwd=second_checkout
                    )
                    self.assert_result(direct, 75, "busy")
            active.terminate()
            self.assert_result(active, 128 + signal.SIGTERM, "window title")
            self.assert_result(self.launch("success", env=env, cwd=second_checkout), 0, "smoke passed")

    def test_unidentified_inherited_connection_fails_before_launch(self):
        client, peer = socket.socketpair()
        with client, peer:
            env = {**self.env, "WAYLAND_SOCKET": str(client.fileno())}
            result = self.launch("success", env=env, pass_fds=(client.fileno(),))
            self.assert_result(result, 1, "launch failed: cannot lock the inherited Wayland connection")

    def test_linux_session_keys_follow_the_backend(self):
        with (
            socket.socket(socket.AF_UNIX) as first,
            socket.socket(socket.AF_UNIX) as second,
            patch.object(native_run.sys, "platform", "linux"),
            patch.object(native_run, "LINUX_LOCK_DIR", self.directory),
            patch.object(Path, "is_dir", return_value=False),
            patch.dict(os.environ, {"XDG_RUNTIME_DIR": str(self.directory), "DISPLAY": ":7"}, clear=True),
        ):
            self.assertEqual(native_run.graphical_session()[2], self.directory / "breakout-display-_7.lock")
            os.environ["DISPLAY"] = ":8"
            self.assertEqual(native_run.graphical_session()[2], self.directory / "breakout-display-_8.lock")
            first.bind(str(self.directory / "wayland-1"))
            second.bind(str(self.directory / "wayland-2"))
            os.environ["WAYLAND_DISPLAY"] = "wayland-1"
            backend, _, lock = native_run.graphical_session()
            self.assertEqual(backend, "Wayland")
            del os.environ["DISPLAY"]
            self.assertEqual(native_run.graphical_session()[2], lock)
            os.environ["WAYLAND_DISPLAY"] = "wayland-2"
            self.assertNotEqual(native_run.graphical_session()[2], lock)


if __name__ == "__main__":
    unittest.main()
