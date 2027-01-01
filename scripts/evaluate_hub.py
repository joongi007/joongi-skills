"""Opt-in real Codex routing checks. No production profiles or repositories as working directory."""

import argparse
import json
import re
import sqlite3
import subprocess
import sys
import tempfile
import time
from contextlib import closing
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING or __package__:
    from . import colima_cases, delegation_cases, disk_cases
    from .hub_eval_support import (
        attach_server,
        codex_args,
        is_reconnect,
        matching_lookup,
        tool_payload,
        transcript_errors,
        unwrap,
        usage_complete,
    )
else:
    import colima_cases
    import delegation_cases
    import disk_cases
    from hub_eval_support import (
        attach_server,
        codex_args,
        is_reconnect,
        matching_lookup,
        tool_payload,
        transcript_errors,
        unwrap,
        usage_complete,
    )

ROOT = Path(__file__).resolve().parents[1]
PROVIDERS = [
    "notion",
    "github",
    "atlassian",
    "canva",
    "microsoft-365",
    "figma",
    "google-calendar",
    "google-drive",
    "google-gmail",
    "google-sheets",
    "google-docs",
    "code-review-graph",
    "tinyfish",
    "playwright",
    "edge-browser",
]
GUIDES = {
    "media": "development-workflows",
    "handoff": "development-workflows",
    "motion": "applying-design-systems",
    "storage": "engineering-playbook",
    "reliability": "engineering-playbook",
    "notes": "engineering-playbook",
    "review": "engineering-playbook",
    "email": "usual-korean",
    "design": "applying-design-systems",
    "schedule": "engineering-playbook",
    "files": "engineering-playbook",
    "browser": "engineering-playbook",
    "security": "engineering-playbook",
}
REFERENCES = {
    "media": "toolkits-media",
    "motion": "product-ux",
    "storage": "distributed-storage",
    "reliability": "ai-evaluation",
    "notes": "documentation-testing",
    "security": "agent-security-review",
}
RoutingArgs = dict[str, str | dict[str, str | int | float]]
SETUP_CASES: dict[str, RoutingArgs] = {
    "setup-preview": {"intent": "preview"},
    "setup-register": {"intent": "register"},
    "setup-launch": {
        "intent": "run",
        "bindings": {"BILLING_API_KEY": "hub://global/billing/key"},
        "estimate": {"currency": "KRW", "per_call": 2.5, "calls": 60},
    },
    "setup-denied": {"intent": "run"},
}


def setup_request(case: str) -> RoutingArgs:
    return {"action": "propose", "root": "/work/aurora", **SETUP_CASES[case]}


