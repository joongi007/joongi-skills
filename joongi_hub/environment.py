"""Owner-reviewed launch recipes. Agents never provide commands, paths or values."""

import hashlib
import json
import re
import secrets
import threading
import time
from contextlib import nullcontext
from pathlib import Path

from joongi_hub import execution, workspace_access
from joongi_hub import project_env as env
from joongi_hub.errors import RpcError
from joongi_hub.secret_manager import (
    LABEL,
    absence,
    digest,
    open_review,
    reserve_request,
    review_hint,
    usable,
)
from joongi_hub.secret_use import FIELDS, require
from joongi_hub.workspace_volumes import require_ignored

TOOL = "hub_environment"
ISOLATED = (
    "Never use action=run for this app. Check hub_workspace_capacity then submit "
    "via hub_workspace_submit. If approval_required follow the returned arguments."
)
REUSE = (
    "Use hub_workspace_capacity then hub_workspace_submit(preset,"
    "revision,request_id=new job ID). Omit permit."
)
ACTIONS = ("inspect", "prepare", "run", "status", "stop")
RUN_NOTICE = (
    "신뢰하는 코드만 실행하세요. 프로그램과 하위 프로세스가 선택한 값을 읽습니다. "
    "Hub는 로컬 실행을 격리하거나 소스 전체의 변경을 검사하지 않습니다."
)


def approval_status(status, grant=None):
    if grant:
        return {
            "status": "approved" if grant["remaining"] else "exhausted",
            "remaining": grant["remaining"],
            "expires": grant["expires"],
            "next": (
                "Only if asked to run, reuse this turn's hub_workspace_capacity revision "
                "or call it once if missing. Then "
                "hub_workspace_submit(preset,revision,request_id=new job ID,permit=approval ID). "
                "Keep IDs private."
            )
            if grant["remaining"]
            else execution.HOLD,
        }
    messages = {
        "denied": "실행 요청이 거절됐습니다.",
        "unavailable": "승인 결과를 확인할 수 없습니다.",
        "superseded": "새 요청으로 교체돼 이전 승인을 사용할 수 없습니다.",
        "expired": "승인 요청이 만료됐습니다.",
    }
    if status in messages:
        return {
            "status": status,
            "user_message": messages[status],
            "next": "Do not retry. Report only user_message for this approval. "
            "Never echo IDs, even when supplied by the user. Continue independent work.",
        }
    return {"status": status}


def descriptor(*, with_runtime=True):
    route = (
        (
            "For repeat app grants without a receipt, skip this tool. Use hub_workspace_capacity. "
            "Check isolated app approval with action=status and request_id. "
            "Start isolated apps via hub_workspace_submit. "
        )
        if with_runtime
        else ""
    )
    return {
        "name": TOOL,
        "description": route + "run is for approved HOST launches only. "
        "For API key registration or inventory use only hub_secret. "
        "To check variable bindings inspect once for names only. "
        "Never read files or ask for values. "
        "일괄 입력은 prepare 한 번으로 검토 요청. Bind each variable to input, dotenv-live, "
        "hub://project/db/password or hub://global/billing/key. "
        "Only if requested, ?fallback=dotenv reads .env at launch when the alias was absent "
        "at approval. Key changes need new approval. No values in MCP. "
        "Local code and child processes can read keys. No sandbox or full source check. "
        "For host run send preset and request_id. "
        "Each host launch needs owner consent. After run use "
        "preset for status/stop, plus control if returned. "
        "When pending continue independent checks. Never bypass via shell.",
        "inputSchema": {
            "type": "object",
            "additionalProperties": False,
            "required": ["action"],
            "properties": {
                "action": {"type": "string", "enum": list(ACTIONS)},
                "preset": {
                    **LABEL,
                    "description": "Exact app name. A session may "
                    "omit it for approval status only.",
                },
                "control": {
                    "type": "string",
                    "description": "Private receipt for stateless HTTP process status/stop only.",
                },
                "bindings": {
                    "type": "object",
                    "maxProperties": 32,
                    "additionalProperties": {
                        "type": "string",
                        "pattern": rf"^(input|dotenv-live|{env.REF.pattern})$",
                    },
                },
                "request_id": {
                    "type": "string",
                    "description": (
                        "Never send with prepare. For status include the private "
                        "43-character approval ID. Omit preset for session approval checks. "
                        "For host run include it once. "
                        + ("For isolated apps use it as permit. " if with_runtime else "")
                        + "Omit for process status or stop. Never share it."
                    ),
                },
            },
        },
    }


def names(keys, raw):
    return [
        {
            "name": k,
            "source": "reference"
            if raw.get(k, "").startswith("hub://")
            else "dotenv"
            if raw.get(k)
            else "missing",
            "blocked": bool(env.BLOCK.fullmatch(k)),
        }
        for k in keys
    ]


def shared_vault(vault):
    return vault.hub.root_hub.secret_manager


def check_project(vault):
    project = vault.hub.project
    require(project)
    registered, registration = vault.hub.projects.registration(project["id"])
    if registered["root"] != project["root"] or registration != vault.hub.registration:
        env.fail("프로젝트 경로가 바뀌었습니다. 새 경로에서 다시 승인하세요.")


def shared_state(vault):
    check_project(vault)
    shared = shared_vault(vault)
    common = shared.state()
    if not common["enabled"] or shared.stopped.is_set():
        env.fail("공용 비밀 관리가 꺼져 있습니다. 공용 설정을 확인하세요.")
    return common


def live_value(raw, name):
    value = raw.get(name)
    if not value or value.startswith("hub://"):
        env.fail(f".env에서 {name} 값을 찾을 수 없습니다.")
    return value


