"""No model, installed profile, network, worker or owner UI is used by these tests."""

import io
import json
import subprocess
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from joongi_hub.upstream import MODERN
from scripts import measure_hub_context as context

USAGE = {
    "input_tokens": 1000,
    "cached_input_tokens": 700,
    "cache_write_input_tokens": 0,
    "output_tokens": 4,
    "reasoning_output_tokens": 0,
}
AUDIT = [
    {"event": "discovery", "method": "server/discover", "instructions_chars": 120},
    {"event": "listing", "visible": 5, "capacity": True},
]
CALL = {
    "type": "mcp_tool_call",
    "id": "c",
    "server": "joongi-hub",
    "tool": context.CAPACITY,
    "arguments": {},
    "status": "completed",
    "result": {"content": [{"type": "text", "text": json.dumps({"policy": {"memory_mib": 4096}})}]},
}
WRAPPER = {"type": "tool_call", "id": "w", "tool": "exec"}


def events(answer="5", actions=()):
    return [
        {"type": "thread.started"},
        {"type": "turn.started"},
        *actions,
        {
            "type": "item.completed",
            "item": {"type": "agent_message", "phase": "final_answer", "text": answer},
        },
        {"type": "turn.completed", "usage": USAGE},
    ]


def completed(item):
    return {"type": "item.completed", "item": item}


class ContextScore(unittest.TestCase):
    def test_startup_counts_cached_input_as_part_of_the_total(self):
        row = context.measure(events(), AUDIT, "full", "startup", 272000, 95)
        self.assertTrue(row["pass"], row)
        self.assertEqual(row["effective_context_window"], 258400)
        self.assertEqual(row["context_window_source"], "cli_argument")
        self.assertEqual(row["input_tokens"], 1000)
        self.assertEqual(row["uncached_input_tokens"], 300)
        self.assertEqual(row["cached_input_tokens"], 700)
        self.assertTrue(context.measure(events(), [], "none", "startup")["pass"])
        self.assertFalse(context.measure(events(), [], "full", "startup")["pass"])
        self.assertFalse(context.measure(events(), AUDIT, "none", "startup")["pass"])
        self.assertFalse(context.measure(events("15"), AUDIT, "compact", "startup")["pass"])

    def test_usage_must_be_complete_for_one_turn(self):
        for stream in (
            events()[:-1],
            events() + events()[-1:],
            events()[:-1]
            + [{"type": "turn.completed", "usage": {**USAGE, "cached_input_tokens": 1001}}],
            events()[:-1]
            + [{"type": "turn.completed", "usage": {**USAGE, "output_tokens": False}}],
            events(actions=[{"type": "turn.failed"}]),
            events(actions=[{"type": "error", "message": "Connection failed"}]),
        ):
            self.assertFalse(context.measure(stream, [], "none", "startup")["pass"])
        reconnect = {"type": "error", "message": "Reconnecting.. 1/5"}
        sample = context.measure(events(actions=[reconnect]), [], "none", "startup")
        self.assertTrue(sample["pass"])
        self.assertEqual(sample["reconnects"], 1)
        self.assertFalse(context.measure([reconnect], [], "none", "startup")["pass"])

    def test_discovery_requires_the_actual_call_and_its_result(self):
        received = [*AUDIT, {"event": "call", "allowed": True}]
        run = [
            {"type": "item.started", "item": WRAPPER},
            {"type": "item.started", "item": CALL},
            completed(CALL),
            completed(WRAPPER),
        ]
        sample = context.measure(events("4096", run), received, "compact", "discovery")
        self.assertTrue(sample["pass"], sample)
        self.assertEqual(sample["metric"], "turn_input")
        self.assertEqual(sample["wrapper_calls"], 1)
        self.assertEqual(sample["calls"], 1)
        self.assertTrue(
            context.measure(events("0", [completed(WRAPPER)]), [], "none", "discovery")["pass"]
        )
        for invalid, logs in (
            ([], received),
            (run, AUDIT),
            (run, [*received, {"event": "call", "allowed": False}]),
            (run + [completed(CALL)], received),
            ([completed({**CALL, "arguments": {"unexpected": 1}})], received),
            ([completed({**CALL, "result": None})], received),
            ([completed({**CALL, "tool": "hub_secret"})], received),
            ([completed({**CALL, "server": "other"})], received),
            ([*run, completed({**WRAPPER, "id": "other", "tool": "web"})], received),
            ([*run, completed({"type": "web_search"})], received),
            ([*run, completed({"type": "command_execution"})], received),
            ([run[0], *run[1:3]], received),
        ):
            self.assertFalse(
                context.measure(events("4096", invalid), logs, "full", "discovery")["pass"]
            )
        for bad in (completed(WRAPPER), completed(CALL), completed({"type": "file_change"})):
            self.assertFalse(
                context.measure(events(actions=[bad]), AUDIT, "full", "startup")["pass"]
            )

    def test_paired_deltas_do_not_treat_invalid_trials_as_zero(self):
        def row(mode, sample, tokens, valid=True):
            return {
                "source": None if mode == "none" else 1,
                "mode": mode,
                "stage": "startup",
                "pass": valid,
                "sample": sample,
                "input_tokens": tokens,
                "effective_context_window": 1000,
            }

        rows = [
            row("none", 1, 100),
            row("full", 1, 160),
            row("full", 2, 200),
            row("none", 2, 180),
            row("none", 3, 0, False),
            row("full", 3, 1200),
        ]
        (result,) = context.summary(rows)
        self.assertFalse(result["pass"])
        self.assertEqual(result["paired"], 2)
        self.assertEqual(result["samples"], 3)
        self.assertEqual(result["median_input_delta"], 40)
        self.assertEqual(result["delta_percent_of_effective_window"], 4)
        (result,) = context.summary([{**r, "stage": "discovery"} for r in rows])
        self.assertNotIn("delta_percent_of_effective_window", result)

    def test_source_comparison_fixes_cwd_model_prompt_and_effort(self):
        runs = []

        def fake_run(cmd, **kw):
            runs.append((cmd, kw))
            configs = [
                arg.split("=", 1)[1]
                for arg in cmd
                if arg.startswith("mcp_servers.joongi-hub.args=")
            ]
            if configs:
                args = json.loads(configs[0])
                Path(args[-1]).write_text(
                    "".join(json.dumps(a) + "\n" for a in AUDIT), encoding="utf-8"
                )
            return subprocess.CompletedProcess(
                cmd, 0, stdout="".join(json.dumps(e) + "\n" for e in events())
            )

        output = io.StringIO()
        with patch.object(context.subprocess, "run", side_effect=fake_run), redirect_stdout(output):
            result = context.main(
                [
                    "--source-root",
                    str(context.ROOT),
                    "--source-root",
                    str(context.ROOT),
                    "--modes",
                    "none",
                    "full",
                    "--model",
                    "fixture",
                    "--samples",
                    "2",
                ]
            )
        self.assertEqual(result, 0)
        self.assertEqual(len(runs), 6)
        self.assertEqual(len({kw["cwd"] for _, kw in runs}), 1)
        self.assertEqual(len({cmd[-1] for cmd, _ in runs}), 1)
        for cmd, kw in runs:
            self.assertIn("--ignore-user-config", cmd)
            self.assertIn("--no-read-memories", cmd)
            self.assertIn("fixture", cmd)
            self.assertIn('model_reasoning_effort="low"', cmd)
            self.assertEqual(kw["stdin"], subprocess.DEVNULL)
        summaries = [json.loads(line) for line in output.getvalue().splitlines()][-2:]
        self.assertEqual({r["source"] for r in summaries}, {1, 2})


