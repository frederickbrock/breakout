"""Supervise one native game per graphical session on macOS and Linux."""

import argparse
import ctypes
import fcntl
import getpass
import hashlib
import os
from pathlib import Path
import re
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time


EXIT_BUSY = 75
EXIT_TIMEOUT = 124
WAYLAND_LOCK_DIR = Path("/tmp")
interrupted = 0


def note(message, *, error=False):
    print(f"native-run: {message}", file=sys.stderr if error else sys.stdout, flush=True)


def on_signal(signum, _frame):
    # Let launch and cleanup finish even if a signal arrives during Popen.
    global interrupted
    interrupted = signum


def mac_session():
    # Security/AuthSession.h: callerSecuritySession and sessionHasGraphicAccess.
    security = ctypes.CDLL("/System/Library/Frameworks/Security.framework/Security")
    get_info = security.SessionGetInfo
    uint = ctypes.c_uint32
    get_info.argtypes = (uint, ctypes.POINTER(uint), ctypes.POINTER(uint))
    get_info.restype = ctypes.c_int32
    session, attributes = uint(), uint()
    result = get_info(0xFFFFFFFF, ctypes.byref(session), ctypes.byref(attributes))
    if result != 0:
        raise OSError(f"cannot identify the macOS login session (OSStatus {result})")
    if not attributes.value & 0x0010:
        raise OSError("the macOS login session has no graphical access")
    return session.value


def wayland_peer(fd):
    # Inspect the inherited connection without closing it before Cargo starts.
    connection = socket.socket(fileno=int(fd))
    try:
        if connection.family != socket.AF_UNIX or connection.type != socket.SOCK_STREAM:
            raise OSError("WAYLAND_SOCKET must be a connected Unix stream socket")
        return connection.getpeername()
    finally:
        connection.detach()


def graphical_session():
    if sys.platform == "darwin":
        # TMPDIR can be overridden per process. Share one lock per login session.
        session = mac_session()
        return "macOS", f"macOS session {session}", Path(f"/tmp/breakout-macos-{session}.lock")
    if sys.platform != "linux":
        raise OSError(f"unsupported desktop platform: {sys.platform}")

    display = os.getenv("DISPLAY")
    wayland_display = os.getenv("WAYLAND_DISPLAY")
    wayland_socket = os.getenv("WAYLAND_SOCKET")
    runtime = os.getenv("XDG_RUNTIME_DIR")
    runtime_dir = Path(runtime or "/tmp")
    # Match winit's Wayland preference and the game's WSLg X11 workaround.
    if (wayland_display or wayland_socket) and not (display and Path("/mnt/wslg").is_dir()):
        if wayland_socket:
            # The Wayland client uses this connection before consulting WAYLAND_DISPLAY.
            peer = wayland_peer(wayland_socket)
            if isinstance(peer, bytes) and peer.startswith(b"\0"):
                session = repr(peer)  # Linux abstract socket, outside the filesystem.
            elif peer:
                # A compositor bound to a relative name reports it verbatim.
                # Resolve it in the Wayland runtime directory, as for a direct launch.
                session = str((runtime_dir / os.fsdecode(peer)).resolve())
            else:
                # Unnamed connections (such as socketpairs) have no compositor path.
                session = os.getenv("XDG_SESSION_ID") or str(runtime_dir.resolve())
        else:
            session = str((runtime_dir / wayland_display).resolve())
        key = hashlib.sha256(os.fsencode(session)).hexdigest()
        # An absolute socket can be used with or without XDG_RUNTIME_DIR.
        return "Wayland", f"Wayland session {session}", WAYLAND_LOCK_DIR / f"breakout-wayland-{key}.lock"
    if display:
        key = re.sub(r"[^A-Za-z0-9]", "_", display)
        return "X11", f"display {display}", runtime_dir / f"breakout-display-{key}.lock"
    raise OSError("no graphical session (set DISPLAY, WAYLAND_DISPLAY or WAYLAND_SOCKET)")


def acquire(lock, wait):
    deadline = time.monotonic() + wait
    while not interrupted:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return True
        except BlockingIOError:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            time.sleep(min(0.1, remaining))
    return False


def stop_group(process):
    try:
        os.killpg(process.pid, signal.SIGTERM)
    except ProcessLookupError:
        process.wait()
        return
    deadline = time.monotonic() + 3
    while time.monotonic() < deadline:
        process.poll()
        try:
            os.killpg(process.pid, 0)
        except ProcessLookupError:
            break
        time.sleep(0.1)
    else:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
    process.wait()


