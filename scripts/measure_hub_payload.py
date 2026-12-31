"""Measure serialized MCP fields offline, separately from Codex's reported context usage.

Run once per trusted checkout. The optional tiktoken package and o200k_base vocabulary
are only used by this report. It never loads the user's registry or starts the worker.
"""

import argparse
import json
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch


def fields(init, listing, prompts, encode):
    def count(value):
        return len(encode(value))

    def wire(value):
        return count(json.dumps(value, ensure_ascii=False, separators=(",", ":")))

    entries = listing["tools"]
    info = init.get("serverInfo") or init.get("_meta", {}).get(
        "io.modelcontextprotocol/serverInfo", {}
    )
    return {
        "visible_tools": len(entries),
        "prompts_supported": prompts is not None,
        "local_prompt_count": len((prompts or {}).get("prompts", [])),
        "instructions": count(init["instructions"]),
        "server_description": count(info.get("description", "")),
        "tool_descriptions": sum(count(t.get("description", "")) for t in entries),
        "schemas": sum(wire(t["inputSchema"]) for t in entries),
        "tools_list": wire(listing),
        "prompts_list": wire(prompts) if prompts is not None else 0,
        "startup_catalog": wire(init) + wire(listing),
        "discovery_results": wire(init)
        + wire(listing)
        + (wire(prompts) if prompts is not None else 0),
        "largest_tools": sorted(
            [(t["name"], wire(t)) for t in entries], key=lambda x: (-x[1], x[0])
        )[:5],
    }


def report(root, mode, profile, encode, *, legacy=False):
    from joongi_hub import components
    from joongi_hub.service import Hub
    from joongi_hub.upstream import MODERN

    installed = ("runtime",) if mode == "workspace" else ("skills", "hub", "runtime")
    with (
        tempfile.TemporaryDirectory() as path,
        patch.object(components, "installed", return_value=installed),
    ):
        p = Path(path)
        hub = Hub(root / "skills" if "skills" in installed else p / "empty", p / "state")
        try:
            app = hub
            if profile == "project":
                folder = p / "project"
                folder.mkdir()
                project = hub.projects.put({"id": "demo", "root": str(folder)})
                app = hub.scoped("demo")
                hub.workspace.configure(
                    project,
                    {
                        "presets": {
                            "dev": {
                                "backend": "compose",
                                "kind": "service",
                                "docker_socket": str(p / "missing.sock"),
                                "components": {"web": {"image": "fixture:local"}},
                            }
                        }
                    },
                )
            if mode == "compact":
                app.configure_catalog({"exposure": "compact"})
            context: dict = {}

            def call(method, params=None):
                values = params or {}
                if not legacy:
                    values = {
                        **values,
                        "_meta": {"io.modelcontextprotocol/protocolVersion": MODERN},
                    }
                result = app.rpc(
                    {"id": 1, "jsonrpc": "2.0", "method": method, "params": values}, context
                )
                if "result" not in result:
                    raise ValueError(f"Hub failed {method}")
                return result["result"]

            if legacy:
                init = call(
                    "initialize",
                    {
                        "protocolVersion": "2025-11-25",
                        "clientInfo": {"name": "measure", "version": "1"},
                        "capabilities": {},
                    },
                )
                app.rpc({"jsonrpc": "2.0", "method": "notifications/initialized"}, context)
            else:
                init = call("server/discover")
            return {
                "discovery_method": "initialize" if legacy else "server/discover",
                "protocol": init["protocolVersion"] if legacy else MODERN,
                "mode": mode,
                "profile": profile,
                **fields(
                    init,
                    call("tools/list"),
                    call("prompts/list") if "prompts" in init["capabilities"] else None,
                    encode,
                ),
            }
        finally:
            hub.close()


def main():
    import tiktoken

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-root", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument(
        "--legacy",
        action="store_true",
        help="Compare 2025-11-25 initialization instead of server/discover.",
    )
    options = parser.parse_args()
    root = options.source_root.resolve(strict=True)
    if not (root / "joongi_hub" / "service.py").is_file():
        parser.error("Expected a trusted Hub source checkout")
    sys.path.insert(0, str(root))
    enc = tiktoken.get_encoding("o200k_base")
    for profile in ("global", "project"):
        for mode in ("full", "compact", "workspace"):
            row = report(root, mode, profile, enc.encode_ordinary, legacy=options.legacy)
            print(json.dumps({"encoding": enc.name, **row}))


if __name__ == "__main__":
    main()
