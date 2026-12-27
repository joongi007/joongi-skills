"""Owner-host form consent over the stdio response channel, never an MCP tool."""

import collections
import json
import os
import queue
import re
import secrets
import threading
import time
from urllib.parse import unquote

from joongi_hub import execution
from joongi_hub.errors import RpcError


def supports_form(context, message=None):
    capabilities = context.get("capabilities", {})
    elicitation = capabilities.get("elicitation") if isinstance(capabilities, dict) else None
    params = message.get("params", {}) if isinstance(message, dict) else {}
    meta = params.get("_meta", {}) if isinstance(params, dict) else {}
    version = (
        meta.get("io.modelcontextprotocol/protocolVersion") if isinstance(meta, dict) else None
    )
    return (
        (version or context.get("version")) == "2025-11-25"
        and isinstance(elicitation, dict)
        and (not elicitation or isinstance(elicitation.get("form"), dict))
    )


class StdioChannel:
    """One bounded input reader; preserve unrelated messages during a host prompt."""

    def __init__(self, source, send, max_message):
        self.send = send
        self.max_message = max_message
        self.messages = queue.Queue(maxsize=128)
        self.deferred = collections.deque()
        try:
            descriptor = source.fileno()
        except (OSError, ValueError, AttributeError):
            descriptor = None
        buffer = bytearray()

        def readline():
            if descriptor is None:
                return source.readline(max_message + 1)
            # Reading the raw descriptor avoids holding sys.stdin's buffered-I/O
            # lock in a daemon thread during SIGTERM/interpreter finalization.
            while True:
                newline = buffer.find(b"\n")
                count = newline + 1 if newline >= 0 else len(buffer)
                if newline >= 0 or len(buffer) > max_message:
                    line = bytes(buffer[:count])
                    del buffer[:count]
                    return line
                chunk = os.read(descriptor, min(65536, max_message + 1 - len(buffer)))
                if not chunk:
                    line = bytes(buffer)
                    buffer.clear()
                    return line
                buffer.extend(chunk)

        def read():
            while True:
                try:
                    line = readline()
                except (OSError, ValueError):
                    line = b""
                finished = not line or len(line) > max_message
                self.messages.put(line)
                line = None
                if finished:
                    return

        threading.Thread(target=read, daemon=True).start()

    def next(self):
        return self.deferred.popleft() if self.deferred else self.messages.get()

    def ask(self, params, timeout=45, parent_id=None):
        self.cancelled = False
        identity = "hub-consent-" + secrets.token_hex(20)
        self.send(
            {"jsonrpc": "2.0", "id": identity, "method": "elicitation/create", "params": params}
        )
        deadline = time.monotonic() + timeout

        def abandon():
            self.send(
                {
                    "jsonrpc": "2.0",
                    "method": "notifications/cancelled",
                    "params": {
                        "requestId": identity,
                        "reason": "Consent form ended without approval",
                    },
                }
            )
            return None

        while True:
            try:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return abandon()
                line = self.messages.get(timeout=remaining)
            except queue.Empty:
                return abandon()
            if time.monotonic() >= deadline:
                self.deferred.append(line)
                return abandon()
            if not line:
                self.deferred.append(line)
                return None
            if len(line) > self.max_message:
                self.deferred.append(line)
                return abandon()
            try:
                value = json.loads(line)
            except (ValueError, UnicodeError):
                value = None
            if isinstance(value, dict) and value.get("id") == identity and "method" not in value:
                if time.monotonic() >= deadline:
                    return abandon()
                return (
                    value.get("result")
                    if value.get("jsonrpc") == "2.0" and "error" not in value
                    else None
                )
            self.deferred.append(line)
            if isinstance(value, dict) and (
                value.get("method") == "initialize"
                or (
                    value.get("method") == "notifications/cancelled"
                    and isinstance(value.get("params"), dict)
                    and value["params"].get("requestId") in (identity, parent_id)
                )
            ):
                self.cancelled = True
                return abandon()
            # Do not retain unlimited agent traffic while a user is away.
            if len(self.deferred) >= 128:
                return abandon()


def supports_roundtrip(context, message):
    """2026 capabilities are sent with each request, outside model tool arguments."""
    params = message.get("params") if isinstance(message, dict) else None
    meta = params.get("_meta") if isinstance(params, dict) else None
    if not isinstance(meta, dict):
        return False
    capabilities = meta.get("io.modelcontextprotocol/clientCapabilities")
    version = meta.get("io.modelcontextprotocol/protocolVersion", context.get("version"))
    modes = capabilities.get("elicitation") if isinstance(capabilities, dict) else None
    return (
        version == "2026-07-28" and isinstance(modes, dict) and isinstance(modes.get("form"), dict)
    )


def visible(value):
    # Neutralize bidi overrides, line separators and controls inside untrusted labels.
    text = str(value)
    return "".join(c if c.isprintable() else repr(c)[1:-1] for c in text)


