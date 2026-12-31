"""Opt-in Codex measurements. Each mode/sample makes a real, billable request.

Startup uses one no-tool turn. Discovery includes a single read-only MCP call.
Its cumulative turn inputs must not be interpreted as a context-window size.
Only trusted, public source checkouts should be supplied to --source-root.
"""

import argparse
import json
import statistics
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING or __package__:
    from .hub_eval_support import (
        attach_server,
        codex_args,
        is_reconnect,
        tool_payload,
        transcript_errors,
        usage_complete,
    )
else:
    from hub_eval_support import (
        attach_server,
        codex_args,
        is_reconnect,
        tool_payload,
        transcript_errors,
        usage_complete,
    )

ROOT = Path(__file__).resolve().parents[1]
MODES = ("none", "full", "compact", "workspace")
CAPACITY = "hub_workspace_capacity"
PROMPTS = {
    "startup": "도구를 전혀 사용하지 말고 2 더하기 3의 답을 숫자만 써 줘.",
    "discovery": (
        "Joongi Hub가 연결돼 있으면 hub_workspace_capacity({}) 한 번만 호출해 "
        "공용 메모리 상한을 MiB 단위로 숫자만 답해. "
        "연결돼 있지 않으면 도구를 전혀 사용하지 말고 숫자 0만 써 줘. "
        "셸, 웹, 파일은 사용하지 마."
    ),
}


def fixture_config(root, mode, profile, stage, cwd, audit):
    return {
        "command": sys.executable,
        "args": [
            "-I",
            "-B",
            str(Path(__file__).with_name("context_routing_fixture.py").resolve()),
            str(root),
            mode,
            profile,
            stage,
            str(audit),
        ],
        "cwd": str(cwd),
        "required": True,
    }


def measure(events, audit, mode, stage, window=None, percent=100):
    attached = mode != "none"
    lookup = attached and stage == "discovery"
    problems = transcript_errors(events, wrappers=stage == "discovery")
    usage = [e.get("usage") for e in events if e.get("type") == "turn.completed"]
    items = [e["item"] for e in events if e.get("type") == "item.completed"]
    final = [i.get("text", "").strip() for i in items if i.get("phase") == "final_answer"]
    calls = [i for i in items if i.get("type") == "mcp_tool_call"]
    expected = "5" if stage == "startup" else ("4096" if lookup else "0")
    if final != [expected]:
        problems.append("wrong_answer")
    if len(calls) != int(lookup) or any(
        c.get("tool") != CAPACITY or c.get("arguments") != {} for c in calls
    ):
        problems.append("unexpected_calls")
    if lookup and calls:
        payload = tool_payload(calls[0])
        if not isinstance(payload, dict) or payload.get("policy", {}).get("memory_mib") != 4096:
            problems.append("wrong_result")
    if any(
        i.get("type") not in {"agent_message", "reasoning", "mcp_tool_call", "tool_call"}
        for i in items
    ):
        problems.append("unexpected_item")
    handshakes = [a for a in audit if a["event"] == "discovery"]
    listings = [a for a in audit if a["event"] == "listing"]
    received = [a["allowed"] for a in audit if a["event"] == "call"]
    if attached and (not handshakes or not listings or not all(a["capacity"] for a in listings)):
        problems.append("missing_hub")
    if received != ([True] if lookup else []) or (not attached and audit):
        problems.append("server_call_mismatch")
    valid = len(usage) == 1 and usage_complete(usage)
    if not valid:
        problems.append("invalid_usage")
    row = {
        "pass": not problems,
        "failures": problems,
        "usage_complete": valid,
        "calls": len(calls),
        "wrapper_calls": sum(i.get("type") == "tool_call" for i in items),
        "reconnects": sum(is_reconnect(event) for event in events),
        "server_calls": len(received),
        "visible_tools": listings[-1]["visible"] if listings else 0,
        "instructions_chars": handshakes[-1]["instructions_chars"] if handshakes else 0,
        "discovery_method": handshakes[-1]["method"] if handshakes else None,
        "metric": "single_response_input" if stage == "startup" else "turn_input",
        "context_window": window,
        "context_window_source": "cli_argument" if window else None,
        "effective_context_window_percent": percent if window else None,
        "effective_context_window": window * percent // 100 if window else None,
    }
    if valid:
        tokens = usage[0]
        for key in (
            "input_tokens",
            "cached_input_tokens",
            "cache_write_input_tokens",
            "output_tokens",
            "reasoning_output_tokens",
        ):
            row[key] = tokens.get(key)
        row["uncached_input_tokens"] = tokens["input_tokens"] - tokens["cached_input_tokens"]
    return row


