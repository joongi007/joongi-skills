"""One-shot management proposals. Only owner UI handlers can decide them."""

import hashlib
import json
import re
import secrets
import threading
import time
from urllib.parse import urlsplit

from joongi_hub import execution, security_events
from joongi_hub.errors import RpcError
from joongi_hub.upstream import SERVER_ID, require_public, validate_url

AUTH = ("none", "oauth", "bearer", "api_key", "basic")


def proposal(args):
    """Allow public HTTPS registrations, never arbitrary commands, env or auth values."""
    url = args.get("url")
    name = args.get("server")
    auth = args.get("auth", "none")
    if (
        set(args) - {"server", "url", "auth"}
        or not isinstance(name, str)
        or not SERVER_ID.fullmatch(name)
        or auth not in AUTH
        or not isinstance(url, str)
        or len(url) > 512
        or not re.fullmatch(r"https://[a-z0-9.-]+(?::443)?(?:/[\w./-]*)?", url, re.ASCII)
    ):
        raise RpcError(
            -32602, "공개 HTTPS 주소·서버 ID·인증 방식만 제안하세요. 비밀값은 제외하세요."
        )
    parsed = urlsplit(url)
    hostname = parsed.hostname or ""
    if (
        "." not in hostname
        or not hostname[-1:].isalpha()
        or not all(
            re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", part)
            for part in hostname.split(".")
        )
        or any(part in (".", "..") for part in parsed.path.split("/"))
    ):
        raise RpcError(-32602, "공개 MCP 호스트 주소를 확인하세요.")
    return {
        "id": name,
        "name": name,
        "transport": "http",
        "url": url,
        "auth": {"type": auth},
        "enabled": True,
        "policy": {},
        "public_only": True,
        "protocol_version": "auto",
    }


def register(hub, config, deadline, *, in_app):
    # No DNS, connection, credential lookup or OAuth until the user accepts.
    require_public(config["url"], validate_url(config["url"], timeout=4))
    execution.allowed(hub.state_dir)
    if (in_app and not execution.interactive(hub)) or time.monotonic() >= deadline:
        raise RpcError(-32043, "승인 유효 기간과 실행 모드를 다시 확인하세요.")
    project = hub.ensure_registered()
    if project and set(project["common_servers"]) != hub.registry.selected:
        raise RpcError(-32043, "프로젝트의 공용 연결이 변경됐습니다.")
    if not hub.add_registrations([config])["added"]:
        raise RpcError(-32043, "이미 등록된 이름입니다. 기존 연결을 바꾸지 않았습니다.")


def local_id(value):
    return isinstance(value, str) and bool(re.fullmatch(r"local-[a-f0-9]{34}", value))