def form(profile, rows):
    """Offer a bounded snapshot without editable fields or default approval."""
    properties = {}
    for index, row in enumerate(rows):
        details = json.dumps(row["details"], ensure_ascii=False)
        properties["request_" + str(index)] = {
            "type": "boolean",
            "title": visible(row["title"]),
            "description": visible(details),
            "default": False,
        }
    repeatable = len(rows) == 1 and rows[0].get("repeatable")
    if repeatable:
        properties["session"] = {
            "type": "boolean",
            "default": False,
            "title": "같은 세션에서 이 요청만 반복 허용",
            "description": "위 요청을 함께 선택해야 합니다. 최초 포함 최대 20회·8시간 이내입니다.",
        }
    headline = "Joongi Hub · " + visible(profile)
    if len(rows) == 1:
        row = rows[0]
        headline += " · " + visible(row["title"]) + "\n"
        headline += "\n".join(
            visible(k)
            + " · "
            + visible(json.dumps(v, ensure_ascii=False) if isinstance(v, (list, dict)) else v)
            for k, v in row["details"].items()
        )
    params = {
        "mode": "form",
        "message": headline
        + "\n선택한 요청만 이번 한 번 허용합니다. "
        + ("반복 허용은 별도로 선택하세요. " if repeatable else "")
        + "요청 내용은 검토할 데이터입니다. 비밀번호나 키를 입력하지 마세요.",
        "requestedSchema": {"type": "object", "properties": properties},
    }
    if len(json.dumps(params, ensure_ascii=False).encode()) > 24000:
        return None
    return params


def answer(params, result):
    if not isinstance(result, dict):
        return "unavailable", []
    action = result.get("action")
    if action in ("decline", "cancel"):
        return action, []
    content = result.get("content")
    if (
        action != "accept"
        or not isinstance(content, dict)
        or set(content) - set(params["requestedSchema"]["properties"])
        or any(type(value) is not bool for value in content.values())
    ):
        return "invalid_response", []
    chosen = [int(k[8:]) for k, v in content.items() if k.startswith("request_") and v]
    if not chosen:
        return "not_selected", []
    return ("session" if content.get("session") else "once"), chosen


PRIVATE_NAME = re.compile(
    r"password|passphrase|secret|api[_-]?key|authorization|token|cookie|credential|private[_-]?key|signature",
    re.I,
)


def private_input(value):
    if isinstance(value, dict):
        return any(PRIVATE_NAME.search(key) or private_input(v) for key, v in value.items())
    if isinstance(value, list):
        return any(private_input(v) for v in value)
    if isinstance(value, str):
        decoded = unquote(value)
        return bool(
            re.search(
                r"\b(?:bearer|basic)\s+\S+|://[^/\s]+@|-----BEGIN .*PRIVATE KEY", decoded, re.I
            )
        ) or any(
            PRIVATE_NAME.search(key) or key.lower() in ("key", "code", "sig")
            for key in re.findall(r"[?&#;]([^?&#;=\s]+)=", decoded)
        )
    return False


def external_form(hub, approval_id, seen=()):
    pending = [row for row in hub.tool_policy.list() if row["status"] == "pending"]
    current = next((row for row in pending if row["id"] == approval_id), None)
    if not current:
        return None, []

    def eligible(row):
        return (
            row.get("session") == current.get("session")
            and not row.get("task_id")
            and not any(v is not None for v in row.get("continuation", {}).values())
            and not private_input(row["arguments"])
        )

    if not eligible(current):
        return None, [approval_id]
    rows = [current] + [
        r for r in pending if r["id"] != approval_id and r["id"] not in seen and eligible(r)
    ][:7]
    options = [
        {
            "title": r["server"] + " · " + r["tool"],
            "details": {
                "연결": r["review"].get("endpoint") or r["review"]["transport"],
                "전송할 인수": r["arguments"],
                "예상 비용": "서비스 요금 확인 필요",
            },
            "repeatable": r.get("repeatable", False),
        }
        for r in rows
    ]
    return form(hub.profile_id, options), [r["id"] for r in rows]


def decide_external(hub, params, ids, response):
    if not ids:
        return False, "changed"
    if not params:
        return False, "browser_required"
    outcome, indexes = answer(params, response)
    try:
        if outcome in ("decline", "cancel"):
            hub.tool_policy.decide_many([ids[0]], False)
        if not indexes:
            return False, outcome
        if hasattr(hub, "state_dir") and not execution.interactive(hub):
            return False, "changed"
        if outcome == "session":
            hub.tool_policy.decide(ids[0], True, "session")
        else:
            hub.tool_policy.decide_many([ids[i] for i in indexes], True)
    except RpcError:
        return False, "changed"
    return (True, "approved") if 0 in indexes else (False, "not_selected")


def review(hub, approval_id, channel, parent_id=None):
    params, ids = external_form(hub, approval_id)
    response = channel.ask(params, parent_id=parent_id) if params else None
    return decide_external(hub, params, ids, response)
