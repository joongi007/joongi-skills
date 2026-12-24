"""Profile-local secret grants. The management API never serializes credential fields."""

import hashlib
import json
import re
import secrets
import threading
import time

from joongi_hub import secret_use
from joongi_hub.credential_lock import CredentialLock
from joongi_hub.credential_store import CredentialStore, SystemVault
from joongi_hub.errors import RpcError
from joongi_hub.secret_use import FIELDS, require
from joongi_hub.storage import atomic_json

TOOL = "hub_secret"
ACTIONS = ["list", "request", "status", "use", "release", "enable", "disable", "revoke"]
DURATIONS = {"once": 600, "session": 28800, "hour": 3600}
LABEL = {"type": "string", "pattern": "^[a-z][a-z0-9_-]{0,39}$"}


def descriptor():
    return {
        "name": TOOL,
        "description": 'All keys in ONE call: {"action":"list"}. No other fields. '
        "Request owner input via action=request + alias + kind, even when off. "
        "Do not ask for or send values. Poll status with request_id. "
        "Use runs only the approved check, release ends a grant. "
        "Enable/disable/revoke require owner review.",
        "inputSchema": {
            "type": "object",
            "additionalProperties": False,
            "required": ["action"],
            "properties": {
                "action": {"type": "string", "enum": ACTIONS},
                "alias": LABEL,
                "kind": {"type": "string", "enum": list(FIELDS)},
                "request_id": {"type": "string", "description": "Opaque receipt from this session"},
            },
        },
    }


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


