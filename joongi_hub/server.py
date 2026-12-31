"""Loopback HTTP control panel, same-origin API, and MCP transport."""

import hashlib
import json
import mimetypes
import re
import secrets
import threading
import time
from contextlib import ExitStack
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

from joongi_hub import updates, workspace_modules, workspace_settings
from joongi_hub.apps import AppSessions
from joongi_hub.connection_transfer import export_connections, import_connections
from joongi_hub.connections import agent_value, configuration, running, state_id
from joongi_hub.errors import RpcError
from joongi_hub.local_auth import authenticate_local, local_token
from joongi_hub.search import DEFAULT_DETAIL, DEFAULT_LIMIT
from joongi_hub.security_events import record
from joongi_hub.upstream import MAX_MESSAGE, MODERN, VERSIONS, validate_server
from joongi_hub.workflow import storage_usage

STATIC = Path(__file__).parent / "static"
SESSION_IDLE = 8 * 3600


def connection_key(headers, profile):
    # A modern client may send an opaque, per-connection capability instead of a legacy session.
    value = headers.get("X-Joongi-Connection")
    if not value:
        return None
    if not re.fullmatch(r"[A-Za-z0-9_-]{43}", value):
        raise RpcError(-32602, "Invalid local connection ID")
    return "modern-" + hashlib.sha256((profile + "." + value).encode()).hexdigest()


class HubServer(ThreadingHTTPServer):
    daemon_threads = True
    request_queue_size = 16

    def __init__(self, address, hub, temporary=None):
        self.hub = hub
        self.apps = AppSessions(hub)
        self.temporary = temporary
        self.private_token = secrets.token_urlsafe(32) if temporary else None
        if not temporary:
            local_token(hub.state_dir, management=True)
            local_token(hub.state_dir)
        self.instance_id = secrets.token_urlsafe(24)
        self.sessions = {}
        self.session_lock = threading.RLock()
        self.next_reap = 0
        self.reaper = None
        self.slots = threading.BoundedSemaphore(32)
        self.auth_failures = {}
        super().__init__(address, Handler)
        self.hub.auth.callback_url = f"http://127.0.0.1:{self.server_address[1]}/oauth/callback"
        self.profile_apps = {"global": self.apps}

    @property
    def token(self):
        return self.private_token or local_token(self.hub.state_dir, management=True)

    def apps_for(self, hub):
        session = self.profile_apps.get(hub.profile_id)
        if session is None or session.hub is not hub:
            session = AppSessions(hub)
            self.profile_apps[hub.profile_id] = session
        return session

    def close_session(self, context):
        hub = (
            self.hub
            if context["profile"] == "global"
            else self.hub.profile_hubs.get(context["profile"])
        )
        if hub:
            hub.close_session(context["owner"])

    def service_actions(self):
        # Session cleanup can wait for child processes. Keep the listener responsive.
        now = time.monotonic()
        if now < self.next_reap or (self.reaper and self.reaper.is_alive()):
            return
        self.next_reap = now + 30
        with self.session_lock:
            if not any(
                ctx.get("last_used", time.monotonic()) <= now - SESSION_IDLE
                and not ctx.get("in_flight")
                for ctx in self.sessions.values()
            ):
                return
        self.reaper = threading.Thread(target=self.reap_sessions, daemon=True)
        self.reaper.start()

    def reap_sessions(self):
        with self.session_lock:
            cutoff = time.monotonic() - SESSION_IDLE
            expired = [
                self.sessions.pop(key)
                for key, ctx in list(self.sessions.items())
                if ctx.get("last_used", time.monotonic()) <= cutoff and not ctx.get("in_flight")
            ]
        for context in expired:
            self.close_session(context)

    def process_request(self, request, client_address):
        if not self.slots.acquire(blocking=False):
            request.close()
            return
        try:
            super().process_request(request, client_address)
        except Exception:
            self.slots.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.slots.release()


