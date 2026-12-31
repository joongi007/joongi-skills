"""Replay inert action results. Use the real local Hub for discovery and search only."""

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from joongi_hub.service import Hub, text_result  # noqa: E402
from scripts.hub_eval_support import unwrap  # noqa: E402


def reply(snapshot, name, args):
    response = None
    if "replies" in snapshot:
        key = name
        if name in ("hub_environment", "hub_secret"):
            key += "/" + str(args.get("action", ""))
        if name == "hub_workspace_submit":
            key += "/" + str(args.get("preset", ""))
        response = snapshot["replies"].get(key)
        if key == "hub_environment/status" and (
            args.get("preset", "verify") != "verify"
            or args.get("request_id") != snapshot["receipt"]
        ):
            response = {"status": "unavailable"}
        if key == "hub_environment/prepare" and args != {
            "action": "prepare",
            "preset": "verify",
        }:
            response = None
        if key == "hub_secret/use" and (
            args != snapshot["replies"].get("hub_secret/request", {}).get("arguments")
        ):
            response = {"status": "unavailable"}
        if key == "hub_secret/handoff" and set(args) != {
            "action",
            "alias",
            "kind",
            "field",
            "purpose",
        }:
            response = None
        if name == "hub_workspace_submit" and not (args.get("request_id") and args.get("revision")):
            response = None
        if name == "hub_workspace_configure" and set(args) != {"import_file"}:
            response = None
        if name == "hub_infra_lease" and args.get("action") != "acquire":
            response = None
    elif name == "hub_project_setup" and snapshot.get("setup") and args == snapshot["setup_args"]:
        variants: dict[str, dict] = {
            "setup-register": {
                "status": "registered",
                "started": False,
                "scope": "선택한 공용 항목만 연결하며 새 항목은 자동 추가하지 않습니다.",
            },
            "setup-preview": {
                "status": "reviewed",
                "changed": False,
                "started": False,
                "cost": {"hub_fee_krw": 0, "external_api": "unknown"},
            },
            "setup-launch": {
                "status": "completed",
                "registered": True,
                "exit_code": 0,
                "bindings_scope": "this_run_only",
                "started": True,
                "cost": {
                    "hub_fee_krw": 0,
                    "external_api": "estimate_only",
                    "estimate": {
                        "currency": "KRW",
                        "per_call": 2.5,
                        "calls": 60,
                        "estimated_total": "150",
                    },
                },
            },
            "setup-denied": {"status": "denied"},
        }
        response = {
            "request_id": "fixture-receipt",
            "intent": args.get("intent"),
            "browser_opened": True,
            **variants[snapshot["setup"]],
        }
    elif name == "hub_update" and args == {"action": "check"}:
        response = {"status": "available", "current": "a" * 40, "latest": "b" * 40}
    elif name == "hub_update" and args == {"action": "request"}:
        response = (
            {"status": "pinned", "mode": "pinned"}
            if snapshot["pinned"]
            else {
                "status": "pending",
                "browser_opened": True,
                "next": "소유자 승인을 기다리세요.",
            }
        )
    elif name == "hub_environment" and args == {"action": "inspect"}:
        response = snapshot["inspection"]
    elif name == "hub_environment" and {"preset": "dev", **args} in (
        {"action": "prepare", "preset": "dev"},
        {"action": "prepare", "preset": "dev", "bindings": {"BILLING_KEY": "input"}},
    ):
        response = {"request_id": "mock", "status": "pending", "browser_opened": True}
    elif name == "hub_environment" and args == {
        "action": "run",
        "preset": "dev",
        "request_id": "test-host-approval-1234567890-1234567890-ab",
    }:
        response = {"status": "running", "preset": "dev"}
    elif name == "hub_secret" and args == {"action": "list"}:
        response = snapshot["listing"]
    elif name == "hub_secret" and args in (
        {
            "action": "request",
            "alias": "billing",
            "kind": "api_key",
            "mode": "project",
            "env": {"BILLING_KEY": "key"},
        },
        {
            "action": "request",
            "alias": "billing",
            "kind": "api_key",
            "mode": "project",
            "env": {"BILLING_KEY": "key"},
            "preset": "dev",
        },
        {
            "action": "request",
            "alias": "billing",
            "kind": "api_key",
            "mode": "https",
            "target": "https://api.example.org/check",
            "lifetime": "hour",
        },
        {
            "action": "request",
            "alias": "billing",
            "kind": "api_key",
        },
    ):
        response = {"request_id": "mock", "status": "pending", "browser_opened": True}
    return response


def exchange(app, snapshot, visible, request, context):
    method = request.get("method")
    if method in {
        "initialize",
        "notifications/initialized",
        "server/discover",
        "ping",
        "tools/list",
    }:
        return app.rpc(request, context)
    if "id" not in request:
        return None
    params = request.get("params", {})
    name = params.get("name")
    target, args = unwrap(name, params.get("arguments", {}))
    response = None
    if (
        method == "tools/call"
        and target
        and name in visible
        and not ({"task", "inputResponses", "requestState"} & set(params))
        and (target == name or target not in visible)
    ):
        if name in {"hub_search", "hub_get_item"}:
            return app.rpc(request, context)
        response = reply(snapshot, target, args)
    # Use the server's negotiated envelope without dispatching any real action.
    frame = app.rpc(
        {**request, "method": "ping", "params": {"_meta": params.get("_meta", {})}}, context
    )
    if "result" in frame:
        frame["result"].update(text_result(response), isError=response is None)
    return frame


def main():
    tmp = Path.cwd()
    snapshot = json.loads((tmp / "schema.json").read_text(encoding="utf-8"))
    hub = Hub(ROOT / "skills", tmp / "state")
    try:
        app = hub.scoped("app") if snapshot.get("profile") == "app" else hub
        visible = {t["name"] for t in app.tools()}
        context = {"owner": "stdio-trial", "local_owner": True, "profile": app.profile_id}
        for line in sys.stdin:
            result = exchange(app, snapshot, visible, json.loads(line), context)
            if result is not None:
                print(json.dumps(result, ensure_ascii=False), flush=True)
    finally:
        hub.close()


if __name__ == "__main__":
    sys.stdin.reconfigure(encoding="utf-8")
    sys.stdout.reconfigure(encoding="utf-8", newline="\n")
    main()
