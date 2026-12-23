"""Count serialized MCP payloads for a synthetic lookup. Optional local tiktoken dependency."""

import json
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

import tiktoken

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from joongi_hub.service import Hub  # noqa: E402

ENC = tiktoken.get_encoding("o200k_base")


def count(value):
    return len(ENC.encode_ordinary(json.dumps(value, ensure_ascii=False, separators=(",", ":"))))


def measure(size, mode):
    with tempfile.TemporaryDirectory() as tmp:
        hub = Hub(ROOT / "skills", Path(tmp))
        try:
            hub.configure_catalog({"exposure": mode})
            if size:
                config = hub.register(
                    {"id": "mock", "transport": "stdio", "command": sys.executable}
                )
                tools = [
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
                hub.clients["mock"] = SimpleNamespace(
                    config=config,
                    tools=tools,
                    version="2025-11-25",
                    skill_entries=[],
                    connect=lambda: None,
                    close=lambda: None,
                    request=lambda *a, **kw: {"content": [{"type": "text", "text": "found"}]},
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

            def call(tool_name, **args):
                params = {"name": tool_name, "arguments": args}
                res = rpc("tools/call", params)
                assert not res.get("isError"), res
                return count(params) + count(res)

            total = start
            if size:
                name = "mock__lookup_0"
                if mode == "all-native":
                    total += call(name, key="one")
                else:
                    total += call("hub_search", query=name, kind="tool", limit=1)
                    total += call("hub_get_item", name=name, kind="tool")
                    total += call("hub_call", name=name, arguments={"key": "one"})
            else:
                total += call("hub_search", query="notes", kind="local_skill", limit=1)
                total += call(
                    "hub_read_skill",
                    name="engineering-playbook",
                    path="references/documentation-testing.md",
                )
            print(size, mode, len(listing["tools"]), start, total)
        finally:
            hub.close()


if __name__ == "__main__":
    print("external mode visible initial total")
    for n in (0, 1, 10, 100):
        for exposure in ("all-native", "search-first", "compact"):
            measure(n, exposure)
