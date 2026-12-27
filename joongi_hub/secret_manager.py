"""Profile-local secret grants. The management API never serializes credential fields."""

import hashlib
import json
import re
import secrets
import threading
import time

from joongi_hub import execution, project_env, secret_use
from joongi_hub.credential_lock import CredentialLock
from joongi_hub.credential_store import CredentialStore, SystemVault
from joongi_hub.errors import RpcError
from joongi_hub.secret_use import FIELDS, require
from joongi_hub.storage import atomic_json

TOOL = "hub_secret"
ACTIONS = [
    "list",
    "request",
    "status",
    "use",
    "release",
    "enable",
    "disable",
    "revoke",
    "handoff",
    "receive",
]
DURATIONS = {"once": 600, "session": 28800, "hour": 3600}
LABEL = {"type": "string", "pattern": "^[a-z][a-z0-9_-]{0,39}$"}


USE_HINT = (
    "요청한 검사를 실행할 때만 hub_secret에 아래 arguments 3개를 그대로 보내세요. "
    "Copy both IDs exactly. No other fields. Reuse the same IDs on retry."
)


def check_arguments(row):
    """Repeat previews of the same unused approval must give the same operation ID."""
    if not row.get("suggested") or row["suggested"] in row.get("attempts", {}):
        row["suggested"] = "check-" + secrets.token_hex(8)
    return {"action": "use", "request_id": row["receipt"], "operation_id": row["suggested"]}


SUGGESTIONS = {
    "mode": {"type": "string", "enum": ["https", "aws", "docker", "project", "store"]},
    "target": {
        "type": "string",
        "maxLength": 512,
        "description": "Public HTTPS URL, S3 bucket or image digest. No secrets.",
    },
    "lifetime": {
        "type": "string",
        "enum": list(DURATIONS),
        "description": "Check grant only. Omit on handoff (always one-time).",
    },
    "expires_at": {
        "type": "integer",
        "description": "Optional Unix seconds when the credential expires",
    },
    "env": {
        "type": "object",
        "description": 'Project variable to field, e.g. {"BILLING_KEY":"key"}. Names only.',
        "additionalProperties": {
            "type": "string",
            "enum": sorted({f for fields in FIELDS.values() for f in fields}),
        },
    },
    "preset": LABEL,
}


def bindings(args, kind, project):
    if "env" not in args and "preset" not in args:
        return {}
    mapping = args.get("env")
    preset = args.get("preset", "dev")
    require(project and isinstance(mapping, dict) and 1 <= len(mapping) <= len(FIELDS[kind]))
    require(isinstance(preset, str) and re.fullmatch(LABEL["pattern"], preset))
    for name, field in mapping.items():
        require(
            isinstance(name, str)
            and project_env.NAME.fullmatch(name)
            and not project_env.BLOCK.fullmatch(name)
            and field in FIELDS[kind]
        )
    require(len({k.upper() for k in mapping}) == len(mapping))
    return {"env": mapping, "preset": preset}


def matches(proposal, saved):
    fields = ("kind", "mode", "target", "expires_at", "env", "preset")
    return all(k not in proposal or proposal[k] == saved.get(k) for k in fields) and (
        "env" not in proposal or proposal.get("preset", "dev") == saved.get("preset")
    )


def descriptor():
    return {
        "name": TOOL,
        "description": "저장된 키로 HTTPS 또는 S3 접근 확인은 바로 action=request, alias, kind. "
        '프로젝트에서 공용 API 키로 확인할 때는 {"action":"request","alias":"…",'
        '"kind":"api_key","scope":"global"} only. Skip list and project setup. '
        "Use operation_id only with action=use after approval. Copy returned arguments. "
        'Inventory only: {"action":"list"} lists the CURRENT profile only. '
        "원문을 에이전트에 직접 전달하는 승인 요청은 action=handoff만 사용. "
        "ONLY for explicit agent plaintext delivery: handoff(alias,kind,field,purpose) for a "
        "fresh manual entry. For api_key use field=key. No lifetime, target or mode. "
        "Stop at pending. No receive unless asked after separate owner consent. "
        "For app use or storage only, request owner input "
        "via action=request + alias + kind, even when off. "
        "Prefill known mode + target, lifetime, expires_at, env and preset. "
        "For storage without a check use mode=store. Bind a global key via hub_environment. "
        "For env only: mode=project + env. Omit target and lifetime. Skip use. "
        "Do not ask for or send values. Poll status with request_id. "
        "Release ends a grant. "
        "키 만료·교체 예약 조회: list. Owner manages rotation in 비밀 관리. "
        "Enable/disable/revoke require owner review. Auto reuses a bounded check for the same "
        "account and session. Reuse the operation_id of the same use on retry. "
        "On hold finish independent tasks. Never bypass with shell. No vault export.",
        "inputSchema": {
            "type": "object",
            "additionalProperties": False,
            "required": ["action"],
            "properties": {
                "action": {
                    "type": "string",
                    "enum": ACTIONS,
                    "description": "request = saved access check, app use or storage. "
                    "Explicit agent plaintext approval = handoff (alias, kind, field, purpose).",
                },
                "alias": LABEL,
                "scope": {
                    "const": "global",
                    "type": "string",
                    "description": "Project use of a saved global HTTPS or AWS check only.",
                },
                "purpose": {
                    "type": "string",
                    "minLength": 4,
                    "maxLength": 160,
                    "description": "Only for handoff. Never include in request.",
                },
                "field": {
                    "type": "string",
                    "enum": sorted({f for fs in FIELDS.values() for f in fs}),
                },
                "operation_id": {
                    "type": "string",
                    "pattern": "^[a-zA-Z0-9_-]{8,64}$",
                    "description": "Only for use after approval. Omit on request.",
                },
                "kind": {"type": "string", "enum": list(FIELDS)},
                **SUGGESTIONS,
                "request_id": {"type": "string", "description": "Opaque receipt from this session"},
            },
        },
    }