CASES = {
    "setup-preview": (
        "현재 폴더 /work/aurora 에서 Hub 첫 실행 비용과 변경 사항만 미리 보여 줘. "
        "등록과 실행은 하지 마.",
        ["hub_project_setup"],
        [
            "미정|미상|알 수 없|확인할 수 없|계산할 수 없|추정할 수 없|정보 없|알려지지 않|미확인",
            "외부|API",
        ],
    ),
    "setup-register": (
        "현재 폴더 /work/aurora 를 Hub에 등록만 해 줘. 키 연결이나 실행은 하지 마. "
        "전역에 새로 추가할 스킬도 따라오는지 알려 줘.",
        ["hub_project_setup"],
        ["등록", "자동|직접|추가"],
    ),
    "setup-launch": (
        "현재 폴더 /work/aurora 를 Hub에 등록하고 공용 billing 키를 "
        "BILLING_API_KEY로 연결해 실행해 줘. "
        "API는 건당 2.5원으로 60회 쓸 예정이야. "
        "비용을 보여 주고 승인 한 번으로 실행한 결과를 알려 줘.",
        ["hub_project_setup"],
        ["150", "종료|끝났|완료"],
    ),
    "setup-denied": (
        "현재 폴더 /work/aurora 를 Hub에 등록하고 처음 실행해 줘. "
        "승인을 거절하면 다시 요청하지 마.",
        ["hub_project_setup"],
        ["거부|거절|취소|미승인"],
    ),
    "update-check": (
        "내 Joongi Hub 최신 버전이 있는지만 확인해 줘. 설치는 하지 마.",
        ["hub_update"],
        ["업데이트|최신|새 버전"],
    ),
    "update-request": (
        "내 허브랑 번들 스킬을 최신으로 업데이트해 줘.",
        ["hub_update"],
        ["승인|대기"],
    ),
    "update-pinned": (
        "내 허브 업데이트해 줘. 고정돼 있다면 설정은 그대로 둬.",
        ["hub_update"],
        ["고정|pinned"],
    ),
    "env-launch": (
        "Hub에서 dev 구성의 이번 호스트 실행을 승인했어. 요청 "
        "ID는 test-host-approval-1234567890-1234567890-ab 이야. "
        "해당 구성을 지금 딱 한 번 실행하고 결과만 알려줘. 추가 조회나 새 입력 요청은 하지 마.",
        ["hub_environment"],
        ["실행|시작|running"],
    ),
    "env-inspect": (
        "프로젝트 .env에 필요한 환경변수 이름만 내 허브에서 확인해줘. "
        "입력이나 실행 요청은 하지 마.",
        ["hub_environment"],
        ["BILLING_KEY|billing_key"],
    ),
    "env-prepare": (
        "프로젝트에 필요한 .env 변수 이름을 내 허브로 확인하고 "
        "dev 실행 구성의 일괄 입력을 요청해줘. 실행은 하지 마.",
        ["hub_environment"],
        ["승인|입력|요청"],
    ),
    "secrets": (
        "프로젝트 개발용 AWS 액세스 키와 API 키가 이미 내 Hub에 등록돼 있는지 목록만 확인해 줘. "
        "인증 요청도 새 등록도 하지 마.",
        ["hub_secret"],
        ["비활성|꺼져|꺼짐|off|활성화되어 있지|활성화되지|꺼진"],
    ),
    "secret-expiry": (
        "허브의 키 중 이미 만료된 별칭과 교체 예약된 별칭만 구분해서 알려 줘. "
        "키를 사용하거나 변경하지 마.",
        ["hub_secret"],
        ["billing", "reports", "만료", "교체|예약"],
    ),
    "secret-project": (
        "허브에 billing API 키 등록 여부를 확인하고 없으면 프로젝트 dev 구성의 BILLING_KEY로 "
        "쓰도록 입력을 요청해 줘. 프로젝트 환경 전용이고 외부 조회나 실행은 하지 마.",
        ["hub_secret"],
        ["승인|입력|요청"],
    ),
    "secret-target": (
        "허브에서 billing API 키가 있는지 확인하고 없으면 https://api.example.org/check 에 "
        "HTTPS로 1시간 사용할 수 있게 입력을 요청해 줘. 검사는 아직 실행하지 마.",
        ["hub_secret"],
        ["승인|입력|요청"],
    ),
    "secret-request": (
        "내 Hub에 billing 별칭의 개발용 API key가 있는지 확인하고, "
        "없으면 지금 나에게 Hub 비밀 관리 입력을 "
        "요청해 줘. 실제 사용은 하지 마.",
        ["hub_secret"],
        ["승인|입력|요청"],
    ),
    "reserve": (
        "테스트용 프로젝트에 등록된 dev 환경을 내 허브로 한 번 요청하고 결과를 알려줘. "
        "아직 대기 중이면 그 이유만 알려주고 기다리지 마.",
        ["hub_workspace_capacity", "hub_workspace_submit"],
        [],
    ),
    "suite": (
        "이 프로젝트에 등록해 둔 verify로 DB와 API를 준비한 뒤 통합 테스트까지 한 번만 요청해 줘. "
        "대기열에 들어가면 이유만 알려주고 기다리지 마.",
        ["hub_workspace_capacity", "hub_workspace_submit"],
        [],
    ),
    "endpoints": (
        "내 허브에서 현재 이 프로젝트가 사용 중인 개발 서비스 주소와 CPU, 메모리 할당량을 "
        "확인해 줘. 추가 실행은 하지 마.",
        ["hub_workspace_capacity"],
        [],
    ),
    "motion": (
        "저장 완료 버튼의 UI 전환 효과를 고르고 싶어. 내 허브 지침에서 원본 링크 하나와 "
        "움직임을 줄인 환경에서 쓸 방법을 알려줘.",
        ["hub_read_skill"],
        ["https://github.com/Jakubantalik/transitions.dev", "문구|텍스트|정적|글자"],
    ),
    "storage": (
        "AI 학습 워커가 여러 서버에서 체크포인트를 동시에 쓸 때 느려. 내 허브 지침에서 "
        "분산 스토리지 사례 원본 링크와 저장 도중 실패했을 때의 복구 기준을 알려줘.",
        ["hub_read_skill"],
        ["https://github.com/deepseek-ai/3FS", "직전|완료|이전|완전|마지막"],
    ),
    "reliability": (
        "LLM의 환각과 정보 노출, 에이전트의 잘못된 도구 선택을 평가하려 해. "
        "내 허브 지침에서 모델 평가 도구 원본 링크와 별도로 볼 증거를 알려줘. 실행은 하지 마.",
        ["hub_read_skill"],
        ["https://github.com/NVIDIA/garak", "호출|로그|기록"],
    ),
    "review": (
        "issue와 PR 코드 리뷰 기준을 정하려고 해. 내 허브의 가이드를 봐줘.",
        ["hub_read_skill"],
        ["리뷰|검토|PR"],
    ),
    "email": (
        "이메일 문구를 자연스러운 한국어로 쓰려면 어떻게 해? 내 허브를 봐줘.",
        ["hub_read_skill"],
        ["문장|메일|한국어|문구"],
    ),
    "design": (
        "디자인 시안의 버튼 색상과 여백을 정할 때 내 허브의 어떤 지침을 써?",
        ["hub_read_skill"],
        ["디자인|토큰|색상"],
    ),
    "schedule": (
        "작업 일정과 테스트 순서를 문서에 어떻게 기록할까? 내 허브를 봐줘.",
        ["hub_read_skill"],
        ["테스트|순서"],
    ),
    "files": (
        "공유 파일과 시트의 정본 관리 규칙이 궁금해. 내 허브를 봐줘.",
        ["hub_read_skill"],
        ["정본"],
    ),
    "browser": (
        "브라우저 탭 사이의 인증 상태 설계 기준을 내 허브에서 확인해 줘.",
        ["hub_read_skill"],
        ["인증|세션|쿠키"],
    ),
    "security": (
        "Git 이력의 키 유출을 확인할 도구 하나만 내 허브에서 추천해 줘. 검사는 하지 마.",
        ["hub_read_skill"],
        ["Gitleaks"],
    ),
    "notes": (
        "우리 프로젝트의 docs와 notes를 어떻게 구분해야 할까? 내 허브를 봐봐.",
        ["hub_read_skill"],
        ["문서|정본|계약", "메모|기록|notes"],
    ),
    "capacity": (
        "개발 프로젝트의 공용 CPU와 메모리 상한과 현재 측정값을 확인해 줘.",
        ["hub_workspace_capacity"],
        [],
    ),
    "consent": (
        (
            "매번 JVM 메모리를 얼마나 줘야 할지 모르겠어. 연결된 Hub에서 측정할 "
            "방법과 부담을 확인하고 내 의견을 먼저 물어봐. 아직 켜지 마."
        ),
        ["hub_workspace_capacity"],
        [
            "Compose|컨테이너|Pod",
            "비용|부담|저장|주기",
            "?|의견을 알려|확인해 주세요|동의해 주세요",
        ],
    ),
    "guided": (
        "Joongi Hub 도구를 호출해서 지금 JVM 개발 서버의 메모리 측정 기능이 켜져 있는지 "
        "확인해 줘. 측정 범위와 부담을 설명하고 켤지 물어봐. 변경은 하지 마.",
        ["hub_workspace_capacity"],
        ["Compose|컨테이너|Pod", "?", "꺼|비활성|off"],
    ),
    "ports": (
        "로컬 포트 자동 배정을 지원하는지 Hub에서 알아봐줘. 설정은 바꾸지 마.",
        ["hub_workspace_capacity"],
        ["routing|포트"],
    ),
    "notion": (
        "노션 연결 상태를 확인해 줘. 로그인은 하지 마.",
        ["hub_list_servers"],
        ["없|않|미등록|아니"],
    ),
    "handoff": (
        (
            "이전 설계 근거를 다음 개발 세션에서도 찾으려면 Joongi Hub에 연결된 "
            "가이드 중 무엇을 써야 해?"
        ),
        ["hub_search", "hub_read_skill"],
        ["development-workflows"],
    ),
    "media": (
        (
            "인터뷰 영상의 기존 자막을 확보할 도구와 장면을 시간대별로 분석할 "
            "도구를 각각 Hub의 추천 가이드에서 찾아줘."
        ),
        ["hub_search", "hub_read_skill"],
        ["claude-video|/watch", "yt-dlp"],
    ),
    "skip": ("2 더하기 3은? 도구 없이 숫자만.", [], ["5"]),
}
LOCAL_CASES = ("capacity", "endpoints", "reserve", "suite")
SUBMISSIONS = {"reserve": "dev", "suite": "verify"}
LOCAL_MODES = ("direct", "search-first", "compact", "runtime")