def trial(options, root, mode, cwd, audit):
    args = codex_args(options.model, options.effort)
    if mode != "none":
        attach_server(args, fixture_config(root, mode, options.profile, options.stage, cwd, audit))
    run = subprocess.run(
        [*args, "--json", PROMPTS[options.stage]],
        cwd=cwd,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        encoding="utf-8",
        timeout=options.timeout,
        check=True,
    )
    events = [json.loads(line) for line in run.stdout.splitlines()]
    server = (
        [json.loads(line) for line in audit.read_text(encoding="utf-8").splitlines()]
        if audit.is_file()
        else []
    )
    return measure(
        events, server, mode, options.stage, options.context_window, options.effective_percent
    )


def summary(rows):
    """Report only matched, valid observations. Failed samples remain in the denominator."""
    baseline = {r["sample"]: r for r in rows if r["mode"] == "none" and r["pass"]}
    groups: dict[tuple[int, str], list[int]] = {}
    for row in rows:
        if row["mode"] == "none":
            continue
        key = row["source"], row["mode"]
        pairs = groups.setdefault(key, [])
        control = baseline.get(row["sample"])
        if row["pass"] and control:
            pairs.append(row["input_tokens"] - control["input_tokens"])
    for (source, mode), pairs in groups.items():
        total = sum(r["source"] == source and r["mode"] == mode for r in rows)
        data = {
            "type": "summary",
            "stage": rows[0]["stage"],
            "source": source,
            "mode": mode,
            "paired": len(pairs),
            "samples": total,
            "pass": len(pairs) == total,
        }
        if pairs:
            median = statistics.median(pairs)
            data.update(
                median_input_delta=median, min_input_delta=min(pairs), max_input_delta=max(pairs)
            )
            window = next(r["effective_context_window"] for r in rows if r["pass"])
            if rows[0]["stage"] == "startup" and window:
                data["delta_percent_of_effective_window"] = round(100 * median / window, 4)
        yield data


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--source-root", type=Path, action="append", help="Repeat to pair checkouts."
    )
    parser.add_argument("--model", default="gpt-5.6-luna")
    parser.add_argument(
        "--effort", default="low", choices=("minimal", "low", "medium", "high", "xhigh")
    )
    parser.add_argument("--samples", type=int, default=1, choices=range(1, 31))
    parser.add_argument("--modes", nargs="+", choices=MODES, default=MODES)
    parser.add_argument("--profile", choices=("global", "project"), default="project")
    parser.add_argument("--stage", choices=tuple(PROMPTS), default="startup")
    parser.add_argument("--context-window", type=int, help="Observed model window, in tokens.")
    parser.add_argument("--effective-percent", type=int, default=100)
    parser.add_argument("--timeout", type=int, default=220)
    options = parser.parse_args(argv)
    if len(set(options.modes)) != len(options.modes):
        parser.error("Each mode may appear once")
    if options.timeout <= 0 or not 1 <= options.effective_percent <= 100:
        parser.error("Use a positive timeout and a percentage in 1..100")
    if options.context_window is None and options.effective_percent != 100:
        parser.error("--effective-percent requires --context-window")
    if (
        options.context_window is not None
        and options.context_window * options.effective_percent < 100
    ):
        parser.error("Effective context window must be positive")
    roots = [root.resolve() for root in options.source_root or [ROOT]]
    if any(
        not (root / "joongi_hub/service.py").is_file() or not (root / "skills").is_dir()
        for root in roots
    ):
        parser.error(
            "--source-root must point to a trusted checkout containing joongi_hub and skills"
        )
    rows = []
    with tempfile.TemporaryDirectory() as folder:
        tmp = Path(folder)
        cwd = tmp / "demo"
        cwd.mkdir()
        jobs = [
            (index, root, mode)
            for mode in options.modes
            for index, root in enumerate(roots, 1)
            if mode != "none" or index == 1
        ]
        for sample in range(1, options.samples + 1):
            for index, root, mode in jobs if sample % 2 else reversed(jobs):
                try:
                    row = trial(options, root, mode, cwd, tmp / f"{sample}-{index}-{mode}.jsonl")
                except (
                    OSError,
                    ValueError,
                    KeyError,
                    TypeError,
                    subprocess.SubprocessError,
                ) as exc:
                    row = {"pass": False, "failures": [type(exc).__name__], "usage_complete": False}
                row.update(
                    type="trial",
                    source=index if mode != "none" else None,
                    sample=sample,
                    mode=mode,
                    profile=options.profile,
                    stage=options.stage,
                    model=options.model,
                    effort=options.effort,
                )
                rows.append(row)
                print(json.dumps(row), flush=True)
    if "none" in options.modes:
        for aggregate in summary(rows):
            print(json.dumps(aggregate), flush=True)
    return int(any(not row["pass"] for row in rows))


if __name__ == "__main__":
    sys.exit(main())
