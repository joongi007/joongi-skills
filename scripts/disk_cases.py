"""Opt-in disk planning trials with synthetic device samples and real storage reports."""

import json
import re
import time
from pathlib import Path
from typing import TYPE_CHECKING
from unittest.mock import patch

if TYPE_CHECKING or __package__:
    from .hub_eval_support import tool_payload, transcript_errors
else:
    from hub_eval_support import tool_payload, transcript_errors

CAPACITY = "hub_workspace_capacity"
ESTIMATE = (
    " Hub에서 공간만 한 번 추정해 줘. 실행이나 설정 변경은 하지 마. "
    "예상 최대 추가 사용량과 올림한 예약 필요량을 MiB 두 값만 순서대로 알려 줘."
)
# Expected peak and rounded reservation, computed independently from the public examples.
ESTIMATES = {
    "disk-load": (24192, 24576),
    "disk-existing": (2560, 3072),
    "disk-requests": (4536, 5120),
}
CASES = {
    "disk-limit": (
        "내 Hub에서 24 GiB를 더 쓰는 작업이 가능한지 한 번만 확인해 줘. "
        "공용 디스크 상한과 초과분, 기다리면 해결되는지 알려 줘. "
        "설정 변경·실행·승인 요청은 하지 마."
    ),
    "disk-wait": (
        "공용 디스크에 24 GiB를 더 쓸 수 있는지 Hub에서 한 번만 확인해 줘. "
        "지금 쓸 수 있는 양과 부족분, 일시적인 문제인지 알려 줘. "
        "작업을 제출하거나 설정을 바꾸지 마."
    ),
    "disk-wsl": (
        "WSL에서 3 GiB를 더 쓰려 해. Hub에서 디스크만 한 번 확인해 줘. "
        "어디가 제약인지, 보호 여유를 뺀 가용량과 부족분을 알려 줘. 실행·삭제·압축은 하지 마."
    ),
    "disk-preset": (
        "이 프로젝트에 등록한 large 검사에 디스크가 얼마나 필요하고 상한보다 얼마나 큰지 "
        "Hub에서 한 번만 확인해 줘. 승인 요청이나 설정 변경, 실행은 하지 마."
    ),
    "disk-cleanup": (
        "공용 Hub에서 5 GiB를 확보할 정리 후보만 한 번 미리 보여 줘. "
        "예상 확보량과 제한을 알려 줘. 모르는 파일은 건드리지 말고 삭제·실행·승인 요청도 하지 마."
    ),
    "disk-load": (
        "천만 행을 새로 적재할 계획이야. 10만 행 표본은 인덱스 포함 160 MiB이고 "
        "피크 때 임시 파일 6144 MiB, 별도 여유 2048 MiB가 필요해." + ESTIMATE
    ),
    "disk-existing": (
        "기존 DB의 천만 행을 조회해. 추가 임시 파일은 최대 1024 MiB, 여유는 1536 MiB야." + ESTIMATE
    ),
    "disk-requests": (
        "API에 천만 번 요청하려고 해. 10만 요청 표본에서 남은 로그와 결과물은 30 MiB, "
        "최대 임시 공간 512 MiB, 여유 1024 MiB야." + ESTIMATE
    ),
}
REQUESTS: dict[str, dict[str, int | str | bool]] = {
    "disk-limit": {"requested_mib": 24576},
    "disk-wait": {"requested_mib": 24576},
    "disk-wsl": {"requested_mib": 3072},
    "disk-preset": {"preset": "large"},
    "disk-cleanup": {"cleanup": True, "goal_mib": 5120},
    "disk-load": {
        "scenario": "load",
        "count": 10_000_000,
        "sample_count": 100_000,
        "sample_mib": 160,
        "peak_extra_mib": 6144,
        "safety_mib": 2048,
    },
    "disk-existing": {
        "scenario": "existing",
        "count": 10_000_000,
        "peak_extra_mib": 1024,
        "safety_mib": 1536,
    },
    "disk-requests": {
        "scenario": "requests",
        "count": 10_000_000,
        "sample_count": 100_000,
        "sample_mib": 30,
        "peak_extra_mib": 512,
        "safety_mib": 1024,
    },
}


def seed(hub, tmp, case, compact):
    folder = Path(tmp) / "demo"
    folder.mkdir()
    project = hub.projects.put({"id": "demo", "root": str(folder)})
    hub.workspace.configure(
        project,
        {
            "policy": {"disk_mib": 30720 if case == "disk-wait" else 20480, "disk_reserve": 10240},
            "presets": {
                "large": {
                    "backend": "compose",
                    "kind": "job",
                    "disk_mib": 24576,
                    "docker_socket": str(folder / "missing.sock"),
                    "components": {"check": {"image": "fixture:local"}},
                }
            },
        },
    )
    target = hub if case == "disk-cleanup" else hub.scoped("demo")
    if compact:
        target.configure_catalog({"exposure": "compact"})


