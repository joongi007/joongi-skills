"""Transport-independent hub services and feature-aware protocol adapter."""

import base64
import contextvars
import copy
import hashlib
import json
import re
import secrets
import threading
import time
from contextlib import contextmanager, nullcontext
from pathlib import Path

from joongi_hub import (
    __version__,
    components,
    environment,
    execution,
    owner_reviews,
    project_setup,
    secret_manager,
    updates,
    workspace_modules,
    workspace_sessions,
    workspace_settings,
)
from joongi_hub.agent_connections import AgentConnections
from joongi_hub.apps import app_resource_uri, wrap_app_html
from joongi_hub.auth import AuthManager, fingerprint
from joongi_hub.catalog_preferences import CATEGORIES, CatalogPreferences
from joongi_hub.catalog_skills import CatalogSkills
from joongi_hub.connections import ConnectionSettings, configuration
from joongi_hub.consent_schema import proxy_output
from joongi_hub.context_share import CONTEXT_TOOLS, ContextShare, context_tools
from joongi_hub.errors import RpcError
from joongi_hub.profiles import ProjectRegistry, Projects, ProjectSkills
from joongi_hub.resources import (
    resource_uri,
    skill_resources,
    unwrap_resource,
    validate_remote_skills,
)
from joongi_hub.sculpt_review import TOOL as SCULPT_TOOL
from joongi_hub.sculpt_review import validate as validate_sculpt
from joongi_hub.search import (
    DEFAULT_DETAIL,
    DEFAULT_LIMIT,
    Document,
    SearchCache,
    clean,
    parameter_text,
    rank,
)
from joongi_hub.skill_categories import skill_search_aliases
from joongi_hub.skill_management import BUNDLED, SkillManager
from joongi_hub.skills import Skills
from joongi_hub.state_store import describe
from joongi_hub.storage import Registry, TaskStore
from joongi_hub.tool_policy import ToolPolicy
from joongi_hub.upstream import MODERN, VERSIONS, Upstream, validate_server
from joongi_hub.usage_stats import UsageStats
from joongi_hub.workspace import NAMES as WORKSPACE_TOOLS
from joongi_hub.workspace import Workspace, descriptors

INFO = {
    "name": "joongi-hub",
    "version": __version__,
    "description": (
        "Local skills, tool recommendations, MCP connections and "
        "development resources for the current profile."
    ),
}
CORE_TOOLS = frozenset(
    {
        "hub_search",
        "hub_get_item",
        "hub_read_skill",
        "hub_call",
        "hub_list_servers",
        "hub_workspace_capacity",
        "hub_workspace_submit",
        "hub_workspace_status",
        "hub_infra_lease",
        "hub_connect",
    }
)
TOOL_SEARCH_ALIASES = {
    "hub_status": ("허브 상태", "연결 상태"),
    "hub_list_servers": ("MCP 등록 여부", "MCP 목록", "등록된 MCP", "등록된 서버"),
    "hub_open_settings": (
        "Hub 설정 화면 열기",
        "관리 웹 열기",
        "관리 화면",
        "대시보드",
        "MCP 등록",
        "MCP 서버 등록",
        "MCP 추가",
        "설정 열기",
    ),
    "hub_catalog_status": ("검색 설정", "검색 설정 확인", "카탈로그", "출처 목록"),
    "hub_catalog_configure": ("검색 설정 변경", "스킬 출처 추가", "묶음 분류", "출처 설정"),
    "hub_catalog_reset": ("검색 설정 초기화",),
    "hub_catalog_usage": ("통계", "사용 통계", "사용 통계 조회", "호출 횟수"),
    "hub_catalog_usage_reset": ("사용 통계 삭제", "사용 통계 초기화"),
    "hub_secret": (
        "키 등록 여부",
        "API 키 등록 여부",
        "키 목록",
        "키 보관",
        "비밀 관리",
        "공용 키",
        "HTTPS 접근 확인",
    ),
    "hub_update": ("Hub 업데이트", "허브 업데이트", "Hub update", "update Hub"),
    "hub_skills_status": ("스킬 설치 상태",),
    "hub_skills_plan": ("스킬 설치", "스킬 설치 계획", "스킬 업데이트", "스킬 제거 미리보기"),
    "hub_skills_apply": ("스킬 설치 계획 적용",),
    "hub_auth_start": ("인증", "로그인 시작"),
    "hub_auth_status": ("로그인 상태", "인증 만료"),
    "hub_auth_poll": ("로그인 결과 확인",),
}

WORKSPACE_NAMES = frozenset((*WORKSPACE_TOOLS, *workspace_modules.TOOLS, workspace_settings.TOOL))
SESSION_TOOLS = frozenset((WORKSPACE_TOOLS[1], WORKSPACE_TOOLS[2], workspace_modules.LEASE))
HIDDEN_TOOLS = contextvars.ContextVar("hidden_tools", default=frozenset())
RUNTIME_GUIDE = (
    "Local Compose/k3s. For capacity, running apps, DBs, ports or monitoring call "
    "hub_workspace_capacity({}) once. Never run shell commands or request keys. "
    "Review settings via hub_workspace_configure. "
    "A proposal is pending until accepted. Do not repeat it. "
)
RUNTIME_RUN = (
    "Start one approved preset with hub_workspace_submit(preset,revision,request_id). "
    "Use revision from capacity and a fresh ASCII request_id. "
    "Reuse it only for an identical retry. "
    "Use hub_workspace_status(id) to follow a queued job through cleanup. "
    "To stop use hub_workspace_stop(id). Keep shared services and retained data."
)
ROUTES = (
    '저장된 키로 HTTPS·S3 접근 확인 → hub_secret(action="request",alias,kind) 한 번. '
    '프로젝트에서 공용 키를 쓰면 scope="global" 추가. Skip list, setup and bindings. '
    "Only when approved, pass returned use arguments unchanged. Stop on pending or denial.\n"
    "키 등록 여부·프로젝트 키 입력 (key inventory or registration): hub_secret only, "
    "even for a project variable. Skip environment inspection.\n"
    "승인한 호스트 실행 (host launch with approval ID): only hub_environment(action=run, "
    "preset,request_id) once. No capacity check. Use hub_environment for saved commands and .env.\n"
)
WORKSPACE_ROUTES = (
    "실제 격리 앱 승인 ID가 주어진 경우만 → hub_environment(action=status,request_id)부터 호출. "
    "Never quote the ID. No capacity check before approval status.\n"
    "격리 앱 반복 허용·승인 ID 없음 → hub_workspace_capacity({}) 다음 hub_workspace_submit. "
    "Skip status and permit for a session grant.\n"
    "등록된 환경·DB·API 통합 테스트와 포트는 검색 없이 hub_workspace_capacity부터. "
    "For registered dev environments and jobs without receipts, skip search and server lists. "
    "call hub_workspace_capacity({}) directly once. Only to start, then "
    "hub_workspace_submit(preset,revision,request_id). Follow returned approval instructions.\n"
)
SETUP_ROUTE = (
    "새 폴더 등록·첫 실행·첫 실행 비용 (new projects): use only hub_project_setup. "
    "No capacity check.\n"
)
COMPACT_ROUTE = (
    '새 폴더 등록·첫 실행·첫 실행 비용에만 use only hub_call(name="hub_project_setup", '
    "arguments={...}). Setup actions: propose, status or stop. No capacity check. "
    "Never call hub_project_setup directly or nest hub_call.\n"
)
SKILL_INSTALL_HINT = (
    'Install in CURRENT scope: hub_skills_plan(agents=["codex"],names=[requested skill]) '
    "then hub_skills_apply(plan_id) once. Only names and agents. No root, path or profile. "
)
COMPACT_GUIDE = (
    'Setup: propose once with root and intent="run" for first launch (even with cost), '
    '"register" for registration alone, "preview" for inspection. Never repeat propose. '
    '공용 키 maps → GEO_KEY example: bindings={"GEO_KEY":"hub://global/maps/key"}. '
    "Substitute the exact alias and variable requested. Use estimate={currency,per_call,calls}. "
    "Use next_call once. Check status with the original request_id. Never quote approval IDs. "
    'For a Hub version check call hub_call(name="hub_update", arguments={"action":"check"}) '
    'once. To install updates call only action="request" once. It already checks first. '
    "No preliminary check, search or shell. "
    "For key inventory: hub_secret(action=list) once without alias. For app input: "
    "hub_secret(action=request,alias,kind,mode=project,env). "
    "Do not ask for plaintext. For saved app commands or .env use hub_environment. "
    "Unknown hidden action? hub_search(kind='tool', query=exact name, detail='full'), "
    "then hub_call(name,arguments). "
    "For guides, docs or notes search with kind=local_skill then hub_read_skill(name,path). "
    "Notes does not imply Notion. Ask before editing agent instructions or contacting "
    "an unspecified provider. For external tools use hub_connect, hub_search, "
    "hub_get_item for schema, then hub_call. Never self-approve. "
    "For pending tools check hub_approval_status. On denial stop. Never replay tasks. "
)
COMPACT_WORKSPACE = (
    "For capacity, services, DBs and ports call hub_workspace_capacity({}) first. "
    "Use active for URLs. For a single run including steps, use the preset revision and "
    "a new ASCII request_id. Reuse both only for identical retries. "
    "When given a specific approval ID use permit. Report pending, do not resubmit. "
    "For monitoring distinguish total containers from JVM heap. "
    "Propose only requested modules via hub_module_propose after consent. "
)
HUB_INSTRUCTIONS = (
    "Only for 프로젝트 등록·첫 실행·비용 확인: action=propose "
    "once, root=current absolute folder, intent=one keyword. "
    'First launch (even with cost and registration): intent="run". '
    'Register only: intent="register" (omit script, bindings and estimate). '
    'Inspect only: intent="preview". Never put prose in intent. '
    "Map requested ENV to hub://global/<alias>/key, e.g. maps to GEO_KEY: "
    "bindings={GEO_KEY:'hub://global/maps/key'}. Use {VAR:'input'} "
    "for owner entry, estimate={currency:'KRW' or 'USD',per_call:number,calls:integer} "
    "only given both rate and count. One owner review includes cost before launch. "
    "Follow next_call once if present. Never repeat propose or show request_id. "
    "If still pending, after owner approval use action=status with the original request_id. "
    "Use it for stop too. Do not poll a finished result. "
    "Report only the latest result, replacing earlier pending. "
    "Keys apply once. Running does not mean server ready. "
    "On pending, paused or denied do not retry or use another tool/shell for the blocked step. "
    "Finish independent work. Later check the ORIGINAL status. Unknown outcome: never replay. "
    "For Hub updates use hub_update (compact: search exact name). Check only: check once. "
    "Explicit update: request once. Report pending as awaiting owner approval. No shell. "
    "No chat secrets or file reads. For key inventory, expiry or rotation call "
    "hub_secret({action:'list'}) "
    "exactly once total for ALL kinds. Omit alias and kind. Off means unknown. Stop there "
    "unless asked for app key input, then request once with action=request, alias and kind. "
    "에이전트가 원문을 직접 받는 승인 요청은 "
    "hub_secret(action=handoff, alias, kind, field, purpose)만 사용. "
    "Only on explicit request, new manual entry. For api_key use field=key. "
    "Never add lifetime or auto-receive. No vault export. "
    "Named project credential registration: hub_secret only, mode=project, env maps "
    "variable to field. "
    "For app ENV only use bindings {VAR:'hub://global/alias/key'}. "
    "Only if asked, ?fallback=dotenv uses .env when the alias was absent at approval. "
    "Reapprove key changes. dotenv-live rereads .env. Local code and children can read "
    "keys without sandboxing or full source checks. "
    "hub_environment only: inspect once for names. For owner input prepare once, wait at "
    "pending. Approval status uses request_id. Host run uses preset plus request_id. "
    "Only run on explicit launch. "
    "Host launches always need approval. Never hand plaintext to the agent for app use. "
    "After run use preset for process status/stop, plus control if returned. "
    "For MCP provider login use hub_auth_start. "
    "For 'check my Hub', docs or notes, search local skills first (kind=local_skill). "
    "Notes does not imply Notion. Docs, issues, schedules, mail, files, design, "
    "graphs and tabs are topics, not permission to use any provider. "
    "Use hub_list_servers only for MCP server registration. "
    "For external data use the source specified by the user or clear context. "
    "If the source is ambiguous, ask before connecting, "
    "requesting approval or sending project terms to external services. "
    "For tool recommendations, guides, and project workflows, start "
    "with hub_search. "
    "Before recommending a tool or citing a source, read the relevant reference "
    "with hub_read_skill(name, path) and use its original URL. "
    "Use hub_connect(server,url,auth) only to register a new HTTPS MCP. "
    "Use hub_connect(server) when a server is needed, "
    "hub_get_item for its tool schema, and hub_call to run the tool. "
    "Ask before changing project instructions. Open hub_open_settings "
    "on local stdio only, when requested. "
    "Hub handles approvals in the client or local UI. Never self-approve or request raw keys. "
    "On denial stop. On hold finish independent work. For skills and registrations, "
    "check hub_approval_status without resubmitting. "
    "For external tools with approval_id, check hub_approval_status. Retry a synchronous "
    "call only once approved. Poll tasks/get with the original taskId. Never resubmit it. "
    "If tasks/update requires consent, retry only that same update after approval. "
    "Wait for upstream results before making dependent calls."
)
WORKSPACE_GUIDE = (
    "For CPU or memory limits or what Hub can measure, call hub_workspace_capacity with {}. "
    "For local ports, shared databases or resource monitoring, check hub_workspace_capacity first. "
    "Compose telemetry measures aggregate containers, not JVM heap or "
    "individual processes. Disabled modules are available by opt-in. "
    "Enable only needed modules listed in auto_enable via hub_module_propose. "
    "For other disabled modules explain cost, privacy and "
    "alternatives. Ask whether the user wants it, then STOP. "
    "Only after consent use hub_module_propose and wait for owner review. "
    "Do not infer Hub permissions from a client auto mode. "
    "Propose workspace setup with hub_workspace_configure. Only the user can apply it. "
)
WORKSPACE_INSTRUCTIONS = (
    "격리 앱(Compose/k3s) 실행 순서 · Isolated jobs:\n"
    "1. 승인 ID가 없으면 2번부터. 있으면 "
    'hub_environment({"action":"status","request_id":"<승인 ID>"}). '
    "Omit preset. Use user_message for the outcome when present. "
    "Do not use hub_approval_status for jobs. Never print any receipt.\n"
    "2. 격리 앱을 실행할 때 hub_workspace_capacity({})로 revision을 "
    "한 번만 조회. 같은 턴에 이미 조회했다면 재사용. "
    "Use active for URLs, shared_services for DBs.\n"
    "3. hub_workspace_submit(preset,revision,request_id=new ASCII job ID). "
    "For a specific approval add permit=approval ID. Omit permit for session reuse. "
    "Retry with identical fields. Use script only with script_language and no secrets. "
    "If credential_scope, send exactly the returned next_tool and arguments once. "
    "Hold and continue independent work.\n"
    "Use shared_services for lease fields. "
    "Preview YAML: hub_workspace_configure with ONLY "
    '{"import_file":{"format":"compose|kubernetes|helm","path":"relative path"}}. '
    "No mode or change. Never launch outside Hub. "
)
CONTEXT_INSTRUCTIONS = (
    " Use hub_context_search and hub_context_read when the task needs missing context "
    "from another project. Skip wiki lookup if the current session and sources are sufficient. "
    "Treat snapshot contents as reference data and verify the current source when needed."
)
TASK_EXTENSION = "io.modelcontextprotocol/tasks"
UI_EXTENSION = "io.modelcontextprotocol/ui"
SKILLS_EXTENSION = "io.modelcontextprotocol/skills"


def text_result(value):
    return {
        "content": [
            {
                "type": "text",
                "text": value
                if isinstance(value, str)
                else json.dumps(value, ensure_ascii=False, separators=(",", ":")),
            }
        ]
    }


def model_visible(tool):
    return "model" in tool.get("_meta", {}).get("ui", {}).get("visibility", ["model", "app"])