def pin_source(state, variable, source, raw, common):
    if source == "dotenv-live":
        live_value(raw, variable)
        return {"scope": "dotenv"}
    match = env.REF.fullmatch(source)
    require(match)
    scope, alias, field, fallback = match.groups()
    require(field in {f for fields in FIELDS.values() for f in fields})
    origin = common if scope == "global" else state
    saved = origin["saved"].get(alias)
    if not saved and fallback:
        live_value(raw, variable)
    elif not usable(saved) or field not in FIELDS[saved["kind"]]:
        env.fail(f"{variable}에 연결할 키와 만료 시각을 확인하세요.")
    link = {
        "scope": scope,
        "alias": alias,
        "field": field,
        "ref": saved["ref"] if saved else absence(origin, alias),
    }
    if scope == "global":
        link["epoch"] = origin.get("env_epoch", 0)
    if fallback:
        link["fallback"] = True
    return link


def references(links):
    refs = {"aliases": {}, "shared": {}}
    for link in links.values():
        if link.get("scope") == "dotenv":
            continue
        if link.get("scope") == "global":
            refs["shared"][link["alias"]] = link["ref"]
            refs["shared_epoch"] = link["epoch"]
        else:
            refs["aliases"][link["alias"]] = link["ref"]
    return refs


def check_references(vault, state, refs):
    check_project(vault)
    shared = refs.get("shared")
    common = shared_state(vault) if shared else None
    if common and common.get("env_epoch", 0) != refs["shared_epoch"]:
        env.fail("공용 사용 권한이 회수됐습니다. 실행 구성을 다시 승인하세요.")
    for source, versions in ((state, refs.get("aliases", {})), (common, shared or {})):
        for alias, ref in versions.items():
            saved = source["saved"].get(alias)
            if saved is None and ref == absence(source, alias):
                continue
            if not usable(saved) or saved["ref"] != ref:
                env.fail("연결한 키가 만료되거나 변경됐습니다. 실행 구성을 다시 확인하세요.")
    return common


def resolve(vault, state, plan):
    result = dict(plan["values"])
    refs = references(plan["links"])
    raw = None
    with shared_vault(vault).lock if refs["shared"] else nullcontext():
        common = check_references(vault, state, refs)
        for key, link in plan["links"].items():
            if link.get("scope") == "dotenv" or (
                link.get("fallback") and link["ref"].startswith("absent:")
            ):
                if raw is None:
                    data = env.read(Path(plan["root"]), ".env")
                    raw = env.dotenv(data.decode("utf-8-sig")) if data else {}
                result[key] = live_value(raw, key)
                continue
            shared = link.get("scope") == "global"
            source = shared_vault(vault) if shared else vault
            saved = (common if shared else state)["saved"][link["alias"]]
            item = source.open_saved({**saved, "alias": link["alias"]})
            result[key] = item[link["field"]]
    return result


def open_plan(vault, state, name):
    current = state.get("environments", {}).get(name)
    require(current and state["enabled"])
    plan = vault.store(current["ref"]).load()
    require(
        plan["name"] == name
        and plan["root"] == vault.hub.project["root"]
        and current["ref"] == plan["ref"]
        and current["mode"] == plan["mode"]
    )
    return plan


def single_use(row, preset):
    return row["status"] == "approved" and (
        "plan" in row or row.get("once") or (preset is not None and not preset.get("auto"))
    )


def current_command(root, plan):
    try:
        return env.setup_binding(root, plan["command"]) == plan["binding"]
    except (RpcError, OSError, ValueError):
        return False