class OwnerReviews:
    """Per-process, per-profile inbox shared by the native and local web UI."""

    def __init__(self, hub):
        self.hub = hub
        self.rows = {}
        self.lock = threading.RLock()

    def _prune(self):
        now = time.monotonic()
        for key, item in list(self.rows.items()):
            if item["deadline"] <= now:
                del self.rows[key]

    def close(self, owner=None):
        with self.lock:
            for key, item in list(self.rows.items()):
                if owner is None or item["owner"] == owner:
                    del self.rows[key]

    def _snapshot(self, name, args, session):
        if name == "hub_skills_apply":
            if set(args) != {"plan_id"}:
                raise RpcError(-32602, "스킬 계획 ID만 지정하세요.")
            plan, revision = self.hub.skill_manager.review(args["plan_id"], session)
            changes = [
                f"{a['agent']} · {a['name']} · {a['action']} · {a['path']} · "
                f"변경 파일 {a['file_changes']}개"
                for a in plan["actions"]
            ]
            if self.hub.project:
                changes.append("프로젝트 설치 목록 · joongi-skills.lock.json")
            return (
                "스킬 변경",
                {
                    "출처": plan.get("download") or plan["source"],
                    "버전": plan["version"],
                    "작업": {
                        "install": "설치",
                        "update": "업데이트",
                        "remove": "제거",
                        "pin": "버전 고정",
                        "unpin": "버전 고정 해제",
                    }[plan["operation"]],
                    "설치 폴더와 변경": changes,
                    "외부 전송": "없음",
                    "예상 비용": "없음",
                },
                revision,
            )
        if name != "hub_connect":
            raise RpcError(-32602, "지원하지 않는 변경입니다.")
        config = proposal(args)
        if any(s["id"] == config["id"] for s in self.hub.registry.list()):
            raise RpcError(-32602, "이미 등록된 이름입니다. 새 ID를 선택하세요.")
        return (
            "MCP 서버 등록",
            {
                "서버": config["id"],
                "연결 주소": config["url"],
                "인증 방식": {
                    "oauth": "OAuth",
                    "none": "사용하지 않음",
                    "bearer": "Bearer",
                    "api_key": "API Key",
                    "basic": "Basic",
                }[config["auth"]["type"]],
                "범위": "연결 설정만 저장합니다. 로그인과 도구 호출은 별도입니다.",
                "예상 비용": "등록 비용 없음 · 이후 서비스 요금은 확인 필요",
            },
            config,
        )

    def request(self, name, args, owner, local, native):
        session = execution.session(owner)
        if not session:
            return execution.connection_required()
        mode = execution.allowed(self.hub.state_dir)
        binding = execution.binding(self.hub)
        title, details, value = self._snapshot(name, args, session)
        details = {"요청한 세션": session[:12], **details}
        fingerprint = hashlib.sha256(
            json.dumps([session, binding, name, args, value], sort_keys=True).encode()
        ).hexdigest()
        with self.lock:
            self._prune()
            for key, item in self.rows.items():
                if fingerprint == item["fingerprint"]:
                    return self.status(key, owner)
            if len(self.rows) >= 64:
                raise RpcError(-32043, "대기 중인 변경이 많습니다. 기존 요청을 확인하세요.")
            key = "local-" + secrets.token_hex(17)
            self.rows[key] = {
                "owner": owner,
                "binding": binding,
                "fingerprint": fingerprint,
                "name": name,
                "args": dict(args),
                "value": value,
                "status": "pending",
                "deadline": time.monotonic() + 300,
                "event": threading.Event(),
                "display": {
                    "id": key,
                    "status": "pending",
                    "managed": True,
                    "server": self.hub.profile_id,
                    "tool": title,
                    "arguments": details,
                    "expires_at": time.time() + 300,
                },
            }
        if mode == "away":
            return self.status(key, owner)
        if local and not native:
            return self.reopen(key, owner)
        result = self.status(key, owner)
        if native:
            result["host_review"] = True
        return result

    def list(self):
        with self.lock:
            self._prune()
            return [row["display"] for row in self.rows.values() if row["status"] == "pending"]

    def status(self, approval_id, owner, wait_seconds=0):
        if type(wait_seconds) not in (int, float) or not 0 <= wait_seconds <= 20:
            raise RpcError(-32602, "승인 대기 시간을 확인하세요.")
        with self.lock:
            self._prune()
            row = self.rows.get(approval_id)
            if not row or row["owner"] != owner:
                return {"status": "unavailable"}
            event = row["event"]
        if wait_seconds and execution.interactive(self.hub):
            event.wait(wait_seconds)
        with self.lock:
            self._prune()
            if approval_id not in self.rows:
                return {"status": "unavailable"}
            status = row["status"]
            result = {"status": status, "approval_id": approval_id}
            if status == "pending":
                result.update(
                    execution="not_started",
                    next_tool="hub_approval_status",
                    instructions=(
                        "Review in this Hub's MCP connections panel. Check status after review. "
                        "The approved change applies once. Do not resubmit."
                        if execution.interactive(self.hub)
                        else execution.HOLD
                    ),
                )
            elif status == "registered":
                result.update(server=row["args"]["server"], next="Connect separately if requested.")
            elif status == "applied":
                result.update(next="Use hub_skills_status to verify. Do not resubmit.")
            else:
                result.update(next="Stop. Do not retry.")
            return result

    def reopen(self, key, owner):
        result = self.status(key, owner)
        if result["status"] == "pending" and execution.interactive(self.hub):
            try:
                panel = self.hub.agent_panels.open(self.hub.profile_id, view="connections")
                result["browser_opened"] = panel["browser_opened"]
            except (RpcError, OSError, RuntimeError):
                result["browser_opened"] = False
        return result

    def decide(self, identity, approve, scope="once", *, owner=None):
        if type(approve) is not bool or scope != "once":
            raise RpcError(-32602, "이 변경은 한 번만 승인할 수 있습니다.")
        with self.hub.projects.lock, self.lock:
            self._prune()
            row = self.rows.get(identity)
            if (
                not row
                or row["status"] != "pending"
                or owner is not None
                and row["owner"] != owner
                or self.hub.closing
            ):
                raise RpcError(-32043, "요청 상태가 바뀌었거나 만료됐습니다.")
            row["status"] = "unavailable"
            try:
                if not approve:
                    row["status"] = "denied"
                else:
                    execution.allowed(self.hub.state_dir)
                    if (owner is not None and not execution.interactive(self.hub)) or row[
                        "binding"
                    ] != execution.binding(self.hub):
                        raise RpcError(-32043, "실행 모드와 프로젝트 등록을 확인하세요.")
                    if row["name"] == "hub_skills_apply":
                        self.hub.skill_manager.apply(
                            row["args"]["plan_id"],
                            session=execution.session(row["owner"]),
                            revision=row["value"],
                        )
                        row["status"] = "applied"
                    else:
                        register(self.hub, row["value"], row["deadline"], in_app=owner is not None)
                        row["status"] = "registered"
                return self.status(identity, row["owner"])
            finally:
                row["event"].set()
                try:
                    security_events.record(self.hub.state_dir, "owner_review", row["status"])
                except (OSError, RpcError):
                    # A failed diagnostic write must not turn an applied change into a retry.
                    pass