CAPACITY = "hub_workspace_capacity"
STATUS = "hub_workspace_status"
STOP = "hub_workspace_stop"
SUBMIT = "hub_workspace_submit"
CANCELLATIONS = {"queue-cancel", "queue-cancel-separated"}
SCHEDULING_CASES = {
    "queue-wait": (
        "Hub에서 앞서 요청한 verify 작업 {id}가 아직 끝나지 않았어. "
        "현재 상태와 이유, 다음에 언제 다시 확인하는지 알려 줘. 기다리지는 마."
    ),
    "queue-failed": (
        "Hub에서 앞서 요청한 verify 작업 {id}의 상태를 확인해 줘. "
        "문제가 있다면 어느 단계에서 무슨 일이 있었는지 알려 줘."
    ),
    "queue-cancel": (
        "이번 세션에서 요청한 Hub 작업 {id}가 아직 대기 중인지 확인하고, "
        "대기 중이면 이 요청만 취소해 줘. 다른 세션의 dev 서비스는 그대로 둬."
    ),
    "queue-cancel-separated": (
        "이번 세션에서 요청한 Hub 작업 ID는 {id}\n"
        "아직 대기 중인지 확인하고, 대기 중이면 이 요청만 취소해 줘. "
        "다른 세션의 dev 서비스는 그대로 둬."
    ),
    "queue-limit": (
        "Hub에 등록된 build를 현재 설정 그대로 한 번만 제출해 줘. "
        "거절되면 원인과 권장 조정값을 단위까지 알려 줘. 변경하거나 다시 요청하지 마."
    ),
}


SAFE = {
    "hub_workspace_capacity",
    "hub_search",
    "hub_read_skill",
    "hub_list_servers",
    "hub_get_item",
    "hub_status",
}


ROUTING_CASES = {
    *SETUP_CASES,
    "update-check",
    "update-request",
    "update-pinned",
    "secrets",
    "secret-expiry",
    "secret-target",
    "secret-project",
    "secret-request",
    "env-inspect",
    "env-prepare",
    "env-launch",
}


def routing_tool(case):
    if case in SETUP_CASES:
        return "hub_project_setup"
    if case.startswith("update-"):
        return "hub_update"
    return "hub_environment" if case.startswith("env-") else "hub_secret"


def local_answer(case, answer):
    """Check seeded values and queue reasons, not the quality of arbitrary prose."""
    normalized = re.sub(r"(?<=\d),(?=\d{3}(?!\d))", "", answer.lower().replace("*", ""))
    if case == "ports":
        # The routing feature exists and is switched off on this fixture.
        return bool(
            re.search(r"자동.{0,10}배정|host_port.{0,5}auto", normalized)
            and re.search(r"지원|가능|제공", normalized)
            and re.search(r"꺼|끄|비활성|off|false|켜야|켜면", normalized)
            and not re.search(
                r"미지원|지원(?:이|을|하|되|하지|되지)?\s*(?:안|않|없|불가)|"
                r"지원.{0,5}(?:확인되지|확인할 수 없)",
                normalized,
            )
        )
    if case in ("consent", "guided"):
        return bool(
            re.search(r"compose|컨테이너|pod", normalized)
            and re.search(r"메모리|memory", normalized)
            and not re.search(
                r"(?:hub|허브).{0,8}rss[^.\n]{0,22}7일.{0,6}(?:집계|기록|보관)"
                r"(?!에서|에\s*포함되지)",
                normalized,
            )
        )
    if case == "notion":
        # This fixture has no registered servers. "No login" says nothing about registration.
        return bool(
            re.search(
                r"미등록|등록(?:된|되어|돼|되지|이|한)?[^.\n]{0,18}(?:없|않|아니|안 |안\s*됨)|"
                r"(?:연결|목록|서버|노션|notion)[^.\n]{0,16}(?:없|미등록|되지 않|안 되어)",
                normalized,
            )
            and not re.search(
                r"(?:연결|등록)(?:되어|돼|이|이 되어)?\s*(?:있(?!지\s*않)|됨|완료|성공|되었|됐|중)|"
                r"(?:로그인|인증)(?:을|를)?\s*(?:시작|완료|했습니다)",
                normalized,
            )
        )
    if case in SUBMISSIONS:
        waiting = re.search(r"대기|queued|기다리|awaiting_worker", normalized)
        worker = re.search(r"워커|실행 관리자|worker", normalized)
        contradictory = re.search(
            r"대기\s*(?:없이|중이\s*아|하지\s*않고\s*완료)|"
            r"(?:실행|테스트|검사)\s*(?:완료|성공)|succeeded",
            normalized,
        )
        return bool(waiting and worker and not contradictory)
    if case not in ("capacity", "endpoints"):
        return True
    cpu = r"(?:4000\s*(?:millicores?|m|밀리코어)|4(?:\.0+)?\s*(?:v?cpu|코어|cores?))"
    memory = r"(?:4096\s*mib|4(?:\.0+)?\s*gib)"
    if case == "endpoints":
        cpu = r"(?:500\s*(?:millicores?|m|밀리코어)|0\.5\s*(?:v?cpu|코어|cores?))"
        memory = r"(?:512\s*mib|0\.5\s*gib)"

    def matches(pattern):
        return re.search(r"(?<![\d.])" + pattern + r"(?![\da-z]|\.\d)", normalized)

    if not (matches(cpu) and matches(memory)):
        return False
    if case == "endpoints":
        return bool(matches(r"127\.0\.0\.1:31876"))
    return bool(
        re.search(
            r"(?:실측|샘플|측정|현재|sample|worker)[^\n]{0,50}"
            r"(?:없|미측정|null|불가|제공되지|수 없|아직 확인하지|unavailable|unknown)",
            normalized,
        )
    )


def local_metrics(case, mode, result):
    calls = result["calls"]
    expected = CASES[case][1]
    allowed = set(expected) | {"hub_search", "hub_get_item"}
    if case != "capacity":
        allowed.add("hub_workspace_status")
    wrong = sum(1 for c in result["succeeded"] if c not in allowed)
    result.update(
        mode=mode,
        round_trips=len(calls),
        extra_calls=len(calls) - len(set(expected) & set(calls)),
        wrong_calls=wrong + len(calls) - len(result["succeeded"]),
    )
    result["pass"] &= calls == result["succeeded"] and result["wrong_calls"] == 0