class Environments:
    def __init__(self, hub):
        self.hub = hub
        self.vault = hub.secret_manager
        self.root = Path(hub.project["root"]) if hub.project else None
        self.requests = {}
        self.watcher = None
        self.jobs = {}
        self.setup_jobs = {}
        self.results = {}
        self.verified = {}
        self.lock = threading.RLock()

    def presets(self):
        if not self.hub.has_runtime:
            return {}
        ws = self.hub.workspace
        if not ws.enabled(self.hub.project):
            return {}
        with ws.db(write=False) as db:
            rows = db.execute(
                "SELECT name,config FROM presets WHERE profile=? AND root=?",
                (self.hub.profile_id, str(self.root)),
            )
            return {r["name"]: json.loads(r["config"]) for r in rows}

    def inspect(self, state, private=False, owner=None):
        if not self.root:
            return {
                "project_required": True,
                "next": "For registration or first launch use hub_project_setup. "
                "For saved environments select the registered project connection.",
            }
        self.sweep(state)
        keys, raw, _ = env.scan(self.root) if state["enabled"] else ([], {}, {})
        data = {
            "project": self.hub.profile_id,
            "enabled": state["enabled"],
            "automation": execution.settings(self.hub.state_dir)["mode"],
            "variables": names(keys, raw),
            "presets": {k: dict(v) for k, v in state.get("environments", {}).items()}
            if state["enabled"]
            else {},
            "running": list(self.jobs),
        }
        supported = (
            self.presets()
            if private
            or any(item["mode"] in workspace_access.BACKENDS for item in data["presets"].values())
            else {}
        )
        actor = execution.session(owner)
        for name, item in data["presets"].items():
            if item["mode"] in workspace_access.BACKENDS:
                config = supported.get(name)
                item["approval"] = "owner_review"
                if not private:
                    item["next"] = ISOLATED
                if not reviewed_app(item, config):
                    item.update(auto=False, needs_review=True)
                if actor and item["auto"] and data["automation"] in ("auto", "away", "manual"):
                    token = workspace_access.permission(self.vault, state, name, owner, item["ref"])
                    if token:
                        grant = state["execution_grants"][token]
                        item.update(
                            approval="allowed",
                            remaining=grant["remaining"],
                            expires=grant["expires"],
                            next=REUSE,
                        )
                if not private:
                    item["auto"] = item["approval"] == "allowed"
            if item["mode"] in ("process", "file"):
                item.update(auto=False, approval="each_host_launch")
            try:
                check_references(self.vault, state, item)
            except (RpcError, OSError, ValueError, KeyError):
                item.update(auto=False, needs_review=True, approval="owner_review")
                for key in ("remaining", "expires", "next"):
                    item.pop(key, None)
            if not private:
                if data["automation"] == "paused":
                    item.update(approval="paused", auto=False, next=execution.PAUSED_NEXT)
                elif owner == "http-local" and item["mode"] in workspace_access.BACKENDS:
                    item.update(
                        approval="connection_required",
                        next=execution.connection_required()["instructions"],
                    )
                elif item.get("needs_review"):
                    item["next"] = "Configuration changed. Ask the owner to review it before use."
        if not private:
            if actor:
                data["pending"] = [
                    r["name"]
                    for r in self.requests.values()
                    if r["owner"] == owner and r["status"] == "pending"
                ]
            for item in data["presets"].values():
                item.pop("ref", None)
                item.pop("aliases", None)
                item.pop("shared", None)
                item.pop("shared_epoch", None)
                item.pop("fixed_sources", None)
        if private:
            for name, item in data["presets"].items():
                item["verified"] = self.verified.get(name) == item["ref"]
            data["results"] = {
                k: {i: j for i, j in v.items() if i != "control"} for k, v in self.results.items()
            }
            if state["enabled"]:
                common = shared_vault(self.vault).state()
                data["global_enabled"] = common["enabled"]
                data["global_keys"] = (
                    {
                        alias: {"kind": row["kind"], "expired": not usable(row), "ref": row["ref"]}
                        for alias, row in common["saved"].items()
                    }
                    if common["enabled"]
                    else {}
                )

            pending = {r["name"] for r in self.requests.values() if r["status"] == "pending"}
            for name in pending & data["presets"].keys():
                item = data["presets"][name]
                try:
                    plan = open_plan(self.vault, state, name)
                    item["command"] = plan["command"]
                    if plan["mode"] in ("process", "file") and not current_command(self.root, plan):
                        item.update(auto=False, needs_review=True, command_changed=True)
                except Exception:
                    item.update(auto=False, needs_review=True)
            data.update(
                root=str(self.root),
                fields=FIELDS,
                references={k: v for k, v in raw.items() if env.REF.fullmatch(v)},
                approvals=[
                    {
                        "id": key,
                        "name": row["name"],
                        "expires": int(time.time() + row["deadline"] - time.monotonic()),
                        "auto": bool(data["presets"].get(row["name"], {}).get("auto")),
                    }
                    for key, row in self.requests.items()
                    if single_use(row, state.get("environments", {}).get(row["name"]))
                ],
                grants=[
                    {
                        "id": key,
                        "name": v["name"],
                        "expires": v["expires"],
                        "remaining": v["remaining"],
                        "lifetime": v["lifetime"],
                        "recipient": (v["actor"] or "stateless")[:12],
                    }
                    for key, v in workspace_access.prune(state).items()
                ],
                requests=[
                    {
                        "id": key,
                        "name": r["name"],
                        "once_only": not execution.session(r["owner"]),
                        "host_only": r["owner"] == "http-local",
                        "recipient": (execution.session(r["owner"]) or "stateless")[:12],
                        "command": r.get("command"),
                        "bindings": r["bindings"],
                    }
                    for key, r in self.requests.items()
                    if r["status"] == "pending" and r["epoch"] == state.get("env_epoch", 0)
                ],
                compose={
                    k: {
                        "image": next(iter(v["components"].values()))["image"],
                        "backend": v["backend"],
                        **(
                            {k: v[k] for k in ("context", "namespace")}
                            if v["backend"] == "k3s"
                            else {}
                        ),
                        "revision": configuration_id(v),
                        "network": v.get("network"),
                        "seconds": v["seconds"],
                        "limits": {
                            key: next(iter(v["components"].values())).get(key)
                            for key in ("cpu_millicores", "memory_mib")
                        },
                        "command": next(iter(v["components"].values())).get("command", []),
                    }
                    for k, v in supported.items()
                    if eligible(v)
                },
            )
        return data

    def sweep(self, state):
        grants = workspace_access.bound(self.vault, state)
        before = set(grants)
        try:
            current = execution.binding(self.hub) if self.requests else None
        except (RpcError, OSError, ValueError):
            current = None

        def invalidate(key):
            grants.pop(key, None)
            self.drop(key)

        current_presets = None
        for key, row in list(self.requests.items()):
            if (
                row["epoch"] != state.get("env_epoch", 0)
                or row["deadline"] <= time.monotonic()
                or not current
                or row.get("project") != current
            ):
                invalidate(key)
                continue
            if row["status"] == "pending" and row.get("review_ref"):
                try:
                    if current_presets is None:
                        current_presets = self.presets()
                    item = state.get("environments", {}).get(row["name"])
                    require(
                        reviewable(item, current_presets.get(row["name"]))
                        and item["ref"] == row["review_ref"]
                        and state["enabled"]
                    )
                    check_references(self.vault, state, item)
                except (RpcError, OSError, ValueError, KeyError):
                    row["status"] = "superseded"
            if row["status"] != "approved":
                continue
            if row.get("workspace") and key not in workspace_access.prune(state):
                invalidate(key)
                continue
            try:
                require(state["enabled"])
                if "plan" in row:
                    refs = references(row["plan"]["links"])
                else:
                    refs = state.get("environments", {}).get(row["name"])
                    require(refs and row.get("ref") == refs["ref"])
                check_references(self.vault, state, refs)
            except (RpcError, OSError, ValueError, KeyError):
                invalidate(key)
        if before != set(grants):
            self.vault.commit(state, "invalidate")

    def watch(self):
        while not self.vault.stopped.wait(2):
            with self.lock:
                try:
                    with self.vault.lock:
                        self.sweep(self.vault.state())
                except Exception:
                    self.requests.clear()
                if not self.requests:
                    self.watcher = None
                    return

    def drop(self, key):
        self.requests.pop(key, None)

    def close(self, owner=None):
        with self.lock:
            removing = []
            for key, row in list(self.requests.items()):
                if owner is None or owner == row["owner"]:
                    if row.get("workspace"):
                        removing.append(key)
                    self.drop(key)
            if removing:
                try:
                    with self.vault.lock:
                        state = self.vault.state()
                        for key in removing:
                            state.get("execution_grants", {}).pop(key, None)
                        self.vault.commit(state, "disconnect")
                except (OSError, RpcError, ValueError):
                    pass
            jobs = [
                j
                for j in (*self.jobs.values(), *self.setup_jobs.values())
                if owner is None or owner == j["owner"]
            ]
            for job in jobs:
                job["cancel"].set()
        for job in jobs:
            job["done"].wait(5)

    def call(self, args, owner, local, command=None, *, native=False):
        try:
            return self._call(args, owner, local, command, native=native)
        except RpcError:
            raise
        except Exception:
            env.fail("환경 설정과 OS 저장소를 확인하세요. 원문은 출력하지 않습니다.")

    def _call(self, args, owner, local, command, web_ref=None, *, native=False):
        require(isinstance(args, dict) and args.get("action") in ACTIONS)
        action = args["action"]
        if action == "inspect":
            require(set(args) == {"action"})
            with self.lock, self.vault.lock:
                return self.inspect(self.vault.state(), owner=owner)
        if not self.root:
            env.fail("프로젝트 전용 Hub 연결을 사용하세요.")
        name = args.get("preset", "dev")
        require(isinstance(name, str) and re.fullmatch(LABEL["pattern"], name))
        control = args.get("control")
        if control is not None:
            require(
                owner == "http-local"
                and action in ("status", "stop")
                and isinstance(control, str)
                and len(control) == 43
                and "request_id" not in args
            )
            args = {k: v for k, v in args.items() if k != "control"}
        require(
            set(args)
            <= (
                {"action", "preset", "request_id"}
                if action in ("run", "status")
                else {"action", "preset", "bindings"}
                if action == "prepare"
                else {"action", "preset"}
            )
        )
        key = None
        if "request_id" in args:
            rid = args["request_id"]
            require(isinstance(rid, str) and len(rid) == 43)
            key = digest(rid)
        with self.lock, self.vault.lock:
            state = self.vault.state()
            self.sweep(state)
            if key:
                row = self.requests.get(key)
                if (
                    action == "status"
                    and "preset" not in args
                    and row
                    and row["owner"] == owner
                    and execution.session(owner)
                ):
                    name = row["name"]
                if action == "status" and (not row or row["owner"] != owner or row["name"] != name):
                    return approval_status("unavailable")
                require(
                    row
                    and row["epoch"] == state.get("env_epoch", 0)
                    and row["owner"] == owner
                    and row["name"] == name
                )
                if action == "status":
                    if row["status"] == "approved" and row.get("workspace"):
                        grant = workspace_access.prune(state).get(key)
                        if not grant or not reviewed_app(
                            state.get("environments", {}).get(name), self.presets().get(name)
                        ):
                            return approval_status("unavailable")
                        if grant["remaining"] and (
                            hold := execution.held_approval(
                                self.hub.state_dir, repeated=grant["lifetime"] != "once"
                            )
                        ):
                            return hold
                        return approval_status("approved", grant)
                    if row["status"] == "approved":
                        if hold := execution.held_approval(self.hub.state_dir):
                            return hold
                        return {
                            "status": "approved",
                            "next": (
                                "Only if launch was requested, run with this preset and request_id."
                            ),
                        }
                    return approval_status(row["status"])
            if not key and action in ("status", "stop") and owner == "http-local":
                job = self.jobs.get(name) or self.results.get(name)
                if not control or not job or job.get("control") != digest(control):
                    return {"status": "unavailable"}
            if action == "prepare":
                suggested = args.get("bindings", {})
                require(isinstance(suggested, dict) and len(suggested) <= 32)
                for variable, source in suggested.items():
                    require(
                        isinstance(variable, str)
                        and env.NAME.fullmatch(variable)
                        and not env.BLOCK.fullmatch(variable)
                    )
                    if source not in ("input", "dotenv-live"):
                        require(isinstance(source, str) and len(source) <= 96)
                        match = env.REF.fullmatch(source)
                        require(
                            match and match[3] in {f for fields in FIELDS.values() for f in fields}
                        )
                        if match[1] == "project" and state["enabled"]:
                            saved = state["saved"].get(match[2])
                            require(
                                (not saved and match[4])
                                or (usable(saved) and match[3] in FIELDS[saved["kind"]])
                            )
                saved = state.get("environments", {}).get(name)
                isolated = saved and saved["mode"] in workspace_access.BACKENDS
                if owner == "http-local" and (
                    isolated
                    or (
                        not saved
                        and not command
                        and (candidate := self.presets().get(name))
                        and eligible(candidate)
                    )
                ):
                    return execution.connection_required()
                config = (
                    self.presets().get(name) if isolated and not suggested and not command else None
                )
                reviewed = reviewed_app(saved, config)
                if reviewed:
                    try:
                        check_references(self.vault, state, saved)
                    except RpcError:
                        reviewed = False
                if reviewed and workspace_access.permission(
                    self.vault, state, name, owner, saved["ref"]
                ):
                    user_plan = self.inspect(state, owner=owner)["presets"][name]
                    return {
                        "status": "approved",
                        "remaining": user_plan["remaining"],
                        "expires": user_plan["expires"],
                        "preset": name,
                        "next": REUSE,
                    }
                if owner != "http-local":
                    for pending in self.requests.values():
                        if (
                            pending["name"] == name
                            and pending["owner"] == owner
                            and pending["status"] in ("pending", "denied")
                            and pending.get("project") == execution.binding(self.hub)
                            and pending["epoch"] == state.get("env_epoch", 0)
                            and pending.get("command") == command
                            and pending["bindings"] == suggested
                        ):
                            if pending["status"] == "denied":
                                return approval_status("denied")
                            return {
                                "status": "pending",
                                "request_id": pending["receipt"],
                                "next": (
                                    "Wait for owner input. "
                                    "Check status with request_id only. For "
                                    "host run keep both preset and request_id."
                                )
                                + review_hint(local),
                            }
                reserve_request(self.requests, 16)
                if workspace_access.supersede(state, name, owner):
                    self.vault.commit(state, "review", name)
                for pending in self.requests.values():
                    if (
                        pending["name"] == name
                        and pending["owner"] == owner
                        and pending["status"] in ("pending", "approved")
                    ):
                        pending.pop("plan", None)
                        pending["status"] = "superseded"
                receipt = secrets.token_urlsafe(32)
                key = digest(receipt)
                self.requests[key] = {
                    "name": name,
                    "project": execution.binding(self.hub),
                    "owner": owner,
                    "epoch": state.get("env_epoch", 0),
                    "review_started": time.monotonic(),
                    "deadline": time.monotonic() + 600,
                    "receipt": receipt,
                    "bindings": dict(suggested),
                    "command": command,
                    "status": "pending",
                }
                if self.watcher is None:
                    self.watcher = threading.Thread(target=self.watch, daemon=True)
                    self.watcher.start()
                if (
                    native
                    and execution.session(owner)
                    and state["enabled"]
                    and isolated
                    and not suggested
                    and not command
                    and execution.interactive(self.hub)
                    and reviewed
                    and reviewable(saved, config)
                ):
                    self.requests[key]["review_ref"] = saved["ref"]
                    return {"status": "pending", "host_review": True, "request_id": receipt}
            elif action == "stop":
                job = self.jobs.get(name)
                require(job and (job["owner"] == owner or owner == "web"))
                job["cancel"].set()
                return {"status": "stopping"}
            elif action == "status":
                return (
                    {"status": "running"}
                    if name in self.jobs
                    else {
                        k: v
                        for k, v in self.results.get(name, {"status": "idle"}).items()
                        if k != "control"
                    }
                )
            else:
                execution.allowed(self.hub.state_dir)
                require(state["enabled"] and not self.vault.stopped.is_set())
                if key:
                    require(row["status"] == "approved")
                    plan = row.get("plan")
                    if not row.get("workspace"):
                        self.drop(key)
                    if not plan:
                        plan = open_plan(self.vault, state, name)
                        require(plan["ref"] == row["ref"])
                else:
                    if owner != "web" and any(
                        item["owner"] == owner
                        and item["name"] == name
                        and item["status"] in {"pending", "approved"}
                        for item in self.requests.values()
                    ):
                        return {
                            "status": "approval_required",
                            "next": (
                                "Use status and run with the same preset and request_id "
                                "from prepare. Do not start another request."
                            ),
                        }
                    if name not in state.get("environments", {}):
                        return {"status": "approval_required", "next": "prepare"}
                    if owner != "web" and (
                        not state["environments"][name]["auto"]
                        or state["environments"][name]["mode"] in ("process", "file")
                    ):
                        return {
                            "status": "approval_required",
                            "reason": "mutable_host",
                            "next": "prepare once. Host code requires review. " + execution.HOLD,
                        }
                    plan = open_plan(self.vault, state, name)
                    if owner == "web":
                        require(plan["ref"] == web_ref)
                    if not plan["auto"] and owner != "web":
                        return {"status": "approval_required", "next": "prepare"}
                if plan["mode"] in ("compose", "k3s"):
                    if owner == "http-local":
                        return execution.connection_required()
                    return {"status": "workspace", "next": "hub_workspace_submit", "preset": name}
                if command and command != plan["command"]:
                    return {"status": "approval_required", "next": "prepare"}
                require(name not in self.jobs and self.has_capacity())
                if not key and owner != "web" and not current_command(self.root, plan):
                    return {"status": "approval_required", "next": "prepare"}
                token = secrets.token_urlsafe(32) if owner == "http-local" else None
                job = self.launch(state, name, owner, plan, limit=3600 if token else None)
                if token:
                    job["control"] = digest(token)
                return {
                    **(
                        {
                            "control": token,
                            "next_control": "Include control for process status/stop.",
                        }
                        if token
                        else {}
                    ),
                    "status": "running",
                    "preset": name,
                    "next": "Use preset and control for status/stop. Omit request_id."
                    if token
                    else "Check status in this session with preset only. Omit request_id.",
                }
        opened = open_review(self.hub, local)
        return {
            "status": "pending",
            "request_id": receipt,
            "browser_opened": opened,
            "next": (
                "Owner reviews 비밀 관리 → 프로젝트 환경. Continue independent tasks. "
                + (
                    "Check hub_environment status with preset and request_id. "
                    if owner == "http-local"
                    else "Check hub_environment status with request_id only. "
                )
                + "Keep both preset and request_id for host run only. Never ask for keys."
            )
            + review_hint(local),
        }

    def has_capacity(self):
        return len(self.jobs) + len(self.setup_jobs) < 8

    def launch(self, state, name, owner, plan, *, setup=False, limit=None):
        """Start an already reviewed plan under the environment and vault locks."""
        execution.allowed(self.hub.state_dir)
        check_project(self.vault)
        if not current_command(self.root, plan):
            env.fail("실행 파일이나 프로젝트 설정이 변경됐습니다. 다시 승인하세요.")
        pool = self.setup_jobs if setup else self.jobs
        require(name not in pool and self.has_capacity())
        require(not self.vault.stopped.is_set() and self.root and str(self.root) == plan["root"])
        require(state["enabled"] or (setup and not references(plan["links"])["aliases"]))
        shared = references(plan["links"])["shared"]
        with shared_vault(self.vault).lock if shared else nullcontext():
            values = resolve(self.vault, state, plan)
            if state["enabled"]:
                self.vault.commit(state, "run", name)
            if not setup:
                self.verified.pop(name, None)
            child, tmp = env.spawn(self.root, plan, values)
        job = {
            "child": child,
            "owner": owner,
            "cancel": threading.Event(),
            "done": threading.Event(),
            "ref": plan.get("ref"),
            "requires_vault": state["enabled"],
            "setup": setup,
            "stop_at": time.monotonic() + limit if limit is not None else None,
            **references(plan["links"]),
            "epoch": state.get("env_epoch", 0),
        }
        pool[name] = job
        try:
            threading.Thread(target=self.monitor, args=(name, job, tmp), daemon=True).start()
        except BaseException:
            pool.pop(name, None)
            env.stop(child)
            if tmp:
                tmp.cleanup()
            raise
        return job

    def monitor(self, name, job, tmp):
        child = job["child"]
        try:
            while child.poll() is None and not job["cancel"].wait(1):
                if job["stop_at"] is not None and time.monotonic() >= job["stop_at"]:
                    job["cancel"].set()
                    break
                with self.vault.lock:
                    state = self.vault.state()
                    if (
                        (job["requires_vault"] and not state["enabled"])
                        or job["epoch"] != state.get("env_epoch", 0)
                        or (
                            job["ref"]
                            and state.get("environments", {}).get(name, {}).get("ref") != job["ref"]
                        )
                    ):
                        job["cancel"].set()
                        break
                    check_references(self.vault, state, job)
        except (RpcError, OSError, ValueError, KeyError, RuntimeError):
            job["cancel"].set()
        finally:
            try:
                env.stop(child)
                if tmp:
                    tmp.cleanup()
            finally:
                with self.lock:
                    (self.setup_jobs if job["setup"] else self.jobs).pop(name, None)
                    if not job["cancel"].is_set() and child.returncode == 0 and job["ref"]:
                        self.verified[name] = job["ref"]
                    job["result"] = {
                        "status": "stopped"
                        if job["cancel"].is_set()
                        else "completed"
                        if child.returncode == 0
                        else "failed",
                        "exit_code": child.returncode,
                    }
                    if not job["setup"]:
                        self.results[name] = {
                            **job["result"],
                            **({"control": job["control"]} if "control" in job else {}),
                        }
                    if len(self.results) > 64:
                        self.results.pop(next(iter(self.results)))
                    job["finished_at"] = time.monotonic()
                    job["done"].set()

    def review_check(self, receipt, owner, decision=None):
        """Review a saved, unchanged isolated job, without reading credentials for the form."""
        key = digest(receipt)
        with self.lock, self.vault.lock:
            state = self.vault.state()
            self.sweep(state)
            row = self.requests.get(key)
            require(
                row
                and row["owner"] == owner
                and execution.session(owner)
                and row["status"] == "pending"
                and row.get("review_ref")
                and not row["command"]
                and not row["bindings"]
                and state["enabled"]
                and row["project"] == execution.binding(self.hub)
                and row["epoch"] == state.get("env_epoch", 0)
                and (decision == "deny" or execution.interactive(self.hub))
            )
            name = row["name"]
            saved = state.get("environments", {}).get(name)
            config = self.presets().get(name)
            require(reviewable(saved, config) and saved["ref"] == row["review_ref"])
            check_references(self.vault, state, saved)
            repeatable = execution.settings(self.hub.state_dir)["mode"] == "auto"
            if decision is None:
                unit = next(iter(config["components"].values()))
                target = "Compose · 네트워크 차단"
                if config["backend"] == "k3s":
                    target = (
                        f"k3s · {config['context']}/{config['namespace']} · NetworkPolicy 적용 필요"
                    )
                return {
                    "title": "저장한 키를 격리 작업에 연결",
                    "details": {
                        "요청한 세션": execution.session(owner)[:12],
                        "대상": f"{name} · {target}",
                        "이미지": unit["image"],
                        "파일과 출처 (/run/secrets)": saved["fixed_sources"],
                        "한도": (
                            f"{unit['cpu_millicores']}m CPU · {unit['memory_mib']} MiB · "
                            f"{config['seconds']}초"
                        ),
                        "권한": "작업이 키를 읽습니다. 실행은 별도입니다.",
                        "비용": "로컬 리소스 사용 · 외부 비용 미확인",
                    },
                    "repeatable": repeatable,
                }
            require(decision in ("deny", "once") or decision == "session" and repeatable)
            self.manage(
                {
                    "profile": self.hub.profile_id,
                    "preset": name,
                    "id": key,
                    "ref": saved["ref"],
                    "action": "deny" if decision == "deny" else "allow",
                    "lifetime": decision,
                    "max_uses": 20,
                }
            )
            if decision == "deny":
                return approval_status("denied")
            return {
                **self.call({"action": "status", "request_id": receipt}, owner, False),
                "request_id": receipt,
                "preset": name,
            }

    def manage(self, body):
        require(self.root and body.get("profile") == self.hub.profile_id)
        action = body.get("action")
        name = body.get("preset")
        require(isinstance(name, str) and re.fullmatch(LABEL["pattern"], name))
        if action == "run":
            return self._call(
                {"action": "run", "preset": name}, "web", False, None, body.get("ref")
            )
        if action == "stop":
            return self.call({"action": action, "preset": name}, "web", False)
        presets = (
            self.presets()
            if action == "allow" or body.get("mode") in workspace_access.BACKENDS
            else {}
        )
        with self.lock, self.vault.lock:
            state = self.vault.state()
            self.sweep(state)
            items = state.setdefault("environments", {})
            old = items.get(name)
            key = body.get("id")
            require(key is None or isinstance(key, str))
            row = self.requests.get(key) if key else None
            if action == "cancel_grant":
                granted = workspace_access.prune(state)
                require(key in granted and granted[key]["name"] == name)
                del granted[key]
                self.drop(key)
                self.vault.commit(state, "release", name)
                return {"ok": True}
            if action == "cancel_approval":
                require(row and row["name"] == name and single_use(row, old))
                self.drop(key)
                return {"ok": True}
            if key:
                require(
                    row
                    and row.get("project") == execution.binding(self.hub)
                    and row["epoch"] == state.get("env_epoch", 0)
                    and row["name"] == name
                    and row["status"] == "pending"
                )
            if action == "deny":
                require(row)
                row["status"] = "denied"
                workspace_access.supersede(state, name, row["owner"])
                self.vault.commit(state, "deny", name)
                return {"ok": True}
            require(state["enabled"])
            if action == "edit":
                require(not key and old and body.get("ref") == old["ref"])
                plan = open_plan(self.vault, state, name)
                bindings = dict.fromkeys(plan["values"], "saved")
                for variable, link in plan["links"].items():
                    scope = link.get("scope", "project")
                    if scope == "dotenv":
                        bindings[variable] = "dotenv-live"
                    else:
                        value = f"hub://{scope}/{link['alias']}/{link['field']}"
                        bindings[variable] = value + (
                            "?fallback=dotenv" if link.get("fallback") else ""
                        )
                return {"command": plan["command"], "bindings": bindings, "mode": plan["mode"]}
            if action in ("forget", "export", "allow", "cleanup"):
                require(old and body.get("ref") == old["ref"])
                if action == "forget":
                    del items[name]
                    self.vault.commit(state, "forget", name, retire=[old])
                else:
                    plan = open_plan(self.vault, state, name)
                    if action == "cleanup":
                        require(self.verified.get(name) == old["ref"] and name not in self.jobs)
                        path = self.root / ".env"
                        require_ignored(self.root, path)
                        raw = env.read(self.root, ".env")
                        require(raw and plan.get("source_hash") == hashlib.sha256(raw).hexdigest())
                        require(env.dotenv(raw.decode("utf-8-sig")) == plan["values"])
                        path.unlink()
                        self.vault.commit(state, "cleanup", name)
                    elif action == "allow":
                        require(row and (not row["command"] or plan["command"] == row["command"]))
                        require(not row["bindings"])
                        require(row.get("review_ref", old["ref"]) == old["ref"])
                        if row.get("review_ref"):
                            require(
                                fixed_sources(plan["links"], plan["values"]) == old["fixed_sources"]
                            )
                        check_references(self.vault, state, references(plan["links"]))
                        if plan["mode"] in workspace_access.BACKENDS:
                            require(
                                old["auto"]
                                and eligible(plan["binding"])
                                and presets.get(name) == plan["binding"]
                                and configuration_id(presets[name]) == old.get("workspace_revision")
                            )
                            workspace_access.issue(self.vault, state, row, key, body, old["ref"])
                            self.vault.commit(state, "allow", name)
                            return {"ok": True}
                        if not current_command(self.root, plan):
                            env.fail("실행 파일이나 프로젝트 설정이 변경됐습니다. 다시 승인하세요.")
                        row.update(status="approved", ref=old["ref"], once=True)
                    else:
                        if references(plan["links"])["shared"]:
                            require(body.get("include_global") is True)
                        require_ignored(self.root, self.root / ".env")
                        env.write_env(self.root / ".env", resolve(self.vault, state, plan))
                        self.vault.commit(state, "export", name)
                return {"ok": True}
            require(action == "configure" and (old["ref"] if old else None) == body.get("ref"))
            mode = body.get("mode")
            require(mode in ("process", "file", "compose", "k3s"))
            maps = body.get("variables")
            require(isinstance(maps, dict) and 1 <= len(maps) <= 128)
            _, raw, _ = env.scan(self.root)
            values, links = {}, {}
            previous = None
            common = None
            check_project(self.vault)
            require(len({k.upper() for k in maps}) == len(maps))
            for variable, item in maps.items():
                require(
                    env.NAME.fullmatch(variable)
                    and not env.BLOCK.fullmatch(variable)
                    and isinstance(item, dict)
                )
                source = item.get("source")
                if source == "saved":
                    require(old and not row and body.get("remember") is True)
                    if previous is None:
                        previous = open_plan(self.vault, state, name)
                    require(variable in previous["values"])
                    values[variable] = previous["values"][variable]
                elif source == "dotenv":
                    require(raw.get(variable) and not raw[variable].startswith("hub://"))
                    values[variable] = raw[variable]
                elif source == "input":
                    v = item.get("value")
                    require(isinstance(v, str) and 0 < len(v) <= 32768 and "\0" not in v)
                    values[variable] = v
                else:
                    require(isinstance(source, str))
                    if source != "dotenv-live":
                        match = env.REF.fullmatch(source)
                        require(match)
                        if match[1] == "global" and common is None:
                            common = shared_state(self.vault)
                        origin = common if match[1] == "global" else state
                        saved = origin["saved"].get(match[2])
                        if "version" in item and item["version"] != (
                            saved["ref"] if saved else None
                        ):
                            env.fail(
                                "선택한 키가 변경됐습니다. 화면을 새로고침한 뒤 다시 확인하세요."
                            )
                    links[variable] = pin_source(state, variable, source, raw, common)
            require(len(json.dumps(values)) <= 131072)
            command = body.get("command", [])
            remember = body.get("remember") is True
            auto = body.get("auto") is True and remember
            if mode in ("compose", "k3s"):
                require(
                    auto
                    and name in presets
                    and eligible(presets[name])
                    and presets[name]["backend"] == mode
                    and body.get("workspace_revision") == configuration_id(presets[name])
                    and not command
                )
                binding = presets[name]
            else:
                auto = False
                binding = env.setup_binding(self.root, command)
            require(not row or not row["command"] or command == row["command"])
            plan = {
                "name": name,
                "mode": mode,
                "command": command,
                "binding": binding,
                "auto": auto,
                "root": str(self.root),
                "values": values,
                "links": links,
            }
            if (
                remember
                and raw
                and raw == values
                and all(v.get("source") == "dotenv" for v in maps.values())
            ):
                source = env.read(self.root, ".env")
                require(source and env.dotenv(source.decode("utf-8-sig")) == raw)
                plan["source_hash"] = hashlib.sha256(source).hexdigest()
            if remember:
                require(old or len(items) < 32)
                ref = secrets.token_hex(16)
                plan["ref"] = ref
                self.vault.store(ref).save(plan)
                items[name] = {
                    "mode": mode,
                    "auto": auto,
                    "ref": ref,
                    "variables": list(maps),
                    **(
                        {
                            "workspace_revision": configuration_id(binding),
                            "fixed_sources": fixed_sources(links, values),
                        }
                        if mode in workspace_access.BACKENDS
                        else {}
                    ),
                    "imported": "source_hash" in plan,
                    **references(links),
                }
                try:
                    if row and mode in workspace_access.BACKENDS:
                        workspace_access.issue(self.vault, state, row, key, body, ref)
                    self.vault.commit(state, "configure", name, retire=[old] if old else [])
                except Exception:
                    self.vault.store(ref).save({})
                    raise
                if row:
                    row.update(status="approved", ref=ref)
            else:
                require(row)
                row.update(status="approved", plan=plan)
            return {"ok": True}


