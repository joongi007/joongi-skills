"""Translate owner prompts to negotiated form channels, outside all MCP tool arguments."""

import hashlib
import json
import secrets
import threading
import time

from joongi_hub import execution, native_consent, owner_reviews
from joongi_hub.errors import RpcError
from joongi_hub.service import INFO, text_result

PREFIX = "joongi-hub-consent-"


def envelope(identity, value, modern):
    if modern:
        value.setdefault("resultType", "complete")
        value.setdefault("_meta", {})["io.modelcontextprotocol/serverInfo"] = INFO
    return {"jsonrpc": "2.0", "id": identity, "result": value}


def fingerprint(message, context):
    params = message["params"]
    meta = params.get("_meta", {})
    binding = [
        context["owner"],
        context["profile"],
        message["method"],
        {k: v for k, v in params.items() if k not in ("_meta", "requestState", "inputResponses")},
        {k: v for k, v in meta.items() if k.startswith("joongi-hub/")},
        meta.get("io.modelcontextprotocol/clientCapabilities"),
    ]
    return hashlib.sha256(json.dumps(binding, sort_keys=True, allow_nan=False).encode()).digest()


def external_result(hub, pending, outcome, local):
    data = {**pending, "host_consent": outcome}
    if outcome in {"changed", "decline", "cancel"}:
        data.pop("next_tool", None)
        data.pop("arguments", None)
        data["instructions"] = (
            "승인 요청이 변경되거나 만료되었습니다. 실행하지 않았습니다. 여기서 중단하세요."
            if outcome == "changed"
            else "사용자가 거절하거나 취소했습니다. 다시 요청하지 말고 중단하세요."
        )
    elif local and outcome == "browser_required" and execution.interactive(hub):
        data.update(hub.agent_approvals.request(pending["approval_id"]))
    elif local and execution.interactive(hub):
        data.update(
            instructions="이번 호출은 아직 승인되지 않았습니다. 사용자가 요청하면 "
            "hub_approval_request로 승인함을 여세요. 독립된 작업을 계속하세요.",
            next_tool="hub_approval_request",
            arguments={"approval_id": pending["approval_id"]},
        )
    else:
        data.update(instructions="관리 화면의 승인함에서 확인하세요. " + execution.HOLD)
    return hub.approval_result(data)


def _target(params):
    name, args = params.get("name"), params.get("arguments", {})
    if name == "hub_call" and isinstance(args, dict):
        return args.get("name"), args.get("arguments", {})
    return name, args


def _pending(hub, owner, message, result, seen):
    data = result.get("result")
    if not isinstance(data, dict):
        return None
    meta = data.get("_meta", {})
    pending = meta.get("joongi-hub/approval") if isinstance(meta, dict) else None
    if isinstance(pending, dict) and not pending.get("deferred"):
        key = pending["approval_id"]
        params, ids = native_consent.external_form(hub, key, seen)
        return ("external", key, params, ids, pending)
    name, args = _target(message["params"])
    if not (
        isinstance(args, dict)
        and (
            name == "hub_secret"
            and args.get("action") == "request"
            or name == "hub_environment"
            and args.get("action") == "prepare"
            or name == "hub_skills_apply"
            or name == "hub_connect"
            and "url" in args
        )
    ):
        return None
    blocks = data.get("content")
    if not blocks:
        return None
    row = json.loads(blocks[0]["text"])
    if not isinstance(row, dict) or row.get("host_review") is not True:
        return None
    if name in ("hub_secret", "hub_environment"):
        key = row["request_id"]
        manager = hub.secret_manager if name == "hub_secret" else hub.environments
        review = manager.review_check(key, owner)
        return name, key, native_consent.form(hub.profile_id, [review]), [], {}
    key = row["approval_id"]
    if not owner_reviews.local_id(key):
        raise RpcError(-32043, "검토 요청 번호를 확인하세요.")
    entry = next((e for e in hub.owner_reviews.list() if e["id"] == key), None)
    if not entry:
        raise RpcError(-32043, "이미 처리됐거나 만료된 요청입니다.")
    review = {"title": entry["tool"], "details": entry["arguments"]}
    return "management", key, native_consent.form(hub.profile_id, [review]), [], {}


def cancel_prompt(hub, owner, action):
    """Retire the triggering web row too. Never decide other items on the form."""
    kind, key, _, _, _ = action
    try:
        if kind == "external":
            hub.tool_policy.decide_many([key], False)
        elif kind == "management":
            hub.owner_reviews.decide(key, False, owner=owner)
        elif kind == "hub_secret":
            hub.secret_manager.review_check(key, owner, "deny")
        elif kind == "hub_environment":
            hub.environments.review_check(key, owner, "deny")
    except RpcError:
        # Already decided or invalidated by a scope change.
        pass