class ContextFixture(unittest.TestCase):
    def test_native_stdio_handshakes_and_restricted_calls(self):
        for mode, profile, stage in (
            ("full", "global", "startup"),
            ("full", "project", "discovery"),
            ("compact", "project", "discovery"),
            ("workspace", "project", "discovery"),
        ):
            with self.subTest(mode=mode, profile=profile), tempfile.TemporaryDirectory() as folder:
                tmp = Path(folder)
                audit = tmp / "audit"
                config = context.fixture_config(context.ROOT, mode, profile, stage, tmp, audit)
                meta = {"io.modelcontextprotocol/protocolVersion": MODERN}
                requests = [
                    ("server/discover", {}),
                    ("tools/list", {}),
                    ("tools/call", {"name": context.CAPACITY, "arguments": {}}),
                    (
                        "tools/call",
                        {"name": "hub_workspace_submit", "arguments": {"preset": "dev"}},
                    ),
                ]
                stream = "".join(
                    json.dumps(
                        {
                            "id": index,
                            "jsonrpc": "2.0",
                            "method": name,
                            "params": {**params, "_meta": meta},
                        }
                    )
                    + "\n"
                    for index, (name, params) in enumerate(requests)
                )
                run = subprocess.run(
                    [config["command"], *config["args"]],
                    input=stream,
                    encoding="utf-8",
                    cwd=tmp,
                    capture_output=True,
                    check=True,
                    timeout=20,
                )
                start, listing, read, denied = [
                    json.loads(line) for line in run.stdout.splitlines()
                ]
                self.assertTrue(start["result"]["instructions"])
                names = {t["name"] for t in listing["result"]["tools"]}
                self.assertIn(context.CAPACITY, names)
                self.assertEqual("hub_search" in names, mode != "workspace")
                self.assertEqual("hub_secret" in names, mode == "full")
                self.assertIn("error" if stage == "startup" else "result", read)
                self.assertIn("error", denied)
                log = [json.loads(line) for line in audit.read_text(encoding="utf-8").splitlines()]
                self.assertEqual(
                    [e["event"] for e in log], ["discovery", "listing", "call", "call"]
                )
                self.assertEqual(log[1]["visible"], len(names))
                self.assertFalse(log[-1]["allowed"])
