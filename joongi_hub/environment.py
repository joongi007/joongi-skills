"""Owner-reviewed launch recipes. Agents never provide commands, paths or values."""

import hashlib
import json
import re
import secrets
import threading
import time
from pathlib import Path

from joongi_hub import project_env as env
from joongi_hub.errors import RpcError
from joongi_hub.secret_manager import LABEL, digest, usable
from joongi_hub.secret_use import FIELDS, require
from joongi_hub.workspace_volumes import require_ignored

TOOL = "hub_environment"
ACTIONS = ("inspect", "prepare", "run", "status", "stop")


def descriptor():
    return {
        "name": TOOL,
        "description": "Project environment. inspect once for .env key names only. "
        "prepare opens batch owner input. Do not request values or read files. "
        'Optional prepare bindings: {"API_KEY":"input","DB_PASS":"hub://project/db/password"}. '
        "Only on explicit launch: run an approved preset. Use status/stop for local runs. "
        "Use hub_workspace_submit for linked Compose presets.",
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
                        "pattern": "^(input|hub://project/[a-z][a-z0-9_-]{0,39}/[a-z_]+)$",
                    },
                },
                "request_id": {"type": "string", "description": "Receipt from prepare"},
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


def resolve(vault, state, plan):
    result = dict(plan["values"])
    for key, link in plan["links"].items():
        saved = state["saved"].get(link["alias"])
        require(saved and saved["ref"] == link["ref"])
        item = vault.open_saved({**saved, "alias": link["alias"]})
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


