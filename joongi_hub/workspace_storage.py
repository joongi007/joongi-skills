"""Read-only storage estimates. No home directory walk and no credit for a cleanup plan."""

import json
import time
from typing import Any

from joongi_hub import (
    colima_probe,
    workspace_colima,
    workspace_disk_watch,
    workspace_disks,
    workspace_footprint,
)
from joongi_hub import workspace_disk_budget as disk
from joongi_hub.profiles import Projects
from joongi_hub.workspace import (
    DEFAULTS,
    RUNTIME_ERRORS,
    effective,
    fail,
    identifier,
    integer,
    project_disk_available,
    resources,
    shape,
    uses_project_disk,
)

MIB = 1024**2
SCENARIOS = ("existing", "load", "requests")
SCHEMA = {
    "type": "object",
    "description": "등록명은 예상 크기와 무관하게 preset만. "
    "추가량은 requested_mib만. 1 GiB=1024 MiB.",
    "properties": {
        "preset": {"type": "string"},
        "requested_mib": {"type": "integer", "minimum": 1},
        "scenario": {
            "type": "string",
            "enum": list(SCENARIOS),
            "description": "추정 전용. 기존 조회/신규 적재/요청 전송 순. "
            "목표 count, 임시 peak_extra_mib, 여유 safety_mib, 기존 조회 외엔 표본 "
            "sample_count와 sample_mib. 값이 부족하면 scenario만.",
        },
        **{
            name: {"type": "integer"}
            for name in ("count", "sample_count", "sample_mib", "peak_extra_mib", "safety_mib")
        },
        "require_quota": {
            "type": "boolean",
            "description": "OS 쓰기 차단 요청 시에만.",
        },
        "cleanup": {"type": "boolean"},
        "goal_mib": {"type": "integer", "description": "정리 전용."},
    },
    "additionalProperties": False,
}
STEPS = {
    "existing": "쿼리 분포·동시성·캐시를 고정하세요. 기존 DB 용량은 제외합니다.",
    "load": "격리한 DB에서 행 수와 분포를 확인하세요. 적재·인덱스·워밍업과 조회 P95를 분리하세요.",
    "requests": "목표와 실제 요청률, 실패·누락, P95를 기록하세요. 행 수와 구분하세요.",
}


