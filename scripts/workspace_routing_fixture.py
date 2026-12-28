"""A disposable stdio comparison. No daemon, external MCP calls, shell or owner UI."""

import sys
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from joongi_hub import components  # noqa: E402
from joongi_hub.__main__ import serve_stdio  # noqa: E402
from joongi_hub.service import Hub  # noqa: E402

DIRECT = {"hub_workspace_capacity", "hub_workspace_status", "hub_workspace_submit"}


def serve(tmp, mode):
    # Same tool schemas, caller, queue and budgets. Only the exposed catalog changes.
    installed = ("runtime",) if mode in {"direct", "runtime"} else ("skills", "hub", "runtime")
    with patch.object(components, "installed", return_value=installed):
        root = Hub(tmp / "empty" if "hub" not in installed else ROOT / "skills", tmp / "state")
    try:
        app = root.scoped("demo")
        rpc, tools = app.rpc, app.tools
        if mode == "direct":
            app.tools = lambda: [t for t in tools() if t["name"] in DIRECT]
            app.session_instructions = lambda context=None: ""

        def limited(message, context):
            params = message.get("params") or {}
            method = message.get("method")
            if method == "tools/call":
                name = params.get("name")
                if name == "hub_call" and mode in {"compact", "search-first"}:
                    name = (params.get("arguments") or {}).get("name")
                if name in DIRECT or (
                    mode in {"compact", "search-first"} and name in {"hub_search", "hub_get_item"}
                ):
                    return rpc(message, context)
            elif method in {
                "initialize",
                "server/discover",
                "ping",
                "tools/list",
                "notifications/initialized",
            }:
                return rpc(message, context)
            elif "id" not in message:
                return None
            return {
                "jsonrpc": "2.0",
                "id": message["id"],
                "error": {"code": -32601, "message": "Not available in this offline trial"},
            }

        app.rpc = limited
        serve_stdio(app, profile="demo")
    finally:
        root.close()


if __name__ == "__main__":
    serve(Path(sys.argv[1]), sys.argv[2])
