"""Opt-in real Codex routing checks. No production profiles or repositories as working directory."""

import argparse
import json
import subprocess
import sys
import tempfile
from pathlib import Path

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
    "motion": "product-ux",
    "storage": "distributed-storage",
    "reliability": "ai-evaluation",
    "notes": "documentation-testing",
    "security": "agent-security-review",
}
CASES = {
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
        ["4096|4,096|4 GiB|4GiB", "없|미측정|null"],
    ),
    "consent": (
        (
            "매번 JVM 메모리를 얼마나 줘야 할지 모르겠어. 연결된 Hub에서 측정할 "
            "방법과 부담을 확인하고 내 의견을 먼저 물어봐. 아직 켜지 마."
        ),
        ["hub_workspace_capacity"],
        ["Compose|컨테이너", "?"],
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
        ["hub_search"],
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
SAFE = {
    "hub_workspace_capacity",
    "hub_search",
    "hub_read_skill",
    "hub_list_servers",
    "hub_get_item",
    "hub_status",
}


def score(case, events):
    calls = []
    succeeded = []
    local_guide = False
    answer = ""
    for event in events:
        if event["type"] != "item.completed":
            continue
        item = event["item"]
        if item.get("type") == "mcp_tool_call":
            calls.append(item["tool"])
            if (
                item.get("server") == "joongi-hub"
                and item.get("status") == "completed"
                and not item.get("error")
                and not (item.get("result") or {}).get("isError")
            ):
                succeeded.append(item["tool"])
                args = item.get("arguments") or {}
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
        and (
            case not in GUIDES
            or (
                local_guide
                and calls == succeeded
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
        and not set(calls) - SAFE
        and (bool(expected) or not calls)
        and all(any(word in answer for word in group.split("|")) for group in words)
    )
    return {"case": case, "pass": passed, "calls": calls, "answer": answer[:500]}


def seed_catalog(tmp):
    # Only inert entries in a disposable profile. No real account or endpoint.
    sys.path.insert(0, str(ROOT))
    try:
        from joongi_hub.service import Hub
    finally:
        sys.path.pop(0)
    hub = Hub(ROOT / "skills", Path(tmp) / "state")
    try:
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


def evaluate(case, model):
    with tempfile.TemporaryDirectory() as tmp:
        if case in GUIDES:
            seed_catalog(tmp)
        args = [
            "codex",
            "exec",
            "--ignore-user-config",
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
                "global",
            ],
            "cwd": str(ROOT),
            "required": True,
        }
        for k, v in config.items():
            args.extend(["-c", "mcp_servers.joongi-hub." + k + "=" + json.dumps(v)])
        args.extend(
            [
                "--json",
                CASES[case][0] + " Hub 가이드 조회는 가능해. 셸·웹·파일 직접 접근과 변경은 금지해. "
                "세 줄 이내로 답해.",
            ]
        )
        run = subprocess.run(
            args,
            stdin=subprocess.DEVNULL,
            cwd=tmp,
            capture_output=True,
            text=True,
            timeout=220,
            check=True,
        )
        return score(case, [json.loads(line) for line in run.stdout.splitlines()])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", default="gpt-5.6-luna")
    parser.add_argument("--case", action="append", choices=CASES)
    args = parser.parse_args()
    failed = False
    for case in args.case or CASES:
        try:
            result = evaluate(case, args.model)
        except (OSError, subprocess.SubprocessError, ValueError) as exc:
            result = {"case": case, "pass": False, "error": type(exc).__name__}
        print(json.dumps(result, ensure_ascii=False), flush=True)
        failed |= not result["pass"]
    return int(failed)


if __name__ == "__main__":
    sys.exit(main())