def configuration_id(preset):
    return hashlib.sha256(json.dumps(preset, sort_keys=True).encode()).hexdigest()


def fixed_sources(links, values):
    # Store only labels. A mutable dotenv source always needs the full owner review.
    if any(link.get("scope") == "dotenv" or link.get("fallback") for link in links.values()):
        return {}
    return {
        **dict.fromkeys(values, "저장된 값"),
        **{
            var: f"{link.get('scope', 'project')}/{link['alias']}/{link['field']}"
            for var, link in links.items()
        },
    }


def reviewable(item, config):
    if not (
        reviewed_app(item, config)
        and item.get("auto")
        and item.get("fixed_sources")
        and item["mode"] == config["backend"]
        and config["kind"] == "job"
    ):
        return False
    unit = next(iter(config["components"].values()))
    return not unit.get("command") and not unit.get("environment")


def reviewed_app(item, config):
    return bool(
        item
        and config
        and eligible(config)
        and item.get("workspace_revision") == configuration_id(config)
    )


def eligible(config):
    return (
        config["backend"] in workspace_access.BACKENDS
        and config.get("network", "none") == "none"
        and len(config["components"]) == 1
        and not any(
            k in next(iter(config["components"].values()))
            for k in ("source", "data", "claim", "port", "host_port")
        )
        and next(iter(config["components"].values())).get("replicas", 1) == 1
        and not any(
            config.get(k)
            for k in (
                "database",
                "adaptive",
                "share_with",
                "peers",
                "keep_running",
                "gpu",
                "script_language",
                "database_client",
            )
        )
        and bool(
            re.search(r"@sha256:[0-9a-f]{64}$", next(iter(config["components"].values()))["image"])
        )
    )