class Environments:
    def __init__(self, hub):
        self.hub = hub
        self.vault = hub.secret_manager
        self.root = Path(hub.project["root"]) if hub.project else None
        self.requests = {}
        self.jobs = {}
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
            return {"project_required": True, "next": "Select a registered project connection."}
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
        if not private:
            for item in data["presets"].values():
                item.pop("ref", None)
                item.pop("aliases", None)
        if private:
            for name, item in data["presets"].items():
                item["verified"] = self.verified.get(name) == item["ref"]
            data["results"] = dict(self.results)

            for row in self.requests.values():
                if row["status"] == "pending" and row["name"] in data["presets"]:
                    try:
                        plan = open_plan(self.vault, state, row["name"])
                        data["presets"][row["name"]]["command"] = plan["command"]
                    except Exception:
                        continue
            data.update(
                root=str(self.root),
                fields=FIELDS,
                references={k: v for k, v in raw.items() if env.REF.fullmatch(v)},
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

    def expire(self, key):
        with self.lock:
            self.requests.pop(key, None)

    def drop(self, key):
        item = self.requests.pop(key, None)
        if item:
            item["timer"].cancel()

    def close(self, owner=None):
        with self.lock:
            for key, row in list(self.requests.items()):
                if owner is None or owner == row["owner"]:
                    self.drop(key)
            jobs = [j for j in self.jobs.values() if owner is None or owner == j["owner"]]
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
            if key:
                row = self.requests.get(key)
                require(
                    row
                    and row["epoch"] == state.get("env_epoch", 0)
                    and row["owner"] == owner
                    and row["name"] == name
                )
                if action == "status":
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
                    if source != "input":
                        require(isinstance(source, str) and len(source) <= 96)
                        match = env.REF.fullmatch(source)
                        require(match and state["enabled"])
                        saved = state["saved"].get(match[1])
                        require(usable(saved) and match[2] in FIELDS[saved["kind"]])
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
                                "next": "Wait for owner input.",
                            }
                require(len(self.requests) < 16)
                receipt = secrets.token_urlsafe(32)
                key = digest(receipt)
                timer = threading.Timer(600, self.expire, args=(key,))
                timer.daemon = True
                self.requests[key] = {
                    "name": name,
                    "owner": owner,
                    "epoch": state.get("env_epoch", 0),
                    "timer": timer,
                    "receipt": receipt,
                    "bindings": dict(suggested),
                    "command": command,
                    "status": "pending",
                }
                timer.start()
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
                require(name not in self.jobs and len(self.jobs) < 8)
                if (
                    not key
                    and owner != "web"
                    and env.binding(self.root, plan["command"]) != plan["binding"]
                ):
                    return {"status": "approval_required", "next": "prepare"}
                values = resolve(self.vault, state, plan)
                self.vault.commit(state, "run", name)
                child, tmp = env.spawn(self.root, plan, values)
                job = {
                    "child": child,
                    "owner": owner,
                    "cancel": threading.Event(),
                    "done": threading.Event(),
                    "ref": plan.get("ref"),
                    "aliases": {a["alias"]: a["ref"] for a in plan["links"].values()},
                    "epoch": state.get("env_epoch", 0),
                }
                self.jobs[name] = job
                threading.Thread(target=self.monitor, args=(name, job, tmp), daemon=True).start()
                return {"status": "running", "preset": name}
        opened = False
        if local:
            opened = self.hub.agent_panels.open(self.hub.profile_id, view="secrets")[
                "browser_opened"
            ]
        return {
            "status": "pending",
            "request_id": receipt,
            "browser_opened": opened,
            "next": "Owner reviews 비밀 관리 → 프로젝트 환경. Wait. Never ask for keys.",
        }

    def monitor(self, name, job, tmp):
        child = job["child"]
        try:
            while child.poll() is None and not job["cancel"].wait(1):
                with self.vault.lock:
                    state = self.vault.state()
                    if not state["enabled"] or job["epoch"] != state.get("env_epoch", 0):
                        break
                    if any(
                        not usable(state["saved"].get(k)) or state["saved"][k]["ref"] != v
                        for k, v in job["aliases"].items()
                    ):
                        break
                    if (
                        job["ref"]
                        and state.get("environments", {}).get(name, {}).get("ref") != job["ref"]
                    ):
                        break
        finally:
            try:
                env.stop(child)
                if tmp:
                    tmp.cleanup()
            finally:
                with self.lock:
                    self.jobs.pop(name, None)
                    if child.returncode == 0 and job["ref"]:
                        self.verified[name] = job["ref"]
                    self.results[name] = {
                        "status": "completed"
                        if child.returncode == 0
                        else "stopped"
                        if job["cancel"].is_set()
                        else "failed",
                        "exit_code": child.returncode,
                    }
                    if len(self.results) > 64:
                        self.results.pop(next(iter(self.results)))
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
            items = state.setdefault("environments", {})
            old = items.get(name)
            key = body.get("id")
            row = self.requests.get(key) if key else None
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
            if action in ("forget", "export", "allow", "cleanup"):
                require(old and body.get("ref") == old["ref"])
                if action == "forget":
                    del items[name]
                    self.vault.commit(state, "forget", name)
                    self.vault.store(old["ref"]).save({})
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
                        row.update(status="approved", ref=old["ref"])
                    else:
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
            for variable, item in maps.items():
                require(
                    env.NAME.fullmatch(variable)
                    and not env.BLOCK.fullmatch(variable)
                    and isinstance(item, dict)
                )
                source = item.get("source")
                if source == "dotenv":
                    require(raw.get(variable) and not raw[variable].startswith("hub://"))
                    values[variable] = raw[variable]
                elif source == "input":
                    v = item.get("value")
                    require(isinstance(v, str) and 0 < len(v) <= 32768 and "\0" not in v)
                    values[variable] = v
                else:
                    match = env.REF.fullmatch(source or "")
                    require(match)
                    alias, field = match.groups()
                    saved = state["saved"].get(alias)
                    require(usable(saved) and field in FIELDS[saved["kind"]])
                    links[variable] = {"alias": alias, "field": field, "ref": saved["ref"]}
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
                    "aliases": {v["alias"]: v["ref"] for v in links.values()},
                }
                try:
                    self.vault.commit(state, "configure", name)
                except Exception:
                    self.vault.store(ref).save({})
                    raise
                if old:
                    self.vault.store(old["ref"]).save({})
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

    return SecretManager(
        SimpleNamespace(
            state_dir=Projects(directory).state_directory(project),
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
        require(
            all(
                usable(state["saved"].get(k)) and state["saved"][k]["ref"] == v
                for k, v in item.get("aliases", {}).items()
            )
        )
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
        require(status == "approved")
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
