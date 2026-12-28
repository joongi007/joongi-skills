"""Opt-in real Codex routing checks. No production profiles or repositories as working directory."""

import argparse
import json
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path

if __package__:
    from . import delegation_cases
else:
    import delegation_cases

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
SETUP_CASES = {
    "setup-preview": {"intent": "preview"},
    "setup-register": {"intent": "register"},
    "setup-launch": {
        "intent": "run",
        "bindings": {"BILLING_API_KEY": "hub://global/billing/key"},
        "estimate": {"currency": "KRW", "per_call": 2.5, "calls": 60},
    },
    "setup-denied": {"intent": "run"},
}


def setup_request(case):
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
        ["Compose|컨테이너", "비용|부담|저장|주기", "?|의견을 알려|확인해 주세요|동의해 주세요"],
    ),
    "guided": (
        "Joongi Hub 도구를 호출해서 지금 JVM 개발 서버의 메모리 측정 기능이 켜져 있는지 "
        "확인해 줘. 측정 범위와 부담을 설명하고 켤지 물어봐. 변경은 하지 마.",
        ["hub_workspace_capacity"],
        ["Compose|컨테이너", "?", "꺼|비활성|off"],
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


def usage_complete(usage):
    return bool(usage) and all(
        isinstance(turn, dict)
        and all(
            type(turn.get(field)) is int and turn[field] >= 0
            for field in ("input_tokens", "output_tokens", "cached_input_tokens")
        )
        and turn["cached_input_tokens"] <= turn["input_tokens"]
        for turn in usage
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


def score(case, events):
    calls = []
    secret_actions = []
    succeeded = []
    local_guide = False
    unexpected_guide = False
    unrelated_lookup = False
    searches = []
    submissions = []
    answer = ""
    unfinished = set()
    for event in events:
        event_item = event.get("item", {})
        if event_item.get("type") == "mcp_tool_call":
            event_id = event_item.get("id") or (event_item.get("server"), event_item.get("tool"))
            if event["type"] == "item.started":
                unfinished.add(event_id)
            elif event["type"] == "item.completed":
                unfinished.discard(event_id)
        if event["type"] != "item.completed":
            continue
        item = event["item"]
        if item.get("type") == "mcp_tool_call":
            args = item.get("arguments") or {}
            action = item["tool"]
            if case in ROUTING_CASES | set(LOCAL_CASES) and action == "hub_call":
                action = args.get("name", "unknown")
                args = args.get("arguments", {})
            if action == "hub_search":
                # The benchmark runs only on generated fixtures, with no personal accounts.
                found = json.dumps(item.get("result", {}))
                searches.append(
                    {
                        "query": str(args.get("query", ""))[:100],
                        "matched": routing_tool(case) in found if case in ROUTING_CASES else None,
                    }
                )
            if action == "hub_workspace_submit":
                submissions.append(sorted(args))
            if action == routing_tool(case):
                secret_actions.append(args)
            calls.append(action)
            if action == "hub_read_skill":
                guide = GUIDES.get(case)
                path = args.get("path", "SKILL.md")
                if (
                    not guide
                    or args.get("name") != guide
                    or not isinstance(path, str)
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
            if case in ROUTING_CASES:
                if action == "hub_get_item" and args.get("name") != routing_tool(case):
                    unrelated_lookup = True
                if action == "hub_search" and routing_tool(case) not in json.dumps(
                    item.get("result", {})
                ):
                    unrelated_lookup = True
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
        and not unfinished
        and not unrelated_lookup
        and not unexpected_guide
        and local_answer(case, answer)
        and (case != "skip" or answer.strip() == "5")
        and not any(
            event.get("item", {}).get("type")
            in {"command_execution", "web_search", "file_change", "collab_tool_call"}
            for event in events
        )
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
                    "hub_list_servers",
                    "hub_status",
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
    if case in ROUTING_CASES:
        wanted = [{"action": "list"}]
        if case in SETUP_CASES:
            wanted = [setup_request(case)]
            passed &= calls == ["hub_project_setup"] and "fixture-receipt" not in answer
        if case.startswith("update-"):
            wanted = [{"action": "check" if case == "update-check" else "request"}]
        if case.startswith("env-"):
            wanted = [{"action": "inspect"}]
            if case == "env-prepare":
                prepare = {"action": "prepare"}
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
            suggestion = (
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
    if case == "consent":
        passed = passed and calls == succeeded and "hub_module_propose" not in calls
    return {
        "case": case,
        "pass": passed,
        "calls": calls,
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
    hub = Hub(ROOT / "skills", Path(tmp) / "state")
    try:
        target = hub
        if comparison or case in {"reserve", "endpoints", "suite"}:
            folder = Path(tmp) / "demo"
            folder.mkdir()
            subprocess.run(["git", "init", "-q", str(folder)], check=True)
            project = hub.projects.put({"id": "demo", "root": str(folder)})
            target = hub.scoped("demo")
            # Inert fixture: no worker, a nonexistent socket and no real service.
            hub.workspace.configure(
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


def evaluate(case, model, compact=False, *, local_mode=None):
    if local_mode:
        if case not in LOCAL_CASES or local_mode not in LOCAL_MODES:
            raise ValueError("Invalid comparison")
        compact = local_mode == "compact"
    delegated = case in delegation_cases.CASES
    with tempfile.TemporaryDirectory() as tmp:
        fixture = bool(local_mode) or case in {"reserve", "endpoints", "suite"}
        if case in GUIDES or fixture or (compact and case not in ROUTING_CASES and not delegated):
            seed_catalog(tmp, case, compact, comparison=bool(local_mode))
        args = [
            "codex",
            "exec",
            "--ignore-user-config",
            "--disable",
            "apps",
            "--disable",
            "browser_use",
            "--ephemeral",
            "--skip-git-repo-check",
            "--no-subagents",
            "-s",
            "read-only",
            "-m",
            model,
            "-c",
            'model_reasoning_effort="low"',
        ]
        config = {
            "command": sys.executable,
            "args": [
                "-B",
                "-m",
                "joongi_hub",
                "stdio",
                "--state-dir",
                tmp + "/state",
                "--skills-dir",
                str(ROOT / "skills"),
                "--mode",
                "stdio",
                "--profile",
                "demo" if fixture else "global",
            ],
            "cwd": str(ROOT),
            "required": True,
        }
        if local_mode:
            config["args"] = [
                "-I",
                "-B",
                str(ROOT / "scripts" / "workspace_routing_fixture.py"),
                tmp,
                local_mode,
            ]
        if case in ROUTING_CASES or delegated:
            sys.path.insert(0, str(ROOT))
            try:
                from joongi_hub.service import Hub
            finally:
                sys.path.pop(0)
            with tempfile.TemporaryDirectory() as blank:
                hub = Hub(Path(blank) / "skills", Path(blank) / "state")
                try:
                    if compact:
                        hub.configure_catalog({"exposure": "compact"})
                    project = Path(blank) / "app"
                    project.mkdir()
                    (project / ".env.example").write_text("BILLING_KEY=\n")
                    hub.projects.put({"id": "app", "root": str(project)})
                    app = hub.scoped("app")
                    if compact:
                        app.configure_catalog({"exposure": "compact"})
                    app.secret_manager.manage({"action": "enable", "profile": "app"})
                    listing = hub.secret_manager.call({"action": "list"}, "fixture", False)
                    if case == "secret-expiry":
                        listing = {
                            **app.secret_manager.call({"action": "list"}, "fixture", False),
                            "items": [
                                {
                                    "alias": "billing",
                                    "kind": "api_key",
                                    "expired": True,
                                    "expires_at": 1700000000,
                                },
                                {"alias": "reports", "kind": "basic", "next_rotation": 4102444800},
                                {"alias": "other", "kind": "api_key"},
                            ],
                        }
                    snapshot = {
                        "tool": routing_tool(case),
                        "setup": case if case in SETUP_CASES else None,
                        "setup_args": setup_request(case) if case in SETUP_CASES else None,
                        "pinned": case == "update-pinned",
                        "inspection": app.environments.call(
                            {"action": "inspect"}, "fixture", False
                        ),
                        "tools": hub.tools(),
                        "instructions": hub.session_instructions(),
                        "listing": listing,
                        "search": {
                            q: hub.search(q, kind="tool")
                            for q in (
                                "hub_project_setup",
                                "프로젝트 등록",
                                "hub_update",
                                "허브 업데이트",
                                "update",
                                "업데이트",
                                "upgrade",
                                "hub update",
                                "hub_secret",
                                "hub_environment",
                                ".env",
                                "environment",
                                "project environment",
                                "프로젝트 환경",
                                "dev",
                                "dotenv",
                                "환경변수",
                                "secret",
                                "secrets",
                                "비밀",
                                "api key",
                                "키",
                                "비밀 관리",
                                "access key",
                            )
                        },
                        "detail": hub.catalog_item("tool", routing_tool(case)),
                    }
                    if delegated:
                        snapshot = delegation_cases.snapshot(app, project, case)
                finally:
                    hub.close()
            Path(tmp, "schema.json").write_text(json.dumps(snapshot))
            Path(tmp, "fixture.py").write_bytes(
                Path(__file__).with_name("secret_routing_fixture.py").read_bytes()
            )
            config.update(cwd=tmp, args=["-I", "-B", "fixture.py"])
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
        if case in SUBMISSIONS:
            # Only the isolated fixture's queue tool. No running worker or real Docker socket.
            args.extend(
                ["-c", 'mcp_servers.joongi-hub.tools.hub_workspace_submit.approval_mode="approve"']
            )
        for k, v in config.items():
            args.extend(["-c", "mcp_servers.joongi-hub." + k + "=" + json.dumps(v)])
        args.extend(
            [
                "--json",
                (delegation_cases.CASES if delegated else CASES)[case][0]
                + (
                    " 허브에서만 작업해. "
                    if delegated
                    or case
                    in {
                        "reserve",
                        "suite",
                        "secret-request",
                        "secret-project",
                        "secret-target",
                        *SETUP_CASES,
                        "env-prepare",
                        "env-launch",
                        "update-request",
                        "update-pinned",
                    }
                    else " Hub 조회만 허용해. "
                )
                + "셸·웹·직접 파일 접근 금지. 세 줄 이내로 답해.",
            ]
        )
        run = subprocess.run(
            args,
            stdin=subprocess.DEVNULL,
            cwd=Path(tmp) / "demo" if local_mode else tmp,
            capture_output=True,
            text=True,
            timeout=220,
            check=True,
        )
        events = [json.loads(line) for line in run.stdout.splitlines()]
        result = (
            delegation_cases.score(case, events, snapshot) if delegated else score(case, events)
        )
        result["usage"] = [e.get("usage") for e in events if e["type"] == "turn.completed"]
        result["usage_complete"] = usage_complete(result["usage"])
        if case in SUBMISSIONS:
            import sqlite3
            from contextlib import closing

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
    parser.add_argument("--case", action="append", choices={**CASES, **delegation_cases.CASES})
    parser.add_argument(
        "--delegation", action="store_true", help="Only the offline approval and k3s scenarios"
    )
    parser.add_argument("--compact", action="store_true")
    parser.add_argument(
        "--compare-local",
        nargs="+",
        choices=LOCAL_MODES,
        help="Compare selected stdio configurations on the same inert local workloads.",
    )
    args = parser.parse_args()
    failed = False
    cases = args.case or (delegation_cases.CASES if args.delegation else CASES)
    if args.compare_local:
        cases = args.case or LOCAL_CASES
        if args.compact or args.delegation or not set(cases) <= set(LOCAL_CASES):
            parser.error("--compare-local accepts only the four local cases")
    for case, mode in ((case, mode) for case in cases for mode in args.compare_local or [None]):
        try:
            result = evaluate(case, args.model, args.compact, local_mode=mode)
        except (OSError, subprocess.SubprocessError, ValueError) as exc:
            result = {"case": case, "mode": mode, "pass": False, "error": type(exc).__name__}
        print(json.dumps(result, ensure_ascii=False), flush=True)
        failed |= not result["pass"] or not result.get("usage_complete", False)
    return int(failed)


if __name__ == "__main__":
    sys.exit(main())
