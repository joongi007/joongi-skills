"""A disposable stdio comparison. No daemon, external MCP calls, shell or owner UI."""

import json
import sys
import time
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from joongi_hub import components, workspace_sessions  # noqa: E402
from joongi_hub.__main__ import serve_stdio  # noqa: E402
from joongi_hub.service import Hub  # noqa: E402

DIRECT = {"hub_workspace_capacity", "hub_workspace_status", "hub_workspace_submit"}


def resume_fixture(app):
    # Simulate an earlier submission on this same stdio connection. The real
    # stop implementation still checks ownership, including the other session.
    session: workspace_sessions.Session | None = workspace_sessions.current.get()
    if session is None:
        raise RuntimeError("No stdio session for the fixture")
    with app.workspace.db() as db:
        job = db.execute(
            "SELECT id FROM jobs WHERE request='fixture-existing' AND state='queued' "
            "AND profile=? AND root=?",
            (app.project["id"], app.project["root"]),
        ).fetchone()
        if not job:
            raise RuntimeError("Missing queued fixture job")
        app.workspace.save(db, "start:" + job["id"], session.id)
        app.workspace.save(
            db,
            "capacity",
            {
                "sampled_at": time.time(),
                "cpu_millicores": 8000,
                "memory_mib": 3584,
                "disk_mib": 32768,
                "gpu": "unknown",
            },
        )


def serve(tmp, mode, scenario=None):
    # Same tool schemas, caller, queue and budgets. Only the exposed catalog changes.
    installed: tuple[str, ...] = (
        ("runtime",) if mode in {"direct", "runtime"} else ("skills", "hub", "runtime")
    )
    if scenario:
        installed = ("hub", "runtime")
    with patch.object(components, "installed", return_value=installed):
        root = Hub(ROOT / "skills" if "skills" in installed else tmp / "empty", tmp / "state")
    try:
        app = root.scoped("demo")
        rpc, tools = app.rpc, app.tools
        allowed = DIRECT.copy()
        resume = scenario in {"queue-cancel", "queue-wait"}
        if scenario and scenario != "queue-limit":
            allowed.remove("hub_workspace_submit")
        if scenario == "queue-cancel":
            allowed.add("hub_workspace_stop")
        if mode == "direct":
            app.tools = lambda: [t for t in tools() if t["name"] in DIRECT]
            app.session_instructions = lambda context=None: ""

        def limited(message, context):
            nonlocal resume
            params = message.get("params") or {}
            method = message.get("method")
            if method == "tools/call":
                # A client using server/discover need not send initialize.
                if resume:
                    resume_fixture(app)
                    resume = False
                name = params.get("name")
                if name == "hub_call" and mode in {"compact", "search-first"}:
                    name = (params.get("arguments") or {}).get("name")
                if name in allowed or (
                    mode in {"compact", "search-first"} and name in {"hub_search", "hub_get_item"}
                ):
                    reply = rpc(message, context)
                    if scenario == "queue-limit" and name == "hub_workspace_submit":
                        # Some clients expose only the error message. Check the
                        # original JSON-RPC error data separately from model prose.
                        error = (reply or {}).get("error", {})
                        (tmp / "limit.json").write_text(json.dumps(error), encoding="utf-8")
                    return reply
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
        with patch.object(app.updates, "startup"):
            serve_stdio(app, profile="demo")
    finally:
        root.close()


if __name__ == "__main__":
    serve(Path(sys.argv[1]), *sys.argv[2:])