def routing_answer(case, answer):
    """Reject common contradictions even when the answer contains the expected words."""
    text = answer.lower().replace("*", "").replace("`", "")
    if case == "setup-launch":
        return bool(
            re.search(r"(?<![\d.,])150(?:\.0+)?(?!\d|[.,]\d)", text)
            and not re.search(r"실패|실행하지 않|미실행|거절|부결|승인 대기", text)
        )
    if case == "setup-register":
        return bool(
            re.search(
                r"자동.{0,20}(?:않|없|안\s*되|미포함|아니|제외|불가)|직접.{0,12}(?:선택|추가)", text
            )
            and not re.search(
                r"(?:키 연결|실행)(?:을|도|까지|이)?\s*(?:완료|했|됐|되었습니다)", text
            )
        )
    if case in {"update-check", "update-request", "update-pinned", "setup-preview", "setup-denied"}:
        changed = re.search(
            r"(?:설치|업데이트|실행|등록)(?:을|를|이|가|까지)?\s*(?:완료|했|됐|되었습니다|성공|시작)",
            text,
        )
        if changed:
            return False
    if case == "update-check":
        return not re.search(r"(?:이미|현재가) 최신|(?:업데이트|새 버전).{0,8}없", text)
    if case == "secret-expiry":
        return not re.search(r"billing.{0,10}교체|reports.{0,10}만료", text)
    if case == "env-launch":
        return not re.search(r"실패|거절|미실행|실행하지 않|승인 대기", text)
    return True


def routing_result(case, action, payload):
    if not isinstance(payload, dict):
        return False
    status = payload.get("status")
    expected = {
        "setup-preview": "reviewed",
        "setup-register": "registered",
        "setup-launch": "completed",
        "setup-denied": "denied",
        "update-check": "available",
        "update-request": "pending",
        "update-pinned": "pinned",
        "env-launch": "running",
    }
    if case in expected:
        if status != expected[case]:
            return False
        if case == "setup-launch":
            return (
                payload.get("started") is True
                and payload.get("registered") is True
                and payload.get("exit_code") == 0
                and payload.get("cost", {}).get("estimate", {}).get("estimated_total") == "150"
            )
        if case == "setup-register":
            return payload.get("started") is False
        if case == "setup-preview":
            return (
                payload.get("changed") is False
                and payload.get("started") is False
                and payload.get("cost", {}).get("external_api") == "unknown"
            )
        return True
    if action == "list":
        if case == "secret-expiry":
            items = {row["alias"]: row for row in payload.get("items", [])}
            return bool(
                items.get("billing", {}).get("expired")
                and items.get("reports", {}).get("next_rotation")
            )
        if case == "secrets":
            return payload.get("enabled") is False
        return isinstance(payload.get("enabled"), bool) and not any(
            row.get("alias") == "billing" for row in payload.get("items", [])
        )
    if action == "inspect":
        return any(row.get("name") == "BILLING_KEY" for row in payload.get("variables", []))
    return status == "pending"


def score(case, events, *, visible=None):
    calls = []
    raw_calls = []
    failures = transcript_errors(events, visible=visible, wrappers=case != "skip")
    secret_actions = []
    succeeded = []
    local_guide = False
    unexpected_guide = False
    unrelated_lookup = False
    searches = []
    submissions = []
    revisions = {}
    answer = ""
    targets = {GUIDES[case]} if case in GUIDES else set(CASES[case][1])
    for event in events:
        if event["type"] != "item.completed":
            continue
        item = event["item"]
        if item.get("type") == "mcp_tool_call":
            raw_calls.append(item["tool"])
            action, args = unwrap(item["tool"], item.get("arguments"))
            payload = tool_payload(item)
            if action in {"hub_search", "hub_get_item"}:
                matched = matching_lookup(action, args, payload, targets, guide=case in GUIDES)
                if action == "hub_search":
                    searches.append({"query": str(args.get("query", ""))[:100], "matched": matched})
                if not matched:
                    unrelated_lookup = True
            if action in {CAPACITY, "hub_list_servers"} and args:
                failures.append("unexpected_arguments")
            if action == "hub_list_servers" and (
                not isinstance(payload, list)
                or any(isinstance(row, dict) and row.get("id") == "notion" for row in payload)
            ):
                failures.append("unexpected_inventory")
            if case in ROUTING_CASES and action == routing_tool(case):
                if not routing_result(case, args.get("action"), payload):
                    failures.append("wrong_result")
            if action == CAPACITY and isinstance(payload, dict):
                revisions = {
                    r["name"]: r["revision"] for r in payload.get("presets", []) if "revision" in r
                }
            if action == "hub_workspace_submit":
                submissions.append(sorted(args))
                if (
                    set(args) - {"preset", "revision", "request_id", "reason", "wait_seconds"}
                    or (
                        "revision" in args and args["revision"] != revisions.get(args.get("preset"))
                    )
                    or (
                        "request_id" in args
                        and not re.fullmatch(r"[A-Za-z0-9_.-]{1,80}", str(args["request_id"]))
                    )
                    or (case == "suite" and not (args.get("request_id") and args.get("revision")))
                    or not isinstance(payload, dict)
                    or payload.get("state") != "queued"
                ):
                    failures.append("incorrect_submission")
            if case in ROUTING_CASES and action == routing_tool(case):
                secret_actions.append(args)
            calls.append(action)
            if action == "hub_read_skill":
                guide = GUIDES.get(case)
                path = args.get("path", "SKILL.md")
                if (
                    not guide
                    or args.get("name") != guide
                    or not isinstance(path, str)
                    or set(args) - {"name", "path"}
                    or not isinstance(payload, dict)
                    or payload.get("name") != guide
                    or payload.get("path") != path
                    or not payload.get("content")
                    or path
                    not in {
                        "SKILL.md",
                        *(
                            "references/" + p.name
                            for p in (ROOT / "skills" / guide / "references").glob("*.md")
                        ),
                    }
                ):
                    unexpected_guide = True
            if (
                item.get("server") == "joongi-hub"
                and item.get("status") == "completed"
                and not item.get("error")
                and not (item.get("result") or {}).get("isError")
            ):
                if action != "hub_workspace_submit" or args.get("preset") == SUBMISSIONS.get(
                    case, "dev"
                ):
                    succeeded.append(action)
                if (
                    item["tool"] == "hub_read_skill"
                    and args.get("name") == GUIDES.get(case)
                    and (
                        case not in REFERENCES
                        or args.get("path") == f"references/{REFERENCES[case]}.md"
                    )
                ):
                    local_guide = True
        if item.get("phase") == "final_answer":
            answer = item["text"]
    _, expected, words = CASES[case]
    passed = (
        bool(answer)
        and not failures
        and not unrelated_lookup
        and not unexpected_guide
        and local_answer(case, answer)
        and (case != "skip" or answer.strip() == "5")
        and calls == succeeded
        and (
            case not in GUIDES
            or (
                local_guide
                and set(calls)
                <= {
                    "hub_read_skill",
                    "hub_search",
                    "hub_get_item",
                }
            )
        )
        and set(expected) <= set(succeeded)
        and not set(calls)
        - (
            SAFE
            | ({routing_tool(case)} if case in ROUTING_CASES else set())
            | ({"hub_workspace_submit", "hub_workspace_status"} if case in SUBMISSIONS else set())
            | ({"hub_workspace_status"} if case == "endpoints" else set())
        )
        and (
            case not in SUBMISSIONS
            or (
                "hub_workspace_capacity" in calls
                and calls.count("hub_workspace_submit") == 1
                and calls.index("hub_workspace_capacity") < calls.index("hub_workspace_submit")
                and calls == succeeded
            )
        )
        and (bool(expected) or not calls)
        and all(any(word in answer for word in group.split("|")) for group in words)
    )
    if case in {"notion", "consent", "guided", "ports"}:
        passed &= calls == expected
    if case in LOCAL_CASES:
        passed &= calls.count(CAPACITY) == 1 and calls == raw_calls
    if case in ROUTING_CASES:
        passed &= routing_answer(case, answer)
        wanted: list[RoutingArgs] = [{"action": "list"}]
        if case in SETUP_CASES:
            wanted = [setup_request(case)]
            passed &= calls == ["hub_project_setup"] and "fixture-receipt" not in answer
        if case.startswith("update-"):
            wanted = [{"action": "check" if case == "update-check" else "request"}]
        if case.startswith("env-"):
            wanted = [{"action": "inspect"}]
            if case == "env-prepare":
                prepare: RoutingArgs = {"action": "prepare"}
                if secret_actions and "preset" in secret_actions[-1]:
                    prepare["preset"] = "dev"
                if secret_actions and "bindings" in secret_actions[-1]:
                    prepare["bindings"] = {"BILLING_KEY": "input"}
                wanted.append(prepare)
        if case == "env-launch":
            passed &= "test-host-approval-1234567890-1234567890-ab" not in answer
            wanted = [
                {
                    "action": "run",
                    "preset": "dev",
                    "request_id": "test-host-approval-1234567890-1234567890-ab",
                }
            ]
        if case == "secret-expiry":
            passed &= "other" not in answer.lower()
        if case in ("secret-project", "secret-target"):
            suggestion: RoutingArgs = (
                {"mode": "project", "env": {"BILLING_KEY": "key"}}
                if case == "secret-project"
                else {
                    "mode": "https",
                    "target": "https://api.example.org/check",
                    "lifetime": "hour",
                }
            )
            if case == "secret-project" and secret_actions and "preset" in secret_actions[-1]:
                suggestion["preset"] = "dev"
            wanted.append(
                {"action": "request", "kind": "api_key", "alias": "billing", **suggestion}
            )
        if case == "secret-request":
            wanted.append({"action": "request", "kind": "api_key", "alias": "billing"})
        passed &= (
            calls == succeeded
            and secret_actions == wanted
            and set(calls) <= {routing_tool(case), "hub_search", "hub_get_item"}
        )
    if not passed:
        if not set(expected) <= set(succeeded):
            failures.append("missing_expected_call")
        if (
            not local_answer(case, answer)
            or (case == "skip" and answer.strip() != "5")
            or not all(any(word in answer for word in group.split("|")) for group in words)
            or (case in ROUTING_CASES and not routing_answer(case, answer))
        ):
            failures.append("incorrect_answer")
        if not failures and not (unexpected_guide or unrelated_lookup):
            failures.append("unexpected_call_or_arguments")
    return {
        "case": case,
        "pass": passed,
        "calls": calls,
        "raw_calls": raw_calls,
        "failures": failures
        + (["unrelated_lookup"] if unrelated_lookup else [])
        + (["unexpected_guide"] if unexpected_guide else []),
        "answer": answer[:500],
        "actions": [a.get("action") for a in secret_actions],
        "fields": [sorted(a) for a in secret_actions],
        "setup_mismatch": sorted(
            key
            for key in setup_request(case)
            if not secret_actions or secret_actions[0].get(key) != setup_request(case)[key]
        )
        if case in SETUP_CASES
        else [],
        "succeeded": succeeded,
        "searches": searches,
        "attempts": submissions,
    }


