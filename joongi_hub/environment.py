"""Owner-reviewed launch recipes. Agents never provide commands, paths or values."""

import hashlib
import json
import re
import secrets
import threading
import time
from contextlib import nullcontext
from pathlib import Path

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
ACTIONS = ("inspect", "prepare", "run", "status", "stop")
RUN_NOTICE = (
    "신뢰하는 코드만 실행하세요. 프로그램과 하위 프로세스가 선택한 값을 읽습니다. "
    "Hub는 로컬 실행을 격리하거나 소스 전체의 변경을 검사하지 않습니다."
)


def descriptor():
    return {
        "name": TOOL,
        "description": "Project environment. inspect once for names only. "
        "Never read files or ask for values. "
        "prepare opens owner review. Bind variables to input, dotenv-live, "
        "hub://project/db/password or hub://global/billing/key. "
        "Only if requested, ?fallback=dotenv reads .env at launch when the alias was absent "
        "at approval. Key changes need new approval. No values in MCP. "
        "Local code and child processes can read keys. No sandbox or full source check. "
        "Same session: use preset and request_id for approval status and run. "
        "Run only on explicit launch. Run without request_id only for a saved auto preset "
        "with no new request. After run, use preset alone for process status/stop. "
        "For Compose use hub_workspace_submit.",
        "inputSchema": {
            "type": "object",
            "additionalProperties": False,
            "required": ["action"],
            "properties": {
                "action": {"type": "string", "enum": list(ACTIONS)},
                "preset": LABEL,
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
                        "Approval status and run only. Consumed on run. "
                        "Omit for process status or stop. Never share it."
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
        return env.binding(root, plan["command"]) == plan["binding"]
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
        ws = self.hub.workspace
        if not ws.enabled(self.hub.project):
            return {}
        with ws.db(write=False) as db:
            rows = db.execute(
                "SELECT name,config FROM presets WHERE profile=? AND root=?",
                (self.hub.profile_id, str(self.root)),
            )
            return {r["name"]: json.loads(r["config"]) for r in rows}

    def inspect(self, state, private=False):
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
            "variables": names(keys, raw),
            "presets": {k: dict(v) for k, v in state.get("environments", {}).items()}
            if state["enabled"]
            else {},
            "running": list(self.jobs),
        }
        for item in data["presets"].values():
            try:
                check_references(self.vault, state, item)
            except (RpcError, OSError, ValueError, KeyError):
                item.update(auto=False, needs_review=True)
        if not private:
            for item in data["presets"].values():
                item.pop("ref", None)
                item.pop("aliases", None)
                item.pop("shared", None)
                item.pop("shared_epoch", None)
        if private:
            for name, item in data["presets"].items():
                item["verified"] = self.verified.get(name) == item["ref"]
            data["results"] = dict(self.results)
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
                    if plan["mode"] != "compose" and not current_command(self.root, plan):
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
                requests=[
                    {
                        "id": key,
                        "name": r["name"],
                        "command": r.get("command"),
                        "bindings": r["bindings"],
                    }
                    for key, r in self.requests.items()
                    if r["status"] == "pending" and r["epoch"] == state.get("env_epoch", 0)
                ],
                compose={
                    k: {
                        "image": next(iter(v["components"].values()))["image"],
                        "network": v.get("network"),
                        "command": next(iter(v["components"].values())).get("command", []),
                    }
                    for k, v in self.presets().items()
                    if eligible(v)
                },
            )
        return data

    def sweep(self, state):
        for key, row in list(self.requests.items()):
            if row["epoch"] != state.get("env_epoch", 0) or row["deadline"] <= time.monotonic():
                self.drop(key)
                continue
            if row["status"] != "approved":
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
                self.drop(key)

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
            for key, row in list(self.requests.items()):
                if owner is None or owner == row["owner"]:
                    self.drop(key)
            jobs = [
                j
                for j in (*self.jobs.values(), *self.setup_jobs.values())
                if owner is None or owner == j["owner"]
            ]
            for job in jobs:
                job["cancel"].set()
        for job in jobs:
            job["done"].wait(5)

    def call(self, args, owner, local, command=None):
        try:
            return self._call(args, owner, local, command)
        except RpcError:
            raise
        except Exception:
            env.fail("환경 설정과 OS 저장소를 확인하세요. 원문은 출력하지 않습니다.")

    def _call(self, args, owner, local, command, web_ref=None):
        require(isinstance(args, dict) and args.get("action") in ACTIONS)
        action = args["action"]
        if action == "inspect":
            require(set(args) == {"action"})
            with self.lock, self.vault.lock:
                return self.inspect(self.vault.state())
        if not self.root:
            env.fail("프로젝트 전용 Hub 연결을 사용하세요.")
        name = args.get("preset", "dev")
        require(isinstance(name, str) and re.fullmatch(LABEL["pattern"], name))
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
                if action == "status" and (not row or row["owner"] != owner or row["name"] != name):
                    return {"status": "unavailable"}
                require(
                    row
                    and row["epoch"] == state.get("env_epoch", 0)
                    and row["owner"] == owner
                    and row["name"] == name
                )
                if action == "status":
                    if row["status"] == "approved":
                        return {
                            "status": "approved",
                            "next": (
                                "Only if launch was requested, run with this preset and request_id."
                            ),
                        }
                    return {"status": row["status"]}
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
                if owner != "http-local":
                    for pending in self.requests.values():
                        if (
                            pending["name"] == name
                            and pending["owner"] == owner
                            and pending["status"] == "pending"
                            and pending["epoch"] == state.get("env_epoch", 0)
                            and pending.get("command") == command
                            and pending["bindings"] == suggested
                        ):
                            return {
                                "status": "pending",
                                "request_id": pending["receipt"],
                                "next": (
                                    "Wait for owner input. "
                                    "Keep this preset and request_id for approval status and run."
                                )
                                + review_hint(local),
                            }
                reserve_request(self.requests, 16)
                receipt = secrets.token_urlsafe(32)
                key = digest(receipt)
                self.requests[key] = {
                    "name": name,
                    "owner": owner,
                    "epoch": state.get("env_epoch", 0),
                    "deadline": time.monotonic() + 600,
                    "receipt": receipt,
                    "bindings": dict(suggested),
                    "command": command,
                    "status": "pending",
                }
                if self.watcher is None:
                    self.watcher = threading.Thread(target=self.watch, daemon=True)
                    self.watcher.start()
            elif action == "stop":
                job = self.jobs.get(name)
                require(job and (job["owner"] == owner or owner == "web"))
                job["cancel"].set()
                return {"status": "stopping"}
            elif action == "status":
                return (
                    {"status": "running"}
                    if name in self.jobs
                    else self.results.get(name, {"status": "idle"})
                )
            else:
                require(state["enabled"] and not self.vault.stopped.is_set())
                if key:
                    require(row["status"] == "approved")
                    plan = row.get("plan")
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
                    if owner != "web" and not state["environments"][name]["auto"]:
                        return {"status": "approval_required", "next": "prepare"}
                    plan = open_plan(self.vault, state, name)
                    if owner == "web":
                        require(plan["ref"] == web_ref)
                    if not plan["auto"] and owner != "web":
                        return {"status": "approval_required", "next": "prepare"}
                if plan["mode"] == "compose":
                    return {"status": "workspace", "next": "hub_workspace_submit", "preset": name}
                if command and command != plan["command"]:
                    return {"status": "approval_required", "next": "prepare"}
                require(name not in self.jobs and self.has_capacity())
                if not key and owner != "web" and not current_command(self.root, plan):
                    return {"status": "approval_required", "next": "prepare"}
                self.launch(state, name, owner, plan)
                return {
                    "status": "running",
                    "preset": name,
                    "next": "Check status in this session with preset only. Omit request_id.",
                }
        opened = open_review(self.hub, local)
        return {
            "status": "pending",
            "request_id": receipt,
            "browser_opened": opened,
            "next": (
                "Owner reviews 비밀 관리 → 프로젝트 환경. Wait. "
                "Keep this preset and request_id for approval status and run. Never ask for keys."
            )
            + review_hint(local),
        }

    def has_capacity(self):
        return len(self.jobs) + len(self.setup_jobs) < 8

    def launch(self, state, name, owner, plan, *, setup=False, limit=None):
        """Start an already reviewed plan under the environment and vault locks."""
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
                        self.results[name] = job["result"]
                    if len(self.results) > 64:
                        self.results.pop(next(iter(self.results)))
                    job["finished_at"] = time.monotonic()
                    job["done"].set()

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
        presets = self.presets() if body.get("mode") == "compose" else {}
        with self.lock, self.vault.lock:
            state = self.vault.state()
            self.sweep(state)
            items = state.setdefault("environments", {})
            old = items.get(name)
            key = body.get("id")
            require(key is None or isinstance(key, str))
            row = self.requests.get(key) if key else None
            if action == "cancel_approval":
                require(row and row["name"] == name and single_use(row, old))
                self.drop(key)
                return {"ok": True}
            if key:
                require(
                    row
                    and row["epoch"] == state.get("env_epoch", 0)
                    and row["name"] == name
                    and row["status"] == "pending"
                )
            if action == "deny":
                require(row)
                row["status"] = "denied"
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
                        require(not row["bindings"] and plan["mode"] != "compose")
                        check_references(self.vault, state, references(plan["links"]))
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
            require(mode in ("process", "file", "compose"))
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
            if mode == "compose":
                require(auto and name in presets and eligible(presets[name]) and not command)
                binding = presets[name]
            else:
                binding = env.binding(self.root, command)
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
                    "imported": "source_hash" in plan,
                    **references(links),
                }
                try:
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


def eligible(config):
    return (
        config["backend"] == "compose"
        and len(config["components"]) == 1
        and not any(
            config.get(k) for k in ("database", "adaptive", "share_with", "peers", "keep_running")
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


def workspace_ref(directory, project, name):
    vault = workspace_vault(directory, project)
    state = vault.state()
    item = state.get("environments", {}).get(name)
    if item and item["mode"] == "compose":
        require(state["enabled"] and item["auto"])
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
        require(ref == [plan["ref"], state.get("env_epoch", 0)] and plan["mode"] == "compose")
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
        if not ticket["browser_opened"]:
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
        env.fail("실행 작업에서 Compose 구성을 시작하세요.")
    print("실행 중입니다. 원문 보호를 위해 프로세스 출력을 수집하지 않습니다.", file=sys.stderr)
    while True:
        with app.lock:
            if args.preset not in app.jobs:
                return app.results[args.preset]["exit_code"]
            event = app.jobs[args.preset]["done"]
        event.wait(1)
