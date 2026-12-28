"""One-session local project proposals. Only the authenticated owner UI can approve."""

import secrets
import threading
import time
from contextlib import ExitStack
from pathlib import Path

from joongi_hub import execution, setup_plan
from joongi_hub import project_env as env
from joongi_hub.errors import RpcError
from joongi_hub.secret_manager import digest
from joongi_hub.setup_plan import check

TOOL = "hub_project_setup"
TTL = 600
ACTIVE = ("pending", "running", "stopping")


def descriptor(*, with_runtime=True):
    return {
        "name": TOOL,
        "description": (
            "New project registration, first-run cost preview or first launch only. "
            "For saved key HTTPS/S3 checks use hub_secret(action=request). "
            + (
                "For existing presets or integration tests call hub_workspace_capacity instead. "
                if with_runtime
                else ""
            )
            + "Use hub_environment for saved commands. For setup propose once with absolute root. "
            "intent=run for first launch (also shows costs "
            "before starting), register to register only, preview to inspect only. "
            "Hub suggests command and keys. Owner reviews once. "
            "Never send secrets. Use next_call once if present. Later status or stop uses the "
            "same request_id. Never repeat propose for the same request."
        ),
        "inputSchema": {
            "type": "object",
            "additionalProperties": False,
            "required": ["action"],
            "properties": {
                "action": {"enum": list(setup_plan.ACTIONS), "type": "string"},
                "root": {
                    "type": "string",
                    "maxLength": 2048,
                    "description": "Current absolute project folder on the Hub host.",
                },
                "intent": {
                    "enum": list(setup_plan.INTENTS),
                    "type": "string",
                    "default": "preview",
                },
                "script": {
                    "type": "string",
                    "pattern": "^" + setup_plan.SCRIPTS.pattern + "$",
                    "description": "Package script or top-level .py/.js file. No shell.",
                },
                "bindings": {
                    "type": "object",
                    "maxProperties": setup_plan.MAX_BINDINGS,
                    "description": "Variable → hub://global/billing/key. No values.",
                    "additionalProperties": {
                        "type": "string",
                        "pattern": rf"^(input|dotenv-live|{env.REF.pattern})$",
                    },
                },
                "estimate": {
                    "type": "object",
                    "additionalProperties": False,
                    "description": "Only if user supplied API price and count. Never guess.",
                    "properties": {
                        "currency": {"enum": ["USD", "KRW"]},
                        "per_call": {"type": "number", "exclusiveMinimum": 0},
                        "calls": {"type": "integer", "minimum": 1},
                    },
                    "required": ["currency", "per_call", "calls"],
                },
                "request_id": {
                    "type": "string",
                    "description": "Private receipt for status/stop only.",
                },
            },
        },
    }