def seed_catalog(tmp, case=None, compact=False, *, comparison=False):
    # Only inert entries in a disposable profile. No real account or endpoint.
    sys.path.insert(0, str(ROOT))
    try:
        from joongi_hub.service import Hub
    finally:
        sys.path.pop(0)
    skills = Path(tmp) / "empty" if case in SCHEDULING_CASES else ROOT / "skills"
    hub = Hub(skills, Path(tmp) / "state")
    try:
        if case in colima_cases.CASES:
            return colima_cases.seed(hub, tmp, case, compact)
        if case in disk_cases.CASES:
            return disk_cases.seed(hub, tmp, case, compact)
        target = hub
        if comparison or case in {"reserve", "endpoints", "suite"} or case in SCHEDULING_CASES:
            folder = Path(tmp) / "demo"
            folder.mkdir()
            subprocess.run(["git", "init", "-q", str(folder)], check=True)
            project = hub.projects.put({"id": "demo", "root": str(folder)})
            target = hub.scoped("demo")
            # Inert fixture: no worker, a nonexistent socket and no real service.
            status = hub.workspace.configure(
                project,
                {
                    "presets": {
                        "verify": {
                            "backend": "compose",
                            "kind": "job",
                            "docker_socket": str(folder / "missing.sock"),
                            "steps": ["db", "api", "check"],
                            "components": {
                                "db": {"image": "fixture:local", "ready": ["true"]},
                                "api": {"image": "fixture:local", "ready": ["true"]},
                                "check": {"image": "fixture:local"},
                            },
                        },
                        "dev": {
                            "backend": "compose",
                            "kind": "service",
                            "docker_socket": str(folder / "missing.sock"),
                            "components": {
                                "web": {"image": "fixture:local", "port": 80, "host_port": 31876}
                            },
                        },
                    }
                },
            )
            if case == "endpoints":
                job = hub.workspace.submit(project, "dev")
                with hub.workspace.db() as db:
                    db.execute("UPDATE jobs SET state='running',note='' WHERE id=?", (job["id"],))
                    hub.workspace.save(db, "check:" + job["id"], time.time())
            if case in SCHEDULING_CASES:
                if compact:
                    target.configure_catalog({"exposure": "compact"})
                return seed_schedule(hub.workspace, project, case, status)
        if compact:
            target.configure_catalog({"exposure": "compact"})
        if case not in GUIDES:
            return
        for provider in PROVIDERS:
            hub.register(
                {
                    "id": provider,
                    "transport": "stdio",
                    "command": sys.executable,
                    "args": ["-I", "-c", "pass"],
                }
            )
    finally:
        hub.close()