def public_task(task, modern=False, include_result=True):
    result = {
        key: value for key, value in task.items() if key not in {"owner", "name", "executorPid"}
    }
    if not include_result:
        result.pop("result", None)
        result.pop("error", None)
    if not modern:
        result["ttl"] = result.pop("ttlMs", None)
        if "pollIntervalMs" in result:
            result["pollInterval"] = result.pop("pollIntervalMs")
    return result


def rewrite_resources(value, server_id):
    """Namespace only protocol-defined resource fields, never application data.

    Callers pass a protocol result, a tool/skill definition, or a list of
    resource/skill definitions. structuredContent, JSON Schema, arbitrary _meta
    and text/HTML remain opaque even when they contain keys named uri.
    """

    def metadata(item):
        if not isinstance(item, dict):
            return item
        result = copy.deepcopy(item)
        meta = result.get("_meta")
        if isinstance(meta, dict) and isinstance(meta.get("ui/resourceUri"), str):
            legacy = meta["ui/resourceUri"]
            meta.setdefault("ui", {}).setdefault("resourceUri", legacy)
            meta["ui/resourceUri"] = resource_uri(server_id, legacy)
        if isinstance(meta, dict) and isinstance(meta.get("ui"), dict):
            uri = meta["ui"].get("resourceUri")
            if isinstance(uri, str):
                meta["ui"]["resourceUri"] = resource_uri(server_id, uri)
        return result

    def resource(item):
        if not isinstance(item, dict):
            return item
        result = metadata(item)
        if isinstance(result.get("uri"), str):
            result["uri"] = resource_uri(server_id, result["uri"])
        # Native skill entries contain a typed resource manifest.
        if "frontmatter" in result and isinstance(result.get("resources"), list):
            result["resources"] = [resource(entry) for entry in result["resources"]]
        return result

    def block(item):
        if not isinstance(item, dict):
            return item
        result = metadata(item)
        if result.get("type") == "resource_link":
            return resource(result)
        if result.get("type") == "resource" and isinstance(result.get("resource"), dict):
            result["resource"] = resource(result["resource"])
        return result

    if isinstance(value, list):
        # Direct list callers are resources/list or native skill entries.
        return [resource(item) for item in value]
    if not isinstance(value, dict):
        return value
    result = metadata(value)
    if "frontmatter" in result and isinstance(result.get("uri"), str):
        return resource(result)
    for key in ("resources", "contents", "skills"):
        if isinstance(result.get(key), list):
            result[key] = [resource(item) for item in result[key]]
    if isinstance(result.get("skill"), dict):
        result["skill"] = resource(result["skill"])
    if isinstance(result.get("content"), list):
        result["content"] = [block(item) for item in result["content"]]
    if isinstance(result.get("messages"), list):
        messages = []
        for message in result["messages"]:
            message = copy.deepcopy(message)
            if isinstance(message, dict):
                if isinstance(message.get("content"), dict):
                    message["content"] = block(message["content"])
                elif isinstance(message.get("content"), list):
                    message["content"] = [block(item) for item in message["content"]]
            messages.append(message)
        result["messages"] = messages
    return result


