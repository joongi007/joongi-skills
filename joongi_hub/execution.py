"""Owner-selected automation mode and caller identity, shared by all local transports."""

import hashlib
import hmac
import json
import os
import secrets
from pathlib import Path

from joongi_hub.credential_lock import CredentialLock
from joongi_hub.errors import RpcError
from joongi_hub.storage import atomic_json

SALT = secrets.token_bytes(32)
MODES = ("auto", "manual", "away", "paused")
DEFAULT = {"mode": "auto", "revision": 0}
PAUSED_NEXT = "Owner paused execution. Check status after resuming."
HOLD = (
    "Do not retry, use a shell, or request raw keys. Keep the original receipt private. "
    "Finish independent work. Check the original status after owner review."
)


def connection_required():
    return {
        "status": "connection_required",
        "execution": "not_started",
        "instructions": "Use stdio, an initialized session or a private X-Joongi-Connection. "
        "No approval was requested. Do not retry on this connection.",
    }


def session(owner):
    if not owner or owner in ("http-local", "local", "web", "cli"):
        return None
    return hmac.digest(SALT, str(owner).encode(), "sha256").hex()


def settings(directory):
    path = Path(directory) / "execution.json"
    try:
        if path.is_symlink():
            raise ValueError
        current = json.loads(path.read_bytes())
        if current["mode"] not in MODES or type(current["revision"]) is not int:
            raise ValueError
        return current
    except FileNotFoundError:
        return dict(DEFAULT)
    except (OSError, KeyError, ValueError, TypeError):
        return {"mode": "paused", "revision": -1}


def change(directory, mode, revision):
    if mode not in MODES or type(revision) is not int:
        raise RpcError(-32602, "실행 모드와 변경 전 상태를 확인하세요.")
    with CredentialLock(Path(directory) / "execution.lock"):
        old = settings(directory)
        if old["revision"] != revision or revision < 0:
            raise RpcError(-32043, "실행 설정을 새로고침하세요.")
        current = {"mode": mode, "revision": revision + 1}
        atomic_json(Path(directory) / "execution.json", current)
        return current


def interactive(hub):
    return settings(hub.state_dir)["mode"] in ("auto", "manual")


def held_approval(directory, *, repeated=False):
    """Reflect the current mode without consuming or reopening a grant."""
    mode = settings(directory)["mode"]
    if mode == "paused":
        return {"status": "paused", "next": PAUSED_NEXT}
    if mode == "manual" and repeated:
        return {
            "status": "approval_required",
            "reason": "manual",
            "next": "This repeat grant cannot be used in manual mode. "
            "Use a separate one-time approval only if asked.",
        }
    return None


def allowed(directory):
    mode = settings(directory)["mode"]
    if mode == "paused":
        raise RpcError(
            -32043,
            "실행이 일시 중지됐습니다. 소유자가 재개한 뒤 상태부터 확인하세요.",
            {"status": "paused", "execution": "not_started", "instructions": HOLD},
        )
    return mode


def project_identity(hub):
    if not hub.project:
        return ["global"]
    current, registration = hub.projects.registration(hub.project["id"])
    if registration != hub.registration or current["root"] != hub.project["root"]:
        raise RpcError(-32043, "프로젝트 등록이 변경됐습니다. 다시 연결하세요.")
    path = Path(current["root"])
    try:
        info = os.stat(path, follow_symlinks=False)
        if path.resolve() != path or not path.is_dir():
            raise ValueError
    except (OSError, ValueError):
        raise RpcError(-32043, "프로젝트 폴더를 확인하세요.") from None
    return [current["id"], registration, current["root"], info.st_dev, info.st_ino]


def binding(hub):
    return hashlib.sha256(json.dumps(project_identity(hub)).encode()).hexdigest()