class Handler(BaseHTTPRequestHandler):
    server_version = "JoongiHub"
    protocol_version = "HTTP/1.1"

    def setup(self):
        super().setup()
        self.connection.settimeout(25)

    def handle(self):
        try:
            super().handle()
        except (ConnectionResetError, BrokenPipeError):
            self.close_connection = True

    def log_message(self, format, *args):
        # Request bodies, resource paths, tokens and tool arguments are never logged.
        pass

    def send_data(
        self, status, data=None, content_type="application/json; charset=utf-8", headers=None
    ):
        body = data if isinstance(data, bytes) else json.dumps(data, ensure_ascii=False).encode()
        if status == 204:
            body = b""
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
            "connect-src 'self'; frame-src 'self'; frame-ancestors 'none'; "
            "base-uri 'none'; form-action 'self'",
        )
        if getattr(self, "next_local_token", None):
            self.send_header("X-Hub-Next-Token", self.next_local_token)
        for key, value in (headers or {}).items():
            self.send_header(key, value)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def reject_authentication(self, scope, status, message, headers=None):
        now = time.monotonic()
        with self.server.session_lock:
            start, count = self.server.auth_failures.get(scope, (now, 0))
            if now - start >= 60:
                start, count = now, 0
            count += 1
            self.server.auth_failures[scope] = (start, count)
        # Valid credentials are checked first and can never be locked out by bad callers.
        if count <= 21:
            record(
                self.server.hub.state_dir,
                "authentication_limited" if count == 21 else "authentication_denied",
                scope,
            )
        self.close_connection = True
        if count > 20:
            self.send_data(
                429,
                {"error": "인증 실패가 반복됐습니다. 잠시 후 다시 시도하세요."},
                headers={"Retry-After": "60", "Connection": "close"},
            )
        else:
            self.send_data(
                status, {"error": message}, headers={**(headers or {}), "Connection": "close"}
            )
        return False

    def guard(self):
        self.next_local_token = None
        host = self.headers.get("Host", "")
        port = self.server.server_address[1]
        allowed = {f"127.0.0.1:{port}", f"localhost:{port}"}
        if host not in allowed:
            self.send_data(403, {"error": "Untrusted Host header"})
            return False
        origin = self.headers.get("Origin")
        if origin and origin not in {"http://" + value for value in allowed}:
            self.send_data(403, {"error": "Cross-origin requests are not allowed"})
            return False
        if self.headers.get("Sec-Fetch-Site") == "cross-site":
            self.send_data(403, {"error": "Cross-site requests are not allowed"})
            return False
        path = unquote(urlparse(self.path).path)
        if path == "/mcp" or path.startswith("/mcp/projects/"):
            if self.server.temporary:
                self.send_data(
                    403, {"error": "임시 설정 화면은 MCP HTTP 연결을 제공하지 않습니다."}
                )
                return False
            profile = (
                path.removeprefix("/mcp/projects/")
                if path.startswith("/mcp/projects/")
                else "global"
            )
            supplied = self.headers.get("Authorization", "")
            renewed = authenticate_local(
                self.server.hub.state_dir,
                supplied[7:] if supplied.startswith("Bearer ") else "",
                profile,
            )
            if not renewed:
                return self.reject_authentication(
                    "mcp",
                    401,
                    "HTTP MCP 연결 자격증명이 필요합니다.",
                    {"WWW-Authenticate": 'Bearer realm="joongi-hub"'},
                )
            if self.headers.get("X-Hub-Profile", profile) != profile:
                self.send_data(400, {"error": "이 연결의 프로젝트를 변경할 수 없습니다."})
                return False
        elif path.startswith("/api/v1/"):
            supplied = self.headers.get("X-Hub-Token", "")
            self.next_local_token = (
                (
                    self.server.private_token
                    if supplied.isascii()
                    and secrets.compare_digest(supplied, self.server.private_token)
                    else None
                )
                if self.server.temporary
                else authenticate_local(self.server.hub.state_dir, supplied, management=True)
            )
            if not self.next_local_token:
                return self.reject_authentication(
                    "management", 403, "Open the local panel to obtain an API session"
                )
            section = path.split("/", 4)[3]
            if (
                not self.server.hub.has_runtime
                and section == "workspace"
                or (
                    not self.server.hub.has_hub
                    and section
                    not in {
                        "workspace",
                        "state",
                        "session",
                        "runtime",
                        "panel",
                        "projects",
                        "connection",
                        "updates",
                        "permissions",
                        "call",
                    }
                )
            ):
                self.send_data(404, {"error": "Feature not installed"})
                return False
        return True

    def mcp_path(self):
        return self.path == "/mcp" or self.path.startswith("/mcp/projects/")

    def path_profile(self):
        if not self.path.startswith("/mcp/projects/"):
            return None
        identity = self.path.removeprefix("/mcp/projects/")
        self.server.hub.projects.get(identity)
        return identity

    def read_json(self):
        if self.headers.get("Transfer-Encoding"):
            raise RpcError(-32600, "Transfer-Encoding is not supported")
        if self.headers.get_content_type() != "application/json":
            raise RpcError(-32600, "Content-Type must be application/json")
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError as exc:
            raise RpcError(-32600, "Invalid Content-Length") from exc
        if length <= 0 or length > MAX_MESSAGE:
            raise RpcError(-32600, "Body must contain JSON and be at most 4 MiB")
        try:
            return json.loads(self.rfile.read(length))
        except (ValueError, UnicodeError) as exc:
            raise RpcError(-32700, "Invalid JSON") from exc

    def active_hub(self):
        profile = self.headers.get("X-Hub-Profile", "global")
        if profile == "global" or not self.path.startswith("/api/v1/"):
            return self.server.hub.scoped(profile)
        try:
            hub = self.server.hub.scoped(profile)
        except RpcError:
            hub = None
        if not hub or self.headers.get("X-Hub-Registration") != hub.registration:
            raise RpcError(
                -32602,
                "프로젝트 등록이 바뀌었습니다. 새로고침 후 범위를 다시 선택하세요.",
                {"registration_changed": True},
            )
        return hub

    def do_HEAD(self):
        self.do_GET()

    def do_GET(self):
        self.next_local_token = None
        parsed = urlparse(self.path)
        if parsed.path == "/oauth/callback":
            port = self.server.server_address[1]
            if self.headers.get("Host") not in {f"127.0.0.1:{port}", f"localhost:{port}"}:
                self.send_data(403, {"error": "Untrusted Host header"})
                return
            try:
                states = parse_qs(parsed.query).get("state", [])
                managers = [
                    self.server.hub.auth,
                    *[h.auth for h in self.server.hub.profile_hubs.values()],
                ]
                manager = next(
                    (m for m in managers if len(states) == 1 and states[0] in m.pending), None
                )
                if manager is None:
                    raise RpcError(-32040, "로그인 요청이 만료되었거나 state를 확인할 수 없습니다.")
                manager.complete(parsed.query)
                self.send_data(
                    200,
                    "로그인을 마쳤습니다. 이 창을 닫고 Hub에서 연결 확인을 누르세요.".encode(),
                    "text/plain; charset=utf-8",
                )
            except RpcError:
                self.send_data(
                    400,
                    "로그인을 완료하지 못했습니다. Hub에서 다시 시작하세요.".encode(),
                    "text/plain; charset=utf-8",
                )
            return
        if not self.guard():
            return
        parsed = urlparse(self.path)
        path = unquote(parsed.path)
        query = parse_qs(parsed.query)
        try:
            hub = self.server.hub if path in ("/api/v1/panel", "/healthz") else self.active_hub()
            if path == "/api/v1/updates":
                self.send_data(200, hub.updates.status())
            elif path == "/api/v1/project-setup/catalog":
                self.send_data(200, hub.project_setup.catalog())
            elif path == "/api/v1/project-setup":
                self.send_data(200, hub.project_setup.view())
            elif path == "/api/v1/environment":
                manager = hub.environments
                with manager.lock, manager.vault.lock:
                    data = manager.inspect(manager.vault.state(), True)
                self.send_data(200, data)
            elif path == "/api/v1/secrets":
                self.send_data(200, hub.secret_manager.view())
            elif path == "/api/v1/panel":
                self.send_data(
                    200,
                    {
                        "mode": "temporary" if self.server.temporary else "persistent",
                        "components": list(self.server.hub.components),
                        "instance": self.server.instance_id,
                    },
                )
            elif path == "/api/v1/permissions":
                self.send_data(200, hub.tool_policy.grants())
            elif path == "/api/v1/approvals":
                self.send_data(200, hub.owner_reviews.list() + hub.tool_policy.list())
            elif path == "/api/v1/projects":
                with self.server.hub.projects.lock:
                    records = [
                        {
                            **item,
                            "connection": self.server.hub.profile_connection(
                                item["id"], direct_http=False
                            ),
                        }
                        for item in self.server.hub.projects.for_management()
                    ]
                self.send_data(200, {"projects": records, "active": hub.profile_id})
            elif path == "/api/v1/skill-management/status":
                self.send_data(200, hub.skill_manager.status())
            elif path == "/api/v1/connection":
                settings = hub.connection_settings.get()
                if self.server.temporary:
                    active = running(self.server.hub.state_dir) or {}
                    runtime = {
                        "running": bool(active),
                        "url": active.get("url", settings["url"]),
                        "instance": active.get("instance"),
                    }
                else:
                    runtime = {
                        "running": True,
                        "url": f"http://127.0.0.1:{self.server.server_port}",
                        "instance": self.server.instance_id,
                    }
                connection = configuration(
                    self.server.hub,
                    hub.profile_id,
                    wsl_distribution=parse_qs(parsed.query, keep_blank_values=True).get(
                        "wsl", [None]
                    )[0],
                    direct_http=query.get("direct") == ["1"],
                )
                self.send_data(
                    200,
                    {
                        "settings": settings,
                        "inherited": bool(hub.project and hub.connection_settings.local() is None),
                        "state_dir": str(hub.state_dir),
                        "connection": connection,
                        "configured": bool(
                            hub.connection_settings.local()
                            or self.server.hub.connection_settings.local()
                        ),
                        "runtime": runtime,
                        "wsl_distribution": updates.wsl_distribution(),
                        "agents": {
                            name: agent_value(name, connection)
                            for name in (
                                "claude",
                                "codex",
                                "cursor",
                                "copilot",
                                "gemini",
                                "opencode",
                            )
                        },
                    },
                )
            elif path == "/healthz":
                self.send_data(
                    200,
                    {
                        "status": "ok",
                        "components": list(self.server.hub.components),
                        "temporary": bool(self.server.temporary),
                        "instance": self.server.instance_id,
                        "state_id": state_id(self.server.hub.state_dir),
                    },
                )
            elif path.startswith("/apps/"):
                profile = query.get("profile", [hub.profile_id])[0]
                app = self.server.apps_for(self.server.hub.scoped(profile)).get(
                    path.removeprefix("/apps/")
                )
                body = app["html"].encode("utf-8")
                self.send_response(200)
                for key, value in {
                    "Content-Type": "text/html; charset=utf-8",
                    "Content-Length": str(len(body)),
                    "Cache-Control": "no-store",
                    "Content-Security-Policy": app["policy"],
                    "X-Content-Type-Options": "nosniff",
                    "Referrer-Policy": "no-referrer",
                }.items():
                    self.send_header(key, value)
                self.end_headers()
                if self.command != "HEAD":
                    self.wfile.write(body)
            elif path == "/api/v1/session":
                self.send_data(200, {"token": self.next_local_token})
            elif path == "/api/v1/state":
                self.send_data(200, hub.state())
            elif path == "/api/v1/workspace/monitor":
                info = workspace_modules.invoke(
                    hub.workspace, hub.project, workspace_modules.CAPACITY, {}
                )
                self.send_data(
                    200,
                    {
                        "modules": info["modules"],
                        "hub_memory": info["hub_memory"],
                        "services": info.get("shared_services", []),
                        "insights": hub.workspace.insights(hub.project),
                    },
                )
            elif path == "/api/v1/workspace/settings":
                self.send_data(200, workspace_settings.owner(hub.workspace, hub.project))
            elif path == "/api/v1/workspace":
                self.send_data(200, hub.workspace.status(hub.project, query.get("id", [None])[0]))
            elif path == "/api/v1/workspace/volumes":
                if not hub.project:
                    raise RpcError(-32602, "볼륨을 조회할 프로젝트를 선택하세요.")
                self.send_data(200, hub.workspace.volumes(hub.project))
            elif path == "/api/v1/workspace/files":
                if not hub.project:
                    raise RpcError(-32602, "파일 용량을 확인할 프로젝트를 선택하세요.")
                self.send_data(200, storage_usage(hub.project["root"]))
            elif path == "/api/v1/context":
                self.send_data(200, hub.context_shares.listing(hub.project))
            elif path == "/api/v1/context/read":
                self.send_data(
                    200,
                    hub.context_shares.read(hub.project, query.get("id", [""])[0], management=True),
                )
            elif path == "/api/v1/servers/export":
                self.send_data(200, export_connections(hub.registry))
            elif path == "/api/v1/catalog/settings":
                self.send_data(200, hub.catalog_settings())
            elif path == "/api/v1/catalog/item":
                self.send_data(
                    200, hub.catalog_item(query.get("kind", [""])[0], query.get("name", [""])[0])
                )
            elif path == "/api/v1/catalog/usage":
                self.send_data(
                    200,
                    hub.usage_stats.snapshot(
                        enabled=hub.catalog_preferences.get()["usage_enabled"]
                    ),
                )
            elif path == "/api/v1/search":
                raw_limit = query.get("limit", [str(DEFAULT_LIMIT)])[0]
                if (
                    not 1 <= len(raw_limit) <= 3
                    or not raw_limit.isascii()
                    or not raw_limit.isdecimal()
                ):
                    raise RpcError(-32602, "Search limit must be an integer from 1 to 100")
                self.send_data(
                    200,
                    hub.search(
                        query.get("q", [""])[0],
                        kind=query.get("kind", ["all"])[0],
                        detail=query.get("detail", [DEFAULT_DETAIL])[0],
                        limit=int(raw_limit),
                    ),
                )
            elif path.startswith("/api/v1/skills/"):
                name = path.removeprefix("/api/v1/skills/")
                self.send_data(200, hub.read_skill(name, query.get("path", ["SKILL.md"])[0]))
            elif path == "/api/v1/tasks":
                self.send_data(200, hub.management_tasks())
            elif path == "/mcp" or path.startswith("/mcp/projects/"):
                self.send_data(
                    405,
                    {"error": "Use POST for MCP; subscriptions are not offered"},
                    headers={"Allow": "POST"},
                )
            elif path == "/" or path.startswith("/static/"):
                relative = "index.html" if path == "/" else path.removeprefix("/static/")
                target = (STATIC / relative).resolve()
                if not target.is_relative_to(STATIC.resolve()) or not target.is_file():
                    self.send_data(404, {"error": "Not found"})
                    return
                mime = mimetypes.guess_type(str(target))[0] or "application/octet-stream"
                self.send_data(200, target.read_bytes(), mime + "; charset=utf-8")
            else:
                self.send_data(404, {"error": "Not found"})
        except RpcError as exc:
            error = {"error": str(exc), "code": exc.code}
            if exc.data == {"registration_changed": True}:
                error["data"] = exc.data
            self.send_data(400, error)
        except Exception:
            self.send_data(500, {"error": "Local request failed"})

    def do_POST(self):
        if not self.guard():
            self.close_connection = True
            return
        locks = ExitStack()
        body = None
        try:
            body = self.read_json()
            if self.mcp_path():
                self.handle_mcp(body)
                return
            if self.headers.get("X-Hub-Profile", "global") != "global" and (
                self.path
                in {
                    "/api/v1/workspace/submit",
                    "/api/v1/workspace/storage",
                    "/api/v1/workspace/lease",
                    "/api/v1/workspace/settings",
                    "/api/v1/workspace/stop",
                    "/api/v1/secrets",
                    "/api/v1/environment",
                    "/api/v1/project-setup",
                    "/api/v1/connection/apply",
                    "/api/v1/skill-management/apply",
                }
            ):
                locks.enter_context(self.server.hub.projects.lock)
            hub = self.server.hub if self.path.startswith("/api/v1/panel/") else self.active_hub()
            if not isinstance(body, dict):
                raise RpcError(-32602, "Request body must be an object")
            if self.path == "/api/v1/updates":
                if hub.project:
                    raise RpcError(-32602, "공용 범위에서 업데이트를 관리하세요.")
                if set(body) == {"mode"}:
                    result = hub.updates.mode(body["mode"])
                elif set(body) == {"revision"} and isinstance(body["revision"], str):
                    result = hub.updates.check(approval=body["revision"])
                elif body == {"action": "check"}:
                    result = hub.updates.check()
                else:
                    raise RpcError(-32602, "업데이트 설정을 확인하세요.")
                self.send_data(200, result)
            elif self.path == "/api/v1/project-setup":
                self.send_data(200, hub.project_setup.manage(body))
            elif self.path == "/api/v1/environment":
                self.send_data(200, hub.environments.manage(body))
            elif self.path == "/api/v1/secrets":
                self.send_data(200, hub.secret_manager.manage(body))
            elif self.path == "/api/v1/panel/heartbeat" or self.path == "/api/v1/panel/close":
                if not self.server.temporary or set(body) != {"page"}:
                    raise RpcError(-32602, "임시 설정 창을 확인하세요.")
                self.server.temporary.touch(body["page"], close=self.path.endswith("/close"))
                self.send_data(200, {"ok": True})
            elif self.path.startswith("/api/v1/approvals/"):
                if set(body) - {"approve", "scope"} or type(body.get("approve")) is not bool:
                    raise RpcError(-32602, "승인 여부를 지정하세요.")
                identity = self.path.removeprefix("/api/v1/approvals/")
                inbox = hub.owner_reviews if identity.startswith("local-") else hub.tool_policy
                self.send_data(
                    200, inbox.decide(identity, body["approve"], body.get("scope", "once"))
                )
            elif self.path == "/api/v1/permissions/auto":
                if (
                    set(body) != {"server", "tools", "profile", "revision"}
                    or body["profile"] != hub.profile_id
                    or not isinstance(body["server"], str)
                ):
                    raise RpcError(-32602, "현재 프로젝트와 연결을 확인하세요.")
                client = hub.client(body["server"])
                if not client or not client.version:
                    raise RpcError(-32602, "서버를 연결한 뒤 다시 시도하세요.")
                epoch = hub.auth.consent_epoch(client.config)
                if body["revision"] != hub.tool_policy.review_revision(client.config, epoch):
                    raise RpcError(-32602, "연결이나 계정이 변경됐습니다. 다시 확인하세요.")
                self.send_data(
                    200,
                    hub.tool_policy.enable_reads(
                        client.config,
                        client.tools,
                        body["tools"],
                        epoch,
                    ),
                )
            elif self.path == "/api/v1/catalog/settings":
                self.send_data(
                    200,
                    hub.configure_catalog(body, revision=self.headers.get("X-Hub-Revision", "")),
                )
            elif self.path in ("/api/v1/workspace/lease", "/api/v1/workspace/submit") and not (
                isinstance(body.get("revision"), str) and body["revision"]
            ):
                raise RpcError(-32602, "새로고침 후 실행 구성을 다시 확인하세요.")
            elif self.path == "/api/v1/workspace/lease":
                self.send_data(
                    200,
                    workspace_modules.invoke(
                        hub.workspace, hub.project, workspace_modules.LEASE, body
                    ),
                )
            elif self.path == "/api/v1/workspace/storage":
                self.send_data(
                    200,
                    workspace_modules.invoke(
                        hub.workspace,
                        hub.project,
                        workspace_modules.CAPACITY,
                        {"storage": body},
                        panel=True,
                    ),
                )
            elif self.path == "/api/v1/workspace/settings":
                self.send_data(200, workspace_settings.owner(hub.workspace, hub.project, body))
            elif self.path == "/api/v1/workspace/stop":
                self.send_data(200, hub.workspace.request_stop(hub.project, body))
            elif self.path == "/api/v1/workspace/submit":
                if not body.get("request_id"):
                    raise RpcError(-32602, "재시도에는 처음 사용한 request_id가 필요합니다.")
                self.send_data(200, hub.workspace.invoke(hub.project, "hub_workspace_submit", body))
            elif self.path == "/api/v1/workspace/pause":
                if hub.project or set(body) != {"paused"}:
                    raise RpcError(-32602, "공용 범위에서만 새 작업을 일시 중지할 수 있습니다.")
                self.send_data(200, hub.workspace.pause(body["paused"]))
            elif self.path == "/api/v1/context/revoke":
                if hub.project or set(body) != {"id"}:
                    raise RpcError(-32602, "공용 범위에서 철회할 공유 문서를 지정하세요.")
                hub.context_shares.revoke(body["id"])
                self.send_data(200, {"revoked": body["id"]})
            elif self.path == "/api/v1/context/preview" or self.path == "/api/v1/context/publish":
                preview = self.path.endswith("/preview")
                fields = (
                    {"source", "target", "path"}
                    if preview
                    else {"source", "target", "path", "sha256", "preview_id"}
                )
                if (
                    hub.project
                    or set(body) != fields
                    or not all(isinstance(body[key], str) for key in fields)
                ):
                    raise RpcError(-32602, "공용 범위에서 출처·대상 프로젝트와 문서를 확인하세요.")
                args = (body["source"], body["target"], body["path"])
                shares = hub.context_shares
                result = (
                    shares.exposed(shares.preview(*args), content=True)
                    if preview
                    else shares.publish(*args, body["sha256"], body["preview_id"])
                )
                self.send_data(200, result)
            elif self.path == "/api/v1/catalog/reset":
                if body:
                    raise RpcError(-32602, "Reset takes no arguments")
                self.send_data(
                    200,
                    hub.configure_catalog(
                        reset=True, revision=self.headers.get("X-Hub-Revision", "")
                    ),
                )
            elif self.path == "/api/v1/catalog/usage/reset":
                if body:
                    raise RpcError(-32602, "Usage reset takes no arguments")
                hub.usage_stats.reset()
                self.send_data(200, {"reset": True})
            elif self.path == "/api/v1/connection":
                self.send_data(200, hub.connection_settings.put(body))
            elif self.path == "/api/v1/connection/plan":
                if set(body) != {"agents"}:
                    raise RpcError(-32602, "에이전트 선택을 확인하세요.")
                self.send_data(200, hub.agent_connections.plan(body["agents"]))
            elif self.path == "/api/v1/connection/apply":
                if set(body) != {"plan_id"}:
                    raise RpcError(-32602, "연결 계획을 확인하세요.")
                self.send_data(200, hub.agent_connections.apply(body["plan_id"]))
            elif self.path == "/api/v1/runtime/stop":
                if self.server.temporary or body != {"instance": self.server.instance_id}:
                    raise RpcError(-32602, "실행 중인 Hub를 다시 확인하세요.")
                self.send_data(200, {"stopping": True})
                threading.Thread(target=self.server.shutdown, daemon=True).start()
            elif self.path == "/api/v1/projects":
                if hub.project:
                    raise RpcError(-32602, "공용 범위에서 프로젝트를 관리하세요.")
                self.send_data(
                    200,
                    self.server.hub.projects.save_reviewed(
                        body,
                        self.headers.get("X-Hub-Project-Revision"),
                        runtime_only=not hub.has_hub,
                    ),
                )
            elif self.path == "/api/v1/skill-management/plan":
                if set(body) - {"operation", "names", "agents", "refresh"}:
                    raise RpcError(-32602, "계획 필드를 확인하세요.")
                self.send_data(200, hub.skill_manager.plan(**body))
            elif self.path == "/api/v1/skill-management/apply":
                self.send_data(200, hub.skill_manager.apply(body.get("plan_id")))
            elif self.path == "/api/v1/auth/cleanup":
                self.send_data(200, {"pending": hub.auth.cleanup(retry=True)})
            elif self.path.startswith("/api/v1/auth/"):
                parts = self.path.split("/")
                if len(parts) != 6:
                    raise RpcError(-32602, "인증 경로를 확인하세요.")
                with hub.reviewed_server(parts[4], self.headers.get("X-Hub-Revision")) as config:
                    action = parts[5]
                    if action == "login":
                        result = hub.auth.begin(
                            config,
                            redirect=f"http://127.0.0.1:{self.server.server_address[1]}/oauth/callback",
                        )
                    elif action == "credentials":
                        result = hub.auth.set_manual(config, body)
                    elif action == "poll":
                        result = hub.auth.poll(config, body.get("login_id"))
                    elif action == "logout":
                        result = hub.auth.logout(config)
                    else:
                        raise RpcError(-32602, "지원하지 않는 인증 동작입니다.")
                self.send_data(200, result)
            elif self.path == "/api/v1/servers":
                config = validate_server(body)
                with hub.registration_lock():
                    if any(c["id"] == config["id"] for c in hub.registry.list()):
                        with hub.reviewed_server(
                            config["id"], self.headers.get("X-Hub-Revision")
                        ) as previous:
                            if previous.get("inherited"):
                                raise RpcError(-32602, "공용 연결은 공용 범위에서 수정하세요.")
                            result = hub.register(config)
                    else:
                        if self.headers.get("X-Hub-Revision"):
                            raise RpcError(-32602, "연결이 제거됐습니다. 새로고침하세요.")
                        result = hub.register(config)
                self.send_data(200, result)
            elif self.path == "/api/v1/servers/new":
                config = validate_server(body)
                if not hub.add_registrations([config])["added"]:
                    raise RpcError(-32602, "이 범위에서 이미 사용하는 MCP 또는 스킬 출처 ID입니다.")
                self.send_data(200, config)
            elif self.path == "/api/v1/servers/import/preview":
                records = import_connections(body)
                self.send_data(200, {"servers": body["servers"], "count": len(records)})
            elif self.path == "/api/v1/servers/import":
                self.send_data(200, hub.add_registrations(import_connections(body)))
            elif self.path == "/api/v1/apps":
                binding = hub.reviewed_connection(
                    body.get("server"), self.headers.get("X-Hub-Revision")
                )
                self.send_data(
                    200,
                    self.server.apps_for(hub).prepare(
                        body["server"], body.get("tool"), expected_connection=binding
                    ),
                )
            elif self.path.startswith("/api/v1/apps/") and self.path.endswith("/close"):
                self.server.apps_for(hub).close(self.path.split("/")[-2])
                self.send_data(204)
            elif self.path.startswith("/api/v1/apps/") and self.path.endswith("/rpc"):
                self.send_data(
                    200,
                    self.server.apps_for(hub).request(
                        self.path.split("/")[-2], body.get("method"), body.get("params", {})
                    ),
                )
            elif self.path.startswith("/api/v1/servers/") and self.path.endswith("/settings"):
                if len(self.path.split("/")) != 6:
                    raise RpcError(-32602, "등록한 MCP를 선택하세요.")
                self.send_data(200, hub.update_section(self.path.split("/")[-2], body))
            elif self.path.startswith("/api/v1/servers/") and self.path.endswith("/probe"):
                identity = self.path.split("/")[-2]
                binding = hub.reviewed_connection(
                    identity, self.headers.get("X-Hub-Revision"), probe=True
                )
                self.send_data(200, hub.probe(identity, expected_connection=binding))
            elif self.path.startswith("/api/v1/servers/") and self.path.endswith("/enable"):
                if body or len(self.path.split("/")) != 6:
                    raise RpcError(-32602, "활성화할 MCP를 확인하세요.")
                with hub.reviewed_server(
                    self.path.split("/")[-2], self.headers.get("X-Hub-Revision")
                ) as config:
                    if config.get("inherited"):
                        raise RpcError(-32602, "공용 범위에서 연결을 켜세요.")
                    hub.registry.enable(config["id"])
                self.send_data(200, {"enabled": True})
            elif self.path == "/api/v1/call":
                name, arguments = body.get("name"), body.get("arguments", {})
                if not isinstance(name, str) or not isinstance(arguments, dict):
                    raise RpcError(-32602, "Tool name and arguments are required")
                target = arguments.get("name") if name == "hub_call" else name
                binding = None
                if isinstance(target, str) and "__" in target:
                    binding = hub.reviewed_connection(
                        target.split("__", 1)[0], self.headers.get("X-Hub-Revision")
                    )
                elif not isinstance(target, str) or not target.startswith("hub_"):
                    raise RpcError(-32602, "서버와 도구 이름을 함께 지정하세요.")
                result = (
                    hub.start_task(name, arguments, "ui", expected_connection=binding)
                    if body.get("task")
                    else hub.invoke(name, arguments, expected_connection=binding)
                )
                self.send_data(200, result)
            elif self.path.startswith("/api/v1/tasks/") and self.path.endswith("/cancel"):
                self.send_data(200, hub.cancel_task(self.path.split("/")[-2]))
            elif self.path.startswith("/api/v1/tasks/") and self.path.endswith("/input"):
                try:
                    result = hub.respond_task(self.path.split("/")[-2], body.get("inputResponses"))
                except RpcError as exc:
                    if (
                        not getattr(exc, "consent_required", False)
                        or exc.data.get("next_method") != "tasks/update"
                    ):
                        raise
                    result = {"status": "approval_required", "approval_id": exc.data["approval_id"]}
                self.send_data(200, result)
            else:
                self.send_data(404, {"error": "Not found"})
        except RpcError as exc:
            self.close_connection = True
            status = 400 if exc.code in {-32600, -32602, -32700} else 502
            if self.mcp_path():
                self.send_data(
                    status,
                    {
                        "jsonrpc": "2.0",
                        "id": body.get("id") if isinstance(body, dict) else None,
                        "error": exc.as_dict(),
                    },
                )
            else:
                self.send_data(status, {"error": str(exc), "code": exc.code, "data": exc.data})
        except Exception:
            self.close_connection = True
            self.send_data(500, {"error": "Local request failed"})
        finally:
            locks.close()

    def handle_mcp(self, body):
        if not isinstance(body, dict):
            raise RpcError(-32600, "JSON-RPC batching is not supported")
        params = body.get("params", {})
        if not isinstance(params, dict):
            raise RpcError(-32602, "params must be an object")
        meta = params.get("_meta", {})
        if not isinstance(meta, dict):
            raise RpcError(-32602, "_meta must be an object")
        profile = self.path_profile() or "global"
        if meta.get("joongi-hub/profile", profile) != profile:
            raise RpcError(-32602, "이 연결의 프로젝트를 변경할 수 없습니다.")
        metadata_version = meta.get("io.modelcontextprotocol/protocolVersion")
        header_version = self.headers.get("MCP-Protocol-Version")
        if metadata_version and header_version and metadata_version != header_version:
            raise RpcError(-32600, "Protocol header and request metadata disagree")
        headers = {}
        self.server.reap_sessions()
        initializing = body.get("method") == "initialize"
        legacy = initializing or (
            metadata_version != MODERN and body.get("method") != "server/discover"
        )
        if initializing:
            session_id = secrets.token_urlsafe(24)
            context = {
                "owner": session_id,
                "profile": profile,
            }
            with self.server.session_lock:
                if len(self.server.sessions) >= 256:
                    raise RpcError(-32000, "Session limit reached. Close unused sessions.")
                context.update(last_used=time.monotonic(), in_flight=1)
                self.server.sessions[session_id] = context
            headers["Mcp-Session-Id"] = session_id
        elif metadata_version == MODERN or body.get("method") == "server/discover":
            session_id = connection_key(self.headers, profile)
            context = {
                "owner": "http-local",
                "version": metadata_version or MODERN,
                "profile": profile,
            }
            if session_id:
                with self.server.session_lock:
                    stored = self.server.sessions.get(session_id)
                    if not stored:
                        if len(self.server.sessions) >= 256:
                            raise RpcError(-32000, "Session limit reached. Close unused sessions.")
                        stored = {
                            "owner": secrets.token_urlsafe(32),
                            "version": MODERN,
                            "profile": profile,
                            "last_used": time.monotonic(),
                            "in_flight": 0,
                        }
                        self.server.sessions[session_id] = stored
                    stored["in_flight"] += 1
                    context = stored
        else:
            session_id = self.headers.get("Mcp-Session-Id", "")
            with self.server.session_lock:
                context = (
                    self.server.sessions.get(session_id)
                    if not session_id.startswith("modern-")
                    else None
                )
                if context and profile != context["profile"]:
                    raise RpcError(-32602, "MCP 세션과 요청의 프로젝트가 다릅니다.")
                if context and header_version and header_version not in VERSIONS:
                    raise RpcError(
                        -32022,
                        "Unsupported protocol version",
                        {"supported": VERSIONS, "requested": header_version},
                    )
                if context:
                    context["in_flight"] = context.get("in_flight", 0) + 1
            if context is None:
                self.send_data(
                    404,
                    {
                        "jsonrpc": "2.0",
                        "id": body.get("id"),
                        "error": {
                            "code": -32000,
                            "message": "Initialize a legacy session or send modern metadata",
                        },
                    },
                )
                return
        result = None
        try:
            context["http"] = True
            result = self.server.hub.rpc(body, context)
        finally:
            if legacy or session_id:
                with self.server.session_lock:
                    context["in_flight"] -= 1
                    context["last_used"] = time.monotonic()
                    if initializing and (not result or "error" in result):
                        self.server.sessions.pop(session_id, None)
                        headers.clear()
                    closed = session_id not in self.server.sessions
                if closed:
                    self.server.close_session(context)
        self.send_data(
            200 if result is not None else 202,
            result if result is not None else b"",
            headers=headers,
        )

    def do_DELETE(self):
        if not self.guard():
            return
        # DELETE bodies are unused. Close rather than leave unread bytes on keep-alive.
        if self.headers.get("Content-Length", "0") != "0" or self.headers.get("Transfer-Encoding"):
            self.close_connection = True
        if self.path.startswith("/api/v1/permissions/"):
            try:
                self.send_data(
                    200,
                    self.active_hub().tool_policy.revoke_grant(
                        self.path.removeprefix("/api/v1/permissions/")
                    ),
                )
            except RpcError as exc:
                self.send_data(400, {"error": str(exc)})
        elif self.path.startswith("/api/v1/projects/"):
            identity = self.path.split("/")[-1]
            try:
                if self.headers.get("X-Hub-Profile", "global") != "global":
                    raise RpcError(-32602, "공용 범위에서 프로젝트를 관리하세요.")
                self.server.hub.projects.delete_reviewed(
                    identity, self.headers.get("X-Hub-Project-Revision")
                )
                self.send_data(204)
            except RpcError as exc:
                self.send_data(400, {"error": str(exc)})
        elif self.path == "/mcp" or self.path.startswith("/mcp/projects/"):
            session_id = self.headers.get("Mcp-Session-Id", "")
            with self.server.session_lock:
                try:
                    profile = self.path_profile() or self.headers.get("X-Hub-Profile", "global")
                    if session_id.startswith("modern-"):
                        raise RpcError(-32602, "Invalid session ID")
                    session_id = session_id or connection_key(self.headers, profile)
                    context = self.server.sessions.get(session_id)
                    if context and context.get("profile", "global") != profile:
                        raise RpcError(-32602, "MCP 세션과 종료 요청의 범위가 다릅니다.")
                except RpcError as exc:
                    self.send_data(400, {"error": str(exc)})
                    return
                self.server.sessions.pop(session_id, None)
            if context:
                self.server.close_session(context)
            self.send_data(204)
        elif self.path.startswith("/api/v1/servers/"):
            try:
                hub = self.active_hub()
                with hub.reviewed_server(
                    self.path.removeprefix("/api/v1/servers/"), self.headers.get("X-Hub-Revision")
                ) as config:
                    hub.remove(config["id"])
                self.send_data(204)
            except RpcError as exc:
                self.send_data(400, {"error": str(exc)})
        else:
            self.send_data(404, {"error": "Not found"})

    def do_OPTIONS(self):
        self.send_data(405, {"error": "Cross-origin access is not enabled"})