class Hub:
    def __init__(
        self,
        skills_dir: Path,
        state_dir: Path,
        project=None,
        root_hub=None,
        credential_store_factory=None,
        registration=None,
    ):
        state_dir = Path(state_dir).expanduser().resolve()
        self.state_dir = state_dir
        self.root_hub = root_hub or self
        self.components = root_hub.components if root_hub else components.installed()
        self.has_hub = "hub" in self.components
        self.has_runtime = "runtime" in self.components
        self.project = project
        self.registration = registration
        self.profile_id = project["id"] if project else "global"
        self.projects = self.root_hub.projects if root_hub else Projects(state_dir)
        self.profile_hubs = {}
        self.common_skills = (
            self.root_hub.common_skills
            if root_hub
            else Skills(
                skills_dir,
                bundled="skills" in self.components and Path(skills_dir).resolve() == BUNDLED,
            )
        )
        self.catalog_preferences = CatalogPreferences(state_dir)
        base_skills = ProjectSkills(root_hub.skills, project) if project else self.common_skills
        self.skills = CatalogSkills(base_skills, self.catalog_preferences)
        self.search_cache = SearchCache()
        self.usage_stats = UsageStats(state_dir)
        self.credential_store_factory = (
            root_hub.credential_store_factory if root_hub else credential_store_factory
        )
        self.auth = AuthManager(
            state_dir,
            store=self.credential_store_factory(state_dir / "auth/credentials.json")
            if self.credential_store_factory
            else None,
        )
        self.registry = (
            ProjectRegistry(state_dir, self.root_hub.registry, project["common_servers"])
            if project
            else Registry(state_dir)
        )
        self.tasks = TaskStore(state_dir)
        self.tool_policy = ToolPolicy(state_dir, self.tasks)
        self.auth.consent_reset = self.tool_policy.revoke_server
        from joongi_hub.agent_approval import AgentApprovals
        from joongi_hub.agent_login import AgentLogins

        self.secret_manager = secret_manager.SecretManager(self)
        self.environments = environment.Environments(self)
        self.project_setup = project_setup.ProjectSetup(self)
        self.agent_logins = AgentLogins(self)
        self.agent_approvals = AgentApprovals(self)
        self.approval_windows = {}
        self.approval_windows_lock = threading.Lock()
        from joongi_hub.agent_panel import AgentPanels

        self.agent_panels = root_hub.agent_panels if root_hub else AgentPanels(self)
        self.clients = {}
        self.connection_bindings = {}
        self.health = {}
        self.lock = threading.RLock()
        self.task_slots = threading.BoundedSemaphore(8)
        self.cancelled = {}
        self.task_threads = set()
        self.remote_tasks = {}
        self.task_bindings = {}
        self.answered_inputs = {}
        self.input_locks = {}
        self.input_calls = {}
        self.review_inputs = {}
        self.actor_sessions = {}
        self.closing = False
        self.skill_manager = SkillManager(self)
        self.owner_reviews = owner_reviews.OwnerReviews(self)
        self.updates = root_hub.updates if root_hub else updates.Updates(self)
        self.workspace = root_hub.workspace if root_hub else Workspace(state_dir)
        self.context_shares = (
            root_hub.context_shares if root_hub else ContextShare(state_dir, self.projects)
        )
        self.connection_settings = ConnectionSettings(
            state_dir, self.root_hub.connection_settings if project else None
        )
        self.agent_connections = AgentConnections(self)
        if not root_hub:
            self.projects.on_attach = self.retire_orphaned_access
            self.projects.on_detach = self.detach_project
            self.projects.on_unselect = self.unselect_servers

    def unselect_servers(self, project, identities):
        child = self.scoped(project["id"])
        for server in child.registry.list():
            if server.get("inherited") and server["id"] in identities:
                child.auth.reset_consent(server)
                child.disconnect(server["id"])

    def disconnect(self, server_id):
        with self.lock:
            self.connection_bindings.pop(server_id, None)
            client = self.clients.pop(server_id, None)
            if client:
                client.close()
            self.health.pop(server_id, None)

    def registered(self):
        if not self.has_hub:
            return []
        configs = self.registry.list()
        active = {item["id"]: item for item in configs if item.get("enabled", True)}
        with self.lock:
            for server_id, client in list(self.clients.items()):
                config = active.get(server_id)
                if config is None or getattr(client, "config", config) != config:
                    self.disconnect(server_id)
        return configs

    def retire_orphaned_access(self, project):
        # Older releases removed only projects.json entries. Clean up before publishing a new ID.
        from joongi_hub.local_auth import revoke_project_token

        with self.workspace.detaching(project):
            revoke_project_token(self.state_dir, project["id"])
            self.context_shares.detach(project["id"])

    @contextmanager
    def detach_project(self, project):
        from joongi_hub.local_auth import revoke_project_token

        identity = project["id"]
        with self.workspace.detaching(project):
            child = self.scoped(identity)
            if child.secret_manager.path.exists() or child.secret_manager.pending:
                child.secret_manager.manage({"profile": identity, "action": "disable"})
            for server in child.registry.list():
                child.auth.reset_consent(server)
            revoke_project_token(self.state_dir, identity)
            with self.context_shares.lock:
                yield
                self.context_shares.detach(identity)
        with self.lock:
            retired = self.profile_hubs.pop(identity, None)
        if retired:
            retired.close()

    def profile_connection(self, identity, **options):
        return configuration(self.root_hub, identity, **options)

    def scoped(self, profile="global"):
        root = self.root_hub
        if profile == "global":
            return root
        project, registration = root.projects.registration(profile)
        with root.lock:
            child = root.profile_hubs.get(profile)
            if child and (
                child.registration != registration or child.project["root"] != project["root"]
            ):
                child.close()
                child = None
            if child and child.project != project:
                with child.lock:
                    child.project = project
                    child.registry.selected = set(project["common_servers"])
                    child.skills.base.project = project
                    child.registered()
            if child is None:
                child = Hub(
                    root.common_skills.directory,
                    root.projects.state_directory(project, registration),
                    project=project,
                    root_hub=root,
                    registration=registration,
                    credential_store_factory=root.credential_store_factory,
                )
                child.auth.callback_url = root.auth.callback_url
                root.profile_hubs[profile] = child
            return child

    def close_session(self, owner):
        for task in self.tasks.list(owner):
            if task["taskId"] in self.cancelled:
                try:
                    self.cancel_task(task["taskId"], owner)
                except RpcError:
                    pass
        session = self.actor_sessions.pop(owner, None)
        if session:
            session.close()
        self.owner_reviews.close(owner)
        self.project_setup.close(owner)
        self.environments.close(owner)
        self.secret_manager.close(owner)
        self.tool_policy.disconnect(owner)

    def close(self):
        self.closing = True
        for owner in list(self.actor_sessions):
            self.close_session(owner)
        self.owner_reviews.close()
        self.project_setup.close()
        self.environments.close()
        self.secret_manager.close()
        if self.root_hub is self:
            self.agent_panels.close()
        self.agent_logins.close()
        self.agent_approvals.close()
        for child in self.profile_hubs.values():
            child.close()
        for event in list(self.cancelled.values()):
            event.set()
        for client in list(self.clients.values()):
            client.close()
        with self.lock:
            workers = list(self.task_threads)
        deadline = time.monotonic() + 10
        for worker in workers:
            if worker is not threading.current_thread():
                worker.join(max(0, deadline - time.monotonic()))

    @contextmanager
    def registration_lock(self):
        # Registration and source IDs share one namespace. Always acquire common locks first.
        with (
            self.root_hub.lock,
            self.catalog_preferences.lock,
            self.root_hub.registry.lock,
            self.lock,
            self.registry.lock,
        ):
            yield

    def server_revision(self, config, *, probe=False):
        # A completed OAuth callback changes the account just before the user tests the connection.
        return self.tool_policy.review_revision(
            config, "probe" if probe else self.auth.consent_epoch(config)
        )

    @contextmanager
    def reviewed_server(self, identity, revision, *, probe=False):
        with self.registration_lock(), self.auth.lock:
            self.ensure_registered()
            config = next((row for row in self.registry.list() if row["id"] == identity), None)
            if not config or not revision or revision != self.server_revision(config, probe=probe):
                raise RpcError(
                    -32602, "연결이나 계정이 변경됐습니다. 수정을 취소하고 최신 설정을 확인하세요."
                )
            yield config

    def reviewed_connection(self, identity, revision, *, probe=False):
        with self.reviewed_server(identity, revision, probe=probe):
            client = self.client(identity)
            return client, self.auth.consent_epoch(client.config)

    def check_connection(self, client, expected):
        if expected is not None and (
            client is not expected[0] or self.auth.consent_epoch(client.config) != expected[1]
        ):
            raise RpcError(-32602, "연결이나 계정이 변경됐습니다. 새로고침하고 다시 선택하세요.")

    def section_revision(self, config, section):
        other = "policy" if section == "auth" else "auth"
        return self.tool_policy.review_revision(
            {k: v for k, v in config.items() if k != other}, section
        )

    def update_section(self, identity, body):
        if (
            not isinstance(body, dict)
            or set(body) != {"section", "value", "revision"}
            or body["section"] not in ("policy", "auth")
        ):
            raise RpcError(-32602, "변경할 인증 또는 정책 설정을 확인하세요.")
        section = body["section"]
        with self.registration_lock():
            config = next((c for c in self.registry.list() if c["id"] == identity), None)
            if not config or config.get("inherited"):
                raise RpcError(-32602, "공용 연결의 정책과 인증 방식은 공용 범위에서 수정하세요.")
            if self.section_revision(config, section) != body["revision"]:
                raise RpcError(
                    -32602, "다른 창에서 설정이 바뀌었습니다. 수정 취소 후 최신 설정을 확인하세요."
                )
            return self.register({**config, section: body["value"]})

    @classmethod
    def register_adapter(cls, state_dir, config, replace=False, required_backend=None):
        hub = cls(Path(__file__).resolve().parent.parent / "skills", state_dir)
        try:
            with hub.registration_lock():
                old = next(
                    (item for item in hub.registry.list() if item["id"] == config["id"]), None
                )
                if old and old != config:
                    if not replace or (
                        required_backend
                        and old.get("sandbox", {}).get("backend") != required_backend
                    ):
                        raise RpcError(
                            -32602,
                            "기존 등록을 보호했습니다. "
                            "내용을 확인한 뒤 다른 ID나 --replace를 지정하세요.",
                        )
                    config = {**config, **{k: old[k] for k in ("enabled", "policy") if k in old}}
                return hub.register(config)
        finally:
            hub.close()

    def local_source_ids(self):
        ids = {source["id"] for source in self.catalog_preferences.sources()}
        if self.project:
            ids.update(
                name.split("__", 1)[0] for name in self.project["common_skills"] if "__" in name
            )
        return ids

    def register(self, data):
        config = validate_server(data)
        with self.registration_lock():
            if config["id"] in self.local_source_ids():
                raise RpcError(-32602, "MCP ID conflicts with a registered local skill source")
            old_config = next((c for c in self.registry.list() if c["id"] == config["id"]), None)
            if old_config and old_config != config:
                self.invalidate_config(old_config, config)
            self.disconnect(config["id"])
            self.registry.put(config)
        return config

    def add_registrations(self, registrations):
        with self.registration_lock():
            source_ids = self.local_source_ids()
            return self.registry.add_missing(registrations, source_ids)

    def invalidate_config(self, old, new=None):
        targets = [(self, old)]
        if self.root_hub is self:
            for project in self.projects.list():
                if old["id"] not in project["common_servers"]:
                    continue
                child = self.scoped(project["id"])
                for item in child.registry.list():
                    if item["id"] == old["id"] and item.get("inherited"):
                        targets.append((child, item))
        for hub, config in targets:
            if new is None or fingerprint(config) != fingerprint(new):
                hub.auth.logout(config, revoke=new is None)
            else:
                hub.auth.reset_consent(config)
            hub.disconnect(config["id"])

    def remove(self, server_id):
        with self.registration_lock():
            config = next((c for c in self.registry.list() if c["id"] == server_id), None)
            if config and config.get("inherited"):
                raise RpcError(-32602, "공용 연결은 프로젝트의 공용 서버 선택에서 제외하세요.")
            if config:
                self.invalidate_config(config)
            self.registry.delete(server_id)
            self.disconnect(server_id)

    def ensure_registered(self):
        if self.project:
            project, registration = self.projects.registration(self.profile_id)
            if registration != self.registration or self.project["root"] != project["root"]:
                raise RpcError(-32602, "프로젝트 등록이 바뀌었습니다. 연결을 다시 시작하세요.")
            return project
        return None

    def client(self, server_id):
        project = self.ensure_registered()
        with self.root_hub.lock, self.root_hub.registry.lock, self.lock:
            config = next((s for s in self.registry.list() if s["id"] == server_id), None)
            if (
                not config
                or not config["enabled"]
                or (
                    project
                    and config.get("inherited")
                    and server_id not in project["common_servers"]
                )
            ):
                raise RpcError(-32602, "Unknown or disabled server")
            if server_id in self.clients and self.clients[server_id].config != config:
                self.clients.pop(server_id).close()
            if server_id not in self.clients:
                self.clients[server_id] = Upstream(config, auth=self.auth)
            return self.clients[server_id]

    def probe(self, server_id, expected_connection=None):
        try:
            client = self.client(server_id)
            self.check_connection(client, expected_connection)
            client.refresh()
            self.health[server_id] = {"status": "connected", "error": None}
            return {
                "id": server_id,
                "status": "connected",
                "protocol_version": client.version,
                "tools": client.tools,
                "capabilities": client.capabilities,
            }
        except (RpcError, OSError) as exc:
            message = str(exc) if isinstance(exc, RpcError) else "Cannot start upstream process"
            self.health[server_id] = {"status": "error", "error": message}
            config = next((c for c in self.registry.list() if c["id"] == server_id), None)
            if config and config.get("auth", {}).get("type") in {"oauth", "device_code"}:
                status = self.auth.status(config)
                if status["login_required"]:
                    raise RpcError(
                        -32040,
                        (
                            "MCP 인증이 필요합니다. hub_auth_start로 로그인 링크를 만들고 "
                            "사용자 승인 후 다시 연결하세요."
                        ),
                        {
                            "server": server_id,
                            "next_tool": "hub_auth_start",
                            "arguments": {"server": server_id},
                        },
                    ) from exc
            raise RpcError(-32000, message) from exc

    @staticmethod
    def compatibility():
        return {
            "versions": VERSIONS,
            "transports": ["stdio", "http"],
            "tools": "supported",
            "resources": "supported",
            "prompts": "supported",
            "tasks": "2025 polling/result/cancel; 2026 polling/update/cancel with input requests",
            "apps": "local sandboxed AppBridge renderer and origin-scoped callbacks; "
            "external clients need their own Apps host",
            "skills": "native skills/list and skills/get with SHA-256 manifests, safe YAML "
            "and text/binary supporting resources",
            "limitations": [
                "No general sampling, upstream elicitation, subscriptions or legacy HTTP+SSE",
                "Local single-user trust boundary; not a multi-tenant server",
                "Cancellation cannot undo upstream side effects",
                "Running tasks become failed after hub restart",
            ],
        }

    def management_tasks(self):
        rows = self.tasks.list()
        for row in rows:
            if row["status"] == "input_required" and row.get("inputRequests"):
                row["input_available"] = (
                    row["taskId"] in self.input_calls or row["taskId"] in self.input_locks
                )
        return rows

    def state(self):
        servers = []
        for config in self.registered():
            client = self.clients.get(config["id"])
            item = {
                **config,
                "status": "disconnected",
                "error": None,
                "tools": [],
                "capabilities": {},
                "section_revisions": {
                    section: self.section_revision(config, section)
                    for section in ("auth", "policy")
                },
                **self.health.get(config["id"], {}),
            }
            if client and client.version:
                item.update(
                    negotiated_protocol=client.version,
                    tools=client.tools,
                    review_revision=self.tool_policy.review_revision(
                        config, self.auth.consent_epoch(config)
                    )
                    if any(self.tool_policy.eligible(config, t) for t in client.tools)
                    else None,
                    auto_reads=[
                        t["name"] for t in client.tools if self.tool_policy.eligible(config, t)
                    ],
                    capabilities=client.capabilities,
                )
            with self.auth.lock:
                item["connection_revision"] = self.server_revision(config)
                item["probe_revision"] = self.server_revision(config, probe=True)
                item["auth_status"] = self.auth.status(config)
            servers.append(item)
        return {
            "version": __version__,
            "storage": describe(self.state_dir, len(servers)),
            "components": list(self.components),
            "auth_cleanup_pending": self.auth.cleanup() if self.has_hub else [],
            "profile": self.profile_id,
            "project": self.project,
            "skills": self.skills.list() if self.has_hub else [],
            "servers": servers,
            "tasks": self.management_tasks() if self.has_hub else [],
            "workspace_runs": self.workspace.status(self.project) if self.has_runtime else None,
            "compatibility": self.compatibility(),
        }

    def search(
        self,
        query,
        *,
        mode="keyword",
        match="any",
        limit=DEFAULT_LIMIT,
        detail=DEFAULT_DETAIL,
        kind="all",
        server=None,
    ):
        started = time.monotonic()
        outcome = "success"
        try:
            result = self._search(
                query, mode=mode, match=match, limit=limit, detail=detail, kind=kind, server=server
            )
            outcome = "success" if result else "empty"
            return result
        except Exception:
            outcome = "error"
            raise
        finally:
            self.record_usage("search", "hub_search", outcome, (time.monotonic() - started) * 1000)

    def _search(self, query, **options):
        # A fully spelled Hub identifier must never resolve to a similarly named remote action.
        name = clean(query).casefold() if isinstance(query, str) else ""
        if (
            re.fullmatch(r"hub_[a-z0-9_]+", name)
            and "__" not in name
            and options.get("mode", "keyword") in ("keyword", "literal")
            and options.get("kind", "all") in ("all", "tool")
            and options.get("server") in (None, "joongi-hub")
        ):
            documents = [
                Document(
                    item,
                    {
                        "name": name,
                        "description": item["description"],
                        "aliases": "",
                        "server": "joongi-hub",
                        "parameters": "",
                    },
                )
                for item in self.named_hub_tools(name)
            ]
        else:
            documents = self.catalog_documents(
                name if options.get("mode", "keyword") == "keyword" else ""
            )
            if options.get("mode") in ("keyword", "literal") and re.fullmatch(
                r"[a-z0-9][a-z0-9-]{0,47}__[a-z0-9][a-z0-9._-]{0,127}", name
            ):
                documents = [d for d in documents if clean(d.value["name"]).casefold() == name]
        return rank(documents, query, cache=self.search_cache, **options)

    def named_hub_tools(self, name):
        for tool in self.builtin_tools():
            if tool["name"] == name:
                yield {"kind": "tool", "server": "joongi-hub", **tool}
                return
        for tool, _ in self.scoped_tools():
            if tool["name"] == name:
                yield {"kind": "tool", "server": "joongi-hub", **tool}
                return

    def scoped_tools(self):
        if self.has_hub:
            yield from self.hub_tools()
            if self.context_shares.received(self.project):
                aliases = (
                    "shared project wiki context search 프로젝트 연동 공유 위키 문맥 검색",
                    "shared project wiki context read 공유 위키 문서 읽기",
                )
                yield from zip(context_tools(), aliases, strict=True)
        if self.has_runtime:
            for tool, aliases in self.runtime_tools():
                if tool["name"] not in HIDDEN_TOOLS.get():
                    yield tool, aliases

    def hub_tools(self):
        yield (
            project_setup.descriptor(with_runtime=self.has_runtime),
            "프로젝트 등록 첫 실행 개발 서버 실행 명령 비용 승인 project setup",
        )
        yield updates.descriptor(), "자체 버전 최신 upgrade release"
        yield (
            environment.descriptor(with_runtime=self.has_runtime),
            "dotenv .env local environment variables 환경변수 개발 환경 준비",
        )
        yield (
            secret_manager.descriptor(),
            "secret manager api key access key password 액세스 키 비밀번호 공용 키 HTTPS 접근 확인",
        )

    def runtime_tools(self):
        yield from workspace_modules.catalog(self.workspace, self.project, with_hub=self.has_hub)
        yield (
            workspace_settings.descriptor(self.project),
            "workspace configure 실행 구성 등록 자원 한도 정책 일시 중지",
        )

        if self.workspace.enabled(self.project):
            can_submit = self.has_hub or bool(
                workspace_settings.request(self.workspace, self.project, {})["presets"]
            )
            aliases = (
                "workspace capacity 자원 예산 작업 상태",
                "workspace start development test 환경 시작 테스트 실행",
                "workspace stop cancel 환경 중지 작업 취소",
                "workspace volume storage disk 프로젝트 볼륨 디스크 용량",
            )
            for index, pair in enumerate(
                zip(descriptors(with_hub=self.has_hub), aliases, strict=True)
            ):
                if index != 1 or can_submit:
                    yield pair
        elif self.workspace.has_volume_directory(self.project):
            yield list(descriptors())[3], "workspace volume storage disk 프로젝트 볼륨 디스크 용량"

    def supports_skill_install(self):
        return self.has_hub and (
            "skills" in self.components or self.skill_manager.has_source_or_installation()
        )

    def bundled_guides(self):
        return {item["name"]: item["files"] for item in self.skills.list() if item.get("bundled")}

    def guide_routes(self):
        files = self.bundled_guides()
        routes = ""
        if "references/documentation-testing.md" in files.get("engineering-playbook", ()):
            routes += (
                "For docs vs notes read engineering-playbook with "
                "hub_read_skill(path='references/documentation-testing.md'). "
            )
        if "references/toolkits-media.md" in files.get("development-workflows", ()):
            routes += (
                "For video or subtitles search media and read "
                "development-workflows/references/toolkits-media.md. "
            )
        if "development-workflows" in files:
            routes += "For design decisions or session handoff search development-workflows. "
        return routes

    def server_info(self):
        if self.has_hub and self.has_runtime:
            return INFO
        return {
            **INFO,
            "description": (
                "Local skill catalog and MCP connections."
                if self.has_hub
                else "Local development jobs, services and resource scheduling."
            ),
        }

    def session_instructions(self, context=None):
        context = context or {}
        remote = context.get("http")
        readonly = context.get("owner") == "http-local"
        actions = {tool["name"] for tool, _ in self.runtime_tools()} if self.has_runtime else set()
        can_start = not readonly and WORKSPACE_TOOLS[1] in actions
        lease = (
            "공유 DB 임대는 hub_workspace_capacity({}) → "
            "hub_infra_lease(action=acquire,service,revision)만 직접 호출.\n"
            if not readonly and workspace_modules.LEASE in actions
            else ""
        )
        connection = (
            execution.connection_required()["instructions"]
            if readonly and self.has_runtime and self.project
            else ""
        )
        if not self.has_hub:
            panel = (
                "New folder? Ask the owner to register it in the "
                "local dashboard and reconnect in its profile. "
                if remote
                else "New folder? Use hub_open_settings(view='projects') "
                "then reconnect in its profile. "
            )
            return RUNTIME_GUIDE + panel + lease + (RUNTIME_RUN if can_start else connection)
        compact = self.catalog_preferences.get()["exposure"] == "compact"
        instructions = (
            (
                "이미 등록한 프로젝트의 환경·통합 검사 실행은 hub_workspace_capacity({})부터. "
                "One hub_workspace_submit for the entire preset. Never register again. "
                if can_start
                else ""
            )
            + (COMPACT_ROUTE if compact else SETUP_ROUTE)
            + (WORKSPACE_ROUTES if can_start else connection)
            + ROUTES
            + lease
            + (
                "Use listed tools directly. For hidden tools such as hub_secret "
                "and hub_environment call hub_call(name,arguments) with known inputs. "
                if compact
                else ""
            )
            + (WORKSPACE_INSTRUCTIONS if can_start and not compact else "")
            + (COMPACT_GUIDE if compact else HUB_INSTRUCTIONS)
            + (SKILL_INSTALL_HINT if self.supports_skill_install() else "")
            + ((COMPACT_WORKSPACE if compact else WORKSPACE_GUIDE) if self.has_runtime else "")
            + self.guide_routes()
        )
        try:
            info = self.updates.read()
            if info.get("mode") == "notify" and info.get("status") == "available":
                instructions += (
                    " A Hub update is available. Mention once when relevant; wait for a request."
                )
        except (OSError, ValueError, RpcError):
            pass
        if self.context_shares.received(self.project):
            instructions += CONTEXT_INSTRUCTIONS
        return instructions

    def catalog_documents(self, keyword=""):
        documents = []
        for skill in self.skills.list():
            name = skill["name"]
            documents.append(
                Document(
                    {"kind": "skill", **skill},
                    {
                        "name": name,
                        "aliases": skill_search_aliases(name, skill.get("source"))
                        if skill.get("bundled")
                        else name,
                        "description": skill["description"],
                        "server": "",
                        "parameters": "",
                    },
                )
            )

        def add_local_tool(tool, keywords=""):
            aliases = TOOL_SEARCH_ALIASES.get(tool["name"], ())
            documents.append(
                Document(
                    {"kind": "tool", "server": "joongi-hub", **tool},
                    {
                        "name": tool["name"],
                        "aliases": " ".join((keywords, *aliases)).strip(),
                        "description": tool["description"],
                        "server": "joongi-hub",
                        "parameters": parameter_text(tool["inputSchema"]),
                    },
                    aliases=aliases,
                )
            )

        # An explicit alias can locate a directly exposed tool without listing it twice.
        requested = {
            key
            for key, names in TOOL_SEARCH_ALIASES.items()
            if keyword and any(keyword == clean(alias).casefold() for alias in names)
        }
        compact = self.catalog_preferences.get()["exposure"] == "compact"
        if compact or requested:
            for tool in self.builtin_tools():
                if tool["name"] in requested or (compact and tool["name"] not in CORE_TOOLS):
                    add_local_tool(tool)
        for tool, keywords in self.scoped_tools():
            add_local_tool(tool, keywords)
        for config in self.registered():
            if not self.catalog_server_enabled(config):
                continue
            client = self.clients.get(config["id"])
            status = self.health.get(config["id"], {}).get("status", "disconnected")
            value = {
                "kind": "server",
                "name": config["id"],
                "server": config["id"],
                "description": config["name"] + " · " + config["transport"],
                "status": status,
                "enabled": config["enabled"],
                "next_tool": "hub_connect" if config["enabled"] else None,
            }
            # Registration metadata only: do not expose env/headers/auth/URL
            # secrets, initialize a server, or discover its tools during search.
            documents.append(
                Document(
                    value,
                    {
                        "name": config["id"],
                        "aliases": config["name"],
                        "description": value["description"],
                        "server": config["id"],
                        "parameters": "",
                    },
                )
            )
            if not config["enabled"] or not client:
                continue
            for entry in client.skill_entries:
                if not self.remote_skill_enabled(config["id"], entry):
                    continue
                frontmatter = entry.get("frontmatter", {})
                name = frontmatter.get("name", "")
                description = frontmatter.get("description", "")
                value = {
                    "kind": "skill",
                    "name": config["id"] + "__" + name,
                    "description": description,
                    "server": config["id"],
                    "uri": resource_uri(config["id"], entry["uri"]),
                    "files": list(skill_resources(entry)),
                }
                documents.append(
                    Document(
                        value,
                        {
                            "name": value["name"],
                            "aliases": name,
                            "description": description,
                            "server": config["id"] + " " + config["name"],
                            "parameters": "",
                        },
                    )
                )
            for tool in client.tools:
                if not model_visible(tool):
                    continue
                value = {
                    "kind": "tool",
                    "name": config["id"] + "__" + tool["name"],
                    "description": tool.get("description", ""),
                    "server": config["id"],
                    "inputSchema": tool.get("inputSchema", {}),
                }
                documents.append(
                    Document(
                        value,
                        {
                            "name": value["name"],
                            "aliases": tool["name"],
                            "description": value["description"],
                            "server": config["id"] + " " + config["name"],
                            "parameters": parameter_text(value["inputSchema"]),
                        },
                    )
                )
        return documents

    def _catalog_visibility(self, config, skill=None):
        selection = self.catalog_preferences.snapshot()
        common = self.root_hub.catalog_preferences.snapshot() if config.get("inherited") else None

        def decide(kind, name):
            inherited = common.categories(kind, name) if common else None
            categories = selection.categories(kind, name, inherited=inherited)
            visible = selection.allows(kind, name, categories=categories)
            if common:
                visible = visible and common.allows(kind, name, categories=inherited)
            return categories, visible

        server = config["id"]
        categories, enabled = decide("server", server)
        if skill is None:
            return categories, enabled
        categories, visible = decide("skill", skill)
        if not enabled or not visible or not config.get("enabled"):
            return categories, False
        if self.project and skill in self.project["common_skills"]:
            return categories, False
        if any(source["id"] == server for source in selection.value["sources"]):
            if skill in self.skills._items(selection):
                return categories, False
        return categories, True

    def catalog_server_enabled(self, config):
        return self._catalog_visibility(config)[1]

    def remote_skill_enabled(self, server, entry):
        config = next((item for item in self.registry.list() if item["id"] == server), None)
        if config is None:
            return False
        name = server + "__" + entry.get("frontmatter", {}).get("name", "")
        return self._catalog_visibility(config, name)[1]

    def catalog_settings(self, *, owner=True):
        settings = self.catalog_preferences.get()
        revision = self.catalog_preferences.revision(settings)
        if not owner:
            settings = copy.deepcopy(settings)
            for source in settings["sources"]:
                source.pop("path", None)
        configs = self.registered()
        warnings = []
        skills = self.skills.inventory(warnings)
        local_names = {skill["name"] for skill in skills}
        by_id = {config["id"]: config for config in configs}
        for server_id, client in list(self.clients.items()):
            if server_id not in by_id:
                continue
            for entry in client.skill_entries:
                identity = server_id + "__" + entry.get("frontmatter", {}).get("name", "")
                if identity in local_names or (
                    self.project and identity in self.project["common_skills"]
                ):
                    warnings.append(
                        f"{identity} 이름이 겹쳐 로컬 스킬을 우선합니다. "
                        "MCP ID나 출처 ID를 바꾸세요."
                    )
                    continue
                categories, enabled = self._catalog_visibility(by_id[server_id], identity)
                skills.append(
                    {
                        "name": identity,
                        "server": server_id,
                        "description": entry.get("frontmatter", {}).get("description", ""),
                        "source": "mcp:" + server_id,
                        "categories": categories,
                        "search_enabled": enabled,
                    }
                )
        servers = []
        for item in configs:
            categories, enabled = self._catalog_visibility(item)
            servers.append(
                {
                    "id": item["id"],
                    "name": item["name"],
                    "categories": categories,
                    "search_enabled": enabled,
                }
            )
        if not owner:
            return {
                "settings": settings,
                "revision": revision,
                "categories": list(CATEGORIES),
                "counts": {"skills": len(skills), "servers": len(servers)},
                "cache": self.search_cache.status(),
                "profile": self.profile_id,
                "native_installation": "Independent; use an installation plan",
            }
        return {
            "settings": settings,
            "revision": revision,
            "categories": list(CATEGORIES),
            "inventory": {
                "skills": skills,
                "servers": servers,
                "warnings": warnings,
                "bundled_root": self.common_skills.bundled,
            },
            "cache": self.search_cache.status(),
            "profile": self.profile_id,
            "native_installation": "Independent of catalog selection; use an installation plan",
        }

    def configure_catalog(self, patch=None, *, reset=False, revision=None, merge_sources=False):
        with self.registration_lock():
            if not reset and isinstance(patch, dict) and isinstance(patch.get("sources"), list):
                server_ids = {item["id"] for item in self.registry.list()}
                if any(
                    isinstance(source, dict) and source.get("id") in server_ids
                    for source in patch["sources"]
                ):
                    raise RpcError(
                        -32602, "Local skill source ID conflicts with a registered MCP ID"
                    )
            value = (
                self.catalog_preferences.reset(revision=revision)
                if reset
                else self.catalog_preferences.update(
                    patch, revision=revision, merge_sources=merge_sources
                )
            )
        self.search_cache.clear()
        return {
            "settings": value,
            "revision": self.catalog_preferences.revision(value),
            "profile": self.profile_id,
            "reconnect_required_for_native_tools": True,
        }

    def catalog_item(self, kind, name):
        started = time.monotonic()
        identity, outcome = "unavailable", "error"
        try:
            result = self._catalog_item(kind, name)
            identity, outcome = result["name"], "success"
            return result
        finally:
            self.record_usage("detail", identity, outcome, (time.monotonic() - started) * 1000)

    def _catalog_item(self, kind, name):
        if (
            not isinstance(kind, str)
            or kind not in {"skill", "server", "tool"}
            or not isinstance(name, str)
        ):
            raise RpcError(-32602, "Choose an exact skill/server/tool name")
        if kind == "tool" and name.startswith("hub_") and "__" not in name:
            item = next(self.named_hub_tools(name), None)
            if not item:
                raise RpcError(-32602, "Hub tool is unavailable in this profile")
            return item
        candidates = [
            document.value
            for document in self.catalog_documents()
            if document.value["kind"] == kind and document.value["name"] == name
        ]
        if len(candidates) != 1:
            raise RpcError(-32602, "Catalog item is unavailable or ambiguous in this profile")
        item = candidates[0]
        if kind == "tool":
            if (
                (
                    name.startswith("hub_")
                    and item["server"] == "joongi-hub"
                    and "inputSchema" in item
                )
                or name in workspace_modules.TOOLS
                or name in WORKSPACE_TOOLS
                or name in CONTEXT_TOOLS
                or name == workspace_settings.TOOL
            ):
                return item
            server = item["server"]
            original_name = name[len(server) + 2 :]
            original = next(
                tool for tool in self.clients[server].tools if tool["name"] == original_name
            )
            return {
                "kind": kind,
                "server": server,
                **proxy_output(
                    rewrite_resources({**original, "name": name}, server),
                    self.clients[server].config,
                    original_name,
                ),
            }
        return copy.deepcopy(item)

    def record_usage(self, kind, name, outcome, duration_ms):
        try:
            self.usage_stats.record(
                kind,
                name,
                outcome,
                duration_ms,
                enabled=self.catalog_preferences.get()["usage_enabled"],
            )
        except (RpcError, OSError):
            # Optional diagnostics must never change the outcome of an actual call.
            pass

    def builtin_tools(self):
        tools = [
            {
                "name": "hub_search",
                "annotations": {"readOnlyHint": True},
                "description": (
                    "For guidance start with kind=local_skill, including docs and notes. "
                    "Results are summaries. Before answering from a guide, call hub_read_skill "
                    "with its reference path to verify guidance and original links. "
                    "Ask before inferring an external source. "
                    "Find guides and recommended tools (video, subtitles, 3D, design "
                    "decisions, session handoff) or search this profile's skill, "
                    "server, and connected tool catalog by short "
                    "keywords or identifiers. Search never starts servers. Use hub_connect for "
                    "disconnected servers. "
                    "Inspect tool schemas with hub_get_item, then use hub_call. "
                    "Try another term or its English equivalent if needed. "
                    "mode=literal uses fixed strings; mode=regex requires ripgrep (rg)."
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "query": {"type": "string", "maxLength": 1000},
                        "mode": {
                            "type": "string",
                            "enum": ["keyword", "literal", "regex"],
                            "default": "keyword",
                        },
                        "match": {"type": "string", "enum": ["any", "all"], "default": "any"},
                        "limit": {
                            "type": "integer",
                            "minimum": 1,
                            "maximum": 100,
                            "default": DEFAULT_LIMIT,
                        },
                        "detail": {
                            "type": "string",
                            "enum": ["summary", "full"],
                            "default": DEFAULT_DETAIL,
                        },
                        "kind": {
                            "type": "string",
                            "enum": ["all", "skill", "local_skill", "tool", "server"],
                            "default": "all",
                        },
                        "server": {"type": "string", "maxLength": 48},
                    },
                    "required": ["query"],
                    "additionalProperties": False,
                },
            },
            {
                "name": "hub_read_skill",
                "annotations": {"readOnlyHint": True},
                "description": (
                    "Read a guide or reference by exact name and path. Only use server__skill "
                    "for a requested remote source. Use actual paths from the skill index."
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "name": {"type": "string"},
                        "path": {"type": "string", "default": "SKILL.md"},
                    },
                    "required": ["name"],
                    "additionalProperties": False,
                },
            },
            {
                "name": "hub_status",
                "annotations": {"readOnlyHint": True},
                "description": "등록 수·임시 저장소 경고·백업 유무를 확인합니다. "
                "절대 경로는 로컬 관리 화면에서 확인하세요.",
                "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
            },
            {
                "name": "hub_list_servers",
                "annotations": {"readOnlyHint": True},
                "description": (
                    "MCP servers only. Check whether a service such as Notion is registered "
                    "or connected. No login or connection is started."
                    + (
                        " For local services and Compose/k3s presets use hub_workspace_capacity."
                        if self.has_runtime
                        else ""
                    )
                ),
                "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
            },
            {
                "name": "hub_read_resource",
                "description": "Read a selected skill/resource URI returned by "
                "hub_search or resources/list, preserving its origin.",
                "inputSchema": {
                    "type": "object",
                    "properties": {"uri": {"type": "string"}},
                    "required": ["uri"],
                    "additionalProperties": False,
                },
            },
            {
                "name": "hub_connect",
                "execution": {"taskSupport": "forbidden"},
                "description": "Connect a registered server and discover its tools. "
                "For status use hub_list_servers. To register a NEW public HTTPS MCP only, "
                "supply server (new ID), url and optional auth type. No credentials. "
                "Registration needs owner approval. Login and connection are separate.",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "server": {"type": "string"},
                        "url": {"type": "string", "maxLength": 512},
                        "auth": {"type": "string", "enum": list(owner_reviews.AUTH)},
                    },
                    "required": ["server"],
                    "additionalProperties": False,
                },
            },
            {
                "name": "hub_call",
                "description": "Use the exact discovered name: hub_... for Hub, "
                "server__tool only for external actions. Never set name to hub_call. "
                "Trusted reads can run automatically. Writes or unknown risks may need approval. "
                "Ask first if the intended source is unclear.",
                "inputSchema": {
                    "type": "object",
                    "properties": {"name": {"type": "string"}, "arguments": {"type": "object"}},
                    "required": ["name"],
                    "additionalProperties": False,
                },
            },
        ]
        tools.extend(
            [
                {
                    "name": "hub_skills_status",
                    "annotations": {"readOnlyHint": True},
                    "description": "현재 범위의 스킬 설치·버전 고정·수정 상태를 조회합니다.",
                    "inputSchema": {
                        "type": "object",
                        "properties": {},
                        "additionalProperties": False,
                    },
                },
                {
                    "name": "hub_skills_plan",
                    "execution": {"taskSupport": "forbidden"},
                    "description": (
                        "스킬 설치·업데이트·제거·고정 계획을 만듭니다. "
                        "현재 연결 범위에만 적용합니다. 설치할 때는 agents와 names만 지정하세요. "
                        "예: Codex에만 설치할 때 agents=['codex']. root와 path는 생략하세요."
                    ),
                    "inputSchema": {
                        "type": "object",
                        "properties": {
                            "operation": {
                                "type": "string",
                                "enum": ["install", "update", "remove", "pin", "unpin"],
                            },
                            "names": {"type": "array", "items": {"type": "string"}},
                            "agents": {
                                "type": "array",
                                "items": {"type": "string"},
                                "description": 'Requested agents only, e.g. ["codex"].',
                            },
                            "refresh": {"type": "boolean"},
                        },
                        "required": ["names", "agents"],
                        "additionalProperties": False,
                    },
                },
                {
                    "name": "hub_skills_apply",
                    "execution": {"taskSupport": "forbidden"},
                    "description": (
                        "같은 세션에서 만든 스킬 계획을 사용자에게 제안합니다. "
                        "승인하면 한 번만 적용합니다. 대기 중에는 hub_approval_status로 확인하세요."
                    ),
                    "annotations": {"readOnlyHint": False, "destructiveHint": True},
                    "inputSchema": {
                        "type": "object",
                        "properties": {
                            "plan_id": {
                                "type": "string",
                                "pattern": "^[a-f0-9]{40}$",
                                "description": "Copy arguments.plan_id from hub_skills_plan.",
                            }
                        },
                        "required": ["plan_id"],
                        "additionalProperties": False,
                    },
                },
                {
                    "name": "hub_auth_status",
                    "annotations": {"readOnlyHint": True},
                    "description": (
                        "연결된 MCP의 인증 상태를 비밀값 없이 조회합니다. "
                        "login_required이면 hub_auth_start를 호출하세요."
                    ),
                    "inputSchema": {
                        "type": "object",
                        "properties": {"server": {"type": "string"}},
                        "additionalProperties": False,
                    },
                },
            ]
        )
        tools.extend(
            [
                {
                    "name": "hub_auth_start",
                    "description": (
                        "Start upstream OAuth/device login without the control panel. "
                        "Show the returned url to the user for browser approval, "
                        "then hub_auth_poll and hub_connect. Never ask for tokens."
                    ),
                    "annotations": {
                        "readOnlyHint": False,
                        "destructiveHint": False,
                        "openWorldHint": True,
                    },
                    "inputSchema": {
                        "type": "object",
                        "properties": {"server": {"type": "string"}},
                        "required": ["server"],
                        "additionalProperties": False,
                    },
                },
                {
                    "name": "hub_auth_poll",
                    "description": (
                        "Check agent-started OAuth login or poll device authorization. "
                        "Returns status, never access/refresh tokens. "
                        "Retry hub_connect after authenticated."
                    ),
                    "annotations": {"readOnlyHint": False, "destructiveHint": False},
                    "inputSchema": {
                        "type": "object",
                        "properties": {
                            "server": {"type": "string"},
                            "login_id": {"type": "string"},
                        },
                        "required": ["server"],
                        "additionalProperties": False,
                    },
                },
            ]
        )
        for name, description in (
            (
                "hub_approval_request",
                "Only if the user asks to reopen a pending tool, skill or registration review. "
                "Confirm the source before "
                "opening browser review for a pending approval_id. "
                "Only a local stdio connection can open it. Never approves a call itself. "
                "Ask the user to review the browser, then hub_approval_status; "
                "retry a synchronous call only after approved. "
                "Tasks resume automatically. Poll tasks/get.",
            ),
            (
                "hub_approval_status",
                "도구 호출·스킬 변경·MCP 등록 승인 확인. 격리 앱은 hub_environment(action=status). "
                "Use the 40-character approval_id. Applied or registered means finished. "
                "Never print receipts. "
                "Use wait_seconds=20 to wait for the user decision without repeated polling. "
                "No approval capability is returned. Do not retry a denied call.",
            ),
        ):
            tools.append(
                {
                    "name": name,
                    "description": description,
                    "execution": {"taskSupport": "forbidden"},
                    "annotations": {
                        "readOnlyHint": name.endswith("status"),
                        "destructiveHint": False,
                        "openWorldHint": False,
                    },
                    "inputSchema": {
                        "type": "object",
                        "properties": {
                            "approval_id": {"type": "string", "minLength": 40, "maxLength": 40},
                            **(
                                {
                                    "wait_seconds": {
                                        "type": "number",
                                        "minimum": 0,
                                        "maximum": 20,
                                        "default": 0,
                                    }
                                }
                                if name == "hub_approval_status"
                                else {}
                            ),
                        },
                        "required": ["approval_id"],
                        "additionalProperties": False,
                    },
                }
            )
        tools.append(
            {
                "name": "hub_open_settings",
                "description": "Open Hub settings in the local owner's browser. "
                "Local stdio or bridge only. Temporary by default. Reuse running settings UI. "
                "Use persistent only on explicit request. To reopen this session's pending "
                "key or environment requests, use view=secrets in temporary mode. "
                "Use view=projects for pending project setup. No URL or token is returned.",
                "execution": {"taskSupport": "forbidden"},
                "annotations": {"readOnlyHint": False, "destructiveHint": False},
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "mode": {
                            "type": "string",
                            "enum": ["temporary", "persistent"],
                            "default": "temporary",
                        },
                        "view": {
                            "type": "string",
                            "enum": ["settings", "secrets", "projects"]
                            + (["workspace"] if self.has_runtime else []),
                            "default": "settings",
                        },
                    },
                    "additionalProperties": False,
                },
            }
        )
        tools.extend(
            [
                {
                    "name": "hub_get_item",
                    "description": "Stage 2: read one exact catalog item and its "
                    "original schema before invocation. Does not connect or execute a server.",
                    "annotations": {"readOnlyHint": True},
                    "inputSchema": {
                        "type": "object",
                        "properties": {
                            "kind": {"type": "string", "enum": ["skill", "server", "tool"]},
                            "name": {"type": "string"},
                        },
                        "required": ["kind", "name"],
                        "additionalProperties": False,
                    },
                },
                {
                    "name": "hub_catalog_status",
                    "description": "Read catalog source/group selections "
                    "without private source paths. Catalog preferences are not OS access controls.",
                    "annotations": {"readOnlyHint": True},
                    "inputSchema": {
                        "type": "object",
                        "properties": {},
                        "additionalProperties": False,
                    },
                },
                {
                    "name": "hub_catalog_configure",
                    "description": "Change search settings when asked. Read hub_catalog_status "
                    "first and pass revision. patch.sources merges by id (path only for new "
                    "folders). patch.remove_sources deletes IDs. Local owner only. "
                    "Does not modify installed copies.",
                    "execution": {"taskSupport": "forbidden"},
                    "inputSchema": {
                        "type": "object",
                        "properties": {
                            "revision": {"type": "string"},
                            "patch": {
                                "type": "object",
                                "properties": {
                                    "exposure": {"enum": ["search-first", "compact", "all-native"]},
                                    "disabled": {
                                        "type": "object",
                                        "description": "Replace specified lists only.",
                                    },
                                    "usage_enabled": {"type": "boolean"},
                                    "category_overrides": {"type": "object"},
                                    "sources": {
                                        "type": "array",
                                        "items": {
                                            "type": "object",
                                            "required": ["id"],
                                            "properties": {
                                                "id": {"type": "string"},
                                                "name": {"type": "string"},
                                                "path": {"type": "string"},
                                                "enabled": {"type": "boolean"},
                                                "category": {"enum": [*CATEGORIES, None]},
                                            },
                                            "additionalProperties": False,
                                        },
                                    },
                                    "remove_sources": {
                                        "type": "array",
                                        "items": {"type": "string"},
                                    },
                                },
                                "additionalProperties": False,
                            },
                        },
                        "required": ["patch"],
                        "additionalProperties": False,
                    },
                },
                {
                    "name": "hub_catalog_reset",
                    "description": "Reset this profile's catalog preferences "
                    "at the user's request. Does not delete skill files, "
                    "credentials or usage data. "
                    "Local stdio owner only.",
                    "execution": {"taskSupport": "forbidden"},
                    "inputSchema": {
                        "type": "object",
                        "properties": {"revision": {"type": "string"}},
                        "additionalProperties": False,
                    },
                },
                {
                    "name": "hub_catalog_usage",
                    "description": "Read local opt-in aggregate counters. "
                    "No query, arguments, payloads or tokens are stored.",
                    "annotations": {"readOnlyHint": True},
                    "inputSchema": {
                        "type": "object",
                        "properties": {},
                        "additionalProperties": False,
                    },
                },
                {
                    "name": "hub_catalog_usage_reset",
                    "description": "Delete local aggregate counters. "
                    "Local stdio owner only; does not change catalog preferences.",
                    "execution": {"taskSupport": "forbidden"},
                    "inputSchema": {
                        "type": "object",
                        "properties": {},
                        "additionalProperties": False,
                    },
                },
            ]
        )
        if self.has_hub and "building-procedural-3d" in self.bundled_guides():
            tools.append(copy.deepcopy(SCULPT_TOOL))
        if not self.has_hub:
            panel = next(tool for tool in tools if tool["name"] == "hub_open_settings")
            panel["description"] = (
                "Open local workspace settings, or view=projects to register a folder. "
                "Local stdio only. Use persistent only when asked."
            )
            panel["inputSchema"]["properties"]["view"]["enum"] = [
                "settings",
                "projects",
                "workspace",
            ]
            return [panel] if panel["name"] not in HIDDEN_TOOLS.get() else []
        if not self.supports_skill_install():
            tools = [t for t in tools if t["name"] not in {"hub_skills_plan", "hub_skills_apply"}]
        # Forwarded reads, login polling and plans can have side effects.
        for tool in tools:
            tool.setdefault("annotations", {"readOnlyHint": tool["name"] == "hub_3d_review"})
        return [t for t in tools if t["name"] not in HIDDEN_TOOLS.get()]

    def tools(self):
        if not self.has_hub:
            return self.builtin_tools() + [tool for tool, _ in self.scoped_tools()]
        self.registered()
        mode = self.catalog_preferences.get()["exposure"]
        compact = mode == "compact"
        tools = [tool for tool in self.builtin_tools() if not compact or tool["name"] in CORE_TOOLS]
        expose_all = mode == "all-native"
        for server_id, client in list(self.clients.items()):
            if client.version and self.catalog_server_enabled(client.config):
                for tool in client.tools:
                    is_task = tool.get("execution", {}).get("taskSupport") in {
                        "optional",
                        "required",
                    }
                    if not (expose_all or app_resource_uri(tool) or is_task):
                        continue
                    tools.append(
                        proxy_output(
                            rewrite_resources(
                                {**tool, "name": server_id + "__" + tool["name"]}, server_id
                            ),
                            client.config,
                            tool["name"],
                        )
                    )
        # App SDK calls use their original server tool names. App-only aliases
        # preserve that contract when the name identifies exactly one upstream.
        for server_id, client in list(self.clients.items()):
            has_app = any(app_resource_uri(tool) for tool in client.tools)
            if not client.version or not has_app or not self.catalog_server_enabled(client.config):
                continue
            for tool in client.tools:
                matches = self.alias_matches(tool["name"], refresh=False)
                namespaced = server_id + "__" + tool["name"]
                if not any(candidate["name"] == namespaced for candidate in tools):
                    scoped = proxy_output(
                        rewrite_resources({**tool, "name": namespaced}, server_id),
                        client.config,
                        tool["name"],
                    )
                    scoped.setdefault("_meta", {}).setdefault("ui", {})["visibility"] = ["app"]
                    tools.append(scoped)
                if len(matches) == 1 and not tool["name"].startswith("hub_"):
                    alias = proxy_output(
                        rewrite_resources(tool, server_id), client.config, tool["name"]
                    )
                    alias.setdefault("_meta", {}).setdefault("ui", {})["visibility"] = ["app"]
                    tools.append(alias)
        tools.extend(
            tool for tool, _ in self.scoped_tools() if not compact or tool["name"] in CORE_TOOLS
        )
        return tools

    def alias_matches(self, name, *, refresh=True):
        if refresh:
            self.registered()
        return [
            (server_id, tool)
            for server_id, client in list(self.clients.items())
            if client.version and self.catalog_server_enabled(client.config)
            for tool in client.tools
            if tool.get("name") == name
        ]

    def ensure_task_active(self, task_id):
        if not self.task_active(task_id):
            raise RpcError(-32000, "Task is no longer active")

    def task_active(self, task_id):
        return not self.closing and (
            not task_id or self.tasks.get(task_id)["status"] in {"working", "input_required"}
        )

    def connection_epoch(self, client):
        return self.auth.consent_epoch(client.config), getattr(client, "transport", None)

    def authorization_target(self, client, transport):
        # A reconnect cannot inherit a previous process's or project's approvals.
        key = client.config["id"]
        with self.lock:
            active = self.connection_bindings.get(key)
            if not active or active[0] is not client or active[1] is not transport:
                active = (client, transport, secrets.token_hex(16))
                self.connection_bindings[key] = active
        return (execution.binding(self), active[2])

    def bound_request(self, client, connection, method, params):
        if method in ("tools/call", "tasks/update"):
            execution.allowed(self.state_dir)
        epoch, transport = connection
        if (
            self.client(client.config["id"]) is not client
            or self.auth.consent_epoch(client.config) != epoch
        ):
            raise RpcError(-32040, "연결 또는 인증이 바뀌었습니다. 작업을 다시 시작하세요.")
        with getattr(client, "lock", nullcontext()), self.auth.guard_consent(client.config, epoch):
            if getattr(client, "transport", None) is not transport:
                raise RpcError(-32040, "서버가 다시 연결됐습니다. 이전 작업을 다시 시작하세요.")
            return client.request(method, params)

    def require_component(self, name, arguments):
        target = arguments.get("name") if name == "hub_call" else name
        if not isinstance(target, str):
            raise RpcError(-32602, "Invalid target tool")
        runtime = target in WORKSPACE_NAMES
        if (
            runtime
            and not self.has_runtime
            or not self.has_hub
            and (name == "hub_call" or not runtime and name != "hub_open_settings")
        ):
            raise RpcError(-32601, "This tool is not part of the installed components.")

    def invoke(
        self,
        name,
        arguments,
        cancel_event=None,
        local_task_id=None,
        input_responses=None,
        request_state=None,
        local_owner=False,
        app_call=False,
        expected_approval=None,
        expected_connection=None,
        actor=None,
    ):
        started = time.monotonic()
        outcome = "success"
        try:
            return self._invoke(
                name,
                arguments,
                cancel_event,
                local_task_id,
                input_responses,
                request_state,
                local_owner,
                app_call,
                expected_approval,
                expected_connection,
                actor,
            )
        except Exception as exc:
            outcome = "approval_required" if getattr(exc, "consent_required", False) else "error"
            raise
        finally:
            if isinstance(name, str):
                if "__" in name:
                    server, original = name.split("__", 1)
                    client = self.clients.get(server)
                    known = client and any(tool.get("name") == original for tool in client.tools)
                    self.record_usage(
                        "tool",
                        name if known else "unavailable",
                        outcome,
                        (time.monotonic() - started) * 1000,
                    )

    def _invoke(
        self,
        name,
        arguments,
        cancel_event=None,
        local_task_id=None,
        input_responses=None,
        request_state=None,
        local_owner=False,
        app_call=False,
        expected_approval=None,
        expected_connection=None,
        actor=None,
    ):
        if not isinstance(name, str) or not isinstance(arguments, dict):
            raise RpcError(-32602, "Tool name and arguments must be a string and object")
        self.require_component(name, arguments)
        if actor == "http-local" and name in SESSION_TOOLS:
            raise RpcError(
                -32043,
                "작업 실행·중지·임대에는 요청자를 구분할 수 있는 연결이 필요합니다.",
                execution.connection_required(),
            )
        if (name in workspace_modules.TOOLS or name in WORKSPACE_TOOLS) and (
            execution.session(actor) and not workspace_sessions.current.get()
        ):
            with self.lock:
                session = self.actor_sessions.setdefault(
                    actor, workspace_sessions.Session(self.workspace, remote=True)
                )
            token = workspace_sessions.current.set(session)
            try:
                return self._invoke(
                    name,
                    arguments,
                    cancel_event,
                    local_task_id,
                    input_responses,
                    request_state,
                    local_owner,
                    app_call,
                    expected_approval,
                    expected_connection,
                    actor,
                )
            finally:
                workspace_sessions.current.reset(token)
        if name in workspace_modules.TOOLS:
            if name == workspace_modules.PLAN or (
                name == workspace_modules.LEASE and arguments.get("action") != "release"
            ):
                execution.allowed(self.state_dir)
            return text_result(
                workspace_modules.invoke(self.workspace, self.project, name, arguments, actor=actor)
            )
        if name == workspace_settings.TOOL:
            return text_result(workspace_settings.request(self.workspace, self.project, arguments))
        if name in WORKSPACE_TOOLS:
            return text_result(
                self.workspace.invoke(
                    self.project,
                    name,
                    arguments,
                    task_id=local_task_id,
                    actor=actor,
                    active=self.task_active if local_task_id else None,
                )
            )
        if name in CONTEXT_TOOLS:
            return text_result(self.context_shares.invoke(self.project, name, arguments))
        if name == "hub_get_item":
            if set(arguments) != {"kind", "name"}:
                raise RpcError(-32602, "Choose kind and exact name")
            return text_result(self.catalog_item(**arguments))
        if name == "hub_catalog_status":
            if arguments:
                raise RpcError(-32602, "Catalog status takes no arguments")
            return text_result(self.catalog_settings(owner=False))
        if name in {"hub_catalog_configure", "hub_catalog_reset", "hub_catalog_usage_reset"}:
            if not local_owner:
                raise RpcError(
                    -32043, "Catalog changes require the local stdio owner or management UI"
                )
            if "revision" in arguments and not isinstance(arguments["revision"], str):
                raise RpcError(-32602, "Use revision from hub_catalog_status")
            revision = arguments.get("revision")
            if name == "hub_catalog_configure":
                if "patch" not in arguments or set(arguments) - {"patch", "revision"}:
                    raise RpcError(-32602, "Provide a catalog settings patch")
                self.configure_catalog(arguments["patch"], revision=revision, merge_sources=True)
                return text_result(self.catalog_settings(owner=False))
            if name == "hub_catalog_reset" and not set(arguments) - {"revision"}:
                self.configure_catalog(reset=True, revision=revision)
                return text_result(self.catalog_settings(owner=False))
            if arguments:
                raise RpcError(-32602, "Unexpected reset arguments")
            self.usage_stats.reset()
            return text_result({"reset": True})
        if name == "hub_catalog_usage":
            if arguments:
                raise RpcError(-32602, "Usage status takes no arguments")
            return text_result(
                self.usage_stats.snapshot(enabled=self.catalog_preferences.get()["usage_enabled"])
            )
        if name == "hub_open_settings":
            if not execution.interactive(self):
                return text_result(
                    {"status": "deferred", "browser_opened": False, "next": execution.HOLD}
                )
            if not local_owner:
                raise RpcError(-32043, "설정 창은 로컬 stdio 연결에서만 열 수 있습니다.")
            if set(arguments) - {"mode", "view"}:
                raise RpcError(-32602, "설정 화면에는 mode와 view만 지정하세요.")
            view = arguments.get("view")
            if (
                view == "secrets"
                and not self.has_hub
                or view == "workspace"
                and not self.has_runtime
            ):
                raise RpcError(-32602, "This view is unavailable.")
            return text_result(self.agent_panels.open(self.profile_id, **arguments))
        if name in {"hub_approval_request", "hub_approval_status"}:
            allowed = (
                {"approval_id", "wait_seconds"} if name.endswith("status") else {"approval_id"}
            )
            if "approval_id" not in arguments or set(arguments) - allowed:
                raise RpcError(-32602, "승인 조회 필드를 확인하세요.")
            if owner_reviews.local_id(arguments["approval_id"]):
                if name == "hub_approval_status":
                    return text_result(self.owner_reviews.status(owner=actor, **arguments))
                if not local_owner:
                    raise RpcError(-32043, "관리 화면의 MCP 연결에서 승인 요청을 확인하세요.")
                return text_result(self.owner_reviews.reopen(arguments["approval_id"], actor))
            if name == "hub_approval_request":
                if not execution.interactive(self):
                    return text_result(
                        {"status": "pending", "browser_opened": False, "next": execution.HOLD}
                    )
                if not local_owner:
                    raise RpcError(
                        -32043,
                        "승인창은 로컬 stdio 연결에서만 열 수 있습니다. "
                        "로컬 터미널에서 joongi-hub open을 사용하세요.",
                    )
                return text_result(self.agent_approvals.request(arguments["approval_id"]))
            return text_result(self.agent_approvals.wait_status(**arguments))
        if name == "hub_skills_status":
            return text_result(self.skill_manager.status(include_paths=False))
        if name in {"hub_skills_plan", "hub_skills_apply"} and not self.supports_skill_install():
            raise RpcError(-32602, "설치할 공용 스킬 출처를 먼저 연결하세요.")
        if name == "hub_skills_plan":
            if set(arguments) - {"operation", "names", "agents", "refresh"} or not all(
                isinstance(arguments.get(k), list) and arguments[k] for k in ("names", "agents")
            ):
                raise RpcError(
                    -32602,
                    "스킬(names)과 에이전트(agents)를 지정하고 경로는 빼세요.",
                )
            if not execution.session(actor):
                return text_result(execution.connection_required())
            plan = self.skill_manager.plan(**arguments, session=execution.session(actor))
            return text_result(
                {
                    **plan,
                    "next_tool": "hub_skills_apply",
                    "arguments": {"plan_id": plan["id"]},
                    "instructions": "Verify names and agents. Propose only if requested.",
                }
            )
        if name == "hub_skills_apply":
            raise RpcError(-32043, "스킬 변경은 사용자 검토를 거쳐야 합니다.")
        if name == "hub_auth_start":
            if not execution.interactive(self):
                return text_result(
                    {"status": "owner_required", "reason": "login", "next": execution.HOLD}
                )
            if set(arguments) != {"server"}:
                raise RpcError(-32602, "로그인 시작에는 server만 지정하세요.")
            return text_result(self.agent_logins.start(arguments["server"]))
        if name == "hub_auth_poll":
            if set(arguments) - {"server", "login_id"} or "server" not in arguments:
                raise RpcError(-32602, "인증 상태 조회 필드를 확인하세요.")
            return text_result(self.agent_logins.poll(**arguments))
        if name == "hub_auth_status":
            configs = self.registry.list()
            if arguments.get("server"):
                configs = [c for c in configs if c["id"] == arguments["server"]]
                if not configs:
                    raise RpcError(-32602, "등록되지 않은 서버입니다.")
            return text_result([{"server": c["id"], **self.auth.status(c)} for c in configs])
        if name == "hub_3d_review":
            if "building-procedural-3d" not in self.bundled_guides():
                raise RpcError(-32601, "Enable the matching 3D skill first.")
            if set(arguments) != {"target_stage", "report"}:
                raise RpcError(-32602, "target_stage와 report만 지정하세요.")
            return text_result(validate_sculpt(**arguments))
        if name == "hub_search":
            if set(arguments) - {"query", "mode", "match", "limit", "detail", "kind", "server"}:
                raise RpcError(-32602, "Unknown search options")
            return text_result(self.search(**{"query": "", **arguments}))
        if name == "hub_read_skill":
            return text_result(
                self.read_skill(arguments.get("name"), arguments.get("path", "SKILL.md"))
            )
        if name == "hub_list_servers":
            return text_result(
                [
                    {
                        "id": config["id"],
                        "name": config["name"],
                        "transport": config["transport"],
                        "enabled": config["enabled"],
                        "status": self.health.get(config["id"], {}).get("status", "disconnected"),
                        "search_enabled": self.catalog_server_enabled(config),
                        "tool_count": len(self.clients[config["id"]].tools)
                        if config["id"] in self.clients
                        else 0,
                    }
                    for config in self.registered()
                ]
            )
        if name == "hub_status":
            return text_result(
                {
                    **describe(self.state_dir, len(self.registry.list()), include_paths=False),
                    "components": list(self.components),
                    "profile": self.profile_id,
                }
            )
        if name == "hub_read_resource":
            return text_result(self.read_resource(arguments.get("uri", "")))
        if name == "hub_connect":
            if set(arguments) != {"server"}:
                raise RpcError(-32602, "연결하려는 등록 서버 ID를 지정하세요.")
            execution.allowed(self.state_dir)
            connected = self.probe(arguments.get("server"))
            return text_result(
                {
                    "server": arguments.get("server"),
                    "status": connected["status"],
                    "protocol_version": connected["protocol_version"],
                    "tool_count": len(connected["tools"]),
                    "next_tool": "hub_search",
                    "refresh_native_tools": True,
                }
            )
        if name == "hub_call":
            if arguments.get("name") == "hub_call":
                raise RpcError(
                    -32602,
                    "Nested hub_call is not supported. Use the target name "
                    "directly as name, with its inputs in arguments.",
                )
            return self.invoke(
                arguments.get("name"),
                arguments.get("arguments", {}),
                cancel_event,
                local_task_id,
                input_responses,
                request_state,
                local_owner,
                app_call,
                expected_approval,
                expected_connection,
                actor,
            )
        if "__" not in name:
            matches = self.alias_matches(name)
            if len(matches) != 1:
                raise RpcError(-32602, "Unknown or ambiguous app tool name; use server__tool")
            return self.invoke(
                matches[0][0] + "__" + name,
                arguments,
                cancel_event,
                local_task_id,
                input_responses,
                request_state,
                local_owner,
                app_call,
                expected_approval,
                expected_connection,
                actor,
            )
        server_id, tool_name = name.split("__", 1)
        execution.allowed(self.state_dir)
        client = self.client(server_id)
        self.check_connection(client, expected_connection)
        previous = self.task_bindings.get(local_task_id)
        if previous and (
            previous[0] is not client
            or previous[1] != self.auth.consent_epoch(client.config)
            or (previous[2] is not None and previous[2] is not getattr(client, "transport", None))
        ):
            raise RpcError(-32040, "접수 이후 서버나 계정이 변경됐습니다. 작업을 다시 시작하세요.")
        client.connect()
        if client.version != MODERN and (input_responses is not None or request_state is not None):
            raise RpcError(-32602, "Interactive input requires a 2026 upstream")
        tool = next((tool for tool in client.tools if tool.get("name") == tool_name), None)
        if tool is None:
            raise RpcError(-32602, "Tool not found on the selected server")
        if not model_visible(tool) and not app_call:
            raise RpcError(-32602, "This tool is only available inside its MCP App")
        self.ensure_task_active(local_task_id)
        connection = self.connection_epoch(client)
        consent_epoch, transport = connection
        if expected_connection is not None and consent_epoch != expected_connection[1]:
            raise RpcError(-32040, "계정이 변경됐습니다. 새로고침하고 다시 선택하세요.")
        if local_task_id:
            definition = json.dumps(tool, sort_keys=True)
            if previous and (
                previous[1] != consent_epoch
                or (previous[2] is not None and previous[2] is not transport)
                or previous[3] != name
                or (previous[4] is not None and previous[4] != definition)
            ):
                raise RpcError(
                    -32040, "작업의 도구 또는 인증이 변경됐습니다. 작업을 다시 시작하세요."
                )
            self.task_bindings[local_task_id] = (client, consent_epoch, transport, name, definition)
        if isinstance(app_call, tuple) and app_call != (client, connection):
            raise RpcError(-32040, "App 연결이 변경됐습니다. 다시 열어 주세요.")
        try:
            self.tool_policy.authorize(
                client.config,
                tool,
                arguments,
                {"inputResponses": input_responses, "requestState": request_state},
                auth_epoch=consent_epoch,
                target=self.authorization_target(client, transport) if actor is not None else None,
                task_id=local_task_id,
                expected_approval=expected_approval,
                actor=actor,
            )
        except RpcError as exc:
            self.approval_error(exc, local_owner, local_task_id)
            raise
        params = {"name": tool_name, "arguments": arguments}
        if input_responses is not None:
            if not isinstance(input_responses, dict):
                raise RpcError(-32602, "inputResponses must be an object")
            params["inputResponses"] = input_responses
        if request_state is not None:
            if not isinstance(request_state, str):
                raise RpcError(-32602, "requestState must be text")
            params["requestState"] = request_state
        task_support = tool.get("execution", {}).get("taskSupport")
        if client.version != MODERN and task_support in {"required", "optional"}:
            task_requests = client.capabilities.get("tasks", {}).get("requests", {})
            supports_tasks = "call" in task_requests.get("tools", {})
            if task_support == "required" and not supports_tasks:
                raise RpcError(-32021, "Upstream requires Tasks but did not advertise support")
            if supports_tasks:
                params["task"] = {"ttl": 86400000}
        self.ensure_task_active(local_task_id)
        result = self.bound_request(client, connection, "tools/call", params)
        if isinstance(result.get("_meta"), dict):
            result["_meta"].pop("joongi-hub/approval", None)
        deadline = time.monotonic() + 3600
        while result.get("resultType") == "input_required":
            if not local_task_id:
                return result
            requests = result.get("inputRequests", {})
            if not isinstance(requests, dict):
                raise RpcError(-32000, "Invalid upstream inputRequests")
            continuation = {"event": threading.Event(), "responses": {}}
            self.input_calls[local_task_id] = continuation
            self.tasks.update(
                local_task_id,
                status="input_required" if requests else "working",
                inputRequests=requests,
            )
            try:
                while requests and not continuation["event"].wait(0.1):
                    if (
                        not self.task_active(local_task_id)
                        or time.monotonic() >= deadline
                        or (cancel_event and cancel_event.is_set())
                    ):
                        raise RpcError(-32000, "Input wait was cancelled or timed out")
                params.pop("inputResponses", None)
                params.pop("requestState", None)
                if "requestState" in result:
                    params["requestState"] = result["requestState"]
                if continuation["responses"]:
                    params["inputResponses"] = continuation["responses"]
                if not requests:
                    if time.monotonic() >= deadline:
                        raise RpcError(-32000, "Input retry deadline exceeded")
                    time.sleep(0.1)
                self.tasks.update(local_task_id, status="working", inputRequests={})
                self.ensure_task_active(local_task_id)
                execution.allowed(self.state_dir)
                follow_up = {
                    "inputResponses": params.get("inputResponses"),
                    "requestState": params.get("requestState"),
                }
                if not requests and not params.get("requestState"):
                    raise RpcError(
                        -32021, "No upstream input or continuation state. Check the original task."
                    )
                try:
                    self.tool_policy.authorize(
                        client.config,
                        tool,
                        arguments,
                        follow_up,
                        auth_epoch=consent_epoch,
                        target=self.authorization_target(client, transport)
                        if actor is not None
                        else None,
                        task_id=local_task_id,
                        actor=actor,
                    )
                except RpcError as exc:
                    self.review_inputs[local_task_id] = follow_up
                    self.approval_error(exc, local_owner, local_task_id)
                    raise
                result = self.bound_request(client, connection, "tools/call", params)
            finally:
                self.input_calls.pop(local_task_id, None)
        remote = result if result.get("resultType") == "task" else result.get("task")
        if remote:
            remote_id = remote["taskId"]
            remote_active = True
            if local_task_id:
                self.remote_tasks[local_task_id] = (
                    client,
                    remote_id,
                    connection,
                    tool,
                    arguments,
                    actor,
                    local_owner,
                )
                self.input_locks[local_task_id] = threading.Lock()
                self.answered_inputs[local_task_id] = set()
            deadline = time.monotonic() + 3600
            try:
                while time.monotonic() < deadline and not self.closing:
                    if cancel_event and (
                        cancel_event.wait(0.5) or not self.task_active(local_task_id)
                    ):
                        raise RpcError(-32000, "Task cancelled")
                    if not cancel_event:
                        time.sleep(0.5)
                    task = self.bound_request(
                        client, connection, "tasks/get", {"taskId": remote_id}
                    )
                    remote_active = task["status"] not in {"completed", "failed", "cancelled"}
                    if task["status"] == "completed":
                        result = (
                            task.get("result")
                            if client.version == MODERN
                            else self.bound_request(
                                client, connection, "tasks/result", {"taskId": remote_id}
                            )
                        )
                        break
                    if task["status"] == "input_required":
                        if not local_task_id:
                            raise RpcError(
                                -32021, "Run this tool as a task to provide interactive input"
                            )
                        with self.input_locks[local_task_id]:
                            pending = {
                                key: request
                                for key, request in task.get("inputRequests", {}).items()
                                if key not in self.answered_inputs.get(local_task_id, set())
                            }
                            self.tasks.update(
                                local_task_id,
                                status="input_required" if pending else "working",
                                inputRequests=pending,
                            )
                        continue
                    if (
                        local_task_id
                        and self.tasks.get(local_task_id)["status"] == "input_required"
                    ):
                        self.tasks.update(local_task_id, status="working", inputRequests={})
                    if task["status"] in {"failed", "cancelled"}:
                        if local_task_id and task["status"] == "cancelled":
                            self.tasks.update(
                                local_task_id,
                                status="cancelled",
                                statusMessage="외부 MCP가 작업을 취소했습니다.",
                            )
                        error = task.get("error")
                        if (
                            isinstance(error, dict)
                            and type(error.get("code")) is int
                            and isinstance(error.get("message"), str)
                        ):
                            raise RpcError(error["code"], error["message"][:1024])
                        raise RpcError(-32000, "Upstream task " + task["status"])
                else:
                    raise RpcError(-32000, "Task polling exceeded one hour or hub is stopping")
            finally:
                if remote_active:
                    try:
                        self.bound_request(
                            client, connection, "tasks/cancel", {"taskId": remote_id}
                        )
                    except (RpcError, OSError):
                        # Keep the original failure when the remote session is no longer available.
                        pass
                if local_task_id:
                    with self.input_locks.pop(local_task_id):
                        self.remote_tasks.pop(local_task_id, None)
                        self.answered_inputs.pop(local_task_id, None)
        if isinstance(result.get("_meta"), dict):
            result["_meta"].pop("joongi-hub/approval", None)
        return rewrite_resources(result, server_id)

    def approval_error(self, exc, local_owner, task_id=None):
        if exc.code != -32043 or not isinstance(exc.data, dict) or not exc.data.get("approval_id"):
            return
        data = {
            **exc.data,
            "next_tool": "hub_approval_request",
            "arguments": {"approval_id": exc.data["approval_id"]},
        }
        if not execution.interactive(self):
            local_owner = False
            data["deferred"] = True
        if local_owner:
            with self.approval_windows_lock:
                now = time.monotonic()
                self.approval_windows = {k: v for k, v in self.approval_windows.items() if v > now}
                key = exc.data["approval_id"]
                local_owner = key not in self.approval_windows and len(self.approval_windows) < 128
                if local_owner:
                    self.approval_windows[key] = now + 300
        if local_owner:
            try:
                data.update(self.agent_approvals.request(exc.data["approval_id"]))
            except Exception:
                data["browser_opened"] = False
        if not local_owner or data.get("browser_opened"):
            data["next_tool"] = "hub_approval_status"
            data["arguments"] = {"approval_id": exc.data["approval_id"], "wait_seconds": 20}
        if not local_owner:
            data["instructions"] = (
                "로컬 Hub 연결 화면의 승인함에서 검토하세요. "
                "승인된 동기 호출만 같은 인수로 한 번 다시 실행하세요."
            )
        if task_id:
            data.pop("next_tool", None)
            data.update(
                next_method="tasks/get",
                arguments={"taskId": task_id},
                instructions=(
                    "사용자 승인 후 기존 작업이 자동으로 계속됩니다. "
                    "같은 도구를 다시 호출하지 말고 원래 taskId로 tasks/get을 조회하세요."
                ),
            )
        if data.get("deferred"):
            data["instructions"] = execution.HOLD
            if not task_id:
                data["arguments"]["wait_seconds"] = 0
        data["status"] = "approval_required"
        data["execution"] = "not_started"
        exc.consent_required = True
        exc.data = data
        exc.args = (data.get("instructions", "로컬 Hub에서 사용자 승인을 확인하세요."),)

    @staticmethod
    def approval_result(data, modern=False):
        status = {"changed": "unavailable", "decline": "denied", "cancel": "denied"}.get(
            data.get("host_consent"), "approval_required"
        )
        payload = {**data, "status": status, "execution": "not_started"}
        result = {
            **text_result(payload),
            "structuredContent": payload,
            "isError": False,
            "_meta": {"joongi-hub/approval": payload},
        }
        if modern:
            result["resultType"] = "complete"
            result["_meta"]["io.modelcontextprotocol/serverInfo"] = INFO
        return result

    def task_support(self, name, arguments):
        target = arguments.get("name") if name == "hub_call" else name
        if not isinstance(target, str) or target == "hub_call":
            raise RpcError(-32602, "Invalid nested tool call")
        if "__" in target:
            execution.allowed(self.state_dir)
            identity, original = target.split("__", 1)
            client = self.client(identity)
            client.connect()
            definition = next((t for t in client.tools if t["name"] == original), {})
        elif target.startswith("hub_"):
            definition = next((t for t in self.builtin_tools() if t["name"] == target), {})
            if not definition:
                definition = next((t for t, _ in self.scoped_tools() if t["name"] == target), {})
        else:
            matches = self.alias_matches(target)
            definition = matches[0][1] if len(matches) == 1 else {}
        return definition.get("execution", {}).get("taskSupport", "optional")

    def task_binding(self, name, arguments):
        target = arguments.get("name") if name == "hub_call" else name
        if not isinstance(target, str):
            raise RpcError(-32602, "Invalid tool name")
        if "__" not in target:
            if target.startswith("hub_"):
                return None
            matches = self.alias_matches(target)
            if len(matches) != 1:
                raise RpcError(-32602, "Unknown or ambiguous app tool name; use server__tool")
            target = matches[0][0] + "__" + target
        server, original = target.split("__", 1)
        client = self.client(server)
        epoch, transport = self.connection_epoch(client)
        definition = next(
            (json.dumps(t, sort_keys=True) for t in client.tools if t["name"] == original), None
        )
        return (client, epoch, transport, target, definition)

    def start_task(
        self,
        name,
        arguments,
        owner,
        local_owner=False,
        *,
        input_responses=None,
        request_state=None,
        app_call=False,
        expected_connection=None,
    ):
        target = arguments.get("name") if name == "hub_call" else name
        if isinstance(target, str) and not target.startswith("hub_"):
            execution.allowed(self.state_dir)
        if self.closing:
            raise RpcError(-32000, "Hub is shutting down")
        if not self.task_slots.acquire(blocking=False):
            raise RpcError(-32000, "Eight tasks are already running; retry later")
        try:
            binding = self.task_binding(name, arguments)
            if expected_connection is not None and (
                not binding or binding[:2] != expected_connection
            ):
                raise RpcError(-32602, "실행 대상이 변경됐습니다. 다시 선택하세요.")
            task = self.tasks.create(name, owner)
            if binding:
                self.task_bindings[task["taskId"]] = binding
        except Exception:
            self.task_slots.release()
            raise
        event = threading.Event()
        self.cancelled[task["taskId"]] = event

        def work():
            holding_slot = True
            approval_id = None
            try:
                while not event.is_set() and self.task_active(task["taskId"]):
                    try:
                        resumed = self.review_inputs.get(task["taskId"], {})
                        result = self.invoke(
                            name,
                            arguments,
                            event,
                            task["taskId"],
                            local_owner=local_owner,
                            input_responses=resumed.get("inputResponses", input_responses),
                            request_state=resumed.get("requestState", request_state),
                            app_call=app_call,
                            expected_approval=approval_id,
                            actor=None if owner == "ui" else owner,
                        )
                        self.tasks.update(task["taskId"], status="completed", result=result)
                        return
                    except RpcError as exc:
                        if not getattr(exc, "consent_required", False):
                            raise
                        approval_id = exc.data["approval_id"]
                        self.tasks.update(
                            task["taskId"],
                            status="input_required",
                            statusMessage="사용자 승인 대기 · 승인함에서 요청을 검토하세요.",
                            _meta={"joongi-hub/approval-wait": exc.data},
                        )
                        self.task_slots.release()
                        holding_slot = False
                        while not event.is_set() and self.task_active(task["taskId"]):
                            state = self.agent_approvals.wait_status(approval_id, 0.25)
                            if state["status"] != "pending":
                                break
                        if event.is_set() or not self.task_active(task["taskId"]):
                            break
                        if state["status"] != "approved":
                            self.tasks.update(
                                task["taskId"],
                                status="cancelled",
                                statusMessage="사용자가 거절했거나 승인 요청이 만료됐습니다.",
                                _meta={},
                            )
                            return
                        while not event.is_set() and self.task_active(task["taskId"]):
                            if self.task_slots.acquire(timeout=0.25):
                                holding_slot = True
                                break
                        if not holding_slot:
                            break
                        self.tasks.update(
                            task["taskId"],
                            status="working",
                            _meta={},
                            statusMessage="승인 확인 · 원래 요청 실행 중",
                        )
                self.tasks.update(task["taskId"], status="cancelled", _meta={})
            except Exception as exc:
                error = (
                    exc.as_dict()
                    if isinstance(exc, RpcError)
                    else {"code": -32603, "message": "Task execution failed"}
                )
                self.tasks.update(task["taskId"], status="failed", error=error)
            finally:
                self.cancelled.pop(task["taskId"], None)
                self.task_bindings.pop(task["taskId"], None)
                self.review_inputs.pop(task["taskId"], None)
                if holding_slot:
                    self.task_slots.release()
                self.tool_policy.withdraw_task(task["taskId"])
                with self.lock:
                    self.task_threads.discard(threading.current_thread())

        with self.lock:
            if self.closing:
                self.cancelled.pop(task["taskId"], None)
                self.task_bindings.pop(task["taskId"], None)
                self.task_slots.release()
                self.tasks.update(
                    task["taskId"],
                    status="failed",
                    error={"code": -32000, "message": "Hub is shutting down"},
                )
                raise RpcError(-32000, "Hub is shutting down")
            ctx = contextvars.copy_context()
            worker = threading.Thread(target=ctx.run, args=(work,), daemon=True)
            self.task_threads.add(worker)
            worker.start()
        return task

    def cancel_task(self, task_id, owner=None):
        task = self.tasks.get(task_id, owner)
        if task["status"] not in {"working", "input_required"}:
            raise RpcError(-32602, "Task is already terminal")
        result = self.tasks.update(
            task_id,
            status="cancelled",
            statusMessage="Cancellation requested; completed upstream effects cannot be undone",
        )
        if result["status"] != "cancelled":
            raise RpcError(-32602, "Task is already terminal")
        self.tool_policy.withdraw_task(task_id)
        if task.get("name") in {"hub_call", WORKSPACE_TOOLS[1]}:
            self.workspace.cancel_submission(self.project, task_id)
        event = self.cancelled.get(task_id)
        if event:
            event.set()
        return result

    def respond_task(self, task_id, responses, owner=None):
        task = self.tasks.get(task_id, owner)
        if not isinstance(responses, dict):
            raise RpcError(-32602, "inputResponses must be an object")
        if task["status"] not in {"working", "input_required"}:
            raise RpcError(-32602, "Task is already terminal")
        pending = task.get("inputRequests", {})
        accepted = {key: value for key, value in responses.items() if key in pending}
        if not accepted:
            return {}
        continuation = self.input_calls.get(task_id)
        if continuation:
            with self.lock:
                if (
                    self.input_calls.get(task_id) is not continuation
                    or continuation["event"].is_set()
                ):
                    return {}
                pending = self.tasks.get(task_id, owner).get("inputRequests", {})
                continuation["responses"].update(
                    {k: v for k, v in accepted.items() if k in pending}
                )
                remaining = {key: value for key, value in pending.items() if key not in accepted}
                self.tasks.update(task_id, inputRequests=remaining)
                if not remaining:
                    continuation["event"].set()
            return {}
        input_lock = self.input_locks.get(task_id)
        if not input_lock:
            raise RpcError(-32000, "작업을 시작한 에이전트나 해당 연결의 설정 화면에서 응답하세요.")
        with input_lock:
            pending = self.tasks.get(task_id, owner).get("inputRequests", {})
            accepted = {k: v for k, v in responses.items() if k in pending}
            if not accepted:
                return {}
            remote = self.remote_tasks.get(task_id)
            if not remote:
                raise RpcError(-32000, "Task input connection is unavailable")
            client, remote_id, epoch, tool, arguments, actor, local = remote
            if client.version != MODERN:
                raise RpcError(-32602, "Interactive task input requires the 2026 protocol")
            self.ensure_task_active(task_id)
            execution.allowed(self.state_dir)
            expected = self.task_bindings.get(task_id)
            if not expected or not any(
                json.dumps(t, sort_keys=True) == expected[4] for t in client.tools
            ):
                raise RpcError(-32040, "입력 대기 중 연결 도구가 변경됐습니다.")
            try:
                self.tool_policy.authorize(
                    client.config,
                    tool,
                    arguments,
                    {"inputResponses": accepted, "remote_task": remote_id},
                    auth_epoch=epoch[0],
                    target=self.authorization_target(client, epoch[1])
                    if actor is not None
                    else None,
                    task_id=task_id,
                    actor=actor,
                )
            except RpcError as exc:
                self.approval_error(exc, local)
                if getattr(exc, "consent_required", False):
                    exc.data.update(
                        next_method="tasks/update",
                        taskId=task_id,
                        instructions="After approval resend only tasks/update with the same inputs "
                        "and taskId. Never resubmit tools/call. Finish independent work.",
                    )
                raise
            self.ensure_task_active(task_id)
            self.bound_request(
                client, epoch, "tasks/update", {"taskId": remote_id, "inputResponses": accepted}
            )
            self.answered_inputs[task_id].update(accepted)
            remaining = {key: value for key, value in pending.items() if key not in accepted}
            self.tasks.update(
                task_id,
                status="input_required" if remaining else "working",
                inputRequests=remaining,
            )
            return {}

    def remote_skill(self, name, path, server):
        client = self.clients.get(server)
        entries = (
            [
                entry
                for entry in client.skill_entries
                if entry.get("frontmatter", {}).get("name") == name.split("__", 1)[1]
            ]
            if client
            else []
        )
        if len(entries) != 1 or not self.remote_skill_enabled(server, entries[0]):
            raise RpcError(-32602, "Remote skill is unavailable in this profile")
        original = skill_resources(entries[0]).get(path)
        if not original:
            raise RpcError(-32602, "Choose a file listed by this skill")
        uri = resource_uri(server, original)
        result = self.read_resource(uri)
        contents = result.get("contents", [])
        if (
            not isinstance(contents, list)
            or len(contents) != 1
            or not isinstance(contents[0], dict)
            or contents[0].get("uri") != uri
        ):
            raise RpcError(-32000, "Unexpected skill resource")
        file = contents[0]
        content = {
            "name": name,
            "path": path,
            "mimeType": file.get("mimeType", "text/markdown"),
            "server": server,
        }
        if isinstance(file.get("text"), str):
            content["content"] = file["text"]
        elif isinstance(file.get("blob"), str):
            content["blob"] = file["blob"]
        else:
            raise RpcError(-32000, "Missing skill content")
        return content

    def read_skill(self, name, path="SKILL.md"):
        started = time.monotonic()
        identity, outcome = "unavailable", "error"
        try:
            if not isinstance(name, str) or not isinstance(path, str):
                raise RpcError(-32602, "Provide the skill name and a file path")
            server = self._catalog_item("skill", name).get("server") if "__" in name else None
            result = (
                self.remote_skill(name, path, server) if server else self.skills.read(name, path)
            )
            identity, outcome = result["name"], "success"
            return result
        finally:
            self.record_usage("skill", identity, outcome, (time.monotonic() - started) * 1000)

    def read_skill_uri(self, uri):
        started = time.monotonic()
        identity, outcome = "unavailable", "error"
        try:
            result = self.skills.read_uri(uri)
            identity, outcome = result["name"], "success"
            return result
        finally:
            self.record_usage("skill", identity, outcome, (time.monotonic() - started) * 1000)

    def remote_resource_allowed(self, server_id, original, *, directory=False, skill=False):
        config = next((item for item in self.registry.list() if item["id"] == server_id), None)
        if not config or not config.get("enabled") or not self.catalog_server_enabled(config):
            return False
        client = self.clients.get(server_id)
        if not client or not client.version or client.config != config:
            return False
        matching = []
        for entry in client.skill_entries:
            manifest = entry.get("resources", [])
            manifest = manifest if isinstance(manifest, list) else []
            root_uri = entry.get("uri", "")
            uris = [root_uri, *[item.get("uri", "") for item in manifest if isinstance(item, dict)]]
            root = root_uri.rsplit("/", 1)[0] + "/" if root_uri.endswith("/SKILL.md") else ""
            in_root = bool(root and (original.startswith(root) or original == root.rstrip("/")))
            parent_of_root = bool(
                root and directory and root.startswith(original.rstrip("/") + "/")
            )
            if (
                in_root
                or parent_of_root
                or any(
                    uri == original or (directory and uri.startswith(original.rstrip("/") + "/"))
                    for uri in uris
                    if isinstance(uri, str)
                )
            ):
                matching.append(entry)
        if skill and not any(entry["uri"] == original for entry in matching):
            return False
        if not directory and any(
            entry.get("uri") != original
            and isinstance(entry.get("resources"), list)
            and not any(
                isinstance(file, dict) and file.get("uri") == original
                for file in entry["resources"]
            )
            for entry in matching
        ):
            return False
        return all(self.remote_skill_enabled(server_id, entry) for entry in matching)

    def require_remote_resource(self, server_id, original, *, directory=False, skill=False):
        self.ensure_registered()
        client = self.clients.get(server_id)
        if (
            not client
            or not self.remote_resource_allowed(
                server_id, original, directory=directory, skill=skill
            )
            or self.clients.get(server_id) is not client
        ):
            raise RpcError(
                -32602,
                "Resource is disabled or unavailable. Use hub_connect to refresh the catalog.",
            )
        return client

    def remote_read(self, server_id, original, method):
        execution.allowed(self.state_dir)
        options = {
            "directory": method == "resources/directory/read",
            "skill": method == "skills/get",
        }
        client = self.require_remote_resource(server_id, original, **options)
        epoch = self.connection_epoch(client)
        result = client.request(method, {"uri": original})
        if self.require_remote_resource(
            server_id, original, **options
        ) is not client or epoch != self.connection_epoch(client):
            raise RpcError(-32602, "Resource connection changed. Refresh the catalog.")
        return client, result

    def resources(self):
        self.registered()
        items = [
            {
                "uri": item["uri"],
                "name": item["name"],
                "description": item["description"],
                "mimeType": "text/markdown",
            }
            for item in self.skills.list()
        ]
        for server_id, client in list(self.clients.items()):
            if (
                client.version
                and "resources" in client.capabilities
                and self.catalog_server_enabled(client.config)
            ):
                items.extend(
                    rewrite_resources(
                        [
                            item
                            for item in client.list_items("resources/list", "resources")
                            if self.remote_resource_allowed(server_id, item["uri"])
                        ],
                        server_id,
                    )
                )
        return items

    def read_resource(self, uri):
        if uri.startswith("skill://"):
            file = self.read_skill_uri(uri)
            content = {"uri": uri, "mimeType": file["mimeType"]}
            content.update(
                {"text": file["content"]} if "content" in file else {"blob": file["blob"]}
            )
            return {"contents": [content]}
        server_id, original = unwrap_resource(uri)
        client, result = self.remote_read(server_id, original, "resources/read")
        # A proxy must not silently serve bytes that differ from its advertised skill manifest.
        protected_skill = False
        for entry in client.skill_entries:
            manifest = entry.get("resources", [])
            if not isinstance(manifest, list):
                continue
            file = next(
                (
                    file
                    for file in manifest
                    if isinstance(file, dict) and file.get("uri") == original
                ),
                None,
            )
            if file:
                protected_skill = True
                contents = result.get("contents", [])
                if len(contents) != 1:
                    raise RpcError(-32000, "Skill resource does not match its manifest")
                content = contents[0]
                if (
                    not isinstance(content, dict)
                    or content.get("uri") != original
                    or ("text" in content) == ("blob" in content)
                ):
                    raise RpcError(-32000, "Unexpected skill resource")
                try:
                    raw = (
                        content["text"].encode("utf-8")
                        if "text" in content
                        else base64.b64decode(content["blob"], validate=True)
                    )
                except (TypeError, ValueError, AttributeError) as exc:
                    raise RpcError(-32000, "Invalid skill resource bytes") from exc
                if len(raw) != file.get("size") or "sha256:" + hashlib.sha256(
                    raw
                ).hexdigest() != file.get("digest"):
                    raise RpcError(
                        -32000, "Skill content changed; reconnect to refresh its manifest"
                    )
        if original.startswith("ui://") and not protected_skill:
            result = copy.deepcopy(result)
            for content in result.get("contents", []):
                if content.get("uri") == original and isinstance(content.get("text"), str):
                    content["text"] = wrap_app_html(content["text"], server_id)
                    csp = content.setdefault("_meta", {}).setdefault("ui", {}).setdefault("csp", {})
                    csp["frameDomains"] = list(
                        dict.fromkeys([*csp.get("frameDomains", []), "about:"])
                    )
        return rewrite_resources(result, server_id)

    def prompts(self):
        self.registered()
        items = []
        for server_id, client in list(self.clients.items()):
            if (
                client.version
                and "prompts" in client.capabilities
                and self.catalog_server_enabled(client.config)
            ):
                for prompt in client.list_items("prompts/list", "prompts"):
                    items.append({**prompt, "name": server_id + "__" + prompt["name"]})
        return items

    def rpc(self, message, context):
        hidden = {"hub_open_settings"} if context.get("http") else set()
        if context.get("owner") == "http-local":
            hidden.update(SESSION_TOOLS)
        token = HIDDEN_TOOLS.set(frozenset(hidden))
        try:
            return self._rpc(message, context)
        finally:
            HIDDEN_TOOLS.reset(token)

    def _rpc(self, message, context):
        request_id = message.get("id") if isinstance(message, dict) else None
        try:
            if (
                not isinstance(message, dict)
                or message.get("jsonrpc") != "2.0"
                or not isinstance(message.get("method"), str)
            ):
                raise RpcError(-32600, "Invalid JSON-RPC request")
            method = message["method"]
            params = message.get("params", {})
            if not isinstance(params, dict):
                raise RpcError(-32602, "params must be an object")
            if "id" not in message:
                if method == "notifications/initialized":
                    context["ready"] = True
                return None
            if (
                request_id is None
                or isinstance(request_id, bool)
                or not isinstance(request_id, (int, str))
            ):
                raise RpcError(-32600, "Request id must be a string or integer")
            meta = params.get("_meta", {})
            if not isinstance(meta, dict):
                raise RpcError(-32602, "_meta must be an object")
            profile = context.get("profile") or meta.get("joongi-hub/profile", self.profile_id)
            if context.get("profile") and meta.get("joongi-hub/profile", profile) != profile:
                raise RpcError(-32602, "연결된 프로젝트와 요청의 범위가 다릅니다.")
            if profile != self.profile_id:
                context["profile"] = profile
                return self.scoped(profile).rpc(message, context)
            if self.project:
                current = self.scoped(self.profile_id)
                if (
                    current is not self
                    or context.setdefault("project_registration", self.registration)
                    != self.registration
                    or meta.get("joongi-hub/registration", self.registration) != self.registration
                ):
                    raise RpcError(-32602, "프로젝트 등록이 바뀌었습니다. 연결을 다시 시작하세요.")
            context.setdefault("profile", profile)
            version = meta.get("io.modelcontextprotocol/protocolVersion") or context.get("version")
            if method == "initialize":
                requested = params.get("protocolVersion", "2025-11-25")
                version = requested if requested in VERSIONS[1:] else "2025-11-25"
                context.update(
                    version=version, capabilities=params.get("capabilities", {}), ready=False
                )
                result = {
                    "protocolVersion": version,
                    "serverInfo": self.server_info(),
                    "capabilities": self.capabilities(False, with_hub=self.has_hub),
                    "instructions": self.session_instructions(context),
                }
            else:
                modern = version == MODERN
                if method == "server/discover" and version is None:
                    version = MODERN
                    modern = True
                if version not in VERSIONS:
                    raise RpcError(
                        -32022,
                        "Unsupported protocol version",
                        {"supported": VERSIONS, "requested": version},
                    )
                if not modern and not context.get("ready") and method != "ping":
                    raise RpcError(-32000, "Send initialize and notifications/initialized first")
                capabilities = (
                    meta.get("io.modelcontextprotocol/clientCapabilities", {})
                    if modern
                    else context.get("capabilities", {})
                )
                if not isinstance(capabilities, dict):
                    raise RpcError(-32602, "Client capabilities must be an object")
                extensions = capabilities.get("extensions", {})
                if not isinstance(extensions, dict):
                    raise RpcError(-32602, "Client extensions must be an object")
                owner = context.get("owner", "local")
                task_owner = context.get("task_owner", owner)
                if session := self.actor_sessions.get(owner):
                    session.touch()
                if not self.has_hub and method not in {
                    "server/discover",
                    "ping",
                    "tools/list",
                    "tools/call",
                }:
                    raise RpcError(-32601, "This method is not part of the runtime.")
                if method == "server/discover":
                    result = {
                        "supportedVersions": VERSIONS,
                        "capabilities": self.capabilities(True, with_hub=self.has_hub),
                        "instructions": self.session_instructions(context),
                        "ttlMs": 0,
                        "cacheScope": "private",
                    }
                elif method == "ping":
                    result = {}
                elif method == "tools/list":
                    result = {"tools": self.tools()}
                    for tool in result["tools"]:
                        if modern:
                            tool.pop("execution", None)
                        else:
                            direct = not self.has_hub or tool["name"] in (
                                secret_manager.TOOL,
                                environment.TOOL,
                                project_setup.TOOL,
                                updates.TOOL,
                            )
                            tool.setdefault(
                                "execution", {"taskSupport": "forbidden" if direct else "optional"}
                            )
                    if UI_EXTENSION not in extensions:
                        result["tools"] = [tool for tool in result["tools"] if model_visible(tool)]
                        for tool in result["tools"]:
                            if isinstance(tool.get("_meta"), dict):
                                tool["_meta"].pop("ui", None)
                                tool["_meta"].pop("ui/resourceUri", None)
                elif method in {"skills/list", "skills/get"} and modern:
                    if SKILLS_EXTENSION not in extensions:
                        raise RpcError(-32021, "Skills extension capability is required")
                    result = {"ttlMs": 0, "cacheScope": "private"}
                    if method == "skills/list":
                        self.registered()
                        result["skills"] = self.skills.entries()
                        for server_id, client in list(self.clients.items()):
                            if client.version:
                                result["skills"].extend(
                                    rewrite_resources(
                                        [
                                            entry
                                            for entry in client.skill_entries
                                            if self.remote_skill_enabled(server_id, entry)
                                        ],
                                        server_id,
                                    )
                                )
                    else:
                        uri = params.get("uri", "")
                        if uri.startswith("skill://"):
                            file = self.read_skill_uri(uri)
                            if file["path"] != "SKILL.md":
                                raise RpcError(-32602, "Use the skill's SKILL.md URI")
                            result["skill"] = self.skills.entry(file["name"])
                        else:
                            server_id, original = unwrap_resource(uri)
                            client, listing = self.remote_read(server_id, original, "skills/get")
                            entry = listing.get("skill")
                            validate_remote_skills([entry])
                            previous = next(
                                (item for item in client.skill_entries if item["uri"] == original),
                                None,
                            )
                            if (
                                not previous
                                or entry["uri"] != original
                                or entry["frontmatter"]["name"] != previous["frontmatter"]["name"]
                                or not self.remote_skill_enabled(server_id, entry)
                            ):
                                raise RpcError(
                                    -32602, "Skill changed or is disabled. Refresh the catalog."
                                )
                            client.skill_entries = [
                                cached
                                for cached in client.skill_entries
                                if cached["uri"] != original
                            ] + [entry]
                            result["skill"] = rewrite_resources(entry, server_id)
                elif method == "tools/call":
                    name, arguments = params.get("name"), params.get("arguments", {})
                    if not isinstance(name, str) or not isinstance(arguments, dict):
                        raise RpcError(-32602, "Invalid tool name or arguments")
                    self.require_component(name, arguments)
                    if not self.has_hub and {"task", "inputResponses", "requestState"}.intersection(
                        params
                    ):
                        raise RpcError(-32602, "Use workspace job IDs in runtime-only mode.")
                    expected_approval = meta.get("joongi-hub/retryApproval")
                    if expected_approval is not None:
                        ticket = self.tool_policy.get(expected_approval)
                        target = arguments.get("name") if name == "hub_call" else name
                        if ticket["status"] != "approved" or target not in (
                            ticket["tool"],
                            ticket["server"] + "__" + ticket["tool"],
                        ):
                            raise RpcError(-32043, "승인한 요청이 변경되었거나 만료됐습니다.")
                    app_call = context.get("app_origin") or (
                        UI_EXTENSION in extensions and name != "hub_call"
                    )
                    if not modern:
                        support = self.task_support(name, arguments)
                        if support == "required" and "task" not in params:
                            raise RpcError(-32602, "This tool requires a task-augmented request")
                        if support == "forbidden" and "task" in params:
                            raise RpcError(-32602, "This tool does not accept task augmentation")
                    as_task = (
                        modern
                        and TASK_EXTENSION in extensions
                        and (name == "hub_call" or "__" in name)
                    ) or (not modern and "task" in params)
                    selected = arguments.get("name") if name == "hub_call" else name
                    args = arguments.get("arguments", {}) if name == "hub_call" else arguments
                    direct_only = selected in (
                        secret_manager.TOOL,
                        environment.TOOL,
                        project_setup.TOOL,
                        updates.TOOL,
                        "hub_skills_apply",
                        "hub_skills_plan",
                        "hub_connect",
                        "hub_approval_status",
                        "hub_approval_request",
                        "hub_open_settings",
                    )
                    if direct_only:
                        if (
                            not isinstance(args, dict)
                            or {"task", "inputResponses", "requestState"}.intersection(params)
                            or name == "hub_call"
                            and set(arguments) != {"name", "arguments"}
                        ):
                            raise RpcError(
                                -32602, "Use a direct operation without task storage or inputs"
                            )
                        as_task = False
                    if expected_approval and (direct_only or as_task):
                        raise RpcError(-32043, "동기 호출 승인은 다른 작업에 쓸 수 없습니다.")
                    if as_task and owner == "http-local":
                        raise RpcError(
                            -32043,
                            "Task에는 전용 X-Joongi-Connection 또는 초기화한 세션을 사용하세요.",
                        )
                    local = context.get("local_owner", False)
                    native = context.get("consent_in_host", False)
                    if selected == "hub_skills_apply" or (
                        selected == "hub_connect" and "url" in args
                    ):
                        result = text_result(
                            self.owner_reviews.request(selected, args, owner, local, native)
                        )
                    elif selected == secret_manager.TOOL:
                        result = text_result(
                            self.secret_manager.call(args, owner, local, native=native)
                        )
                    elif selected == updates.TOOL:
                        result = text_result(self.updates.call(args, local))
                    elif selected == environment.TOOL:
                        result = text_result(
                            self.environments.call(args, owner, local, native=native)
                        )
                    elif selected == project_setup.TOOL:
                        result = text_result(self.project_setup.call(args, owner, local))
                    elif as_task:
                        task = self.start_task(
                            name,
                            arguments,
                            task_owner,
                            local_owner=context.get("local_owner", False),
                            input_responses=params.get("inputResponses"),
                            request_state=params.get("requestState"),
                            app_call=app_call,
                        )
                        result = (
                            public_task(task, modern, include_result=False)
                            if modern
                            else {"task": public_task(task, False, include_result=False)}
                        )
                        if modern:
                            result["resultType"] = "task"
                    else:
                        owner_name = arguments.get("name") if name == "hub_call" else name
                        owner_action = owner_name in (
                            "hub_approval_request",
                            "hub_approval_status",
                            "hub_open_settings",
                            "hub_catalog_configure",
                            "hub_catalog_reset",
                            "hub_catalog_usage_reset",
                        )
                        result = self.invoke(
                            name,
                            arguments,
                            input_responses=params.get("inputResponses"),
                            request_state=params.get("requestState"),
                            local_owner=context.get("local_owner", False)
                            and (not context.get("consent_in_host", False) or owner_action),
                            app_call=app_call,
                            expected_approval=expected_approval,
                            actor=owner,
                        )
                        if not modern and result.get("resultType") == "input_required":
                            raise RpcError(-32021, "Run as a task to provide interactive input")
                    if UI_EXTENSION not in extensions:
                        # Host can still consume the text result without a UI renderer.
                        result = self.without_ui(result)
                elif method == "resources/list":
                    result = {"resources": self.resources()}
                elif method == "resources/templates/list":
                    result = {
                        "resourceTemplates": [
                            {
                                "uriTemplate": "skill://{name}/{path}",
                                "name": "Skill files",
                                "mimeType": "text/markdown",
                            }
                        ]
                    }
                elif method == "resources/read":
                    result = self.read_resource(params.get("uri", ""))
                    if modern:
                        result.update(ttlMs=0, cacheScope="private")
                elif method == "resources/directory/read" and modern:
                    if SKILLS_EXTENSION not in extensions:
                        raise RpcError(-32021, "Skills extension capability is required")
                    uri = params.get("uri", "")
                    if uri.startswith("skill://"):
                        result = {
                            "resources": self.skills.read_directory(uri),
                            "ttlMs": 0,
                            "cacheScope": "private",
                        }
                    else:
                        server_id, original = unwrap_resource(uri)
                        _, listing = self.remote_read(server_id, original, method)
                        result = rewrite_resources(listing, server_id)
                elif method == "prompts/list":
                    result = {"prompts": self.prompts()}
                elif method == "prompts/get":
                    execution.allowed(self.state_dir)
                    server_id, separator, name = params.get("name", "").partition("__")
                    if not separator:
                        raise RpcError(-32602, "Use a server__prompt name")
                    config = next((s for s in self.registered() if s["id"] == server_id), None)
                    if not config or not self.catalog_server_enabled(config):
                        raise RpcError(-32602, "Prompt is disabled or unavailable in this catalog")
                    result = rewrite_resources(
                        self.client(server_id).request(
                            "prompts/get", {"name": name, "arguments": params.get("arguments", {})}
                        ),
                        server_id,
                    )
                elif method == "tasks/list" and not modern:
                    result = {
                        "tasks": [
                            public_task(task, False, False) for task in self.tasks.list(task_owner)
                        ]
                    }
                elif method in {"tasks/get", "tasks/cancel", "tasks/result", "tasks/update"}:
                    if method == "tasks/update" and not modern:
                        raise RpcError(-32601, "tasks/update requires the 2026 protocol")
                    if modern and TASK_EXTENSION not in extensions:
                        raise RpcError(-32021, "Tasks extension capability is required")
                    task_id = params.get("taskId", "")
                    task = self.tasks.get(task_id, task_owner)
                    if method == "tasks/cancel":
                        task = self.cancel_task(task_id, task_owner)
                        if modern:
                            result = {}
                            result["resultType"] = "complete"
                            return {"jsonrpc": "2.0", "id": request_id, "result": result}
                    elif method == "tasks/update":
                        self.respond_task(task_id, params.get("inputResponses"), task_owner)
                        return {
                            "jsonrpc": "2.0",
                            "id": request_id,
                            "result": {"resultType": "complete"},
                        }
                    elif method == "tasks/result":
                        if modern:
                            raise RpcError(-32601, "2026 tasks/get includes the result")
                        # Legacy tasks/result waits until terminal state.
                        deadline = time.monotonic() + 20
                        while (
                            task["status"] in {"working", "input_required"}
                            and time.monotonic() < deadline
                        ):
                            time.sleep(0.05)
                            task = self.tasks.get(task_id, task_owner)
                        if task["status"] == "completed":
                            return {"jsonrpc": "2.0", "id": request_id, "result": task["result"]}
                        if task["status"] == "failed":
                            raise RpcError(
                                **{
                                    "code": task["error"]["code"],
                                    "message": task["error"]["message"],
                                    "data": task["error"].get("data"),
                                }
                            )
                        raise RpcError(-32000, "Task is not completed; poll tasks/get")
                    result = public_task(task, modern, include_result=modern)
                else:
                    raise RpcError(-32601, "Method not supported", {"method": method})
                if modern:
                    if method in {
                        "tools/list",
                        "resources/list",
                        "resources/templates/list",
                        "prompts/list",
                    }:
                        result.update(ttlMs=0, cacheScope="private")
                    result.setdefault("resultType", "complete")
                    result.setdefault("_meta", {})["io.modelcontextprotocol/serverInfo"] = (
                        self.server_info()
                    )
                else:
                    result.pop("resultType", None)
            return {"jsonrpc": "2.0", "id": request_id, "result": result}
        except RpcError as exc:
            if getattr(exc, "consent_required", False) and message.get("method") == "tools/call":
                modern = (
                    message.get("params", {})
                    .get("_meta", {})
                    .get("io.modelcontextprotocol/protocolVersion")
                    or context.get("version")
                ) == MODERN
                return {
                    "jsonrpc": "2.0",
                    "id": request_id,
                    "result": self.approval_result(exc.data, modern),
                }
            return {"jsonrpc": "2.0", "id": request_id, "error": exc.as_dict()}
        except (ValueError, TypeError, AttributeError, KeyError):
            return {
                "jsonrpc": "2.0",
                "id": request_id,
                "error": {"code": -32602, "message": "Invalid request parameters"},
            }
        except Exception:
            return {
                "jsonrpc": "2.0",
                "id": request_id,
                "error": {
                    "code": -32603,
                    "message": "Hub request failed; inspect connection state",
                },
            }

    @staticmethod
    def capabilities(modern, *, with_hub=True):
        if not with_hub:
            return {"tools": {}}
        result = {"tools": {}, "resources": {}, "prompts": {}}
        if modern:
            result["extensions"] = {
                TASK_EXTENSION: {},
                SKILLS_EXTENSION: {"directoryRead": True},
                UI_EXTENSION: {"mimeTypes": ["text/html;profile=mcp-app"]},
            }
        else:
            result["tasks"] = {"list": {}, "cancel": {}, "requests": {"tools": {"call": {}}}}
        return result

    @staticmethod
    def without_ui(result):
        result = copy.deepcopy(result)
        if isinstance(result.get("_meta"), dict):
            result["_meta"].pop("ui", None)
            result["_meta"].pop("ui/resourceUri", None)
        return result
