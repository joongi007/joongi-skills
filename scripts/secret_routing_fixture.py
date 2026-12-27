"""Offline MCP transcript for routing evals. No network, owner UI, storage or secrets."""

import json
import sys
from pathlib import Path

snapshot = json.loads(Path("schema.json").read_text())
for line in sys.stdin:
    request = json.loads(line)
    if "id" not in request:
        continue
    method = request["method"]
    params = request.get("params", {})
    result = {}
    if method == "initialize":
        result = {
            "protocolVersion": params["protocolVersion"],
            "capabilities": {"tools": {}},
            "serverInfo": {"name": "joongi-hub", "version": "test"},
            "instructions": snapshot["instructions"],
        }
    elif method == "tools/list":
        result = {"tools": snapshot["tools"]}
    elif method == "tools/call":
        name = params["name"]
        args = params["arguments"]
        if name == "hub_call":
            name, args = args.get("name"), args.get("arguments", {})
        response = None
        if "replies" in snapshot:
            key = name
            if name in ("hub_environment", "hub_secret"):
                key += "/" + args.get("action", "")
            if name == "hub_workspace_submit":
                key += "/" + args.get("preset", "")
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
            if name == "hub_workspace_submit" and not (
                args.get("request_id") and args.get("revision")
            ):
                response = None
            if name == "hub_workspace_configure" and set(args) != {"import_file"}:
                response = None
            if name == "hub_infra_lease" and args.get("action") != "acquire":
                response = None
            if name == "hub_search":
                response = snapshot["search"].get(args.get("query", "").lower(), [])
            if name == "hub_get_item":
                response = snapshot["details"].get(args.get("name"))
        elif (
            name == "hub_project_setup"
            and snapshot.get("setup")
            and args.get("action") == "propose"
        ):
            response = {
                "request_id": "fixture-receipt",
                "intent": args.get("intent"),
                "browser_opened": True,
                **{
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
                }[snapshot["setup"]],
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
        elif name == "hub_search":
            response = snapshot["search"].get(args.get("query", "").lower(), [])
        elif name == "hub_get_item" and args.get("name") == snapshot["tool"]:
            response = snapshot["detail"]
        result = {
            "content": [{"type": "text", "text": json.dumps(response)}],
            "isError": response is None,
        }
    print(json.dumps({"jsonrpc": "2.0", "id": request["id"], "result": result}), flush=True)