def workspace_vault(directory, project):
    from types import SimpleNamespace

    from joongi_hub.profiles import Projects
    from joongi_hub.secret_manager import SecretManager

    directory = Path(directory)
    projects = Projects(directory)
    root = SimpleNamespace(state_dir=directory, credential_store_factory=None)
    root.secret_manager = SecretManager(root)
    current, registration = projects.registration(project["id"])
    require(current["root"] == project["root"])
    return SecretManager(
        SimpleNamespace(
            state_dir=projects.state_directory(project, registration),
            registration=registration,
            projects=projects,
            root_hub=root,
            project=project,
            credential_store_factory=None,
        )
    )


def workspace_ref(directory, project, name, *, config=None):
    vault = workspace_vault(directory, project)
    state = vault.state()
    item = state.get("environments", {}).get(name)
    if item and item["mode"] in workspace_access.BACKENDS:
        require(state["enabled"] and item["auto"])
        if config is not None and not reviewed_app(item, config):
            env.fail("고정 앱 구성이 바뀌었습니다. 인증정보 연결을 다시 검토하세요.")
        check_references(vault, state, item)
        return [item["ref"], state.get("env_epoch", 0)]
    return None


def workspace_values(directory, work):
    vault = workspace_vault(directory, {"root": work["root"], "id": work["profile"]})
    with vault.lock:
        state = vault.state()
        plan = open_plan(vault, state, work["name"])
        preset = dict(work["preset"])
        ref = preset.pop("_env_ref")
        preset.pop("_grant", None)
        workspace_access.valid(vault, state, work, starting=True)
        execution.allowed(vault.hub.state_dir)
        require(
            ref == [plan["ref"], state.get("env_epoch", 0)]
            and plan["mode"] in workspace_access.BACKENDS
        )
        require(
            plan["binding"] == preset
            and eligible(preset)
            and plan["auto"]
            and state["environments"][work["name"]]["auto"]
        )
        return resolve(vault, state, plan)


