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
import stat
import struct
import subprocess
import sys
import tempfile
import time


EXIT_BUSY = 75
EXIT_TIMEOUT = 124
# Share Linux session locks across different launcher environments.
LINUX_LOCK_DIR = Path("/tmp")
# Linux netlink and unix_diag UAPI (include/uapi/linux/{netlink,sock_diag,unix_diag}.h).
NETLINK_SOCK_DIAG = 4
SOCK_DIAG_BY_FAMILY = 20
NLM_F_REQUEST_DUMP = 0x301
NLMSG_ERROR, NLMSG_DONE = 2, 3
NLM_F_DUMP_INTR = 0x10
UNIX_DIAG_VFS, UNIX_DIAG_PEER, UNIX_DIAG_ICONS = 1, 2, 3
UDIAG_SHOW_VFS_PEER_ICONS = 0x0E
NETLINK_HEADER = struct.Struct("=IHHII")
UNIX_DIAG_REQUEST = struct.Struct("=BBHIIIII")
UNIX_DIAG_MESSAGE = struct.Struct("=BBBBIII")
NETLINK_ATTRIBUTE = struct.Struct("=HH")
U32 = struct.Struct("=I")
VFS_IDENTITY = struct.Struct("=II")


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


def socket_diagnostics():
    """Read VFS identities, peer inodes, and pending clients from Linux."""
    request = UNIX_DIAG_REQUEST.pack(
        socket.AF_UNIX, 0, 0, 0xFFFFFFFF, 0, UDIAG_SHOW_VFS_PEER_ICONS, 0xFFFFFFFF, 0xFFFFFFFF
    )
    header = NETLINK_HEADER.pack(
        NETLINK_HEADER.size + len(request), SOCK_DIAG_BY_FAMILY, NLM_F_REQUEST_DUMP, 1, 0
    )
    with socket.socket(socket.AF_NETLINK, socket.SOCK_RAW, NETLINK_SOCK_DIAG) as diagnostic:
        diagnostic.settimeout(1)
        diagnostic.sendto(header + request, (0, 0))
        while True:
            packet, _, flags, sender = diagnostic.recvmsg(65536)
            if not packet or flags & socket.MSG_TRUNC or sender != (0, 0):
                raise OSError("invalid Linux Unix socket diagnostic response")
            offset = 0
            while offset < len(packet):
                length, kind, flags, sequence, _ = NETLINK_HEADER.unpack_from(packet, offset)
                if sequence != 1 or not NETLINK_HEADER.size <= length <= len(packet) - offset:
                    raise OSError("invalid Linux Unix socket diagnostic message")
                payload = packet[offset + NETLINK_HEADER.size : offset + length]
                offset += (length + 3) & ~3
                if flags & NLM_F_DUMP_INTR or kind == NLMSG_ERROR:
                    raise OSError("Linux Unix socket diagnostics failed")
                if kind == NLMSG_DONE:
                    if payload and U32.unpack_from(payload)[0]:
                        raise OSError("Linux Unix socket diagnostics failed")
                    return
                if kind != SOCK_DIAG_BY_FAMILY or length < NETLINK_HEADER.size + UNIX_DIAG_MESSAGE.size:
                    raise OSError("unexpected Linux Unix socket diagnostic message")
                _, _, _, _, inode, _, _ = UNIX_DIAG_MESSAGE.unpack_from(payload)
                attributes = {}
                index = UNIX_DIAG_MESSAGE.size
                while index < len(payload):
                    size, attribute = NETLINK_ATTRIBUTE.unpack_from(payload, index)
                    if size < NETLINK_ATTRIBUTE.size or index + size > len(payload):
                        raise OSError("invalid Linux Unix socket diagnostic attribute")
                    attributes[attribute] = payload[index + NETLINK_ATTRIBUTE.size : index + size]
                    index += (size + 3) & ~3
                yield inode, attributes


def inherited_wayland_identity(fd):
    # A connecting socket's peer inode is available after accept(). Before
    # accept(), the listening socket instead lists this client in its queue.
    client = os.fstat(fd).st_ino & 0xFFFFFFFF
    for _ in range(2):  # The compositor may accept the connection during a dump.
        sockets = dict(socket_diagnostics())
        peer = sockets.get(client, {}).get(UNIX_DIAG_PEER)
        if peer:
            attributes = sockets.get(U32.unpack(peer)[0], {})
            if identity := attributes.get(UNIX_DIAG_VFS):
                return VFS_IDENTITY.unpack(identity)
        for attributes in sockets.values():
            identity = attributes.get(UNIX_DIAG_VFS)
            pending = attributes.get(UNIX_DIAG_ICONS, b"")
            if identity and (client,) in U32.iter_unpack(pending):
                return VFS_IDENTITY.unpack(identity)
    raise OSError("cannot identify the inherited Wayland compositor socket")


def wayland_path_identity(path):
    entry = path.stat()
    if not stat.S_ISSOCK(entry.st_mode):
        raise OSError(f"Wayland display is not a socket: {path}")
    # unix_diag returns the low 32 bits of the inode and Linux's kernel dev_t.
    return entry.st_ino & 0xFFFFFFFF, (os.major(entry.st_dev) << 20) | os.minor(entry.st_dev)


def wayland_session(runtime_dir, display, fd):
    if not fd:
        path = (runtime_dir / display).resolve()
        return str(path), wayland_path_identity(path)

    # Inspect the inherited connection without closing it before Cargo starts.
    connection = socket.socket(fileno=int(fd))
    try:
        if connection.family != socket.AF_UNIX or connection.type != socket.SOCK_STREAM:
            raise OSError("WAYLAND_SOCKET must be a connected Unix stream socket")
        peer = connection.getpeername()
        if isinstance(peer, bytes) and peer.startswith(b"\0"):
            return repr(peer), peer
        try:
            identity = inherited_wayland_identity(connection.fileno())
        except (OSError, struct.error) as error:
            raise OSError(f"cannot lock the inherited Wayland connection: {error}") from error
        return os.fsdecode(peer) or "inherited socket", identity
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
    # Match winit's Wayland preference and the game's WSLg X11 workaround.
    if (wayland_display or wayland_socket) and not (display and Path("/mnt/wslg").is_dir()):
        runtime_dir = Path(os.getenv("XDG_RUNTIME_DIR") or "/tmp")
        session, identity = wayland_session(runtime_dir, wayland_display, wayland_socket)
        key = hashlib.sha256(repr(identity).encode()).hexdigest()
        return "Wayland", f"Wayland session {session}", LINUX_LOCK_DIR / f"breakout-wayland-{key}.lock"
    if display:
        key = re.sub(r"[^A-Za-z0-9]", "_", display)
        return "X11", f"display {display}", LINUX_LOCK_DIR / f"breakout-display-{key}.lock"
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