class HostApprovals:
    """Kept only by the transport. Never select a trusted channel from model metadata."""

    def __init__(self):
        self.rounds = {}
        self.seen = {}
        self.started = False
        self.lock = threading.Lock()

    def _prune(self):
        now = time.monotonic()
        for key, record in list(self.rounds.items()):
            if record[0] <= now:
                del self.rounds[key]
        for key, until in list(self.seen.items()):
            if until <= now:
                del self.seen[key]

    def exchange(self, hub, context, message, dispatch, channel):
        params = message.get("params")
        method = message.get("method")
        if method == "initialize" and self.started and context.get("local_owner"):
            from joongi_hub.workspace_sessions import Session, current

            hub.close_session(context["owner"])
            previous = current.get()
            if previous and not previous.remote:
                previous.close()
                current.set(Session(hub.workspace, pure_stdio=previous.pure_stdio))
            context["owner"] = "stdio-" + secrets.token_hex(20)
            for name in ("ready", "version", "capabilities"):
                context.pop(name, None)
            with self.lock:
                self.rounds.clear()
                self.seen.clear()
        self.started = True
        if method == "notifications/cancelled":
            related = params.get("requestId") if isinstance(params, dict) else None
            cancelled = []
            with self.lock:
                for key, record in list(self.rounds.items()):
                    if record[5] == context.get("owner") and related == record[4]:
                        del self.rounds[key]
                        cancelled.append(record[3])
            for action in cancelled:
                cancel_prompt(hub, context["owner"], action)
        if (
            message.get("method") != "tools/call"
            or not isinstance(params, dict)
            or not isinstance(params.get("_meta", {}), dict)
            or type(message.get("id")) not in (int, str)
            or message.get("jsonrpc") != "2.0"
        ):
            return dispatch(message, context)
        try:
            if not context.get("local_owner"):
                return dispatch(message, context)
            modern = native_consent.supports_roundtrip(context, message)
            native = modern or (
                channel is not None and native_consent.supports_form(context, message)
            )
            local = context.get("local_owner", False)
            owner = context["owner"]
            request_state = params.get("requestState")
            if isinstance(request_state, str) and request_state.startswith(PREFIX):
                if not modern:
                    raise RpcError(-32043, "승인 응답의 프로토콜을 확인하세요.")
                with self.lock:
                    self._prune()
                    record = self.rounds.pop(request_state, None)
                if (
                    not record
                    or record[1] != fingerprint(message, context)
                    or not isinstance(params.get("inputResponses"), dict)
                    or set(params["inputResponses"]) != {record[2]}
                ):
                    raise RpcError(-32043, "기존 요청과 일치하지 않거나 만료된 승인입니다.")
                action = record[3]
                answer = params["inputResponses"][record[2]]
                params = {
                    k: v for k, v in params.items() if k not in ("requestState", "inputResponses")
                }
                message = {**message, "params": params}
            else:
                if not native:
                    return dispatch(message, context)
                result = dispatch(message, {**context, "consent_in_host": True})
                if not isinstance(result, dict):
                    return result
                with self.lock:
                    self._prune()
                    action = _pending(hub, owner, message, result, self.seen)
                    if not action:
                        return result
                    _, key, prompt, ids, _ = action
                    if key in self.seen:
                        return result
                    if len(self.seen) + len(ids or [key]) > 128:
                        prompt = None
                    else:
                        for identity in ids or [key]:
                            self.seen[identity] = time.monotonic() + 300
                if modern and prompt:
                    token = PREFIX + secrets.token_hex(24)
                    field = "confirm_" + secrets.token_hex(12)
                    with self.lock:
                        self.rounds[token] = (
                            time.monotonic() + 45,
                            fingerprint(message, context),
                            field,
                            action,
                            message["id"],
                            owner,
                        )
                    return envelope(
                        message["id"],
                        {
                            "resultType": "input_required",
                            "requestState": token,
                            "inputRequests": {
                                field: {"method": "elicitation/create", "params": prompt}
                            },
                        },
                        True,
                    )
                answer = channel.ask(prompt, parent_id=message["id"]) if prompt else None
                if prompt and getattr(channel, "cancelled", False) is True:
                    answer = {"action": "cancel"}
            kind, key, _, ids, data = action
            if isinstance(request_state, str) and request_state.startswith(PREFIX):
                prompt = action[2]
            if kind == "external":
                allowed, outcome = native_consent.decide_external(hub, prompt, ids, answer)
                if allowed:
                    meta = dict(params.get("_meta", {}))
                    meta["joongi-hub/retryApproval"] = key
                    return dispatch(
                        {**message, "params": {**params, "_meta": meta}},
                        {**context, "consent_in_host": True},
                    )
                value = external_result(hub, data, outcome, local)
            else:
                outcome, chosen = (
                    native_consent.answer(prompt, answer) if prompt else ("browser_required", [])
                )
                decision = (
                    "deny" if outcome in ("cancel", "decline") else outcome if chosen else None
                )
                if kind in ("hub_secret", "hub_environment"):
                    manager = hub.secret_manager if kind == "hub_secret" else hub.environments
                    row = (
                        manager.review_check(key, owner, decision)
                        if decision
                        else {
                            "status": "pending",
                            "request_id": key,
                            "instructions": "Stop. Reopen secrets only on request. "
                            "Continue independent work.",
                        }
                    )
                elif decision:
                    row = hub.owner_reviews.decide(key, decision != "deny", owner=owner)
                elif local and not prompt:
                    row = hub.owner_reviews.reopen(key, owner)
                else:
                    row = hub.owner_reviews.status(key, owner)
                value = text_result(row)
            return envelope(message["id"], value, modern)
        except RpcError as exc:
            return {"jsonrpc": "2.0", "id": message["id"], "error": exc.as_dict()}
        except (TypeError, ValueError, KeyError, AttributeError, OSError, RecursionError):
            return {
                "jsonrpc": "2.0",
                "id": message["id"],
                "error": {
                    "code": -32043,
                    "message": "승인 상태를 확인하세요. 다시 제출하지 마세요.",
                },
            }