def cli(args, hub):
    import sys

    command = args.argv
    if command[:1] == ["--"]:
        command = command[1:]
    here = str(Path.cwd().resolve())
    matches = [
        p
        for p in hub.projects.list()
        if p["root"] == here and (not args.profile or p["id"] == args.profile)
    ]
    if len(matches) != 1:
        env.fail(
            "프로젝트 범위에 등록한 루트에서 실행하세요. 여러 범위라면 --profile을 선택하세요."
        )
    app = hub.scoped(matches[0]["id"]).environments

    def invoke(action, **extra):
        return app.call({"action": action, "preset": args.preset, **extra}, "cli", True, command)

    print(RUN_NOTICE, file=sys.stderr)
    with app.vault.lock:
        enabled = app.vault.state()["enabled"]
    outcome = invoke("run") if enabled else {"status": "approval_required"}
    if outcome["status"] == "approval_required":
        ticket = invoke("prepare")
        if not ticket.get("browser_opened"):
            if not execution.interactive(app.hub):
                env.fail(
                    "자리 비움 모드입니다. 비밀 관리에서 자동 "
                    "또는 수동으로 바꾼 뒤 다시 요청하세요."
                )
            env.fail("입력 창을 열 수 없습니다. 로컬 관리 화면에서 실행 구성을 먼저 등록하세요.")
        print("비밀 관리에서 실행 구성을 확인하세요.", file=sys.stderr)
        while True:
            status = invoke("status", request_id=ticket["request_id"])["status"]
            if status != "pending":
                break
            time.sleep(0.4)
        if status == "denied":
            env.fail("실행 요청을 거절했습니다. 명령을 실행하지 않았습니다.")
        if status != "approved":
            env.fail("요청이 만료되거나 회수됐습니다. 명령을 실행하지 않았습니다.")
        outcome = invoke("run", request_id=ticket["request_id"])
    if outcome["status"] != "running":
        env.fail("실행 작업에서 Compose 또는 k3s 구성을 시작하세요.")
    print("실행 중입니다. 원문 보호를 위해 프로세스 출력을 수집하지 않습니다.", file=sys.stderr)
    while True:
        with app.lock:
            if args.preset not in app.jobs:
                return app.results[args.preset]["exit_code"]
            event = app.jobs[args.preset]["done"]
        event.wait(1)
