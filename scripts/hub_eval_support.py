"""Shared Codex JSONL checks for disposable Hub evaluations."""

import json


def usage_complete(usage):
    """All trials ask for a visible final answer. Missing/zero usage is not evidence."""
    if not isinstance(usage, list) or not usage:
        return False
    for turn in usage:
        if not isinstance(turn, dict):
            return False
        for field in ("input_tokens", "output_tokens", "cached_input_tokens"):
            if type(turn.get(field)) is not int or turn[field] < 0:
                return False
        for field in ("cache_write_input_tokens", "reasoning_output_tokens"):
            if type(turn.get(field, 0)) is not int or turn.get(field, 0) < 0:
                return False
        if (
            not turn["input_tokens"]
            or not turn["output_tokens"]
            or turn["cached_input_tokens"] > turn["input_tokens"]
            or turn.get("cache_write_input_tokens", 0) > turn["input_tokens"]
            or turn.get("reasoning_output_tokens", 0) > turn["output_tokens"]
        ):
            return False
    return True


def codex_args(model, effort):
    return [
        "codex",
        "exec",
        "--ignore-user-config",
        "--disable",
        "apps",
        "--disable",
        "browser_use",
        "--web-search",
        "disabled",
        "--no-read-memories",
        "--ephemeral",
        "--skip-git-repo-check",
        "--no-subagents",
        "-s",
        "read-only",
        "-m",
        model,
        "-c",
        f'model_reasoning_effort="{effort}"',
    ]


def attach_server(args, config):
    for key, value in config.items():
        args.extend(["-c", "mcp_servers.joongi-hub." + key + "=" + json.dumps(value)])


def tool_payload(item):
    result = item.get("result")
    if not isinstance(result, dict) or result.get("isError"):
        return None
    content = result.get("content")
    if not isinstance(content, list) or not content or not isinstance(content[0], dict):
        return None
    text = content[0].get("text")
    if not isinstance(text, str):
        return None
    try:
        return json.loads(text)
    except ValueError:
        return None


def unwrap(name, args):
    """Return the operation without accepting malformed or nested hub_call."""
    if not isinstance(name, str) or not isinstance(args, dict):
        return None, {}
    if name == "hub_call":
        if set(args) != {"name", "arguments"}:
            return None, {}
        name, args = args["name"], args["arguments"]
        if not isinstance(name, str) or name == "hub_call" or not isinstance(args, dict):
            return None, {}
    return name, args


def matching_lookup(name, args, payload, targets, *, guide=False):
    """Validate scope and exact catalog identity instead of searching response text."""
    kind = "skill" if guide else "tool"
    if name == "hub_search":
        if (
            not isinstance(args.get("query"), str)
            or not args["query"].strip()
            or args.get("kind", "all") not in ({"local_skill"} if guide else {"tool", "all"})
            or not isinstance(payload, list)
            or set(args) - {"query", "kind", "detail", "server", "limit", "mode", "match"}
            or args.get("server") not in (None, "joongi-hub")
        ):
            return False
        rows = payload
    else:
        if (
            set(args) != {"kind", "name"}
            or args.get("kind") != kind
            or args.get("name") not in targets
        ):
            return False
        rows = [payload]
        targets = {args["name"]}
    return any(
        isinstance(row, dict)
        and row.get("kind") == kind
        and row.get("name") in targets
        and row.get("server") in (None, "joongi-hub")
        for row in rows
    )


def is_reconnect(event):
    return event.get("type") == "error" and str(event.get("message", "")).startswith("Reconnecting")


def transcript_errors(events, *, visible=None, expected_error=None, wrappers=True):
    """Validate what was called, including attempts that do not finish."""
    problems = []
    pending: dict[str, tuple[object, object]] = {}
    finished = set()
    final = False
    for event in events:
        item = event.get("item") or {}
        kind = item.get("type")
        phase = event.get("type")
        if phase in {"turn.failed", "error"} and not is_reconnect(event):
            problems.append("failed_turn")
        if kind in {
            "command_execution",
            "web_search",
            "file_change",
            "collab_tool_call",
            "dynamic_tool_call",
            "mcp_resource_read",
            "mcp_resource_list",
        }:
            problems.append("outside_hub")
        if item.get("phase") == "final_answer" and phase == "item.completed":
            if final or not (item.get("text") or "").strip() or pending:
                problems.append("invalid_answer")
            final = True
        wrapper = kind == "tool_call"
        if kind != "mcp_tool_call" and not wrapper:
            continue
        if final or (not wrapper and item.get("server") != "joongi-hub"):
            problems.append("unexpected_call")
        name = item.get("tool")
        if wrapper and (not wrappers or name not in {"exec", "wait"}):
            problems.append("unexpected_wrapper")
        key = item.get("id")
        if phase == "item.started":
            if not isinstance(key, str) or key in pending or key in finished:
                problems.append("duplicate_or_missing_id")
                continue
            pending[key] = (kind, name)
            continue
        if phase != "item.completed":
            continue
        if key is not None:
            if pending.pop(key, (kind, name)) != (kind, name) or key in finished:
                problems.append("mismatched_id")
            finished.add(key)
        if wrapper:
            continue
        target, _ = unwrap(name, item.get("arguments"))
        if not target or (
            visible is not None and (name not in visible or (name != target and target in visible))
        ):
            problems.append("wrong_route")
        if target and target == expected_error:
            continue
        if item.get("status") != "completed" or item.get("error") or tool_payload(item) is None:
            problems.append("missing_or_failed_result")
    if pending or not final:
        problems.append("unfinished")
    return problems
