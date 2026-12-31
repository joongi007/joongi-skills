"""Read-only stdio probe of a trusted checkout. All Hub state lives in a scratch dir."""

import json
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch


def serve(root, mode, profile, stage, audit):
    sys.path.insert(0, str(root))
    from joongi_hub import components
    from joongi_hub.__main__ import serve_stdio
    from joongi_hub.service import Hub

    def record(**fields):
        with audit.open("a", encoding="utf-8") as file:
            print(json.dumps(fields), file=file)

    installed = ("runtime",) if mode == "workspace" else ("skills", "hub", "runtime")
    with (
        tempfile.TemporaryDirectory() as tmp,
        patch.object(components, "installed", return_value=installed),
    ):
        state = Path(tmp)
        hub = Hub(root / "skills" if "skills" in installed else state / "empty", state / "state")
        try:
            app = hub
            if profile == "project":
                project = hub.projects.put({"id": "demo", "root": str(Path.cwd())})
                app = hub.scoped("demo")
                hub.workspace.configure(
                    project,
                    {
                        "presets": {
                            "dev": {
                                "backend": "compose",
                                "kind": "service",
                                "docker_socket": str(state / "missing.sock"),
                                "components": {"web": {"image": "fixture:local"}},
                            }
                        }
                    },
                )
            if mode == "compact":
                app.configure_catalog({"exposure": "compact"})
            rpc = app.rpc

            def limited(message, context):
                method = message.get("method")
                params = message.get("params") or {}
                allowed = method in {
                    "initialize",
                    "notifications/initialized",
                    "server/discover",
                    "ping",
                    "tools/list",
                }
                if method == "tools/call":
                    valid = (
                        stage == "discovery"
                        and params.get("name") == "hub_workspace_capacity"
                        and params.get("arguments", {}) == {}
                        and not ({"task", "requestState", "inputResponses"} & set(params))
                    )
                    record(event="call", allowed=valid)
                    allowed = valid
                if not allowed:
                    if "id" not in message:
                        return None
                    return {
                        "jsonrpc": "2.0",
                        "id": message["id"],
                        "error": {"code": -32601, "message": "Disabled in this measurement"},
                    }
                response = rpc(message, context)
                result = (response or {}).get("result", {})
                if method in {"initialize", "server/discover"} and "instructions" in result:
                    record(
                        event="discovery",
                        method=method,
                        instructions_chars=len(result["instructions"]),
                        protocol=result.get("protocolVersion") or context.get("version"),
                    )
                if method == "tools/list" and "tools" in result:
                    names = [tool["name"] for tool in result["tools"]]
                    record(
                        event="listing",
                        visible=len(names),
                        capacity="hub_workspace_capacity" in names,
                    )
                return response

            with patch.object(app, "rpc", limited), patch.object(app.updates, "startup"):
                serve_stdio(app, profile=app.profile_id)
        finally:
            hub.close()


if __name__ == "__main__":
    serve(Path(sys.argv[1]), sys.argv[2], sys.argv[3], sys.argv[4], Path(sys.argv[5]))
