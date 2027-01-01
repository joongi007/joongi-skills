"""Best-effort, payload-free wakeups. The database remains the source of truth."""

import os
import re
import secrets
import socket
import sys
import time
from contextlib import contextmanager, suppress
from pathlib import Path

from joongi_hub import workspace_queue


def address(token):
    if sys.platform == "darwin":
        return f"/tmp/jh-{os.getuid()}-{token}/wake"
    return f"\x00joongi-workspace-{os.getuid()}-{token}"


def notify(token):
    if not isinstance(token, str) or not re.fullmatch("[0-9a-f]{32}", token):
        return
    if sys.platform != "darwin" and not sys.platform.startswith("linux"):
        return
    with suppress(OSError), socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as sender:
        sender.setblocking(False)
        sender.sendto(b".", address(token))


@contextmanager
def listener(workspace, once):
    if once or (sys.platform != "darwin" and not sys.platform.startswith("linux")):
        yield time.sleep
        return
    token = secrets.token_hex(16)
    try:
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
    except OSError:
        yield time.sleep
        return
    with sock:
        folder = None
        try:
            if sys.platform == "darwin":
                path = Path(address(token))
                path.parent.mkdir(mode=0o700)
                folder = path.parent
            sock.bind(address(token))
        except OSError:
            if folder:
                with suppress(OSError):
                    folder.rmdir()
            yield time.sleep
            return
        # A Linux abstract address leaves no socket after a crash.
        with workspace.db() as db:
            workspace_queue.save(db, "worker_wake", token)
        try:
            yield lambda timeout: wait(sock, timeout)
        finally:
            if folder:
                with suppress(OSError):
                    (folder / "wake").unlink()
                    folder.rmdir()
            with workspace.db() as db:
                db.execute("DELETE FROM setting WHERE key='worker_wake'")


def wait(sock, timeout):
    sock.settimeout(timeout)
    try:
        sock.recv(1)
    except TimeoutError:
        return
    # Coalesce a burst into one scheduling pass.
    sock.setblocking(False)
    with suppress(BlockingIOError):
        for _ in range(256):
            sock.recv(1)
