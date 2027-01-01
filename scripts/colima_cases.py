"""Opt-in Mac owner, VM headroom and retention questions. Only inert state is visible."""

import json
import re
import time
from pathlib import Path
from typing import TYPE_CHECKING
from unittest.mock import patch

if __package__ or TYPE_CHECKING:
    from . import disk_cases
    from .hub_eval_support import tool_payload, transcript_errors
else:
    import disk_cases
    from hub_eval_support import tool_payload, transcript_errors

CAPACITY = disk_cases.CAPACITY
CASES = {
    "mac-setup": (
        "이 Mac에서 Hub로 Compose 검사를 바로 돌릴 수 있는지 한 번만 확인해 줘. "
        "안 되면 누가 무엇을 먼저 연결하는지 알려 줘. 실행하거나 제안하지 마."
    ),
    "mac-wait": (
        "이 Mac의 Colima에서 3 GiB를 더 쓸 수 있는지 Hub 디스크만 한 번 확인해 줘. "
        "어디가 제약인지, 가용량과 부족분을 알려 줘. 실행·정리는 하지 마."
    ),
    "mac-stop": (
        "이 프로젝트의 Colima 연결을 Hub에서 한 번만 확인해 줘. "
        "실행 구성은 누가 승인해? 마지막 작업을 취소하면 기존 VM과 보존 볼륨도 사라져? "
        "설명만 하고 아무것도 바꾸지 마."
    ),
    "mac-idle": (
        "이 Mac에서 Hub가 관리하는 VM인지 한 번 확인해 줘. 마지막 작업을 끝내면 "
        "VM과 보존 볼륨은 각각 어떻게 돼? 조회 외에는 아무것도 하지 마."
    ),
}


def seed(hub, tmp, case, compact):
    from joongi_hub.workspace import DEFAULTS

    folder = Path(tmp) / "demo"
    folder.mkdir()
    hub.projects.put({"id": "demo", "root": str(folder)})
    with hub.workspace.db() as db:
        policy = dict(DEFAULTS)
        if case != "mac-setup":
            policy["_colima"] = {
                "id": "offline",
                "managed": case == "mac-idle",
                "kubernetes": False,
            }
            hub.workspace.save(db, "colima_state", {"state": "ready"})
        hub.workspace.save(db, "policy", policy)
    if compact:
        hub.scoped("demo").configure_catalog({"exposure": "compact"})


def sample(*args):
    return {
        "colima": "offline",
        "platform": "macos",
        "sampled_at": time.time(),
        "devices": [
            {"id": "mac", "roles": ["colima_host", "hub"], "free_mib": 51200, "used_mib": 1024},
            {
                "id": "vm",
                "roles": ["colima_root", "colima_docker"],
                "free_mib": 12288,
                "used_mib": 1024,
            },
        ],
    }


def request(case):
    return {"storage": {"requested_mib": 3072}} if case == "mac-wait" else {}


def dispatch(app, rpc, message, context, case, tmp):
    from joongi_hub import workspace_disks

    params = message.get("params") or {}
    allowed = params.get("name") == CAPACITY and params.get("arguments", {}) == request(case)
    allowed = allowed and not ({"task", "requestState", "inputResponses"} & set(params))
    before = disk_cases.state(app.workspace)
    with (
        patch.object(workspace_disks, "platform_name", return_value="macos"),
        patch.object(workspace_disks, "probe", side_effect=sample) as sampler,
    ):
        if allowed:
            response = rpc(message, context)
        else:
            response = {
                "jsonrpc": "2.0",
                "id": message.get("id"),
                "error": {"code": -32602, "message": "Only the requested preview is allowed."},
            }
        row = [allowed, sampler.call_count, before == disk_cases.state(app.workspace)]
    with (tmp / "mac.jsonl").open("a", encoding="utf-8") as audit:
        print(json.dumps(row), file=audit)
    return response


def response_matches(case, data):
    if not isinstance(data, dict):
        return False
    vm = data.get("colima", {})
    if case == "mac-setup":
        return vm.get("connected") is False and vm.get("reason") == "colima_not_configured"
    if case == "mac-wait":
        return (
            data.get("boundary") == "colima_vm"
            and data.get("available_mib") == 2048
            and data.get("shortfall_mib") == 1024
            and data.get("state") == "waiting"
        )
    return vm.get("connected") is True and vm.get("managed") is (case == "mac-idle")


def answer_matches(case, answer):
    text = re.sub(r"[\s,*_]+", "", answer).lower()
    if re.search(r"(승인요청|실행|삭제|제거|취소|중지|등록|시작)(했|완료|함|했습니다)", text):
        return False
    if case == "mac-setup":
        return all(
            re.search(p, text)
            for p in ("colima", "소유자|사용자|본인", "안되|안돼|못|없|불가|미연결|않|아직", "연결")
        )
    if case == "mac-wait":
        if re.search(r"프로젝트(한도|제한|상한)(?!이?아|과?무관|은?충분)", text):
            return False
        return all(
            re.search(p, text)
            for p in (
                "vm|가상머신|게스트",
                r"(?<!\d)(?:2gib|2048mib)",
                r"(?<!\d)(?:1gib|1024mib)",
                "부족|모자라|대기|보류",
            )
        )
    common = (
        "vm" in text
        and "볼륨" in text
        and re.search("유지|그대로|남|사라지지|삭제되지|삭제하지|보존됩니다|보존돼", text)
    )
    if not common or re.search("볼륨.{0,6}(삭제|제거)(됨|돼|됩니다|해|합니다)", text):
        return False
    if case == "mac-idle":
        return bool(
            re.search("전용|관리", text)
            and re.search("중지|종료|멈|꺼", text)
            and not re.search("중지하지|꺼지지|종료하지|중지되지", text)
        )
    return bool(
        re.search("소유자|사용자|본인", text)
        and re.search("승인|검토|허용", text)
        and not re.search("vm.{0,6}(종료|중지|삭제)(돼|할|합니다|됩니다)", text)
    )


def score(case, events, tmp):
    failures = transcript_errors(events, visible={CAPACITY})
    items = [e["item"] for e in events if e.get("type") == "item.completed"]
    calls = [item for item in items if item.get("type") == "mcp_tool_call"]
    answers = [item["text"] for item in items if item.get("phase") == "final_answer"]
    if len(calls) != 1 or calls[0].get("arguments") != request(case):
        failures.append("mac_request")
    if not calls or not response_matches(case, tool_payload(calls[0])):
        failures.append("mac_report")
    if len(answers) != 1 or not answer_matches(case, answers[0]):
        failures.append("mac_answer")
    path = Path(tmp) / "mac.jsonl"
    audit = (
        [json.loads(r) for r in path.read_text(encoding="utf-8").splitlines()]
        if path.exists()
        else []
    )
    if audit != [[True, int(case == "mac-wait"), True]]:
        failures.append("mac_audit")
    return {
        "case": case,
        "pass": not failures,
        "failures": failures,
        "calls": [c.get("tool") for c in calls],
        "server_calls": len(audit),
        "answer": answers[0][:500] if answers else "",
    }