def find_x11_window(title):
    pattern = re.sub(r"([][\\.^$*+?(){}|])", r"\\\1", title)
    try:
        result = subprocess.run(
            ["xdotool", "search", "--limit", "1", "--name", f"^{pattern}$"],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=1,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    return result.stdout.strip() if result.returncode == 0 else None


def read_milestones(progress):
    try:
        return progress.read_text().splitlines()
    except FileNotFoundError:
        return []


def smoke_phase(milestones):
    return {
        "launch": "menu startup",
        "menu": "level startup",
        "level": "game exit",
    }.get(milestones[-1] if milestones else "", "launch")


def supervise(args, env, title, look_up_window, progress, pass_fds):
    deadline = time.monotonic() + args.timeout if progress else None
    try:
        process = subprocess.Popen(
            ["cargo", "run", *args.cargo_args], env=env, start_new_session=True, pass_fds=pass_fds
        )
    except (OSError, ValueError) as error:
        note(f"launch failed: {error}", error=True)
        return 1

    try:
        while (status := process.poll()) is None:
            if interrupted:
                return 128 + interrupted
            if deadline is not None and time.monotonic() >= deadline:
                phase = smoke_phase(read_milestones(progress))
                note(f"smoke timed out during {phase}", error=True)
                return EXIT_TIMEOUT
            if look_up_window and (window_id := find_x11_window(title)):
                note(f"window id: {window_id}")
                look_up_window = False
            time.sleep(0.5 if look_up_window else 0.1)
        if interrupted:
            return 128 + interrupted
        if progress:
            milestones = read_milestones(progress)
            phase = smoke_phase(milestones)
            if status:
                note(f"smoke failed during {phase} (cargo exit {status})", error=True)
                return status if status > 0 else 128 - status
            if milestones != ["launch", "menu", "level"]:
                note(f"smoke failed during {phase}: launch, menu and level milestones required", error=True)
                return 1
            note("smoke passed (menu and level started)")
        return status if status >= 0 else 128 - status
    finally:
        stop_group(process)


def run(args):
    backend, session, lock_path = graphical_session()
    look_up_window = not args.smoke and backend == "X11" and bool(shutil.which("xdotool"))
    actor = os.getenv("AGENT_ACTOR") or f"{getpass.getuser()}@{Path.cwd().name}"
    label = f" {args.label}" if args.label else ""
    title = f"Breakout [{actor}{label}]"
    holder = lock_path.with_suffix(".lock.holder")

    # Keep the lock file inode stable across runs. The OS releases the lock
    # when the file closes, after the game group has been stopped.
    with lock_path.open("a") as lock:
        if not acquire(lock, args.wait):
            if interrupted:
                return 128 + interrupted
            try:
                busy_by = holder.read_text().strip() or "unknown holder"
            except OSError:
                busy_by = "unknown holder"
            note(f"{session} busy: {busy_by}", error=True)
            return EXIT_BUSY

        holder.write_text(
            f"{actor} ({args.label or 'no label'}) pid {os.getpid()} "
            f"since {time.strftime('%H:%M:%S')}\n"
        )
        try:
            if interrupted:
                return 128 + interrupted
            env = {**os.environ, "BREAKOUT_WINDOW_TITLE": title}
            env.pop("BREAKOUT_NATIVE_SMOKE", None)
            wayland_fd = env.get("WAYLAND_SOCKET") if backend == "Wayland" else None
            pass_fds = (int(wayland_fd),) if wayland_fd else ()
            note(f"window title: {title}")
            if not args.smoke:
                return supervise(args, env, title, look_up_window, None, pass_fds)
            with tempfile.TemporaryDirectory(prefix="breakout-smoke-") as temp:
                progress = Path(temp) / "progress"
                env["BREAKOUT_NATIVE_SMOKE"] = str(progress)
                return supervise(args, env, title, False, progress, pass_fds)
        finally:
            holder.write_text("")


def main():
    parser = argparse.ArgumentParser(
        prog="native-run.sh",
        description=__doc__,
        usage="%(prog)s [--label TEXT] [--wait SECONDS] [--smoke [--timeout SECONDS]] [-- CARGO_ARGS...]",
        allow_abbrev=False,
    )
    parser.add_argument("--label", default="", help="text added to the window title")
    parser.add_argument("--wait", type=int, default=0, help="seconds to wait if the session is busy")
    parser.add_argument("--smoke", action="store_true", help="start a level automatically and exit")
    parser.add_argument("--timeout", type=int, default=120, help="smoke timeout in seconds")
    options = sys.argv[1:]
    cargo_args = []
    if "--" in options:
        split = options.index("--")
        options, cargo_args = options[:split], options[split + 1 :]
    args = parser.parse_args(options)
    args.cargo_args = cargo_args
    if args.wait < 0 or args.timeout <= 0:
        parser.error("--wait must be nonnegative and --timeout must be positive")
    signal.signal(signal.SIGINT, on_signal)
    signal.signal(signal.SIGTERM, on_signal)
    signal.signal(signal.SIGHUP, on_signal)
    try:
        return run(args)
    except (OSError, ValueError, OverflowError) as error:
        note(f"launch failed: {error}", error=True)
        return 1


if __name__ == "__main__":
    sys.exit(main())