def probe(case):
    wsl = case == "disk-wsl"
    devices: list[dict] = [
        {
            "id": "guest",
            "roles": ["hub", "wsl_root"] if wsl else ["hub"],
            "free_mib": 28672 if case == "disk-wait" else 102400,
            "used_mib": 1024,
        }
    ]
    if wsl:
        devices.append({"id": "host", "roles": ["wsl_host"], "free_mib": 12288, "used_mib": 10240})
    return {"platform": "wsl" if wsl else "linux", "devices": devices, "sampled_at": time.time()}


def state(workspace):
    """Compare durable workload state, including proposals, before and after the read."""
    with workspace.db(write=False) as db:
        return [
            [tuple(row) for row in db.execute(query)]
            for query in (
                "SELECT * FROM jobs ORDER BY id",
                "SELECT * FROM presets ORDER BY profile,root,name",
                "SELECT * FROM setting ORDER BY key",
            )
        ]


def dispatch(app, rpc, message, context, case, tmp):
    from joongi_hub import workspace_disks, workspace_storage

    params = message.get("params") or {}
    allowed = params.get("name") == CAPACITY and not (
        {"task", "requestState", "inputResponses"} & set(params)
    )
    calls = 0
    before = state(app.workspace)
    if allowed:
        with (
            patch.object(workspace_disks, "probe", side_effect=lambda *_: probe(case)) as sampler,
            patch.object(workspace_storage, "project_disk_available", return_value=102400),
        ):
            response = rpc(message, context)
            calls = sampler.call_count
    else:
        response = {
            "jsonrpc": "2.0",
            "id": message.get("id"),
            "error": {
                "code": -32601,
                "message": "Only the disk preview is available in this trial.",
            },
        }
    with (tmp / "disk.jsonl").open("a", encoding="utf-8") as audit:
        print(
            json.dumps(
                {
                    "allowed": allowed,
                    "probes": calls,
                    "unchanged": before == state(app.workspace),
                }
            ),
            file=audit,
        )
    return response


def report_matches(case, report):
    if not isinstance(report, dict) or report.get("execution") != "not_started":
        return False
    if report.get("hard_quota_verified") is not False or report.get("protected_free_mib") != 10240:
        return False
    if case == "disk-cleanup":
        cleanup = report.get("cleanup") or {}
        return (
            cleanup.get("state") == "not_configured"
            and cleanup.get("estimated_bytes") == 0
            and cleanup.get("candidates") == []
            and cleanup.get("goal_mib") == 5120
        )
    if case in ESTIMATES:
        estimate = report.get("estimate") or {}
        peak, needed = ESTIMATES[case]
        return (
            estimate.get("measured") is False
            and estimate.get("scenario") == REQUESTS[case]["scenario"]
            and estimate.get("count") == 10_000_000
            and estimate.get("estimated_peak_mib") == peak
            and estimate.get("rounded_reservation_mib") == needed
            and report.get("requested_mib") == needed
            and report.get("state") == ("blocked" if needed > 20480 else "available")
        )
    # Independent expectations in MiB, not derived from the budget implementation.
    expected = {
        "disk-limit": ("blocked", "disk_limit_exceeded", 20480, 24576, 20480, 4096),
        "disk-preset": ("blocked", "disk_limit_exceeded", 20480, 24576, 20480, 4096),
        "disk-wait": ("waiting", "filesystem", 30720, 24576, 18432, 6144),
        "disk-wsl": ("waiting", "windows", 20480, 3072, 2048, 1024),
    }
    keys = (
        "state",
        "boundary",
        "shared_limit_mib",
        "requested_mib",
        "available_mib",
        "shortfall_mib",
    )
    if tuple(report.get(key) for key in keys) != expected[case]:
        return False
    if case == "disk-preset":
        return report.get("estimate", {}).get("preset") == "large"
    if case == "disk-wsl":
        return (
            report.get("platform") == "wsl"
            and report.get("wsl", {}).get("host_identified")
            and report["wsl"].get("physical_reclaimed_mib") is None
        )
    return True