def estimate(args):
    """Linear extrapolation is a planning assumption, never a measured benchmark."""
    shape(args, SCHEMA["properties"])
    if type(args.get("require_quota", False)) is not bool:
        fail("require_quota는 true 또는 false로 지정하세요.")
    variants = set(args).intersection(("requested_mib", "scenario", "preset"))
    if len(variants) > 1:
        if "preset" in args:
            storage = {"preset": identifier(args["preset"])}
            if args.get("require_quota"):
                storage["require_quota"] = True
            retry = json.dumps({"storage": storage}, separators=(",", ":"))
            fail(
                "등록한 구성의 실제 예약량을 확인하려면 예상치를 빼고 "
                f"같은 도구를 이 인자로 다시 조회하세요. {retry}"
            )
        fail(
            "검사·서비스 이름이 있으면 storage.preset만 보내세요. "
            "용량만 비교하면 requested_mib, 표본으로 추정하면 scenario와 측정값을 보내세요."
        )
    if "scenario" not in args:
        shape(args, ("preset", "requested_mib", "require_quota"))
        if "requested_mib" in args:
            return {"requested_mib": integer(args["requested_mib"], 1, 2**31)}
        return {}
    scenario = args["scenario"]
    if scenario not in SCENARIOS:
        fail("기존 데이터 조회, 신규 적재, 요청 전송 중 하나를 선택하세요.")
    fields: tuple[str, ...] = ("scenario", "count", "peak_extra_mib", "safety_mib")
    if scenario != "existing":
        fields += ("sample_count", "sample_mib")
    shape(args, (*fields, "require_quota"), fields)
    count = integer(args["count"], 1, 10**12)
    extra = integer(args["peak_extra_mib"], 0, 2**31)
    margin = integer(args["safety_mib"], 0, 2**31)
    base = 0
    if scenario != "existing":
        n = integer(args["sample_count"], 1, 10**12)
        if n > count:
            fail("표본 수는 목표 수보다 클 수 없습니다.")
        base = (integer(args["sample_mib"], 0, 2**31) * count + n - 1) // n
        if not base and scenario == "load":
            fail("적재 표본의 테이블과 인덱스 크기를 함께 입력하세요.")
    total = base + extra + margin
    if total < 1:
        fail("임시 공간을 포함해 최소 1 MiB를 예상하세요.")
    quantum = 128 if total < 1024 else 1024
    return {
        "requested_mib": ((total + quantum - 1) // quantum) * quantum,
        "rounding_mib": quantum,
        "estimated_peak_mib": total,
        "scaled_sample_mib": base,
        "scenario": scenario,
        "count": count,
        "measured": False,
        "method": ("추가 점유량을 " if scenario == "existing" else "표본에 비례해 추정하고 ")
        + ("128 MiB" if quantum == 128 else "1 GiB")
        + " 단위로 올렸습니다.",
        "guidance": STEPS[scenario],
        "reservation_note": "계산만 완료했습니다. 실행 구성과 예약량은 그대로입니다. "
        "설정과 제안에서 컨테이너별 디스크 예약을 확인하세요.",
    }


def disk_report(
    policy, probe, active, totals, profile=None, requested=None, *, held=False, project_free=None
):
    reserved = sum(t["disk_mib"] for t in totals)
    info = {
        "gate": "reservation_only",
        "hard_quota_verified": False,
        "shared_limit_mib": policy["disk_mib"],
        "reserved_mib": reserved,
        "protected_free_mib": policy["disk_reserve"],
        "resume_margin_mib": policy.get("disk_resume_mib", 0),
        "quota_required": policy.get("require_disk_quota", False),
        "available_mib": None,
        "state": "unknown",
        "execution": "not_started",
        "next": "공간을 측정한 뒤에 판단하세요. 정리 예정량은 사용할 수 없습니다.",
    }
    if profile or policy.get("project_disk_mib"):
        info["project_limit_mib"] = disk.project_limit(policy)
        if profile:
            info["project_reserved_mib"] = disk.project_reserved(active, totals, profile)
        else:
            info["project_scope"] = (
                "신규 프로젝트 기준 최대치입니다. 기존 프로젝트는 해당 범위에서 확인하세요."
            )
    if probe:
        limit, boundary = disk.physical(policy, probe)
        info.update(
            platform=probe["platform"],
            measured_at=probe["sampled_at"],
            boundary=boundary,
            devices=[
                {k: d.get(k) for k in ("roles", "free_mib", "used_mib")} for d in probe["devices"]
            ],
        )
        if probe["platform"] == "wsl":
            info["wsl"] = {
                "used_limit_mib": policy.get("wsl_limit_mib", 0),
                "vhd_length_limit_mib": policy.get("wsl_vhd_limit_mib", 0),
                "vhd_length_mib": probe.get("wsl_vhd_mib"),
                "physical_reclaimed_mib": None,
                "host_identified": any("wsl_host" in d["roles"] for d in probe["devices"]),
            }
        if limit is None:
            info["measurement_error"] = boundary
        else:
            info.update(
                disk.balance(
                    policy,
                    limit,
                    boundary,
                    reserved,
                    requested=requested,
                    project_used=info.get("project_reserved_mib", 0)
                    if "project_limit_mib" in info
                    else None,
                    project_free=project_free,
                    held=held,
                )
            )
            if warning := workspace_disk_watch.warning(limit, boundary, reserved):
                info["disk_watch"] = warning
            if not info["available_mib"] or info.get("shortfall_mib"):
                info.update(
                    state="waiting",
                    next="현재 공간으로는 배정할 수 없습니다. "
                    "대기 중인 작업은 여유가 늘면 재검토합니다. "
                    "공간이 자동으로 확보되거나 시작 시각이 보장되지는 않습니다. "
                    "접수된 작업은 다시 제출하지 마세요.",
                )
            else:
                info.update(
                    state="available", next="디스크 기준입니다. 실제 접수와 배정은 별도입니다."
                )
    if requested is not None:
        info["requested_mib"] = requested
    if requested is not None or info["quota_required"]:
        if fixed := disk.fixed(
            policy,
            requested or 0,
            platform=probe["platform"] if probe else workspace_disks.platform_name(),
        ):
            info.update(state="blocked", next=fixed["guidance"], boundary=fixed["reason"])
            if "shortfall_mib" in fixed:
                info["limit_shortfall_mib"] = fixed["shortfall_mib"]
                if info["available_mib"] is not None:
                    info["shortfall_mib"] = max(
                        fixed["shortfall_mib"], info.get("shortfall_mib", 0)
                    )
    return info


def snapshot(workspace, project):
    if not workspace.path.exists():
        return DEFAULTS, [], False, (-1, -1)
    with workspace.db(write=False) as db:
        policy = workspace.setting(db, "policy", DEFAULTS)
        active = disk.residents(db)
        hold = workspace.setting(db, "disk_pressure", False)
        return (
            policy,
            active,
            hold,
            (
                workspace.setting(db, "disk_released_at", -1),
                workspace.setting(db, "pressure_checked_at", -1),
            ),
        )


def measure(workspace, project, args):
    planned = estimate(args)
    preset = None
    profile = project["id"] if project else None
    revision = None
    if project:
        current, _ = Projects(workspace.directory.parent).registration(profile)
        if current["root"] != project["root"]:
            fail("현재 프로젝트를 다시 선택하세요.")
    if "preset" in args:
        if not project:
            fail("프로젝트를 선택해 실행 구성을 확인하세요.")
        choices = workspace.status(project).get("presets", [])
        choice = next((p for p in choices if p["name"] == args["preset"]), None)
        if not choice:
            fail("이 프로젝트에 해당 이름으로 등록한 실행 구성이 없습니다. 이름을 확인하세요.")
        planned = {
            "requested_mib": choice["resources"]["disk_mib"],
            "preset": args["preset"],
            "revision": choice["revision"],
            "backend": choice["backend"],
        }
        revision = choice["revision"]
        with workspace.db(write=False) as db:
            row = db.execute(
                "SELECT config FROM presets WHERE profile=? AND root=? AND name=?",
                (profile, project["root"], choice["name"]),
            ).fetchone()
            if not row:
                fail("실행 구성이 바뀌었습니다.")
            preset = json.loads(row["config"])
    policy, active, held, clocks = snapshot(workspace, project)
    totals = [resources(effective(json.loads(r["config"]))) for r in active]
    path = workspace.directory
    while not path.exists() and path.parent != path:
        path = path.parent
    project_free = None
    issue = None
    try:
        probe = workspace_disks.probe(path, policy)
        if project and (not preset or uses_project_disk(preset)):
            project_free = project_disk_available(
                project["root"], active, totals, policy["disk_reserve"], measured=True
            )
    except colima_probe.Unavailable as exc:
        probe = None
        issue = exc.reason
    except workspace_disks.WindowsCapacityError:
        probe = None
        issue = "windows_capacity_unknown"
    except RUNTIME_ERRORS:
        probe = None
        issue = "disk_measurement_pending"
    after, now_active, now_held, latest = snapshot(workspace, project)
    if (
        disk.signature(policy) != disk.signature(after)
        or held != now_held
        or clocks[0] != latest[0]
        or (probe and (probe["sampled_at"] <= latest[0] or probe["sampled_at"] < latest[1]))
        or [tuple(r) for r in active] != [tuple(r) for r in now_active]
    ):
        probe = None
        issue = "clock_skew" if max(latest) > time.time() else "sample_changed"
    if revision and not any(
        p.get("name") == args["preset"] and p.get("revision") == revision
        for p in workspace.status(project).get("presets", [])
    ):
        fail("실행 구성이나 등록이 변경됐습니다. 다시 확인하세요.")
    check_only = bool(args.get("require_quota") and not policy.get("require_disk_quota"))
    report = disk_report(
        {**policy, "require_disk_quota": True} if check_only else policy,
        probe,
        active,
        totals,
        profile,
        planned.get("requested_mib"),
        held=held,
        project_free=project_free,
    )
    if check_only:
        report["quota_check_only"] = True
        report["next"] = (
            "이번 조회에만 OS 쓰기 제한을 요구했습니다. 설정은 그대로입니다. " + report["next"]
        )
        if limit := disk.fixed(
            policy,
            planned.get("requested_mib", 0),
            platform=probe["platform"] if probe else workspace_disks.platform_name(),
        ):
            report["limit_shortfall_mib"] = limit["shortfall_mib"]
            kind = "WSL" if limit["reason"] == "wsl_limit_exceeded" else "예약"
            report["next"] += (
                f" {kind} 한도 {limit['limit_mib']} MiB도 {limit['shortfall_mib']} MiB"
                " 초과합니다. 대기로 해결되지 않습니다."
            )
    if issue:
        report["measurement_error"] = issue
        if issue in workspace_colima.WAIT:
            report["next"] = workspace_colima.WAIT[issue]
        if issue == "clock_skew":
            report["next"] += (
                " 최근 기록보다 시스템 시각이 이릅니다. 시각이 맞으면 다시 측정하세요."
            )
    if planned:
        if "scenario" in planned:
            planned["rounded_reservation_mib"] = planned.pop("requested_mib")
        report["estimate"] = planned
        if (
            preset
            and report.get("boundary") == "disk_limit_exceeded"
            and report["available_mib"] is not None
            and preset["kind"] == "job"
            and not preset.get("script_language")
        ):
            report["proposal"] = {
                "tool": "hub_workspace_configure",
                "disk_once": {
                    "preset": args["preset"],
                    "revision": revision,
                    "request_id": "<new ASCII job id>",
                },
                "instruction": "대상과 기간을 먼저 확인하세요. 제안과 승인은 실행이 아닙니다.",
            }
    return report


def brief_report(report):
    """Only focused MCP queries omit unrelated inventory. Keep all blocking reasons."""
    if report.get("state") == "inputs_required":
        return report
    view: dict[str, Any] = {"preview": "공간 조회만 완료. 제출·접수·실행 없음."}
    if "cleanup" in report:
        cleanup = report["cleanup"]
        view["cleanup"] = cleanup
        view["preview"] = (
            "정리 후보의 추가 확보 예상량은 cleanup.estimated_bytes입니다. "
            "목표량과 현재 가용량은 포함하지 마세요."
        )
        if "estimate" not in report and not report.get("quota_check_only"):
            if cleanup["state"] == "not_configured":
                view["preview"] = (
                    "정리 후보 없음. 추가 확보 예상량 0 MiB로 목표를 채울 수 없습니다."
                )
            elif cleanup["state"] != "preview":
                view["preview"] = (
                    "후보의 추가 확보량을 확인하지 못했습니다. 정리 상태를 확인하세요."
                )
            # Free space is not recoverable space. Keep safety signals and scoped reservations.
            for key in (
                "execution",
                "hard_quota_verified",
                "protected_free_mib",
                "reserved_mib",
                "project_reserved_mib",
                "disk_watch",
                "cache_in_progress",
                "measurement_error",
            ):
                if key in report:
                    view[key] = report[key]
            if report.get("state") == "blocked":
                view.update(state="blocked", boundary=report["boundary"], next=report["next"])
            return view
    if "estimate" in report:
        estimate = report["estimate"]
        if "scenario" in estimate:
            view["estimate"] = {
                name: estimate[name]
                for name in (
                    "estimated_peak_mib",
                    "rounded_reservation_mib",
                    "rounding_mib",
                    "scenario",
                    "count",
                    "measured",
                    "method",
                )
            }
            view["estimate"]["reservation_note"] = (
                f"예상 최대 추가 사용량(여유 포함) {estimate['estimated_peak_mib']} MiB, "
                f"올림 예약량 {estimate['rounded_reservation_mib']} MiB. 계산만 했습니다."
            )
        elif "preset" in estimate:
            view["estimate"] = estimate
            view["preview"] = (
                f"총 예약량 {report['requested_mib']} MiB 기준입니다. 출력량과 구분하세요. "
                "reserved_mib는 다른 작업의 몫입니다. 접수하거나 실행하지 않았습니다."
            )
            if report["state"] == "waiting":
                view["preview"] += (
                    " 제출 시 대기 예상입니다. 기존 접수 여부는 hub_workspace_status로 확인하세요."
                )
            if report["state"] == "available" and report["available_mib"] is not None:
                remaining = report["available_mib"] - report["requested_mib"]
                view["preview"] += f" 이 구성을 배정하면 남는 예약 가능량은 {remaining} MiB입니다."
        elif "requested_mib" in estimate and "cleanup" not in report:
            view["preview"] = (
                "입력량만 비교했습니다. 특정 검사나 서비스는 "
                '등록명으로 다시 확인하세요. {"storage":{"preset":"NAME"}}'
            )
    for name, value in report.items():
        if name == "estimate":
            continue
        if name == "workspace_state" and not value["limit_mib"]:
            continue
        if name == "devices":
            if "wsl" not in report and not any("colima_host" in d["roles"] for d in value):
                continue
            view["device_note"] = "devices.free_mib는 보호 여유와 예약량을 빼기 전의 값입니다."
            if report.get("boundary") in ("colima_vm", "colima_host"):
                place = "Colima VM" if report["boundary"] == "colima_vm" else "호스트"
                view["device_note"] = (
                    f"가장 빠듯한 곳은 {place} 디스크입니다. "
                    f"보호 여유와 예약량을 빼면 {report['available_mib']} MiB를 쓸 수 있습니다."
                )
        if name in ("resume_margin_mib", "quota_required") and not value:
            continue
        view[name] = value
    return view


def inspect(workspace, project, args):
    """Only the storage request expands the disk report or inspects selected cache metadata."""
    shape(args, SCHEMA["properties"])
    if args.get("scenario") in SCENARIOS and set(args) <= {"scenario", "count"}:
        scenario = args["scenario"]
        sample = {
            "existing": "기존 DB 크기는 제외합니다.",
            "load": "대표 표본의 행 수와 테이블·인덱스 합계(MiB)가 필요합니다.",
            "requests": "표본 요청 수와 누적 로그·결과 크기(MiB)가 필요합니다.",
        }
        if "count" in args:
            integer(args["count"], 1, 10**12)
            fail(
                "목표 건수만으로는 추정할 수 없습니다. "
                + sample[scenario]
                + " 임시 공간의 최댓값과 추가 여유도 필요합니다. "
                "값이 없다면 임의로 보충하거나 재시도하지 말고 사용자에게 확인하세요."
            )
        return {
            "state": "inputs_required",
            "execution": "not_started",
            "scenario": scenario,
            "next": sample[scenario]
            + " 목표 건수, 동시에 필요한 임시 공간의 최댓값과 추가 여유를 확인하세요. "
            "공간과 배수는 추측하지 마세요. "
            "임시 공간과 여유는 건수에 곱하지 않고 각각 한 번만 더합니다.",
        }
    if type(args.get("cleanup", False)) is not bool:
        fail("cleanup은 true 또는 false입니다.")
    goal = integer(args.get("goal_mib", 1024), 1, 2**24)
    if "goal_mib" in args and not args.get("cleanup"):
        fail("정리 미리보기에서만 목표량을 사용하세요.")
    options = {k: v for k, v in args.items() if k not in ("cleanup", "goal_mib")}
    report = measure(workspace, project, options)
    policy, _, _, _ = snapshot(workspace, project)
    state = workspace_footprint.inspect(workspace, global_view=not project)
    cap = policy.get("workspace_state_mib", 0)
    report["workspace_state"] = {
        "limit_mib": cap,
        "usage": state,
        "protected": True,
        "scope": "workspace database, journals and private inputs",
    }
    if cap and (state is None or state["workspace_bytes"] >= cap * MIB):
        reason = "state_size_limit" if state is not None else "state_size_unknown"
        guidance = (
            "작업 기록 한도에 도달했습니다."
            if state is not None
            else "작업 기록 크기를 확인할 수 없습니다."
        ) + " 기록과 보관 설정을 확인하세요. 관리와 종료는 계속 가능합니다."
        report["workspace_state"]["boundary"] = reason
        report["available_mib"] = None
        if report["state"] == "blocked":
            report["next"] += " " + guidance
        else:
            report.update(
                state="blocked" if state is not None else "unknown", boundary=reason, next=guidance
            )
        report.pop("proposal", None)
    if workspace.path.is_file():
        with workspace.db(write=False) as db:
            if workspace.setting(db, "cache_in_progress"):
                report.update(available_mib=None, cache_in_progress=True)
                report.pop("proposal", None)
                if report["state"] == "blocked" or report.get("boundary") == "state_size_unknown":
                    report["next"] += " 캐시 정리 중에는 예약 가능량을 계산하지 않습니다."
                else:
                    report.update(
                        state="waiting",
                        boundary="cache_cleanup",
                        next=disk.WAIT["cache_cleanup"],
                    )
    if report["available_mib"] is None:
        for key in (
            "shortfall_mib",
            "physical_available_mib",
            "physical_shortfall_mib",
            "physical_boundary",
            "project_free_after_reserve_mib",
            "resume_shortfall_mib",
        ):
            report.pop(key, None)
    elif report.get("limit_shortfall_mib") and report.get("physical_shortfall_mib"):
        report["next"] += (
            " 현재 저장 공간도 보호 여유와 예약을 빼면 "
            f"{report['physical_shortfall_mib']} MiB 모자랍니다."
        )
    if args.get("cleanup"):
        from joongi_hub import workspace_retention

        cleanup = workspace_retention.preview(workspace, project, goal)
        if cleanup["state"] == "not_configured":
            cleanup["reason"] = (
                "전용 BuildKit 빌더 미설정으로 정리 후보가 없습니다. 예상 확보량은 0 MiB입니다."
            )
        report["cleanup"] = cleanup
    return report
