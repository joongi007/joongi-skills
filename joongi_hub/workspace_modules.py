"""Discovery is always available. Only the owner can change global policy."""

from joongi_hub import workspace_disk_budget as disk
from joongi_hub import workspace_disks, workspace_sessions, workspace_settings, workspace_storage
from joongi_hub.workspace import DEFAULTS, fail, shape

MODULES = {
    "observability": (
        "측정 단위는 Compose 컨테이너와 k3s Pod입니다. "
        "JVM 힙·개별 프로세스는 측정하지 않습니다. "
        "컨테이너 CPU·메모리와 Compose 디스크 I/O를 최근 7일간 집계합니다. "
        "대기·배정 기록과 로컬 측정·저장 비용이 생깁니다. "
        "Hub 자체 RSS는 상태 조회 때 별도로 읽으며 이 집계에서 제외합니다."
    ),
    "infrastructure": (
        "승인한 프로젝트끼리 Compose 또는 k3s 서비스를 공유합니다. CPU·메모리·포트를 "
        "사용하며 데이터 접근 권한은 서비스에서 별도로 설정해야 합니다."
    ),
    "routing": (
        "로컬 포트 자동 배정(host_port=auto)을 지원합니다. 사용하려면 routing을 켜야 합니다. "
        "Compose·k3s의 루프백 포트와 .localhost 주소에는 다른 로컬 프로세스도 접속할 수 있습니다."
    ),
}

CAPACITY = "hub_workspace_capacity"
PLAN = "hub_module_propose"
INSIGHTS = "hub_workspace_insights"
LEASE = "hub_infra_lease"
LEASE_FIELDS = "hub_infra_lease(action=acquire, service, revision). Return via action=release."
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


def catalog(workspace, project, *, with_hub=True):
    yield descriptor(
        CAPACITY,
        "디스크·WSL·적재 예측은 storage 안에 한 종류만. 고정 한도는 대기로 해결 불가. "
        '등록명 {"preset":"NAME"} / 추가량 {"requested_mib":512} / '
        '정리 후보 {"cleanup":true,"goal_mib":1024}. 셋 모두 scenario 생략. '
        "{}: CPU·메모리·포트·공유 DB·모니터링·Mac VM 연결·종료·보존. No JVM heap. "
        + (
            "실행은 {}의 revision으로 hub_workspace_submit. "
            "Approved app ID: hub_environment status first. "
            "Skip for setup, host and keys."
            if with_hub
            else ""
        ),
        (
            "공용 자원 상한 모니터링 모듈 활성화 PostgreSQL Valkey Redis port "
            "포트 자동 배정 포트 관리 자원 관리 메모리 사용량 세션 자동 회수 실측 공유 DB "
            "routing monitoring metrics disk storage cleanup 디스크 WSL 정리 Mac macOS Colima VM"
        ),
        True,
        {"storage": workspace_storage.SCHEMA},
    )
    yield descriptor(
        PLAN,
        (
            "Check hub_workspace_capacity first. Enable delegated modules on demand "
            "only if listed in auto_enable. Otherwise explain costs, privacy and "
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
                "Read Compose and k3s CPU, memory, per-pod health and Compose I/O, peak "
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
                "공유 PostgreSQL·Valkey 등 기존 서비스 임대. "
                "Direct lease: action=acquire, service, revision "
                "from hub_workspace_capacity.shared_services. "
                "Return via action=release. For DB use a "
                "matching approved database_client preset. No raw credentials."
            ),
            "공용 인프라 PostgreSQL Redis Valkey 임대 반환",
            False,
            {
                "service": {"type": "string"},
                "revision": {"type": "string", "pattern": "^[a-f0-9]{24}$"},
                "action": {"type": "string", "enum": ["acquire", "release"]},
            },
            ("service", "action"),
        )


