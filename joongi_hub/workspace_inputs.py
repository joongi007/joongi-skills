"""Bounded, private spool for secret-free script jobs. Never include source in job history."""

import hashlib
import json
import os
import re
import sqlite3
import stat
from contextlib import contextmanager

from joongi_hub import workspace_queue
from joongi_hub.errors import RpcError


class ReceiptConnection(sqlite3.Connection):
    """A DB rollback cannot roll back an exclusive file create."""

    new_inputs: dict[str, list] | None = None

    def remember_file(self, identity, stamp):
        if self.new_inputs is None:
            self.new_inputs = {}
        self.new_inputs[identity] = stamp


def folder(workspace):
    target = workspace.directory / "inputs"
    if target.is_symlink() or os.name != "posix":
        raise RpcError(-32602, "격리 검사에는 비공개 Linux 작업 폴더가 필요합니다.")
    target.mkdir(mode=0o700, exist_ok=True)
    info = target.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise RpcError(-32602, "작업 폴더의 권한을 확인하세요.")
    return target


@contextmanager
def directory(workspace):
    fd = os.open(folder(workspace), os.O_DIRECTORY | os.O_NOFOLLOW | os.O_RDONLY)
    try:
        info = os.fstat(fd)
        if info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise PermissionError("private input directory changed")
        yield fd
    finally:
        os.close(fd)


def proof(info):
    if (
        not stat.S_ISREG(info.st_mode)
        or info.st_uid != os.getuid()
        or info.st_nlink != 1
        or info.st_mode & 0o077
        or not 0 <= info.st_size <= 32768
    ):
        raise PermissionError("unverified input")
    return [info.st_dev, info.st_ino, info.st_size, info.st_ctime_ns]


def save(workspace, db, identity, script):
    with directory(workspace) as parent:
        fd = os.open(identity, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600, dir_fd=parent)
        with os.fdopen(fd, "wb", buffering=0) as out:
            try:
                data = script.encode()
                if out.write(data) != len(data):
                    raise OSError("partial input write")
            finally:
                stamp = proof(os.fstat(fd))
                db.remember_file(identity, stamp)
        workspace_queue.save(db, "spool:" + identity, stamp)


def discard(parent, name, stamp):
    if not stamp or proof(os.stat(name, dir_fd=parent, follow_symlinks=False)) != stamp:
        raise PermissionError("input identity changed")
    os.unlink(name, dir_fd=parent)


def take(workspace, job):
    name = job["id"]
    with workspace.db(write=False) as db:
        stamp = workspace_queue.read(db, "spool:" + name)
    with directory(workspace) as parent:
        fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
        with os.fdopen(fd, "rb") as src:
            if proof(os.fstat(fd)) != stamp:
                raise PermissionError("input identity changed")
            body = src.read(32769)
            if hashlib.sha256(body).hexdigest() != job["preset"]["_script_digest"]:
                raise ValueError("script changed")
            discard(parent, name, stamp)
    return {"JH_CHECK": body.decode()}


def unverified(workspace, db):
    """Report possible older crash leftovers. Do not claim them from their names."""
    target = workspace.directory / "inputs"
    try:
        if os.name != "posix":
            return target.exists() or target.is_symlink()
        fd = os.open(target, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            return _unknown_inputs(fd, db)
        finally:
            os.close(fd)
    except FileNotFoundError:
        return False
    except OSError:
        return True


def _unknown_inputs(fd, db):
    info = os.fstat(fd)
    if info.st_uid != os.getuid() or info.st_mode & 0o077:
        return True
    receipts = dict(
        db.execute("SELECT substr(key,7),value FROM setting WHERE key LIKE 'spool:%' LIMIT 256")
    )
    with os.scandir(fd) as entries:
        for index, entry in enumerate(entries):
            if index >= 256 or entry.name not in receipts:
                return True
            if proof(entry.stat(follow_symlinks=False)) != json.loads(receipts[entry.name]):
                return True
    return False


def sweep(workspace, db):
    # Only receipts for files this Hub created. A matching filename is never ownership.
    stale = db.execute(
        "SELECT key FROM setting WHERE key LIKE 'spool:%' AND NOT EXISTS "
        "(SELECT 1 FROM jobs WHERE id=substr(key,7) AND state IN ('starting','queued')) LIMIT 256"
    ).fetchall()
    if not stale:
        return
    uncertain = False
    with directory(workspace) as parent:
        for (key,) in stale:
            name = key[6:]
            if not re.fullmatch("[a-f0-9]{20}", name):
                uncertain = True
                continue
            try:
                discard(parent, name, workspace_queue.read(db, key))
            except FileNotFoundError:
                pass
            except OSError:
                uncertain = True
                continue
            db.execute("DELETE FROM setting WHERE key=?", (key,))
    if uncertain:
        raise PermissionError("unverified input retained")


def command(preset):
    language = preset.get("script_language")
    if not language:
        return None
    return (["python3", "-I", "-S", "-B"] if language == "python" else ["node"]) + [
        "/run/secrets/JH_CHECK"
    ]
