"""CLI entry points for the local panel and MCP stdio server."""

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

from joongi_hub import __version__
from joongi_hub.connections import ConnectionSettings, running, select_bridge
from joongi_hub.errors import RpcError
from joongi_hub.lifecycle import manage
from joongi_hub.local_auth import LocalAuth
from joongi_hub.native_consent import StdioChannel, review, supports_form
from joongi_hub.server import HubServer
from joongi_hub.service import Hub
from joongi_hub.state_store import (
    default_directory,
    describe,
    import_servers,
    restore_backup,
    temporary,
)
from joongi_hub.storage import atomic_json
from joongi_hub.upstream import MAX_MESSAGE, HttpTransport


def serve_stdio(hub, bridge=None, profile="global"):
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", newline="\n")
    context = {"owner": "stdio-" + str(os.getpid()), "profile": profile, "local_owner": True}

    def send(value):
        print(json.dumps(value, ensure_ascii=False), flush=True)

    if hub:
        hub.updates.startup()
    channel = StdioChannel(sys.stdin.buffer, send, MAX_MESSAGE)
    while True:
        line = channel.next()
        if not line:
            break
        if len(line) > MAX_MESSAGE:
            print(
                json.dumps(
                    {
                        "jsonrpc": "2.0",
                        "id": None,
                        "error": {"code": -32600, "message": "Message exceeds 4 MiB"},
                    }
                ),
                flush=True,
            )
            break
        try:
            message = json.loads(line)
        except (ValueError, UnicodeError):
            result = {
                "jsonrpc": "2.0",
                "id": None,
                "error": {"code": -32700, "message": "Invalid JSON"},
            }
        else:
            # Host responses (including late elicitation replies) are not MCP requests.
            if (
                isinstance(message, dict)
                and "method" not in message
                and ("result" in message or "error" in message)
            ):
                continue
            if not isinstance(message, dict):
                result = {
                    "jsonrpc": "2.0",
                    "id": None,
                    "error": {"code": -32600, "message": "Invalid JSON-RPC request"},
                }
            elif bridge:
                try:
                    params = message.setdefault("params", {})
                    if isinstance(params, dict):
                        meta = params.setdefault("_meta", {})
                        if isinstance(meta, dict):
                            if meta.get("joongi-hub/profile", profile) != profile:
                                raise RpcError(-32602, "이 연결의 프로젝트를 변경할 수 없습니다.")
                            meta["joongi-hub/profile"] = profile
                    params = message.get("params", {})
                    meta = params.get("_meta", {}) if isinstance(params, dict) else {}
                    if isinstance(meta, dict) and meta.get(
                        "io.modelcontextprotocol/protocolVersion"
                    ):
                        bridge.version = meta["io.modelcontextprotocol/protocolVersion"]
                    # Owner-only review is handled in this local process, never
                    # authorized by an HTTP bearer or client-controlled metadata.
                    call = params if message.get("method") == "tools/call" else {}
                    tool_name = call.get("name")
                    tool_args = call.get("arguments", {})
                    if tool_name == "hub_call" and isinstance(tool_args, dict):
                        tool_name, tool_args = tool_args.get("name"), tool_args.get("arguments", {})
                    if tool_name in {
                        "hub_approval_request",
                        "hub_approval_status",
                        "hub_update",
                        "hub_environment",
                        "hub_secret",
                        "hub_open_settings",
                        "hub_catalog_configure",
                        "hub_catalog_reset",
                        "hub_catalog_usage_reset",
                    }:
                        if "task" in params:
                            raise RpcError(
                                -32602, "Approval helpers do not accept task augmentation"
                            )
                        result = hub.rpc(
                            {
                                **message,
                                "params": {**params, "name": tool_name, "arguments": tool_args},
                            },
                            {**context, "version": bridge.version, "ready": True},
                        )
                    else:
                        result = bridge.exchange(message)
                    if isinstance(result, dict) and isinstance(result.get("result"), dict):
                        value = result["result"]
                        meta_value = value.get("_meta", {})
                        data = (
                            meta_value.get("joongi-hub/approval")
                            if isinstance(meta_value, dict)
                            else None
                        )
                        if message.get("method") == "tools/call" and isinstance(data, dict):
                            exc = RpcError(-32043, "사용자 승인 대기", data)
                            hub.approval_error(exc, not supports_form(context, message))
                            result["result"] = hub.approval_result(
                                exc.data, bridge.version == "2026-07-28"
                            )
                        if message.get("method") == "tasks/get" and isinstance(meta_value, dict):
                            waiting = meta_value.get("joongi-hub/approval-wait")
                            if isinstance(waiting, dict) and waiting.get("approval_id"):
                                exc = RpcError(-32043, "사용자 승인 대기", waiting)
                                hub.approval_error(exc, True)
                                meta_value["joongi-hub/approval-wait"] = exc.data
                    if message.get("method") == "initialize" and result and "result" in result:
                        bridge.version = result["result"]["protocolVersion"]
                        context.update(
                            version=bridge.version,
                            capabilities=message.get("params", {}).get("capabilities", {}),
                        )
                except RpcError as exc:
                    result = {"jsonrpc": "2.0", "id": message.get("id"), "error": exc.as_dict()}
            else:
                context["consent_in_host"] = supports_form(context, message)
                result = hub.rpc(message, context)
            if supports_form(context, message) and isinstance(result, dict):
                value = result.get("result", {})
                meta = value.get("_meta", {}) if isinstance(value, dict) else {}
                pending = meta.get("joongi-hub/approval") if isinstance(meta, dict) else None
                if message.get("method") == "tools/call" and isinstance(pending, dict):
                    scoped = hub if profile == hub.profile_id else hub.scoped(profile)
                    accepted, outcome = review(
                        scoped, pending["approval_id"], channel, parent_id=message.get("id")
                    )
                    if accepted:
                        # Retry only this exact original wire request after its one-time grant.
                        channel.deferred.appendleft(line)
                        continue
                    data = {**pending, "host_consent": outcome}
                    data["instructions"] = (
                        "호스트 승인 폼의 결과를 확인하세요. 호출은 실행되지 않았습니다. "
                        "decline/cancel이면 중단하세요. 그 외에는 사용자 요청 시 "
                        "hub_approval_request로 브라우저 승인함을 열 수 있습니다."
                    )
                    result["result"] = hub.approval_result(data, False)
        if result is not None:
            send(result)
        # Do not keep the preceding request/result alive while idle on stdin.
        # Dropping references reduces lifetime; immutable Python data is not zeroized.
        message = result = line = value = meta = pending = None
        params = call = tool_args = data = None