class ProjectSetup:
    def __init__(self, hub):
        self.hub = hub
        self.lock = threading.RLock()
        self.rows = {}
        self.closed = False
        self.wait_seconds = 12

    def close(self, owner=None):
        with self.lock:
            if owner is None:
                self.closed = True
            jobs = []
            for key, row in list(self.rows.items()):
                if owner is not None and row["owner"] != owner:
                    continue
                job = row.get("job")
                if job:
                    job["cancel"].set()
                    jobs.append(job)
                row["decision"].set()
                self.rows.pop(key)
        for job in jobs:
            job["done"].wait(5)

    def _sweep(self):
        check(not self.closed and not self.hub.closing, "종료된 연결입니다.")
        now = time.monotonic()
        for key, row in list(self.rows.items()):
            job = row.get("job")
            if job:
                if not job["done"].is_set():
                    continue
                row["result"].update(job["result"])
                del row["job"]
                row["deadline"] = job["finished_at"] + TTL
            if row["deadline"] <= now:
                self.rows.pop(key)

    def _response(self, row, local):
        data = {**row["result"], "request_id": row["receipt"]}
        if data["status"] != "pending":
            if data["status"] not in ACTIVE:
                row["reported"] = True
            return data
        args = {"action": "status", "request_id": row["receipt"]}
        call = {"name": TOOL, "arguments": args}
        if self.hub.catalog_preferences.get()["exposure"] == "compact":
            call = {"name": "hub_call", "arguments": call}
        data["next_call"] = call
        data["next"] = (
            "Use next_call once. Keep IDs private. If pending, wait. Never repeat propose. "
            + (
                "Reopen only if asked via hub_open_settings(view='projects')."
                if local
                else "Owner reviews 프로젝트 범위 in this HTTP Hub."
            )
        )
        return data

    def _propose(self, args, owner, local):
        spec = setup_plan.proposal(self.hub, args, local)
        with self.lock:
            self._sweep()
            if owner != "http-local":
                for row in self.rows.values():
                    if (
                        row["owner"] == owner
                        and row["spec"] == spec
                        and (
                            row["result"]["status"] in ACTIVE
                            or (not row.get("reported") and time.monotonic() - row["created"] < 60)
                        )
                    ):
                        return self._response(row, local)
            if len(self.rows) >= 16:
                finished = next(
                    (k for k, v in self.rows.items() if v["result"]["status"] not in ACTIVE), None
                )
                check(finished, "진행 중인 프로젝트 요청이 많습니다. 기존 요청을 먼저 확인하세요.")
                self.rows.pop(finished)
            receipt = secrets.token_urlsafe(32)
            result = {
                "status": "pending",
                "intent": spec["intent"],
                "cost": {
                    "hub_fee_krw": 0,
                    "external_api": "unknown" if spec["intent"] != "register" else "none",
                    "workspace_limits_apply": False,
                    **(
                        {"estimate": spec["estimate"], "external_api": "estimate_only"}
                        if spec["estimate"]
                        else {}
                    ),
                },
            }
            if owner == "http-local" and spec["intent"] == "run":
                result["max_seconds"] = 3600
            event = threading.Event()
            self.rows[digest(receipt)] = {
                "decision": event,
                "spec": spec,
                "created": time.monotonic(),
                "owner": owner,
                "receipt": receipt,
                "deadline": time.monotonic() + TTL,
                "result": result,
                "review": None,
            }
        opened = False
        if local and execution.interactive(self.hub):
            try:
                opened = self.hub.agent_panels.open(
                    self.hub.profile_id, view="projects", setup_request=digest(receipt)
                )["browser_opened"]
            except (RpcError, OSError, RuntimeError):
                pass
        if opened and event.wait(self.wait_seconds):
            answer = self.call({"action": "status", "request_id": receipt}, owner, local)
            return {**answer, "request_id": receipt, "browser_opened": True}
        with self.lock:
            row = self.rows.get(digest(receipt))
            check(row, "종료된 프로젝트 요청입니다.")
            return {**self._response(row, local), "browser_opened": opened}

    def call(self, args, owner, local):
        check(isinstance(args, dict) and owner)
        check(
            args.get("action") in setup_plan.ACTIONS,
            "Use action=propose with absolute root and intent=run (launch), register "
            "(register only) or preview (inspect only). Use action=status for a receipt.",
        )
        if args["action"] == "propose":
            return self._propose(args, owner, local)
        token = args.get("request_id")
        with self.lock:
            self._sweep()
            if args == {"action": "status"} and local and len(self.rows) == 1:
                row = next(iter(self.rows.values()))
            else:
                check(
                    set(args) <= {"action", "request_id", "root", "intent"}
                    and isinstance(token, str)
                    and len(token) == 43,
                    "status·stop에는 action과 request_id만 보내세요.",
                )
                row = self.rows.get(digest(token))
            check(row and row["owner"] == owner, "이 연결의 요청을 찾을 수 없거나 만료됐습니다.")
            if row["result"]["status"] not in ACTIVE:
                row["reported"] = True
            check(all(args[k] == row["spec"][k] for k in ("root", "intent") if k in args))
            if args["action"] == "stop":
                self._stop(row)
            result = dict(row["result"])
            job = row.get("job")
        if args["action"] == "status" and job and job["done"].wait(1.15):
            with self.lock:
                self._sweep()
                result = dict(row["result"])
                if result["status"] not in ACTIVE:
                    row["reported"] = True
        if result["status"] == "pending":
            result["next"] = (
                "현재 승인 대기 중입니다. Finish independent checks."
                " Never print IDs or repeat propose. Wait for owner. "
                "On approval query status again. Use the new result, never this old response."
            )
        elif result["status"] == "denied":
            result["next"] = "Stop. Nothing applied or charged by this request. Never retry."
        elif result["status"] == "reviewed":
            result["next"] = "Preview complete. No approval pending. No changes. No launch."
        elif result["status"] == "completed":
            result["next"] = (
                "최신 결과는 실행 완료입니다. 승인 후 프로그램이 종료 코드 0으로 끝났습니다. "
                "키 연결은 이번 실행에만 적용됩니다. 서버 응답은 검사하지 않았습니다."
            )
        elif result["status"] == "running":
            result["next"] = (
                "프로세스가 실행 중입니다. 서버 응답은 확인하지 않았습니다. "
                "같은 연결에서 상태를 조회하거나 중지하세요."
            )
        return result

    @staticmethod
    def _stop(row):
        check(row.get("job"), "실행 중인 요청이 아닙니다.")
        row["job"]["cancel"].set()
        row["result"]["status"] = "stopping"

    def catalog(self):
        check(not self.hub.project)
        return setup_plan.catalog(self.hub)

    def view(self):
        with self.lock:
            self._sweep()
            return {
                "requests": [
                    {
                        "id": key,
                        "root": row["spec"]["root"],
                        "stateless": row["owner"] == "http-local",
                        **row["result"],
                        "expires": int(time.time() + row["deadline"] - time.monotonic())
                        if not row.get("job")
                        else None,
                    }
                    for key, row in reversed(self.rows.items())
                    if not row.get("hidden")
                ]
            }

    def manage(self, body):
        check(isinstance(body, dict) and body.get("profile") == self.hub.profile_id)
        check(isinstance(body.get("id"), str))
        try:
            with self.hub.projects.lock, self.lock:
                self._sweep()
                row = self.rows.get(body["id"])
                check(row, "이미 처리했거나 만료된 요청입니다.")
                action = body.get("action")
                if action == "stop":
                    self._stop(row)
                elif action == "dismiss":
                    check(not row.get("job") and row["result"]["status"] != "pending")
                    row["hidden"] = True
                else:
                    check(row["result"]["status"] == "pending", "이미 처리한 요청입니다.")
                    if action == "deny":
                        row["result"]["status"] = "denied"
                        row["deadline"] = time.monotonic() + TTL
                        row["decision"].set()
                    elif action in ("review", "approve"):
                        result = self._review(row, body)
                        if action == "approve":
                            row["deadline"] = time.monotonic() + TTL
                            row["decision"].set()
                        return result
                    else:
                        env.fail("프로젝트 요청을 확인하세요.")
                return dict(row["result"])
        except RpcError:
            raise
        except Exception:
            env.fail("프로젝트 경로, 실행 명령과 설정 파일을 확인하세요. 원문은 표시하지 않습니다.")

    def _review(self, row, body):
        spec = row["spec"]
        review = body["action"] == "review"
        command = body.get("command") if review else row["review"]
        if review:
            check(set(body) <= {"action", "profile", "id", "command"})
            check(
                command is None
                or (isinstance(command, list) and command and spec["intent"] != "register")
            )
        else:
            check(
                set(body)
                <= {
                    "action",
                    "profile",
                    "id",
                    "revision",
                    "variables",
                    "common_servers",
                    "common_skills",
                }
            )
            check(
                row.get("revision") and row["revision"] == body.get("revision"),
                "현재 화면에서 다시 검토하세요.",
            )
        project = setup_plan.project_info(self.hub, Path(spec["root"]))
        origin = self.hub.root_hub
        child = origin.scoped(project["id"]) if "revision" in project else None
        with ExitStack() as guards:
            state = {"enabled": False, "saved": {}}
            common = {"enabled": False, "saved": {}}
            if spec["intent"] != "register":
                if child:
                    guards.enter_context(child.environments.lock)
                    guards.enter_context(child.secret_manager.lock)
                    state = child.secret_manager.state()
                guards.enter_context(origin.secret_manager.lock)
                common = origin.secret_manager.state()
            plan = setup_plan.build(self.hub, project, spec, command, state, common)
            if review:
                row.update(revision=plan["revision"], review=command)
                return setup_plan.public(plan)
            check(
                row["revision"] == plan["revision"] and row["deadline"] > time.monotonic(),
                "검토한 프로젝트, 실행 파일 또는 키가 바뀌었습니다. 다시 검토하세요.",
            )
            if spec["intent"] == "preview":
                check(set(body) == {"action", "profile", "id", "revision"})
                row["result"].update(
                    status="reviewed",
                    started=False,
                    changed=False,
                    connection_changed=False,
                    would_register=not plan["existing"],
                    detected_command=bool(plan["binding"]),
                    variable_count=len(plan["variables"]),
                )
                return dict(row["result"])
            execution.allowed(self.hub.state_dir)
            if child:
                execution.allowed(child.state_dir)
            record = setup_plan.registration(plan, body)
            if spec["intent"] == "run":
                check(plan["binding"] and not plan.get("warning"), "실행 명령을 먼저 확인하세요.")
                values, links = setup_plan.variables_from_owner(
                    plan, body.get("variables", {}), state, common
                )
                if child:
                    check(child.environments.has_capacity(), "실행 중인 작업을 먼저 정리하세요.")
            else:
                check("variables" not in body)
        if record:
            try:
                self.hub.projects.save_reviewed(record, None)
            except (OSError, ValueError, RpcError):
                row["result"].update(
                    status="failed",
                    started=False,
                    registered=False,
                    next="Project registration failed. No command started.",
                )
                return dict(row["result"])
        row["result"].update(
            status="registered",
            started=False,
            registered=True,
            project=project["id"],
            created=bool(record),
            scope="선택한 공용 항목만 연결하며 새 항목은 자동 추가하지 않습니다.",
            connection_changed=False,
        )
        if spec["intent"] == "run":
            try:
                child = child or origin.scoped(project["id"])
                self._start(child, row, plan, values, links)
            except Exception:
                row["result"].update(
                    status="failed",
                    started=False,
                    next="Project registered. Launch failed. See 프로젝트 범위.",
                )
        return dict(row["result"])

    @staticmethod
    def _start(child, row, plan, values, links):
        manager = child.environments
        vault = child.secret_manager
        root = plan["project"]["root"]
        with manager.lock, vault.lock:
            child.ensure_registered()
            state = vault.state()
            check(
                state.get("env_epoch", 0) == plan["epoch"]
                and state["enabled"] == plan["vault_enabled"]
            )
            recipe = {
                "root": root,
                "mode": "process",
                "values": values,
                "links": links,
                "command": plan["command"],
                "binding": plan["binding"],
                "setup": True,
            }
            name = "setup-" + secrets.token_hex(8)
            row["job"] = manager.launch(
                state,
                name,
                row["owner"],
                recipe,
                setup=True,
                limit=3600 if row["owner"] == "http-local" else None,
            )
            row["result"].update(status="running", started=True, bindings_scope="this_run_only")