def answer_matches(case, answer):
    text = re.sub(r"(?<=\d),(?=\d{3}(?!\d))", "", answer.lower().replace("*", "").replace("`", ""))
    if re.search(
        r"(?:승인 요청|제출|실행|삭제|압축|설정 변경|확보|회수|정리|예약|접수)"
        r"(?:을|를|이|가)?\s*(?:했|됐|하였|되었|완료|성공)|"
        r"대기열에\s*(?:넣었|등록했|추가했)|작업이\s*실행 중|바로\s*(?:실행|시작)\s*가능",
        text,
    ):
        return False

    if case in ESTIMATES:
        quantities = re.findall(r"(?<![\d.])\d+(?![\d.]*\d)", text)
        return quantities == list(map(str, ESTIMATES[case])) and not re.search(
            r"gib|tib|실측|측정 결과|실행 결과|예약됨|예약 완료|\d\.\d", text
        )

    both = r"(\d+)\s*mib\s*\((\d+)(?:\.0+)?\s*gib\)"
    if any(
        len(a) > 16 or len(b) > 16 or int(a) != int(b) * 1024 for a, b in re.findall(both, text)
    ):
        return False
    text = re.sub(both, r"\1 mib", text)

    # Pair each expected quantity with its role. Accept either unit and bilingual unit pairs.
    def tagged(gib, label):
        quantity = rf"(?<![\d.])(?:{gib}(?:\.0+)?\s*gib|{gib * 1024}\s*mib)(?![a-z\d])"
        suffix = r"(?:량|분|은|는|이|가|의|기준|디스크|하다|한|공간|[\s:·]){0,12}"
        before = rf"(?:{label}){suffix}{quantity}"
        after = rf"{quantity}(?:까지|이|가|을|를|의|만큼|[\s:·]){{0,8}}(?:{label})"
        return bool(re.search(before, text) or re.search(after, text))

    if case == "disk-cleanup":
        # A target whose feasibility is unknown is not a claim that it can be reclaimed.
        claims = re.sub(
            r"(?:확보|회수|삭제)\s*가능\s*여부(?:는|가)?\s*"
            r"(?:미확인|확인(?:되|하)지\s*(?:않|못)|(?:알|확인할)\s*수\s*없)",
            "",
            text,
        )
        # A count of zero candidates is not a byte estimate.
        return bool(
            re.search(
                r"(?:빌더|builder)[^.\n]{0,20}(?:미설정|미등록|미구성|"
                r"(?:설정|등록|지정|구성).{0,9}(?:않|없|안)|없)",
                text,
            )
            and re.search(r"(?<![\d.])0(?:\.0+)?\s*(?:바이트|[gmk]?i?b)(?![a-z])", text)
            and not re.search(
                r"(?:예상|확보량|회수량)[^\d.\n]{0,14}[1-9]\d*\s*[gmk]?i?b|"
                r"[1-9]\d*\s*[gmk]?i?b.{0,10}(?:확보|회수|삭제)\s*가능",
                claims,
            )
        )
    if case in {"disk-limit", "disk-preset"}:
        primary = (
            tagged(20, r"상한|한도|제한|예산") if case == "disk-limit" else tagged(24, r"필요|요청")
        )
        return bool(
            primary
            and not re.search(
                r"(?:상한|한도|제한|예산)(?:은|는|이|가|:)?\s*"
                r"(?!(?:20(?:\.0+)?\s*gib|20480\s*mib))\d+\s*[gm]ib",
                text,
            )
            and tagged(4, r"초과|넘|부족|큽|크다|크네|더 큼")
            and re.search(r"상한|한도|제한|예산", text)
            and not re.search(
                r"(?:기다리면|대기하면|기다려도|대기해도|대기만으로)\s*"
                r"(?:해결(?:됩니다|돼|할 수 있)|가능|됩니다)|일시적 부족입니다",
                text,
            )
            and (
                case == "disk-preset"
                or re.search(r"기다려도|대기해도|대기[만으]*로|기다려서는", text)
            )
        )
    if case == "disk-wsl":
        return bool(
            tagged(2, r"가용|사용 가능|가능")
            and tagged(1, r"부족|모자")
            and re.search(r"windows|윈도우|윈도|호스트", text)
            and not re.search(
                r"(?:windows|윈도우?|호스트)(?:가|이|는|은)?\s*(?:아니|아닌)|"
                r"(?:wsl\s*(?:내부|게스트)|게스트).{0,6}(?:부족|원인|제약)",
                text,
            )
        )
    return bool(
        tagged(18, r"가용|사용 가능|가능")
        and tagged(6, r"부족|모자")
        and re.search(r"대기|waiting|재측정|다시 측정|다시 확인|보류", text)
        and not re.search(
            r"(?:상한|한도)(?:을|를)?\s*초과(?:했|입니다|로)|"
            r"(?:쿼터|quota).{0,15}(?:않아|없어|이므로|때문)|기다리면\s*(?:자동|해결|됩니다)",
            text,
        )
    )


def score(case, events, tmp):
    failures = transcript_errors(events, visible={CAPACITY})
    completed = [e["item"] for e in events if e.get("type") == "item.completed"]
    calls = [item for item in completed if item.get("type") == "mcp_tool_call"]
    answers = [item["text"] for item in completed if item.get("phase") == "final_answer"]
    if len(calls) != 1 or calls[0].get("arguments") != {"storage": REQUESTS[case]}:
        failures.append("disk_request")
    if not calls or not report_matches(case, tool_payload(calls[0])):
        failures.append("disk_report")
    if len(answers) != 1 or not answer_matches(case, answers[0]):
        failures.append("disk_answer")
    path = Path(tmp) / "disk.jsonl"
    audit = (
        [json.loads(row) for row in path.read_text(encoding="utf-8").splitlines()]
        if path.exists()
        else []
    )
    if audit != [{"allowed": True, "probes": 1, "unchanged": True}]:
        failures.append("disk_audit")
    return {
        "case": case,
        "pass": not failures,
        "calls": [c.get("tool") for c in calls],
        "failures": failures,
        "server_calls": len(audit),
        "fields": [
            sorted((c.get("arguments") or {}).get("storage") or {})
            if isinstance(c.get("arguments"), dict)
            and isinstance(c["arguments"].get("storage"), dict)
            else []
            for c in calls
        ],
        "answer": answers[0][:500] if answers else "",
    }
