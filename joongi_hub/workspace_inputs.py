"""Bounded, private spool for secret-free script jobs. Never include source in job history."""

import hashlib
import os
import re
import stat

from joongi_hub.errors import RpcError


def folder(workspace):
    target = workspace.directory / "inputs"
    if target.is_symlink() or os.name != "posix":
        raise RpcError(-32602, "격리 검사에는 비공개 Linux 작업 폴더가 필요합니다.")
    target.mkdir(mode=0o700, exist_ok=True)
    info = target.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise RpcError(-32602, "작업 폴더의 권한을 확인하세요.")
    return target


def save(workspace, identity, script):
    fd = os.open(folder(workspace) / identity, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    with os.fdopen(fd, "wb") as out:
        out.write(script.encode())


def take(workspace, job):
    path = folder(workspace) / job["id"]
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as src:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise ValueError("invalid script")
        body = src.read(32769)
    path.unlink()
    if hashlib.sha256(body).hexdigest() != job["preset"]["_script_digest"]:
        raise ValueError("script changed")
    return {"JH_CHECK": body.decode()}


def sweep(workspace, db):
    try:
        (workspace.directory / "inputs").lstat()
    except FileNotFoundError:
        return
    paths = list(folder(workspace).iterdir())
    if not paths:
        return
    waiting = {r[0] for r in db.execute("SELECT id FROM jobs WHERE state IN ('starting','queued')")}
    for path in paths:
        if (
            re.fullmatch("[a-f0-9]{20}", path.name)
            and path.name not in waiting
            and not path.is_dir()
        ):
            path.unlink(missing_ok=True)


def command(preset):
    language = preset.get("script_language")
    if not language:
        return None
    return (["python3", "-I", "-S", "-B"] if language == "python" else ["node"]) + [
        "/run/secrets/JH_CHECK"
    ]
