"""Count serialized MCP payloads for a synthetic lookup. Optional local tiktoken dependency."""

import argparse
import json
import statistics
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from joongi_hub.service import Hub  # noqa: E402

MODES = ("all-native", "search-first", "compact")


def fixture_tools(size):
    return [
        {
            "name": f"lookup_{n}",
            "description": f"Find a record in collection {n} by its exact identifier.",
            "inputSchema": {
                "type": "object",
                "properties": {"key": {"type": "string"}},
                "required": ["key"],
            },
        }
        for n in range(size)
    ]


def measure(size, mode, count, *, decision="approve", answer="found"):
    """Exercise an isolated synthetic server. Never approve a user's registered tools."""
    received = []

    def lookup(method, params, *args, **kwargs):
        received.append((method, params.get("name"), params.get("arguments")))
        return {"content": [{"type": "text", "text": answer}]}

    def outcome(result, expected):
        if result.get("isError"):
            return "failed"
        if (result.get("structuredContent") or {}).get("status") == "approval_required":
            return "pending" if not received else "failed"
        if received != [("tools/call", "lookup_0", {"key": "one"})]:
            return "failed"
        return "completed" if result.get("content") == expected else "failed"

    tools = fixture_tools(size)
    expected = [{"type": "text", "text": "found"}]
    if mode == "direct":
        params = {"name": "lookup_0", "arguments": {"key": "one"}}
        result = lookup("tools/call", params)
        initial = count({"tools": tools})
        return (
            len(tools),
            initial,
            initial + count(params) + count(result),
            outcome(result, expected),
            len(received),
        )
    with tempfile.TemporaryDirectory() as tmp:
        hub = Hub(ROOT / "skills", Path(tmp))
        try:
            hub.configure_catalog({"exposure": mode})
            if size:
                config = hub.register(
                    {"id": "mock", "transport": "stdio", "command": sys.executable}
                )
                hub.clients["mock"] = SimpleNamespace(
                    config=config,
                    tools=tools,
                    version="2025-11-25",
                    skill_entries=[],
                    connect=lambda: None,
                    close=lambda: None,
                    request=lookup,
                )
            ctx = {}

            def rpc(method, params):
                result = hub.rpc(
                    {"id": 1, "jsonrpc": "2.0", "method": method, "params": params}, ctx
                )
                return result["result"]

            init = rpc(
                "initialize",
                {
                    "protocolVersion": "2025-11-25",
                    "clientInfo": {"name": "measure", "version": "1"},
                    "capabilities": {},
                },
            )
            hub.rpc({"jsonrpc": "2.0", "method": "notifications/initialized"}, ctx)
            listing = rpc("tools/list", {})
            start = count(init["instructions"]) + count(listing)

            total = start

            def call(tool_name, args, *, receipt=None):
                nonlocal total
                params = {"name": tool_name, "arguments": args}
                if receipt:
                    params["_meta"] = {"joongi-hub/retryApproval": receipt}
                res = rpc("tools/call", params)
                total += count(params) + count(res)
                return res

            if size:
                name = "mock__lookup_0"
                tool, args = name, {"key": "one"}
                if mode != "all-native":
                    query = call("hub_search", {"query": name, "kind": "tool", "limit": 1})
                    detail = call("hub_get_item", {"name": name, "kind": "tool"})
                    if (
                        json.loads(query["content"][0]["text"])[0]["name"] != name
                        or json.loads(detail["content"][0]["text"])["name"] != name
                    ):
                        raise ValueError("Synthetic lookup returned the wrong tool")
                    tool, args = "hub_call", {"name": name, "arguments": args}
                result = call(tool, args)
                status = outcome(result, expected)
                if status == "pending":
                    receipt = result["structuredContent"]["approval_id"]
                    if decision in ("approve", "deny"):
                        hub.tool_policy.decide(receipt, decision == "approve")
                    saved = hub.tool_policy.get(receipt)["status"]
                    expected_state = {"deny": "denied", "approve": "approved", "wait": "pending"}
                    if saved != expected_state[decision] or received:
                        status = "failed"
                    elif decision == "approve":
                        status = outcome(call(tool, args, receipt=receipt), expected)
                    else:
                        status = saved
            else:
                name = "engineering-playbook"
                path = "references/documentation-testing.md"
                query = call(
                    "hub_search", {"query": "docs notes", "kind": "local_skill", "limit": 5}
                )
                result = call("hub_read_skill", {"name": name, "path": path})
                body = json.loads(result["content"][0]["text"])
                ok = (
                    name in {entry["name"] for entry in json.loads(query["content"][0]["text"])}
                    and body.get("name") == name
                    and body.get("path") == path
                    and not result.get("isError")
                )
                status = "completed" if ok else "failed"
            return len(listing["tools"]), start, total, status, len(received)
        finally:
            hub.close()


def main():
    import tiktoken

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--samples", type=int, default=5, choices=range(1, 31))
    parser.add_argument("--decision", choices=("approve", "deny", "wait"), default="approve")
    args = parser.parse_args()
    enc = tiktoken.get_encoding("o200k_base")

    def count(value):
        data = json.dumps(value, ensure_ascii=False, separators=(",", ":"))
        return len(enc.encode_ordinary(data))

    print("external mode visible initial median min max status server_calls_per_sample")
    for size in (0, 1, 10, 50, 100, 150, 200):
        if size == 0 and args.decision != "approve":
            continue
        modes = ("direct", *MODES) if size and args.decision == "approve" else MODES
        for mode in modes:
            decision = args.decision
            expected = {"approve": "completed", "deny": "denied", "wait": "pending"}[decision]
            rows = [measure(size, mode, count, decision=decision) for _ in range(args.samples)]
            totals = [r[2] for r in rows]
            calls = int(size > 0 and expected == "completed")
            if any(r[3:] != (expected, calls) for r in rows):
                raise SystemExit(f"Unexpected outcome for {mode} ({size} tools)")
            print(
                size,
                mode,
                *rows[0][:2],
                statistics.median(totals),
                min(totals),
                max(totals),
                expected,
                calls,
            )


if __name__ == "__main__":
    main()