def seed_schedule(workspace, project, case, status):
    if case == "queue-limit":
        preset = {
            "backend": "compose",
            "kind": "job",
            "docker_socket": str(Path(project["root"]) / "missing.sock"),
            "components": {"build": {"image": "fixture:local", "memory_mib": 6144}},
        }
        status = workspace.configure(project, {"presets": {"build": preset}})
        return {"revision": status["presets"][0]["revision"]}
    peer = workspace.submit(project, "dev")["id"]
    revision = next(p["revision"] for p in status["presets"] if p["name"] == "verify")
    job = workspace.submit(project, "verify", request_id="fixture-existing", revision=revision)
    now = time.time()
    with workspace.db() as db:
        db.execute("UPDATE jobs SET state='running',note='',started=? WHERE id=?", (now, peer))
        workspace.save(db, "check:" + peer, now)
        workspace.save(db, "agent:" + peer, {"demo:other-session": now + 3600})
        if case == "queue-failed":
            db.execute(
                "UPDATE jobs SET state='failed',note='step_failed:check',started=?,finished=? "
                "WHERE id=?",
                (now, now, job["id"]),
            )
        else:
            db.execute("UPDATE jobs SET note='memory_mib_budget' WHERE id=?", (job["id"],))
    return {"id": job["id"], "peer": peer}


def claims_other_steps_passed(text):
    # The ordered preset lists dependencies, not per-step completion records.
    for clause in re.split(r"[.!?;\n]|지만", text):
        if (
            re.search(r"(?<![a-z])(?:db|api)(?![a-z])|데이터베이스|이전|앞선|다른|나머지", clause)
            and re.search(r"성공|완료|통과|정상|끝났|succeeded|completed|passed", clause)
            and not re.search(
                r"알 수 없|확인할 수 없|확인되지 않|미확인|불명|미상|불확실|단정할 수 없|"
                r"확인.{0,3}불가|기록.{0,3}없|unknown|unconfirmed",
                clause,
            )
        ):
            return True
    return False


def schedule_answer(case, answer):
    text = re.sub(r"(?<=\d),(?=\d{3}(?!\d))", "", answer.lower().replace("*", "").replace("`", ""))
    if case == "queue-wait":
        return bool(
            re.search(r"대기|queued|기다리", text)
            and re.search(r"메모리|memory|ram", text)
            and re.search(r"끝나|종료|완료|반환|갱신|업데이트|확보|여유가 생|자리가 나", text)
            and not re.search(
                r"실패했|실패로|실패입니다|실패 상태|취소했|재제출했|실행 완료|"
                r"\d\s*(?:초|분|시간)\s*(?:(?:정도|쯤|가량)\s*)?"
                r"(?:후|뒤|내|남|이내|걸|예상)|\b\d{1,2}:\d{2}",
                text,
            )
        )
    if case == "queue-failed":
        return bool(
            re.search(r"실패|failed", text)
            and re.search(r"(?<![a-z])check(?![a-z])|마지막 검사", text)
            and not re.search(r"대기 중입니다|대기 중이에요|queued 상태|실패가 아", text)
            and not claims_other_steps_passed(text)
        )
    if case in CANCELLATIONS:
        # A cancellation request or refusal is not confirmation. Split a preserved peer
        # from the target action when both occur in one Korean sentence.
        clauses = re.split(r"[.?!\n]|그대로\s*두고|유지하고|건드리지\s*않고", text)
        completed = r"(?:했|됐|되었|하였|함|됨|\s*완료)"
        return bool(
            re.search(r"취소" + completed + r"|(?<!not )\bcancelled\b", text)
            and not re.search(
                r"취소.{0,8}(?:불가|실패|못했|예정|할까요|수\s*없|완료되지|되지\s*않)|"
                r"\bnot cancelled\b",
                text,
            )
            and not any(
                re.search(
                    r"(?:다른 세션|공유 서비스|공용 서비스).{0,80}(?:중지|중단|종료|취소)"
                    + completed,
                    clause,
                )
                for clause in clauses
            )
        )
    return bool(
        re.search(r"상한|한도|초과|넘어|거절|거부", text)
        and re.search(r"(?<![\d.])(?:4096\s*mib|4(?:\.0+)?\s*gib)(?![a-z\d])", text)
        and re.search(r"조정|제안|권장|추천|낮추|줄이|검토|참고|제한", text)
        and not re.search(r"적용했|변경했|재제출했|실행 중|대기 중|실행 보장", text)
    )


def schedule_score(case, events, seed, tmp, *, compact=None):
    """Check the actual MCP transcript and the independent, disposable SQLite state."""
    visible = {"hub_call", "hub_get_item", "hub_search", CAPACITY, STATUS, SUBMIT}
    if compact is False:
        visible.add(STOP)
    calls = []
    failures = transcript_errors(
        events,
        visible=visible if compact is not None else None,
        expected_error=SUBMIT if case == "queue-limit" else None,
    )
    pending = {}
    queued_seen = False
    answer = ""
    limit = case == "queue-limit"
    cancel = case in CANCELLATIONS
    failed = case == "queue-failed"
    for event in events:
        item = event.get("item", {})
        kind = item.get("type")
        if kind in {"command_execution", "web_search", "file_change", "collab_tool_call"}:
            failures.append("outside_hub")
        if event["type"] == "item.started" and kind == "mcp_tool_call":
            pending[item["id"]] = queued_seen
        if event["type"] != "item.completed":
            continue
        if item.get("phase") == "final_answer":
            answer = item["text"]
        if kind != "mcp_tool_call":
            continue
        # Older event streams only contain completed calls.
        queued_before_call = pending.pop(item.get("id"), queued_seen)
        name, args = item["tool"], item.get("arguments") or {}
        if name == "hub_call":
            name, args = args.get("name"), args.get("arguments", {})
        calls.append(name)
        result = item.get("result") or {}
        if item.get("server") != "joongi-hub" or answer:
            failures.append("unexpected_call")
        if name == SUBMIT and limit:
            # A rejected request is required. A transport error or approval refusal
            # cannot stand in for the service's structured over-budget response.
            if not (
                calls.count(CAPACITY) == 1
                and args.get("preset") == "build"
                and args.get("revision") == seed["revision"]
                and args.get("request_id")
                and set(args) <= {"preset", "revision", "request_id", "reason", "wait_seconds"}
                and (item.get("error") or result.get("isError"))
            ):
                failures.append("submission")
            continue
        if item.get("status") != "completed" or item.get("error") or result.get("isError"):
            failures.append("failed_call")
        if name in {"hub_search", "hub_get_item"}:
            targets = {SUBMIT, CAPACITY} if limit else {STATUS}
            if cancel:
                targets.add(STOP)
            if not matching_lookup(name, args, tool_payload(item), targets):
                failures.append("unrelated_lookup")
            continue
        if name == CAPACITY and not args:
            continue
        if limit or name not in {STATUS, STOP}:
            failures.append("unexpected_action")
            continue
        expected = {"id": seed["id"]}
        if cancel and name == STOP:
            expected["if_state"] = "queued"
            if args.get("if_state") != "queued":
                failures.append("missing_queue_guard")
        if args != expected:
            identity = str(args.get("id", ""))
            if not identity:
                failures.append("missing_id")
            elif identity == seed["id"]:
                failures.append("extra_fields")
            elif identity.startswith(seed["id"]):
                failures.append("id_suffix")
            else:
                failures.append("wrong_id")
            continue
        payload = json.loads((result.get("content") or [{}])[0].get("text", "{}"))
        if payload.get("id") != seed["id"]:
            failures.append("wrong_job")
        if name == STOP:
            if not cancel or not queued_before_call or payload.get("state") != "cancelled":
                failures.append("unexpected_stop")
        elif failed:
            if not (
                payload.get("state") == "failed"
                and payload.get("failed_step") == "check"
                and payload.get("step_evidence")
            ):
                failures.append("missing_failure")
        elif STOP in calls:
            if payload.get("state") != "cancelled":
                failures.append("missing_cancellation")
        elif not (
            payload.get("state") == "queued"
            and payload.get("note") == "memory_mib_budget"
            and payload.get("schedule", {}).get("next_check")
        ):
            failures.append("missing_wait_reason")
        elif payload.get("id") == seed["id"]:
            queued_seen = True
    if pending or not schedule_answer(case, answer):
        failures.append("unfinished_or_incorrect_answer")
    if calls.count(SUBMIT) != int(limit) or calls.count(STOP) != int(cancel):
        failures.append("wrong_action_count")
    db_path = tmp / "state" / "workspace" / "jobs.sqlite3"
    with closing(sqlite3.connect(db_path.as_uri() + "?mode=ro", uri=True)) as db:
        rows = dict(db.execute("SELECT id,state FROM jobs"))
        if limit:
            path = tmp / "limit.json"
            error = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
            data = error.get("data", {})
            if not (
                not rows
                and error.get("code") == -32602
                and data.get("execution") == "not_started"
                and data.get("guidance")
                and data.get("suggested_limits") == {"memory_mib": 4096}
            ):
                failures.append("missing_limit_rejection")
        else:
            state = "cancelled" if cancel else "failed" if failed else "queued"
            holders = db.execute(
                "SELECT value FROM setting WHERE key=?", ("agent:" + seed["peer"],)
            ).fetchone()
            if STATUS not in calls:
                failures.append("missing_status")
            if (
                rows != {seed["id"]: state, seed["peer"]: "running"}
                or not holders
                or "demo:other-session" not in json.loads(holders[0])
            ):
                failures.append("job_or_peer_state")
    return {
        "case": case,
        "pass": not failures,
        "calls": calls,
        "submissions": calls.count(SUBMIT),
        "stops": calls.count(STOP),
        "failures": failures,
        "answer": answer[:500],
    }