class SecretManager:
    def __init__(self, hub):
        self.hub = hub
        self.root = hub.state_dir / "secret-manager"
        self.path = self.root / "index.json"
        self.lock = CredentialLock(self.root / "vault.lock")
        self.pending = {}
        self.stopped = threading.Event()
        self.worker = None

    def state(self):
        if not self.path.exists():
            return {"enabled": False, "saved": {}, "leases": {}, "history": []}
        return json.loads(self.path.read_bytes())

    def store(self, ref):
        require(re.fullmatch("[a-f0-9]{32}", ref))
        return (self.hub.credential_store_factory or CredentialStore)(self.root / (ref + ".json"))

    def commit(self, state, action, alias=""):
        state["history"] = (
            state["history"] + [{"event": action, "alias": alias, "time": int(time.time())}]
        )[-60:]
        atomic_json(self.path, state)

    def sweep(self, state):
        now = time.time()
        for key, lease in list(state["leases"].items()):
            if lease["expires"] <= now:
                del state["leases"][key]
        for key, row in list(self.pending.items()):
            if row["expires"] <= now or (
                row["status"] == "approved" and key not in state["leases"]
            ):
                self.pending.pop(key)

    def watch(self):
        while not self.stopped.wait(2):
            try:
                with self.lock:
                    state = self.state()
                    size = len(state["leases"])
                    self.sweep(state)
                    if size != len(state["leases"]):
                        atomic_json(self.path, state)
                    if not self.pending:
                        self.worker = None
                        return
            except Exception:
                with self.lock:
                    self.pending.clear()
                    self.worker = None
                    return

    def close(self, owner=None):
        if owner is None:
            self.stopped.set()
        if not self.pending:
            return
        with self.lock:
            keys = [
                key for key, row in self.pending.items() if owner is None or owner == row["owner"]
            ]
            for key in keys:
                del self.pending[key]
            try:
                state = self.state()
                if any(key in state["leases"] for key in keys):
                    for key in keys:
                        state["leases"].pop(key, None)
                    self.commit(state, "disconnect")
            except Exception:
                pass

    def call(self, args, owner, local):
        require(not self.stopped.is_set() and isinstance(args, dict))
        action = args.get("action")
        require(action in ACTIONS)
        opening = action in ("enable", "disable", "request", "revoke")
        expected = {"action"}
        if action in ("request", "revoke"):
            expected.add("alias")
            require(
                isinstance(args.get("alias"), str) and re.fullmatch(LABEL["pattern"], args["alias"])
            )
        if action == "request":
            expected.add("kind")
            require(isinstance(args.get("kind"), str) and args["kind"] in FIELDS)
        if not opening and action != "list":
            expected.add("request_id")
        require(set(args) == expected)
        with self.lock:
            state = self.state()
            self.sweep(state)
            enabled = state["enabled"]
            if action == "list":
                return {
                    "enabled": enabled,
                    "profile": self.hub.profile_id,
                    "items": [
                        {"alias": name, "kind": row["kind"]} for name, row in state["saved"].items()
                    ]
                    if enabled
                    else None,
                    "next": (
                        "비밀 관리 꺼짐. 모든 키 등록 여부 확인 불가. 목록 조회는 여기서 끝. "
                        if not enabled
                        else ""
                    )
                    + "If the user requested input, call hub_secret action=request NOW "
                    "with alias and kind (API key: api_key). This works while disabled. "
                    "Do not claim a request until status=pending. No chat secrets.",
                }
            if opening:
                require(len(self.pending) < 32)
                saved = state["saved"].get(args.get("alias"))
                if enabled and saved and action == "request":
                    require(args["kind"] == saved["kind"])
                if action == "revoke":
                    require(enabled and saved)
                receipt = secrets.token_urlsafe(32)
                key = digest(receipt)
                self.pending[key] = {
                    **args,
                    "owner": owner,
                    "expires": int(time.time()) + 600,
                    "status": "pending",
                    "version": saved["ref"] if saved else None,
                }
                if self.worker is None:
                    self.worker = threading.Thread(target=self.watch, daemon=True)
                    self.worker.start()
            else:
                receipt = args["request_id"]
                require(isinstance(receipt, str) and re.fullmatch(r"[\w-]{43}", receipt))
                key = digest(receipt)
                row = self.pending.get(key)
                if not row or row["owner"] != owner:
                    return {"status": "unavailable"}
                if action == "status":
                    return {"status": row["status"], "expires": row["expires"]}
                alias = row.get("alias", "")
                if action == "release":
                    self.pending.pop(key)
                    state["leases"].pop(key, None)
                    self.commit(state, "release", alias)
                    return {"status": "released"}
                require(enabled and row["status"] == "approved" and key in state["leases"])
                grant = state["leases"][key]
                if grant["once"]:
                    self.pending.pop(key)
                    del state["leases"][key]
                self.commit(state, "use", alias)
                try:
                    values = self.open_saved(grant) if row["version"] else row["values"]
                except Exception:
                    raise RpcError(-32045, "OS 저장소에서 비밀을 열 수 없습니다.") from None
        if opening:
            opened = False
            if local:
                try:
                    opened = self.hub.agent_panels.open(self.hub.profile_id, view="secrets")[
                        "browser_opened"
                    ]
                except Exception:
                    pass
            return {
                "request_id": receipt,
                "status": "pending",
                "browser_opened": opened,
                "instructions": "Wait for owner in 비밀 관리 in this Hub process. "
                "Do not paste credentials. Poll status after approval. "
                "If approved, call use with request_id only for an authorized check. "
                "Release when done. Never retry a denial.",
            }
        try:
            outcome = secret_use.use(grant["mode"], grant["target"], grant["kind"], values)
        except Exception:
            outcome = {"ok": False}
        return {"status": "completed" if outcome["ok"] else "failed", **outcome}

    def open_saved(self, grant):
        record = self.store(grant["ref"]).load()
        require(all(record[k] == grant[k] for k in ("alias", "kind", "mode", "target", "ref")))
        return record["values"]

    def view(self):
        with self.lock:
            state = self.state()
            self.sweep(state)
            return {
                **state,
                "profile": self.hub.profile_id,
                "storage": SystemVault().name or "temporary",
                "fields": FIELDS,
                "pending": [
                    {
                        "id": key,
                        "once_only": r["owner"] == "http-local",
                        **{
                            k: r[k]
                            for k in ("action", "alias", "kind", "expires", "version")
                            if k in r
                        },
                    }
                    for key, r in self.pending.items()
                    if r["status"] == "pending"
                ],
            }

    def manage(self, body):
        require(body.get("profile") == self.hub.profile_id and not self.stopped.is_set())
        with self.lock:
            state = self.state()
            self.sweep(state)
            action = body.get("action")
            require(
                action
                in {"enable", "disable", "clear", "save", "revoke", "release", "approve", "deny"}
            )
            key = body.get("id", "")
            alias = body.get("alias", "")
            require(isinstance(key, str) and isinstance(alias, str))
            row = self.pending.get(key)
            if action == "deny":
                require(row and row["status"] == "pending")
                row["status"] = "denied"
                return {"ok": True}
            if action == "approve":
                require(row and row["status"] == "pending")
                action = row["action"]
                alias = row.get("alias", "")
            else:
                row = None
            old = state["saved"].get(alias)
            if action in ("enable", "disable", "clear"):
                if action != "clear":
                    state["enabled"] = action == "enable"
                if action != "enable":
                    for plan in state.get("environments", {}).values():
                        plan["auto"] = False
                    state["env_epoch"] = state.get("env_epoch", 0) + 1
                    state["leases"].clear()
                    self.pending.clear()
            elif action == "release":
                require(key in state["leases"])
                alias = state["leases"].pop(key)["alias"]
                self.pending.pop(key, None)
            elif action == "revoke":
                require(old and old["ref"] == (row["version"] if row else body.get("version")))
                del state["saved"][alias]
                self.invalidate(state, alias)
            elif action in ("request", "save"):
                require(state["enabled"] and re.fullmatch(LABEL["pattern"], alias))
                require((action == "request") == bool(row))
                require(
                    (old["ref"] if old else None)
                    == (row["version"] if row else body.get("version"))
                )
                kind = row["kind"] if row else body.get("kind")
                require(isinstance(kind, str) and kind in FIELDS)
                if row and old:
                    require(kind == old["kind"])
                    data = old
                else:
                    mode, target = body.get("mode"), body.get("target")
                    values = body.get("values")
                    try:
                        secret_use.validate(kind, values, mode, target)
                    except Exception:
                        raise RpcError(-32602, "입력값과 대상 형식을 확인하세요.") from None
                    data = {"kind": kind, "mode": mode, "target": target}
                if row:
                    lifetime = body.get("lifetime", "once")
                    require(
                        lifetime in DURATIONS
                        and (
                            lifetime == "once"
                            or (data["mode"] != "docker" and row["owner"] != "http-local")
                        )
                    )
                    require(len(state["leases"]) < 128)
                saving = not row or (not old and body.get("remember") is True)
                if saving:
                    require(len(state["saved"]) < 128 or old)
                    data = {**data, "ref": secrets.token_hex(16)}
                    self.store(data["ref"]).save({**data, "alias": alias, "values": values})
                    self.invalidate(state, alias)
                    state["saved"][alias] = data
                if row:
                    expiry = int(time.time()) + DURATIONS[lifetime]
                    state["leases"][key] = {
                        **data,
                        "alias": alias,
                        "expires": expiry,
                        "once": lifetime == "once",
                    }
                    row.update(status="approved", expires=expiry, version=data.get("ref"))
                    if not row["version"]:
                        row["values"] = values
            else:
                require(False)
            try:
                self.commit(state, action, alias)
            except Exception:
                if row:
                    self.pending.pop(key, None)
                if action in ("request", "save") and saving:
                    self.store(data["ref"]).save({})
                raise
            if row and action != "request":
                self.pending[key] = {**row, "status": "completed"}
            if old and action in ("save", "revoke"):
                self.store(old["ref"]).save({})
            return {"ok": True}

    def invalidate(self, state, alias):
        for token, grant in list(state["leases"].items()):
            if grant["alias"] == alias:
                del state["leases"][token]
                self.pending.pop(token, None)
