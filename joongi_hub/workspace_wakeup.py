"""Best-effort, payload-free wakeups. The database remains the source of truth."""

import os
import secrets
import socket
import sys
import time
from contextlib import contextmanager, suppress

from joongi_hub import workspace_queue


def address(token):
    return f"\x00joongi-workspace-{os.getuid()}-{token}"


def notify(token):
    if not token or not sys.platform.startswith("linux"):
        return
    with suppress(OSError), socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as sender:
        sender.setblocking(False)
        sender.sendto(b".", address(token))


@contextmanager
def listener(workspace, once):
    if once or not sys.platform.startswith("linux"):
        yield time.sleep
        return
    token = secrets.token_hex(16)
    try:
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
    except OSError:
        yield time.sleep
        return
    with sock:
        try:
            sock.bind(address(token))
        except OSError:
            yield time.sleep
            return
        # A Linux abstract address leaves no socket after a crash.
        with workspace.db() as db:
            workspace_queue.save(db, "worker_wake", token)
        try:
            yield lambda timeout: wait(sock, timeout)
        finally:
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