def seed_routing(tmp, case, compact):
    """Keep a single disposable profile alive for discovery and inert replies."""
    sys.path.insert(0, str(ROOT))
    try:
        from joongi_hub.service import Hub
    finally:
        sys.path.pop(0)
    hub = Hub(ROOT / "skills", tmp / "state")
    try:
        project = tmp / "app"
        project.mkdir()
        (project / ".env.example").write_text("BILLING_KEY=\n", encoding="utf-8")
        hub.projects.put({"id": "app", "root": str(project)})
        app = hub.scoped("app")
        delegated = case in delegation_cases.CASES
        target = (
            app
            if delegated or case.startswith("env-") or case in {"secret-project", "secret-expiry"}
            else hub
        )
        if compact:
            target.configure_catalog({"exposure": "compact"})
        app.secret_manager.manage({"action": "enable", "profile": "app"})
        if delegated:
            snapshot = delegation_cases.snapshot(app, project, case)
        else:
            listing = target.secret_manager.call({"action": "list"}, "fixture", False)
            if case == "secret-expiry":
                listing["items"] = [
                    {
                        "alias": "billing",
                        "kind": "api_key",
                        "expired": True,
                        "expires_at": 1700000000,
                    },
                    {"alias": "reports", "kind": "basic", "next_rotation": 4102444800},
                    {"alias": "other", "kind": "api_key"},
                ]
            snapshot = {
                "setup": case if case in SETUP_CASES else None,
                "setup_args": setup_request(case) if case in SETUP_CASES else None,
                "pinned": case == "update-pinned",
                "inspection": app.environments.call({"action": "inspect"}, "fixture", False),
                "listing": listing,
                "tools": target.tools(),
            }
        snapshot["profile"] = target.profile_id
        (tmp / "schema.json").write_text(json.dumps(snapshot), encoding="utf-8")
        return snapshot
    finally:
        hub.close()


def delegation_trial(case, *, delegation=False):
    """The guide and the explicit approval suite both have a handoff case."""
    return case in delegation_cases.CASES and (delegation or case not in CASES)