def main(argv=None):
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="backslashreplace")
    parser = argparse.ArgumentParser(description="Local skills and MCP hub")
    parser.add_argument("--version", action="version", version=__version__)
    subparsers = parser.add_subparsers(dest="command")
    from joongi_hub import context_share, workflow, workspace

    workflow.register(subparsers)
    workspace.register(subparsers, default_directory())
    context_share.register(subparsers, default_directory())
    for name in (
        "run",
        "serve",
        "stdio",
        "start",
        "stop",
        "restart",
        "status",
        "open",
        "configure",
        "state",
        "credentials",
        "sandbox",
        "browser",
        "edge-browser",
    ):
        command = subparsers.add_parser(name)
        command.add_argument(
            "--state-dir",
            type=Path,
            default=default_directory(),
        )
        command.add_argument(
            "--skills-dir",
            type=Path,
            default=Path(
                os.environ.get(
                    "JOONGI_HUB_SKILLS_DIR", Path(__file__).resolve().parent.parent / "skills"
                )
            ),
        )
        if name == "run":
            command.add_argument("--profile")
            command.add_argument("--preset", default="dev")
            command.add_argument("argv", nargs=argparse.REMAINDER)
        if name in {"stdio", "configure"}:
            command.add_argument("--mode", choices=["stdio", "hybrid", "http"])
            command.add_argument("--url", help="Local HTTP Hub base URL")
            command.add_argument("--fallback", choices=["stdio", "error"])
        if name in {"stdio", "configure"}:
            command.add_argument(
                "--profile", default="global", help="Registered project ID, or global"
            )
        if name == "serve":
            command.add_argument("--host", choices=["127.0.0.1", "localhost"], default="127.0.0.1")
        if name in {"serve", "start", "restart", "open"}:
            command.add_argument("--port", type=int, default=8765 if name == "serve" else None)
        if name == "state":
            operation = command.add_mutually_exclusive_group()
            operation.add_argument(
                "--import-from",
                type=Path,
                help="Merge server registrations from another state directory",
            )
            operation.add_argument(
                "--restore-backup",
                action="store_true",
                help="Restore a missing server registry from its last committed backup",
            )
        if name == "sandbox":
            command.add_argument(
                "--prepare", action="store_true", help="Prepare the pinned sandbox runtime image"
            )
        if name == "browser":
            command.add_argument(
                "--prepare",
                action="store_true",
                help="Explicitly build the pinned optional Playwright container",
            )
            command.add_argument(
                "--register",
                action="store_true",
                help="Register the prepared browser without starting it",
            )
            command.add_argument("--image", help="Prepared local sha256 image ID")
            command.add_argument(
                "--replace",
                action="store_true",
                help="Replace an existing browser profile after owner review",
            )
            command.add_argument(
                "--origin",
                action="append",
                default=[],
                help="Allowed HTTPS origin; repeat for assets and redirects",
            )
            command.add_argument("--display", choices=["headless", "wayland"], default="headless")
        if name == "edge-browser":
            command.add_argument(
                "--prepare",
                action="store_true",
                help="Prepare pinned Windows companion: personal account access, no OS sandbox",
            )
            command.add_argument(
                "--register",
                action="store_true",
                help="Register the prepared personal Edge mode separately",
            )
            command.add_argument("--replace", action="store_true")
            command.add_argument("--connection-id")
            command.add_argument("--fingerprint")
            command.add_argument(
                "--windows-python", help="WSL preparation only: signed Windows Python exe path"
            )
            command.add_argument(
                "--profile",
                default="Default",
                help="Edge profile directory name: Default or Profile N",
            )
            command.add_argument(
                "--origin",
                action="append",
                default=[],
                help="Enabled top-level HTTPS origin (not a network firewall)",
            )
        if name == "credentials":
            command.add_argument(
                "--rotate-local",
                action="store_true",
                help="Immediately revoke and rotate local HTTP credentials",
            )
            command.add_argument(
                "--migrate",
                action="store_true",
                help="Move legacy plaintext credentials into the OS-protected store",
            )
    args = parser.parse_args(argv or None)
    if not args.command:
        parser.print_help()
        return 0
    if args.command == "workflow":
        return workflow.run(args)
    if args.command == "workspace":
        return workspace.cli(args)
    if args.command == "context":
        return context_share.cli(args)
    args.state_dir = args.state_dir.expanduser().resolve()
    args.skills_dir = args.skills_dir.expanduser().resolve()
    if args.command == "run":
        from joongi_hub.environment import cli

        hub = Hub(args.skills_dir, args.state_dir)
        try:
            return cli(args, hub)
        except RpcError as exc:
            print(str(exc), file=sys.stderr)
            return 1
        except KeyboardInterrupt:
            return 130
        finally:
            hub.close()
    if args.command == "edge-browser":
        from joongi_hub.edge_runtime import cli

        try:
            print(json.dumps(cli(args), ensure_ascii=False))
            return 0
        except (RpcError, ValueError, OSError, subprocess.SubprocessError):
            print(
                "개인 Edge 준비/등록 실패. Windows Python 서명·인터넷·기존 등록을 확인하세요. "
                "자동 우회하지 않습니다.",
                file=sys.stderr,
            )
            return 1
    if args.command == "browser":
        from joongi_hub.browser_runtime import prepare, server_config
        from joongi_hub.storage import Registry

        try:
            if args.prepare == args.register:
                raise RpcError(-32602, "browser --prepare 또는 --register 중 하나를 선택하세요.")
            if args.prepare:
                if args.image or args.origin or args.display != "headless" or args.replace:
                    raise RpcError(-32602, "이미지 준비와 연결 등록은 별도 명령입니다.")
                result = prepare()
            else:
                config = server_config(args.image or "", args.origin, args.display)
                registry = Registry(args.state_dir)
                with registry.lock:
                    old = next((s for s in registry.list() if s["id"] == "playwright"), None)
                    if old is not None and old != config:
                        if (
                            not args.replace
                            or old.get("sandbox", {}).get("backend") != "first-party-browser"
                        ):
                            raise RpcError(
                                -32602,
                                "기존 등록을 보존했습니다. 변경하려면 --replace를 지정하세요.",
                            )
                    registry.put(config)
                result = {
                    "server": "playwright",
                    "registered": True,
                    "display": args.display,
                    "origins": config["sandbox"]["browser_origins"],
                    "started": False,
                }
            print(json.dumps(result, ensure_ascii=False))
            return 0
        except (RpcError, OSError, subprocess.SubprocessError) as error:
            print(str(error), file=sys.stderr)
            return 1
    if args.command == "sandbox":
        from joongi_hub.sandbox import prepare, status

        try:
            print(json.dumps(prepare() if args.prepare else status()))
            return 0
        except RpcError as error:
            print(str(error), file=sys.stderr)
            return 1
    if args.command == "credentials":
        from joongi_hub.auth import AuthManager

        manager = AuthManager(args.state_dir)
        try:
            if args.rotate_local:
                if args.migrate:
                    raise RpcError(-32602, "인증 이전과 로컬 토큰 회전은 따로 실행하세요.")
                from joongi_hub.local_auth import rotate_local_tokens

                print(json.dumps(rotate_local_tokens(args.state_dir)))
                return 0
            with manager.lock:
                if (
                    manager.path.is_symlink()
                    or manager.path.parent.is_symlink()
                    or (manager.path.exists() and manager.path.stat().st_size > 1024**2)
                ):
                    raise RpcError(-32045, "인증 저장소 경로·크기를 확인하세요.")
                value = (
                    manager.store.migrate()
                    if args.migrate
                    else {
                        "storage": manager.store.vault.name,
                        "exists": manager.path.exists(),
                        "requires_plaintext_migration": manager.path.exists()
                        and "protected" not in json.loads(manager.path.read_text(encoding="utf-8")),
                    }
                )
            print(json.dumps(value, ensure_ascii=False))
            return 0
        except (RpcError, OSError, ValueError) as error:
            print(str(error), file=sys.stderr)
            return 1
    if args.command == "state":
        try:
            result = {}
            if args.import_from:
                result = import_servers(args.state_dir, args.import_from)
            elif args.restore_backup:
                result = restore_backup(args.state_dir)
            print(json.dumps({**result, **describe(args.state_dir)}, ensure_ascii=False))
            return 0
        except (RpcError, OSError) as exc:
            print(str(exc), file=sys.stderr)
            return 1
    if args.command in {"serve", "stdio", "start", "open", "restart"}:
        print(f"Joongi Hub state: {args.state_dir}", file=sys.stderr)
        if temporary(args.state_dir):
            print(
                "WARNING: 임시 저장소입니다. 공용 사용에는 기본 영구 저장소를 사용하세요.",
                file=sys.stderr,
            )
    endpoint = args.state_dir / "endpoint.json"
    bridge = None
    if args.command in {"start", "stop", "restart", "status", "open"}:
        try:
            print(
                json.dumps(
                    manage(
                        args.command, args.state_dir, args.skills_dir, getattr(args, "port", None)
                    ),
                    ensure_ascii=False,
                )
            )
            return 0
        except (RpcError, OSError) as exc:
            print(str(exc), file=sys.stderr)
            return 1
    if args.command == "configure":
        hub = Hub(args.skills_dir, args.state_dir)
        try:
            scoped = hub.scoped(args.profile)
            settings = scoped.connection_settings.get()
            for key in ("mode", "url", "fallback"):
                if getattr(args, key) is not None:
                    settings[key] = getattr(args, key)
            scoped.connection_settings.put(settings)
            print(
                json.dumps(
                    {"settings": settings, "connection": hub.profile_connection(args.profile)},
                    ensure_ascii=False,
                )
            )
            return 0
        except RpcError as exc:
            print(str(exc), file=sys.stderr)
            return 1
        finally:
            hub.close()
    hub = None
    if args.command == "stdio":
        try:
            settings = ConnectionSettings(args.state_dir)
            if args.profile != "global":
                from joongi_hub.profiles import Projects

                projects = Projects(args.state_dir)
                settings = ConnectionSettings(
                    projects.state_directory(projects.get(args.profile)), settings
                )
            selected = settings.get()
            for key in ("mode", "url", "fallback"):
                if getattr(args, key) is not None:
                    selected[key] = getattr(args, key)
            selected = ConnectionSettings.validate(selected)
            url = select_bridge(args.state_dir, selected, explicit_url=args.url is not None)
            if url:
                from joongi_hub.connections import mcp_url
                from joongi_hub.local_auth import local_token

                local_token(args.state_dir, args.profile)
                bridge = HttpTransport(
                    {"url": mcp_url(url, args.profile)},
                    auth=LocalAuth(args.state_dir, args.profile),
                )
        except RpcError as exc:
            print(str(exc), file=sys.stderr)
            return 1
    hub = Hub(args.skills_dir, args.state_dir)
    if os.name != "nt":
        import signal

        def terminate(signum, frame):
            raise KeyboardInterrupt

        signal.signal(signal.SIGTERM, terminate)
    try:
        if args.command == "serve":
            if running(args.state_dir):
                parser.error(
                    "A panel already uses this state directory; open its URL or choose --state-dir"
                )
            server = HubServer((args.host, args.port), hub)
            atomic_json(
                endpoint,
                {
                    "pid": os.getpid(),
                    "url": f"http://127.0.0.1:{server.server_address[1]}",
                    "instance": server.instance_id,
                },
            )
            print(f"Joongi Hub http://127.0.0.1:{server.server_address[1]}", file=sys.stderr)
            try:
                server.serve_forever(poll_interval=0.25)
            finally:
                server.server_close()
                endpoint.unlink(missing_ok=True)
        else:
            if bridge or not hub:
                serve_stdio(hub.scoped(args.profile) if hub else None, bridge, args.profile)
            else:
                from joongi_hub.workspace_sessions import Session, current

                session = Session(hub.workspace)
                token = current.set(session)
                try:
                    serve_stdio(hub.scoped(args.profile), None, args.profile)
                finally:
                    current.reset(token)
                    session.close()
    except KeyboardInterrupt:
        pass
    finally:
        if hub:
            hub.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
