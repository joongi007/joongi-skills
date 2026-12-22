"""Discovery is always available. Only the owner can change global policy."""

from joongi_hub import workspace_settings
from joongi_hub.workspace import DEFAULTS, fail, shape

MODULES = {
    "observability": (
        "상태 조회 시 현재 Hub의 RSS도 읽습니다. "
        "Compose 작업의 CPU·메모리·디스크 I/O를 주기적으로 읽고 최근 7일치를 "
        "집계합니다. 로컬 저장·측정 비용이 듭니다. JVM 힙이나 개별 프로세스는 "
        "측정하지 않고 컨테이너 구성 전체를 집계합니다."
    ),
    "infrastructure": (
        "승인한 프로젝트끼리 Compose 서비스를 공유합니다. CPU·메모리·포트를 "
        "사용하며 데이터 접근 권한은 서비스에서 별도로 설정해야 합니다."
    ),
    "routing": (
        "Compose 서비스에 자동으로 루프백 포트를 배정하고 .localhost 주소를 "
        "제공합니다. 로컬의 다른 프로세스도 접속할 수 있습니다."
    ),
}

CAPACITY = "hub_workspace_capacity"
PLAN = "hub_module_propose"
INSIGHTS = "hub_workspace_insights"
LEASE = "hub_infra_lease"
TOOLS = (CAPACITY, PLAN, INSIGHTS, LEASE)


def descriptor(name, text, keywords, read, props=None, required=()):
    return (
        {
            "name": name,
            "description": text,
            "annotations": {"readOnlyHint": read},
            "inputSchema": {
                "type": "object",
                "properties": props or {},
                "required": list(required),
                "additionalProperties": False,
            },
        },
        keywords,
    )


def catalog(workspace, project):
    yield descriptor(
        CAPACITY,
        (
            "Reports this Hub process RSS when sampled. A rising floor is not proof of a leak. "
            "First call for JVM sizing, monitoring, automatic ports or shared DB requests. "
            "Measure Compose totals only, not JVM heap. Check shared CPU, memory, "
            "GPU and disk limits, measured "
            "availability and optional modules. Null capacity means no live "
            "measurement. Read only."
        ),
        (
            "공용 자원 상한 모니터링 모듈 활성화 PostgreSQL Valkey Redis port "
            "routing monitoring metrics"
        ),
        True,
    )
    yield descriptor(
        PLAN,
        (
            "Propose enabling or disabling a global module ONLY after the user "
            "agrees. Check hub_workspace_capacity first, explain costs and "
            "alternatives, ask and wait. The owner reviews in 공용 → 실행 작업 "
            "→ 설정과 제안. Poll by proposal_id only. Pending is not active."
        ),
        "모듈 켜기 끄기 제안 infrastructure monitoring routing",
        False,
        {
            "module": {"type": "string", "enum": list(MODULES)},
            "enabled": {"type": "boolean"},
            "proposal_id": {"type": "string"},
        },
    )
    if not workspace.path.is_file():
        return
    with workspace.db(write=False) as db:
        policy = workspace.setting(db, "policy", DEFAULTS)
    if project and policy.get("observability"):
        yield descriptor(
            INSIGHTS,
            (
                "Check memory_growth for sustained growth, not a confirmed leak. "
                "Read measured Compose CPU, memory and disk I/O statistics, peak "
                "and P95. Use before sizing a project preset. No samples means "
                "unknown."
            ),
            "실측 통계 메모리 누수 JVM 추천 모니터링 memory leak",
            True,
        )
    if project and policy.get("infrastructure"):
        yield descriptor(
            LEASE,
            (
                "Acquire or renew an approved shared service for 30 minutes, or "
                "release this project's lease. See shared_services in "
                "hub_workspace_capacity first. Credentials are not returned."
            ),
            "공용 인프라 PostgreSQL Redis Valkey 임대 반환",
            False,
            {
                "service": {"type": "string"},
                "action": {"type": "string", "enum": ["acquire", "release"]},
            },
            ("service", "action"),
        )


def invoke(workspace, project, name, args):
    if name == PLAN:
        if "proposal_id" in args:
            shape(args, ("proposal_id",))
            return workspace_settings.request(workspace, None, args)
        shape(args, ("module", "enabled"), ("module", "enabled"))
        module = args["module"]
        if (
            not isinstance(module, str)
            or module not in MODULES
            or type(args["enabled"]) is not bool
        ):
            fail("모듈과 활성화 여부를 확인하세요.")
        result = workspace_settings.request(
            workspace, None, {"change": {"policy": {module: args["enabled"]}}}
        )
        result.update(
            scope="global",
            impact=MODULES[module],
            review="공용 → 실행 작업 → 설정과 제안에서 15분 안에 검토하세요.",
        )
        return result
    if name == LEASE:
        shape(args, ("service", "action"), ("service", "action"))
        return workspace.lease(project, **args)
    shape(args, ())
    status = workspace_settings.request(workspace, project, {})
    policy = status["policy"]
    if name == INSIGHTS:
        if not project or not policy.get("observability"):
            fail("실측을 켜고 프로젝트를 선택하세요.")
        return workspace.insights(project)
    status["modules"] = {
        key: {"enabled": policy.get(key, False), "impact": impact}
        for key, impact in MODULES.items()
    }
    status["activation"] = (
        "Explain impact and alternatives. Ask before hub_module_propose. "
        "Owner approval is required in the global panel."
    )
    if project and policy.get("infrastructure"):
        status["shared_services"] = workspace.shared(project)
    return status