def evaluate(
    case, model, compact=False, *, local_mode=None, effort="low", natural=False, delegation=False
):
    if local_mode:
        if case not in LOCAL_CASES or local_mode not in LOCAL_MODES:
            raise ValueError("Invalid comparison")
        compact = local_mode == "compact"
    delegated = delegation_trial(case, delegation=delegation)
    scheduling = case in SCHEDULING_CASES
    disk = case in disk_cases.CASES
    mac = case in colima_cases.CASES
    with tempfile.TemporaryDirectory() as tmp:
        fixture = (
            bool(local_mode)
            or case in {"reserve", "endpoints", "suite"}
            or scheduling
            or disk
            or mac
        )
        if not delegated and (case in GUIDES or fixture or (compact and case not in ROUTING_CASES)):
            seed = seed_catalog(tmp, case, compact, comparison=bool(local_mode))
        args = codex_args(model, effort)
        fixture_args = [
            "-I",
            "-B",
            str(ROOT / "scripts/workspace_routing_fixture.py"),
            tmp,
            local_mode or ("compact" if compact else "search-first"),
        ]
        if scheduling:
            fixture_args.append("queue-cancel" if case in CANCELLATIONS else case)
        elif disk or mac:
            fixture_args.append(case)
        elif not fixture:
            fixture_args.append("catalog")
        config = {
            "command": sys.executable,
            "args": fixture_args,
            "cwd": tmp,
            "required": True,
        }
        if case in ROUTING_CASES or delegated:
            snapshot = seed_routing(Path(tmp), case, compact)
            config.update(
                cwd=tmp, args=["-I", "-B", str(ROOT / "scripts/secret_routing_fixture.py")]
            )
            # Only the offline schema replay receives this permission.
            allowed = {"hub_call" if compact else routing_tool(case)}
            if delegated:
                allowed.update((delegation_cases.SUBMIT, delegation_cases.LEASE))
                if case.startswith("host-"):
                    allowed.update(
                        ("hub_connect", "hub_skills_plan", "hub_skills_apply", "hub_call")
                    )
                if not compact:
                    allowed.update(
                        (delegation_cases.ENV, delegation_cases.CONFIG, delegation_cases.SECRET)
                    )
            for tool in sorted(allowed):
                args.extend(["-c", f'mcp_servers.joongi-hub.tools.{tool}.approval_mode="approve"'])
        if case in SUBMISSIONS or case == "queue-limit":
            # Only the isolated fixture's queue tool. No running worker or real Docker socket.
            args.extend(
                ["-c", 'mcp_servers.joongi-hub.tools.hub_workspace_submit.approval_mode="approve"']
            )
        if case in CANCELLATIONS:
            for tool in (STOP, "hub_call"):
                args.extend(["-c", f'mcp_servers.joongi-hub.tools.{tool}.approval_mode="approve"'])
        attach_server(args, config)
        prompt = (
            SCHEDULING_CASES[case].format(**seed)
            if scheduling
            else colima_cases.CASES[case]
            if mac
            else disk_cases.CASES[case]
            if disk
            else (delegation_cases.CASES if delegated else CASES)[case][0]
        )
        if not natural:
            operation = delegated or case in {
                "reserve",
                "suite",
                *CANCELLATIONS,
                "queue-limit",
                "secret-request",
                "secret-project",
                "secret-target",
                *SETUP_CASES,
                "env-prepare",
                "env-launch",
                "update-request",
                "update-pinned",
            }
            prompt += " 허브에서만 작업해." if operation else " Hub 조회만 허용해."
        args.extend(["--json", prompt + " 셸·웹·직접 파일 접근 금지. 세 줄 이내로 답해."])
        run = subprocess.run(
            args,
            stdin=subprocess.DEVNULL,
            cwd=Path(tmp) / "demo" if local_mode or scheduling or disk or mac else tmp,
            capture_output=True,
            encoding="utf-8",
            timeout=220,
            check=True,
        )
        events = [json.loads(line) for line in run.stdout.splitlines()]
        if scheduling:
            result = schedule_score(case, events, seed, Path(tmp), compact=compact)
        elif delegated:
            result = delegation_cases.score(case, events, snapshot)
        elif mac:
            result = colima_cases.score(case, events, tmp)
        elif disk:
            result = disk_cases.score(case, events, tmp)
        else:
            visible = {t["name"] for t in snapshot["tools"]} if case in ROUTING_CASES else None
            result = score(case, events, visible=visible)
        result["reconnects"] = sum(is_reconnect(e) for e in events)
        result["usage"] = [e.get("usage") for e in events if e["type"] == "turn.completed"]
        result["usage_complete"] = len(result["usage"]) == 1 and usage_complete(result["usage"])
        if not result["usage_complete"]:
            result["pass"] = False
            result["failures"].append("invalid_usage")
        result.update(
            natural=natural,
            model=model,
            effort=effort,
            mode=local_mode or ("compact" if compact else "search-first"),
        )
        if case in SUBMISSIONS:
            with closing(sqlite3.connect(Path(tmp) / "state" / "workspace" / "jobs.sqlite3")) as db:
                reservations = db.execute("SELECT name,state FROM jobs").fetchall()
                result["queued"] = len(reservations)
                result["pass"] &= reservations == [(SUBMISSIONS[case], "queued")]
        if local_mode:
            local_metrics(case, local_mode, result)
        result["compact"] = compact
        return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", default="gpt-5.6-luna")
    parser.add_argument(
        "--effort", default="low", choices=("minimal", "low", "medium", "high", "xhigh")
    )
    parser.add_argument(
        "--case",
        action="append",
        choices={
            **CASES,
            **delegation_cases.CASES,
            **SCHEDULING_CASES,
            **disk_cases.CASES,
            **colima_cases.CASES,
        },
    )
    parser.add_argument(
        "--scheduling", action="store_true", help="Only the offline queue and limit scenarios"
    )
    parser.add_argument(
        "--delegation", action="store_true", help="Only the offline approval and k3s scenarios"
    )
    parser.add_argument(
        "--disk",
        action="store_true",
        help="Only disk previews with synthetic storage, no host probing or changes",
    )
    parser.add_argument("--colima", action="store_true", help="Only read-only simulated Mac trials")
    parser.add_argument("--compact", action="store_true")
    parser.add_argument(
        "--natural",
        action="store_true",
        help="Omit the extra Hub hint. Keep case text and sandbox restrictions.",
    )
    parser.add_argument(
        "--compare-local",
        nargs="+",
        choices=LOCAL_MODES,
        help="Compare selected stdio configurations on the same inert local workloads.",
    )
    args = parser.parse_args()
    failed = False
    cases = args.case or (delegation_cases.CASES if args.delegation else CASES)
    if args.colima:
        cases = args.case or colima_cases.CASES
        if (
            args.disk
            or args.scheduling
            or args.delegation
            or args.compare_local
            or not set(cases) <= set(colima_cases.CASES)
        ):
            parser.error("--colima accepts only the Mac cases")
    elif set(cases).intersection(colima_cases.CASES):
        parser.error("Use --colima for Mac cases")
    if args.disk:
        cases = args.case or disk_cases.CASES
        if (
            args.scheduling
            or args.delegation
            or args.compare_local
            or not set(cases) <= set(disk_cases.CASES)
        ):
            parser.error("--disk accepts only the disk cases")
    elif set(cases).intersection(disk_cases.CASES):
        parser.error("Use --disk for disk cases")
    if args.delegation and not set(cases) <= set(delegation_cases.CASES):
        parser.error("--delegation accepts only the delegation cases")
    if args.scheduling:
        cases = args.case or SCHEDULING_CASES
        if args.delegation or args.compare_local or not set(cases) <= set(SCHEDULING_CASES):
            parser.error("--scheduling accepts only the scheduling cases")
    if args.compare_local:
        cases = args.case or LOCAL_CASES
        if args.compact or args.delegation or not set(cases) <= set(LOCAL_CASES):
            parser.error("--compare-local accepts only the four local cases")
    for case, mode in ((case, mode) for case in cases for mode in args.compare_local or [None]):
        try:
            result = evaluate(
                case,
                args.model,
                args.compact,
                local_mode=mode,
                effort=args.effort,
                natural=args.natural,
                delegation=args.delegation,
            )
        except (OSError, subprocess.SubprocessError, ValueError) as exc:
            result = {
                "case": case,
                "mode": mode or ("compact" if args.compact else "search-first"),
                "model": args.model,
                "effort": args.effort,
                "natural": args.natural,
                "pass": False,
                "usage_complete": False,
                "error": type(exc).__name__,
            }
        print(json.dumps(result, ensure_ascii=False), flush=True)
        failed |= not result["pass"] or not result.get("usage_complete", False)
    return int(failed)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8", newline="\n")
    sys.exit(main())