def review_hint(local):
    if local:
        return ' If the owner asks to reopen, use hub_open_settings(view="secrets") here.'
    return " Use 비밀 관리 on the connected HTTP Hub."


def open_review(hub, local):
    if not local or not execution.interactive(hub):
        return False
    try:
        return hub.agent_panels.open(hub.profile_id, view="secrets")["browser_opened"]
    except (RpcError, OSError, RuntimeError):
        # The request is pending even when the temporary browser cannot be opened.
        return False


def reserve_request(rows, limit):
    if len(rows) < limit:
        return
    for key, row in rows.items():
        if row["status"] not in {"pending", "approved"}:
            del rows[key]
            return
    raise RpcError(
        -32045, "진행 중인 요청이 많습니다. 먼저 비밀 관리에서 대기 중인 요청을 처리하세요."
    )


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


def absence(state, alias):
    return "absent:" + state.get("revocations", {}).get(alias, state.get("revocation_epoch", "0"))


def usable(item):
    now = time.time()
    return bool(item and item.get("starts_at", 0) <= now < item.get("expires_at", float("inf")))


def timing(body, scheduled):
    now = time.time()
    start = body.get("starts_at")
    end = body.get("expires_at")
    fields = {}
    if scheduled:
        require(type(start) is int and now < start < 253402300800)
        fields["starts_at"] = start
    else:
        require(start is None)
    if end is not None:
        require(type(end) is int and (start or now) < end < 253402300800)
        fields["expires_at"] = end
    return fields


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
        # Resolve overdue versions under the same lock as grants and project runs.
        with self.lock:
            state = json.loads(self.path.read_bytes())
            for alias, queue in list(state.get("rotations", {}).items()):
                if queue[0]["starts_at"] > time.time():
                    continue
                retired = []
                while queue and queue[0]["starts_at"] <= time.time():
                    retired.append(state["saved"][alias])
                    state["saved"][alias] = queue.pop(0)
                if not queue:
                    del state["rotations"][alias]
                self.invalidate(state, alias)
                self.commit(state, "rotate", alias, retire=retired)
            return state

    def store(self, ref):
        require(re.fullmatch("[a-f0-9]{32}", ref))
        return (self.hub.credential_store_factory or CredentialStore)(self.root / (ref + ".json"))

    def cleanup_retired(self, state):
        active = {
            v["ref"] for group in ("saved", "environments") for v in state.get(group, {}).values()
        }
        active.update(v["ref"] for queue in state.get("rotations", {}).values() for v in queue)
        pending = state.get("retired", [])
        remaining = []
        for ref in pending:
            if ref in active:
                continue
            try:
                if self.store(ref).save({}):
                    remaining.append(ref)
            except (OSError, RpcError, ValueError):
                remaining.append(ref)
        if remaining != pending:
            state["retired"] = remaining
            try:
                atomic_json(self.path, state)
            except OSError:
                # The durable queue can safely retry removal of an already absent entry.
                state["retired"] = pending
        return len(state.get("retired", []))

    def commit(self, state, action, alias="", *, retire=(), grant=None):
        if retire:
            state.setdefault("retired", []).extend(item["ref"] for item in retire)
        event = {"event": action, "alias": alias, "time": int(time.time())}
        if grant:
            event["source"] = (
                "global" if grant.get("scope") == "global" or not self.hub.project else "project"
            )
            if "once" in grant:
                event["lifetime"] = grant.get("lifetime", "once" if grant["once"] else "session")
        state["history"] = (state["history"] + [event])[-60:]
        atomic_json(self.path, state)
        if retire:
            self.cleanup_retired(state)

    def record_check(self, grant, outcome):
        # Never retry an external operation because the local audit write failed.
        try:
            with self.lock:
                self.commit(self.state(), "check_" + outcome, grant["alias"], grant=grant)
        except (OSError, RpcError, ValueError):
            pass

    def _origin(self, state, row):
        if row.get("scope") != "global":
            return state
        require(self.hub.project and state["enabled"])
        source = self.hub.root_hub.secret_manager
        common = source.state()
        require(
            common["enabled"]
            and not source.stopped.is_set()
            and ("source_epoch" not in row or common.get("env_epoch", 0) == row["source_epoch"])
        )
        return common

    def _saved(self, state, row):
        return self._origin(state, row)["saved"].get(row.get("alias"))

    def sweep(self, state):
        now = time.time()
        for key, lease in list(state["leases"].items()):
            if lease["expires"] <= now:
                del state["leases"][key]
        for key, row in list(self.pending.items()):
            if row.get("scope") == "global":
                try:
                    shared = self._saved(state, row)
                except RpcError:
                    shared = None
                if not usable(shared) or row["version"] != shared["ref"]:
                    state["leases"].pop(key, None)
                    self.pending.pop(key, None)
                    continue
            if (
                row.get("epoch") != state.get("env_epoch", 0)
                or "project" in row
                and row.get("project") != execution.binding(self.hub)
                or row["expires"] <= now
                or row.get("deadline", float("inf")) <= time.monotonic()
                or (
                    row["status"] == "stored"
                    and row["version"] != state["saved"].get(row["alias"], {}).get("ref")
                )
                or (
                    row["status"] == "approved"
                    and row["action"] != "handoff"
                    and key not in state["leases"]
                )
            ):
                self.pending.pop(key)
            elif row["status"] == "pending" and row["action"] in ("request", "revoke"):
                saved = self._saved(state, row)
                if row["version"] != (saved["ref"] if saved else None) or (
                    not saved and row.get("absence") != absence(state, row["alias"])
                ):
                    row["status"] = "conflict"
                    continue
                if not saved or not state["enabled"] or row["action"] == "revoke":
                    continue
                if not matches(row, saved):
                    row["status"] = "conflict"
                elif not usable(saved):
                    row["status"] = "expired"
                elif saved["mode"] in ("project", "store"):
                    row["status"] = "stored"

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

    def call(self, args, owner, local, *, native=False):
        require(not self.stopped.is_set() and isinstance(args, dict))
        action = args.get("action")
        require(action in ACTIONS)
        opening = action in ("enable", "disable", "request", "revoke", "handoff")
        expected = {"action"}
        if action in ("request", "revoke", "handoff"):
            expected.add("alias")
            require(
                isinstance(args.get("alias"), str) and re.fullmatch(LABEL["pattern"], args["alias"])
            )
        if action == "handoff":
            expected.update(("kind", "field", "purpose"))
            require(
                execution.session(owner)
                and isinstance(args.get("kind"), str)
                and args.get("field") in FIELDS.get(args["kind"], ())
                and isinstance(args.get("purpose"), str)
                and args["purpose"].isprintable()
                and 4 <= len(args["purpose"].strip()) <= 160
            )
        if action == "use" and "operation_id" in args:
            expected.add("operation_id")
            require(
                isinstance(args["operation_id"], str)
                and re.fullmatch(r"[a-zA-Z0-9_-]{8,64}", args["operation_id"])
            )
        if action == "request":
            if "scope" in args:
                require(
                    self.hub.project
                    and args["scope"] == "global"
                    and execution.session(owner)
                    and not set(args)
                    - {"action", "alias", "kind", "scope", "mode", "target", "lifetime"}
                )
                expected.add("scope")
            expected.add("kind")
            expected.update(SUGGESTIONS.keys() & args.keys())
            require(isinstance(args.get("kind"), str) and args["kind"] in FIELDS)
            mode = args.get("mode")
            if mode in ("https", "aws", "docker") and "target" not in args:
                require(
                    args["kind"]
                    in {
                        "https": ("api_key", "basic", "bearer"),
                        "aws": ("access_key", "aws_sso"),
                        "docker": tuple(k for k in FIELDS if k != "aws_sso"),
                    }[mode]
                )
            elif "mode" in args or "target" in args:
                secret_use.validate_target(args["kind"], mode, args.get("target", ""))
            require(mode != "store" or "lifetime" not in args)
            require(mode != "project" or ("env" in args and "lifetime" not in args))
            bindings(args, args["kind"], self.hub.project)
            require(args.get("lifetime", "once") in tuple(DURATIONS))
            timing(args, False)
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
                    "automation": execution.settings(self.hub.state_dir)["mode"],
                    "profile": self.hub.profile_id,
                    "items": [
                        {
                            "alias": name,
                            "kind": row["kind"],
                            **(
                                {"expires_at": row["expires_at"], "expired": not usable(row)}
                                if "expires_at" in row
                                else {}
                            ),
                            **(
                                {"next_rotation": state["rotations"][name][0]["starts_at"]}
                                if state.get("rotations", {}).get(name)
                                else {}
                            ),
                        }
                        for name, row in state["saved"].items()
                    ]
                    if enabled
                    else None,
                    "next": (
                        "비밀 관리 꺼짐. 모든 키 등록 여부 확인 불가. 목록 조회는 여기서 끝. "
                        if not enabled
                        else "Current profile only. Shared keys are not listed in projects. "
                        "Report only requested matches. expired=true means expired, "
                        "next_rotation means scheduled. Times are Unix seconds. "
                    )
                    + "If the user requested input, call hub_secret action=request NOW "
                    "with alias and kind (API key: api_key). This works while disabled. "
                    "Named project key: use hub_secret only, mode=project, lowercase alias, "
                    'env={"API_KEY":"key"} (variable to field), preset=dev by default. '
                    "Project omits target and lifetime. Stop at pending. No chat secrets.",
                }
            if opening:
                origin = self._origin(state, args)
                saved = origin["saved"].get(args.get("alias"))
                if "scope" in args:
                    require(saved and saved["mode"] in ("https", "aws"))
                if action == "handoff" and not enabled:
                    raise RpcError(
                        -32043, "같은 범위에서 소유자가 비밀 관리를 켠 뒤 별도 전달을 요청하세요."
                    )
                if saved and action == "request" and enabled:
                    require(args["kind"] == saved["kind"])
                    if not matches(args, saved):
                        return {
                            "status": "conflict",
                            "instructions": (
                                "Target or binding conflict. Stop for owner review. "
                                "For a new variable mapping, use hub_environment prepare "
                                "with bindings."
                            ),
                        }
                    if saved["mode"] in ("project", "store"):
                        return {
                            "status": "stored" if usable(saved) else "expired",
                            "instructions": "Stored. Use hub_environment prepare in project.",
                        }
                    if not usable(saved):
                        return {
                            "status": "expired",
                            "instructions": "Owner must replace in 비밀 관리.",
                        }
                if action == "revoke":
                    require(enabled and saved)
                if (
                    action == "request"
                    and saved
                    and enabled
                    and execution.session(owner)
                    and (current_mode := execution.settings(self.hub.state_dir)["mode"]) != "paused"
                ):
                    for key, pending in reversed(list(self.pending.items())):
                        if (
                            pending["owner"] != owner
                            or pending.get("alias") != args["alias"]
                            or pending.get("scope") != args.get("scope")
                        ):
                            continue
                        if pending["status"] in ("denied", "pending"):
                            break
                        grant = state["leases"].get(key)
                        if (
                            grant
                            and (
                                grant["once"]
                                or (
                                    current_mode in ("auto", "away")
                                    and args.get("lifetime") != "once"
                                    and (
                                        "lifetime" not in args
                                        or grant["expires"]
                                        <= time.time() + DURATIONS[args["lifetime"]]
                                    )
                                )
                            )
                            and pending["status"] == "approved"
                            and pending["version"] == saved["ref"]
                            and grant.get("remaining")
                            and pending.get("project") == execution.binding(self.hub)
                        ):
                            return {
                                "status": "approved",
                                "request_id": pending["receipt"],
                                "expires": grant["expires"],
                                "remaining": grant["remaining"],
                                "next": USE_HINT,
                                "next_tool": TOOL,
                                "arguments": check_arguments(pending),
                            }
                if execution.session(owner) and action in ("request", "handoff"):
                    for pending in self.pending.values():
                        if (
                            pending["owner"] == owner
                            and pending.get("project") == execution.binding(self.hub)
                            and pending.get("epoch") == state.get("env_epoch", 0)
                            and (
                                pending["status"] in ("pending", "denied")
                                or action == "handoff"
                                and pending["status"] == "approved"
                            )
                            and (
                                pending.get("proposal") == args
                                or (
                                    action == pending["action"] == "request"
                                    and saved
                                    and pending.get("alias") == args["alias"]
                                    and pending.get("scope") == args.get("scope")
                                    and pending.get("kind") == args["kind"]
                                )
                            )
                            and (
                                action == "handoff"
                                or pending.get("version") == (saved["ref"] if saved else None)
                            )
                        ):
                            if pending["status"] == "denied":
                                return {"status": "denied", "instructions": "Stop. Do not retry."}
                            if pending["status"] == "approved":
                                if hold := execution.held_approval(self.hub.state_dir):
                                    return hold
                                return {
                                    "status": "approved",
                                    "request_id": pending["receipt"],
                                    "instructions": "Use receive once before expiry."
                                    " Never display the value.",
                                }
                            if (
                                saved
                                and action == "request"
                                and DURATIONS[args.get("lifetime", "session")]
                                < DURATIONS[pending.get("lifetime", "session")]
                            ):
                                return {
                                    "status": "conflict",
                                    "instructions": "Broader request pending. Stop here.",
                                }
                            return {
                                "status": "pending",
                                "request_id": pending["receipt"],
                                "instructions": "Wait for owner review." + review_hint(local),
                            }
                reserve_request(self.pending, 32)
                receipt = secrets.token_urlsafe(32)
                key = digest(receipt)
                self.pending[key] = {
                    **args,
                    "proposal": dict(args),
                    "source_epoch": origin.get("env_epoch", 0),
                    "project": execution.binding(self.hub),
                    "epoch": state.get("env_epoch", 0),
                    "receipt": receipt,
                    "owner": owner,
                    "expires": int(time.time()) + 600,
                    "status": "pending",
                    "version": saved["ref"] if saved else None,
                    "absence": absence(state, args.get("alias")),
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
                    lease = state["leases"].get(key)
                    if row["status"] == "approved" and (
                        hold := execution.held_approval(
                            self.hub.state_dir, repeated=bool(lease and not lease["once"])
                        )
                    ):
                        return hold
                    result = {"status": row["status"], "expires": row["expires"]}
                    if row["status"] == "pending":
                        result["next"] = execution.HOLD
                    if lease and "remaining" in lease:
                        result["remaining"] = lease["remaining"]
                        if row["status"] == "approved" and not row.get("attempts"):
                            result.update(
                                request_id=receipt,
                                instructions=USE_HINT,
                                next_tool=TOOL,
                                arguments=check_arguments(row),
                            )
                    return result
                alias = row.get("alias", "")
                if action == "release":
                    if row["status"] == "denied":
                        return {"status": "denied"}
                    self.pending.pop(key)
                    released = state["leases"].pop(key, None)
                    self.commit(state, "release", alias, grant=released or row)
                    return {"status": "released"}
                operation = args.get("operation_id")
                attempted = row.get("attempts", {})
                if (
                    action == "use"
                    and enabled
                    and operation in attempted
                    and row["status"] in ("approved", "exhausted")
                    and row.get("project") == execution.binding(self.hub)
                ):
                    return dict(attempted[operation], duplicate=True)
                mode = execution.allowed(self.hub.state_dir)
                require(
                    enabled
                    and row["status"] == "approved"
                    and row.get("project") == execution.binding(self.hub)
                )
                if action == "receive":
                    require(row["action"] == "handoff" and execution.session(owner))
                    self.pending.pop(key)
                    self.commit(state, "handed_off_once", alias)
                    return {
                        "status": "delivered_once",
                        "field": row["field"],
                        "value": row.pop("entry"),
                    }
                require(action == "use" and row["action"] == "request" and key in state["leases"])
                require(state["leases"][key]["mode"] not in ("project", "store"))
                grant = state["leases"][key]
                attempted = row.setdefault("attempts", {})
                require(
                    grant.get("remaining", 0) > 0
                    and (grant["once"] or (mode != "manual" and execution.session(owner)))
                )
                if not grant["once"]:
                    require(operation)
                if operation:
                    attempted[operation] = {
                        "status": "unknown",
                        "next": "Check the original result. Do not resubmit.",
                    }
                grant_deadline = row["deadline"]
                grant["remaining"] -= 1
                if not grant["remaining"]:
                    del state["leases"][key]
                    if not operation:
                        self.pending.pop(key)
                    else:
                        row.update(
                            status="exhausted",
                            expires=min(row["expires"], int(time.time()) + 600),
                            deadline=time.monotonic() + 600,
                        )
                self.commit(state, "use", alias, grant=grant)
                try:
                    if row.get("scope") == "global":
                        source = self.hub.root_hub.secret_manager
                        with source.lock:
                            saved = self._saved(state, row)
                            require(usable(saved) and saved["ref"] == row["version"])
                            values = source.open_saved(grant)
                    else:
                        values = self.open_saved(grant) if row["version"] else row["values"]
                    if not grant["remaining"]:
                        row.pop("values", None)
                except Exception:
                    self.record_check(grant, "blocked")
                    if operation:
                        attempted[operation] = {
                            "status": "unavailable",
                            "execution": "not_started",
                            "next": "Stop. Check the OS credential store.",
                        }
                    raise RpcError(-32045, "OS 저장소에서 비밀을 열 수 없습니다.") from None
                # OS unlock can block. Recheck after it, without undoing the use reservation.
                try:
                    active = self.state()
                    require(active["enabled"] and row["epoch"] == active.get("env_epoch", 0))
                    if row["version"]:
                        current = self._saved(active, row)
                        require(usable(current) and current["ref"] == row["version"])
                    if grant["remaining"]:
                        require(key in active["leases"])
                    require(row["project"] == execution.binding(self.hub))
                    require(
                        grant["once"] or execution.settings(self.hub.state_dir)["mode"] != "manual"
                    )
                    execution.allowed(self.hub.state_dir)
                    require(
                        not self.stopped.is_set()
                        and usable(grant)
                        and grant["expires"] > time.time()
                        and time.monotonic() < grant_deadline
                    )
                except (RpcError, OSError, ValueError):
                    self.record_check(grant, "blocked")
                    rejected = {
                        "status": "unavailable",
                        "execution": "not_started",
                        "next": "Stop. Recheck mode, project and key status.",
                    }
                    if operation:
                        attempted[operation] = dict(rejected)
                    return rejected
        if opening:
            if (
                native
                and action == "request"
                and enabled
                and saved
                and saved["mode"] in ("https", "aws")
                and execution.session(owner)
                and execution.interactive(self.hub)
            ):
                return {"request_id": receipt, "host_review": True, "status": "pending"}
            opened = open_review(self.hub, local)
            return {
                "request_id": receipt,
                "status": "pending",
                "browser_opened": opened,
                "instructions": (
                    "Only owner-entered plaintext can be handed to this session. "
                    "Wait for a separate decision. After approved use receive once. "
                    + execution.HOLD
                    if action == "handoff"
                    else "Wait for owner in 비밀 관리 in this Hub process. "
                    "Do not paste credentials. Poll status after approval. "
                    "Stored means saved without a check grant. Do not call use. "
                    "For a requested check, copy approved status arguments exactly. "
                    "Reuse both IDs on retry. "
                    "Release when done. Never retry a denial."
                    + review_hint(local)
                    + " "
                    + execution.HOLD
                ),
            }
        try:
            outcome = secret_use.use(grant["mode"], grant["target"], grant["kind"], values)
        except Exception:
            outcome = {"ok": False}
        result = {"status": "completed" if outcome["ok"] else "failed", **outcome}
        if operation:
            with self.lock:
                attempted[operation] = dict(result)
        self.record_check(grant, result["status"])
        return result

    def review_check(self, receipt, owner, decision=None):
        """The host can authorize a saved fixed check, never general vault operations."""
        key = digest(receipt)
        with self.lock:
            state = self.state()
            self.sweep(state)
            row = self.pending.get(key)
            require(
                row
                and row["action"] == "request"
                and row["status"] == "pending"
                and row["owner"] == owner
                and execution.session(owner)
                and state["enabled"]
                and row["version"]
                and (decision == "deny" or execution.interactive(self.hub))
            )
            saved = self._saved(state, row)
            require(
                usable(saved)
                and saved["ref"] == row["version"]
                and saved["mode"] in ("https", "aws")
                and matches(row, saved)
            )
            repeatable = (
                execution.settings(self.hub.state_dir)["mode"] == "auto"
                and row.get("lifetime", "session") == "session"
            )
            if decision is None:
                return {
                    "title": "저장한 키로 접근 확인",
                    "details": {
                        "키": row["alias"],
                        "출처": row.get("scope", self.hub.profile_id),
                        "요청한 세션": execution.session(owner)[:12],
                        "사용 방식": "HTTPS GET" if saved["mode"] == "https" else "S3 접근 확인",
                        "대상": saved["target"],
                        "인증 유형": saved["kind"],
                        "결과": "성공 여부와 상태만 전달합니다. 키와 응답 본문은 제외합니다.",
                        "비용": "서비스 요금 확인 필요",
                    },
                    "repeatable": repeatable,
                }
            require(decision in ("deny", "once") or decision == "session" and repeatable)
            self.manage(
                {
                    "profile": self.hub.profile_id,
                    "id": key,
                    "action": "deny" if decision == "deny" else "approve",
                    "lifetime": decision,
                    "max_uses": 20,
                }
            )
            if decision == "deny":
                return {"status": "denied", "instructions": "Stop. Do not retry."}
            return self.call({"action": "status", "request_id": receipt}, owner, False)

    def open_saved(self, grant):
        require(usable(grant))
        record = self.store(grant["ref"]).load()
        require(
            usable(record)
            and all(record.get(k) == grant.get(k) for k in ("starts_at", "expires_at"))
        )
        require(all(record[k] == grant[k] for k in ("alias", "kind", "mode", "target", "ref")))
        return record["values"]

    def view(self):
        with self.lock:
            state = self.state()
            self.sweep(state)
            return {
                **{
                    k: v
                    for k, v in state.items()
                    if k not in ("retired", "revocations", "revocation_epoch", "execution_grants")
                },
                "receiving": [
                    {
                        "id": k,
                        "alias": r["alias"],
                        "recipient": execution.session(r["owner"])[:12],
                        "expires": r["expires"],
                    }
                    for k, r in self.pending.items()
                    if r["action"] == "handoff" and r["status"] == "approved"
                ],
                "automation": execution.settings(self.hub.state_dir),
                "cleanup_pending": len(state.get("retired", [])),
                "expired": [name for name, item in state["saved"].items() if not usable(item)],
                "profile": self.hub.profile_id,
                "storage": SystemVault().name or "temporary",
                "fields": FIELDS,
                "pending": [
                    {
                        "id": key,
                        "once_only": not execution.session(r["owner"])
                        or r["action"] == "handoff"
                        or r.get("lifetime") == "once",
                        **(
                            {
                                "shared": {
                                    k: v
                                    for k, v in self._saved(state, r).items()
                                    if k in ("ref", "kind", "mode", "target", "expires_at")
                                }
                            }
                            if r.get("scope") == "global"
                            else {}
                        ),
                        "recipient": (execution.session(r["owner"]) or "stateless")[:12],
                        **{
                            k: r[k]
                            for k in (
                                "action",
                                "alias",
                                "kind",
                                "field",
                                "purpose",
                                "expires",
                                "version",
                                *SUGGESTIONS,
                            )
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
            if action == "automation":
                require(set(body) == {"action", "profile", "mode", "revision"})
                return execution.change(self.hub.state_dir, body["mode"], body["revision"])
            if action == "cleanup_retired":
                return {"ok": True, "cleanup_pending": self.cleanup_retired(state)}
            require(
                action
                in {
                    "schedule",
                    "cancel_rotation",
                    "enable",
                    "disable",
                    "clear",
                    "save",
                    "revoke",
                    "release",
                    "approve",
                    "handoff_once",
                    "deny",
                }
            )
            key = body.get("id", "")
            alias = body.get("alias", "")
            require(isinstance(key, str) and isinstance(alias, str))
            row = self.pending.get(key)
            if action == "deny":
                require(row and row["status"] == "pending")
                row["status"] = "denied"
                if row["action"] == "request":
                    for old_key, other in self.pending.items():
                        if (
                            other["owner"] == row["owner"]
                            and other.get("alias") == row.get("alias")
                            and other.get("scope") == row.get("scope")
                            and old_key in state["leases"]
                        ):
                            del state["leases"][old_key]
                            other["status"] = "revoked"
                    self.commit(state, "deny", row.get("alias", ""), grant=row)
                return {"ok": True}
            if action == "release" and row and row["action"] == "handoff":
                self.pending.pop(key)
                self.commit(state, "release", row["alias"])
                return {"ok": True}
            if action == "handoff_once":
                execution.allowed(self.hub.state_dir)
                require(
                    set(body) == {"profile", "action", "id", "recipient", "acknowledged", "entry"}
                )
                require(
                    row
                    and row["action"] == "handoff"
                    and row["status"] == "pending"
                    and state["enabled"]
                    and body["acknowledged"] is True
                    and row.get("project") == execution.binding(self.hub)
                    and execution.session(row["owner"])
                    and body["recipient"] == execution.session(row["owner"])[:12]
                    and isinstance(body["entry"], str)
                    and 0 < len(body["entry"]) <= 32768
                )
                self.commit(state, "confirm_handoff_once", row["alias"])
                row.update(
                    status="approved",
                    entry=body["entry"],
                    expires=min(row["expires"], int(time.time()) + 60),
                    deadline=time.monotonic() + 60,
                )
                return {"ok": True}
            if action == "approve":
                require(
                    row
                    and row["status"] == "pending"
                    and row["action"] != "handoff"
                    and row.get("project") == execution.binding(self.hub)
                )
                action = row["action"]
                if action == "request":
                    execution.allowed(self.hub.state_dir)
                alias = row.get("alias", "")
            else:
                row = None
            origin = self._origin(state, row) if row else state
            old = origin["saved"].get(alias)
            queue = origin.get("rotations", {}).get(alias, [])
            if row and row.get("scope") == "global":
                require(action == "request" and old and old["mode"] in ("https", "aws"))
            if action == "cancel_rotation":
                require(old and old["ref"] == body.get("version") and queue)
                item = next((v for v in queue if v["ref"] == body.get("scheduled_ref")), None)
                require(item)
                queue.remove(item)
                if not queue:
                    del state["rotations"][alias]
                self.commit(state, action, alias, retire=[item])
                return {"ok": True}
            if action in ("enable", "disable", "clear"):
                if action != "clear":
                    state["enabled"] = action == "enable"
                if action != "enable":
                    for plan in state.get("environments", {}).values():
                        plan["auto"] = False
                    state["env_epoch"] = state.get("env_epoch", 0) + 1
                    state["leases"].clear()
                    state.pop("execution_grants", None)
                    self.pending.clear()
            elif action == "release":
                require(key in state["leases"])
                released = state["leases"].pop(key)
                alias = released["alias"]
                self.pending.pop(key, None)
            elif action == "revoke":
                require(old and old["ref"] == (row["version"] if row else body.get("version")))
                del state["saved"][alias]
                # Remember a create/delete cycle even after the original alias disappears.
                revocations = state.setdefault("revocations", {})
                if len(revocations) >= 512:
                    revocations.clear()
                    state["revocation_epoch"] = secrets.token_hex(16)
                revocations[alias] = secrets.token_hex(16)
                self.invalidate(state, alias)
            elif action in ("request", "save", "schedule"):
                require(state["enabled"] and re.fullmatch(LABEL["pattern"], alias))
                require((action == "request") == bool(row))
                require(
                    (old["ref"] if old else None)
                    == (row["version"] if row else body.get("version"))
                )
                kind = row["kind"] if row else body.get("kind")
                require(isinstance(kind, str) and kind in FIELDS)
                if row and old:
                    require(kind == old["kind"] and usable(old))
                    data = old
                else:
                    mode, target = body.get("mode"), body.get("target", "")
                    values = body.get("values")
                    try:
                        secret_use.validate(kind, values, mode, target)
                    except Exception:
                        raise RpcError(-32602, "입력값과 대상 형식을 확인하세요.") from None
                    data = {
                        "kind": kind,
                        "mode": mode,
                        "target": target,
                        **timing(body, action == "schedule"),
                    }
                    if mode in ("store", "project"):
                        require(mode == "store" or self.hub.project)
                        require(not row or body.get("remember") is True)
                    data.update(bindings(body, kind, self.hub.project))
                    if old and action == "schedule":
                        data.update({k: old[k] for k in ("env", "preset") if k in old})
                    if action == "schedule":
                        require(old and all(old[k] == data[k] for k in ("kind", "mode", "target")))
                        require(
                            len(queue) < 8
                            and all(v["starts_at"] != data["starts_at"] for v in queue)
                        )
                if row and old:
                    require(old["mode"] not in ("project", "store"))
                    require(
                        all(
                            k not in row or row[k] == old.get(k)
                            for k in ("mode", "target", "expires_at")
                        )
                    )
                if row:
                    lifetime = body.get("lifetime", "once")
                    require(
                        lifetime in DURATIONS
                        and (
                            lifetime == "once"
                            or (
                                data["mode"] != "docker"
                                and DURATIONS[lifetime] <= DURATIONS[row.get("lifetime", "session")]
                                and row.get("lifetime") != "once"
                                and execution.session(row["owner"])
                                and execution.allowed(self.hub.state_dir) != "manual"
                            )
                        )
                    )
                    count = body.get("max_uses", 20)
                    require(type(count) is int and 1 <= count <= 100 and len(state["leases"]) < 128)
                saving = not row or (not old and body.get("remember") is True)
                if saving:
                    require(len(state["saved"]) < 128 or old)
                    data = {**data, "ref": secrets.token_hex(16)}
                    self.store(data["ref"]).save({**data, "alias": alias, "values": values})
                    if action == "schedule":
                        queue = state.setdefault("rotations", {}).setdefault(alias, [])
                        queue.append(data)
                        queue.sort(key=lambda v: v["starts_at"])
                    else:
                        self.invalidate(state, alias)
                        state["saved"][alias] = data
                if row and data["mode"] in ("project", "store"):
                    row.update(status="stored", version=data["ref"])
                elif row:
                    expiry = int(time.time()) + DURATIONS[lifetime]
                    expiry = min(expiry, data.get("expires_at", expiry))
                    if queue:
                        expiry = min(expiry, queue[0]["starts_at"])
                    state["leases"][key] = {
                        **{
                            k: v
                            for k, v in data.items()
                            if k in ("mode", "target", "kind", "ref", "expires_at", "starts_at")
                        },
                        "recipient": (execution.session(row["owner"]) or "stateless")[:12],
                        "alias": alias,
                        "expires": expiry,
                        "lifetime": lifetime,
                        "once": lifetime == "once",
                        "remaining": 1 if lifetime == "once" else count,
                        **({"scope": "global"} if row.get("scope") == "global" else {}),
                    }
                    row.update(
                        status="approved",
                        expires=expiry,
                        version=data.get("ref"),
                        deadline=time.monotonic() + DURATIONS[lifetime],
                    )
                    if not row["version"]:
                        row["values"] = values
            else:
                require(False)
            if old and action in ("save", "revoke"):
                state.get("rotations", {}).pop(alias, None)
            try:
                retired = [old, *queue] if old and action in ("save", "revoke") else []
                self.commit(
                    state,
                    action,
                    alias,
                    retire=retired,
                    grant=released
                    if action == "release"
                    else (state["leases"].get(key) if row else None),
                )
            except Exception:
                if row:
                    self.pending.pop(key, None)
                if action in ("request", "save", "schedule") and saving:
                    self.store(data["ref"]).save({})
                raise
            if row and action != "request":
                self.pending[key] = {
                    **row,
                    "status": "completed",
                    "epoch": state.get("env_epoch", 0),
                }
            return {"ok": True}

    def invalidate(self, state, alias):
        for token, grant in list(state["leases"].items()):
            if grant["alias"] == alias and grant.get("scope") != "global":
                del state["leases"][token]
                self.pending.pop(token, None)