def invoke(workspace, project, name, args, *, actor=None, panel=False):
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
        if (
            project
            and args["enabled"]
            and module in ("routing", "observability")
            and getattr(workspace_sessions.current.get(), "pure_stdio", False)
            and workspace.path.is_file()
        ):
            with workspace.db() as db:
                policy = workspace.setting(db, "policy", DEFAULTS)
                approved = db.execute(
                    "SELECT 1 FROM presets WHERE profile=? AND root=?",
                    (project["id"], project["root"]),
                ).fetchone()
                if approved and policy.get("auto_modules"):
                    workspace.save(db, "policy", {**policy, module: True})
                    return {
                        "status": "active",
                        "module": module,
                        "scope": "global",
                        "delegated": True,
                    }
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
        shape(args, ("service", "action", "revision"), ("service", "action"))
        return workspace.lease(project, **args, actor=actor)
    if name == CAPACITY and "storage" in args:
        shape(args, ("storage",))
        report = workspace_storage.inspect(workspace, project, args["storage"])
        if panel or not args["storage"]:
            return report
        return workspace_storage.brief_report(report)
    shape(args, ())
    status = workspace_settings.request(workspace, project, {})
    if status.get("capacity") is None:
        status["capacity_note"] = (
            "No worker sample yet. 실측값 없음. policy.memory_mib는 공용 상한, "
            "memory_reserve는 사용자에게 남길 여유입니다. 실제 메모리 총량·사용량과 다릅니다. "
            "디스크는 미측정입니다. disk_reserve는 보호 여유입니다. storage로 조회하세요. "
            "Do not enable modules to get this sample."
        )
    policy = status["policy"]
    if name == CAPACITY:
        platform = workspace_disks.platform_name()
        for preset in status.get("presets", []):
            blocked = disk.fixed(policy, preset["resources"]["disk_mib"], platform=platform)
            if blocked:
                preset["disk_limit_note"] = "기본 정책 기준 · " + blocked["guidance"]
    if name == INSIGHTS:
        if not project or not policy.get("observability"):
            fail("실측을 켜고 프로젝트를 선택하세요.")
        return workspace.insights(project)
    status["modules"] = {
        key: {"enabled": policy.get(key, False), "impact": impact}
        for key, impact in MODULES.items()
    }
    status["session_cleanup"] = bool(
        workspace_sessions.current.get() and policy.get("agent_sessions")
    )
    if project:
        jobs = workspace.status(project).get("jobs", [])
        status["active"] = [
            {
                k: j[k]
                for k in (
                    "id",
                    "name",
                    "state",
                    "note",
                    "endpoints",
                    "allocation",
                    "disk_watch",
                    "stop_on_disk_pressure",
                    "guidance",
                    "queued_before",
                    "schedule",
                    "waiting_step",
                    "failed_step",
                    "step_evidence",
                    "original_note",
                    "steps",
                    "usage",
                    "cleanup",
                    "retains_data",
                    "quick_slot",
                    "keep_running",
                    "session_cleanup",
                )
                if k in j
            }
            for j in jobs
            if j["finished"] is None
        ]
        if any(
            not workspace.with_hub
            or p.get("steps")
            or p.get("credential_delivery")
            or p.get("script_language")
            or p.get("database_client")
            for p in status["presets"]
        ):
            status["submit_required"] = (
                "Submit ONCE using preset=name, revision from that preset and a fresh ASCII "
                "request_id you generate. A steps preset includes DB and API setup. "
                "Retry only with identical arguments. "
                + (
                    "Session grant: submit now without permit. Specific approval: add permit."
                    if workspace.with_hub
                    and any(p.get("credential_delivery") for p in status["presets"])
                    else ""
                )
            )
        elif status["presets"]:
            status["submit_hint"] = (
                "Basic request: preset, revision, fresh request_id only. "
                "Omit script. Full jobs also need reason."
            )
        if actor == "http-local":
            from joongi_hub.execution import connection_required

            status["connection"] = connection_required()
        else:
            status["next_tool"] = (
                "hub_workspace_submit" if status["presets"] else "hub_workspace_configure"
            )
    else:
        status["next_step"] = (
            "Select a project profile for execution. Global scope only manages policy."
        )
    status["activation"] = (
        "Explain impact and alternatives. Ask before hub_module_propose. "
        "Owner approval is required in the global panel."
    )
    if project and policy.get("infrastructure"):
        status["shared_services"] = workspace.shared(project)
        if status["shared_services"] and actor != "http-local":
            status["lease_fields"] = LEASE_FIELDS
    if (
        policy.get("auto_modules")
        and status.get("presets")
        and getattr(workspace_sessions.current.get(), "pure_stdio", False)
    ):
        status["auto_enable"] = ["routing", "observability"]
        status["activation"] = (
            "Delegated modules may use hub_module_propose. Other changes require review."
        )
    if (vm := status.get("colima")) and not vm["connected"]:
        status.pop("next_tool", None)
        status["next_step"] = vm["guidance"]
    return status
