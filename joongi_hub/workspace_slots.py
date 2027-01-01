"""Admission for a single queue of service and check reservations."""

import json
from collections import Counter

from joongi_hub.kube_resources import RETRYABLE


def short_check(preset, needs):
    return (
        preset["kind"] == "job"
        and preset["level"] == "quick"
        and preset["seconds"] <= 600
        and len(preset["components"]) == 1
        and not needs["gpu_slots"]
        and needs["cpu_millicores"] <= 1000
        and needs["memory_mib"] <= 1024
        and needs["disk_mib"] <= 1024
    )


def usage(policy, rows, configs):
    # When the extra place is turned off an in-flight check consumes an ordinary place.
    return Counter(
        row["profile"]
        for row, cfg in zip(rows, configs, strict=True)
        if not (policy.get("quick_slot") and cfg.get("_quick_slot"))
    )


def choose(policy, profile, preset, needs, active, configs, *, healthy):
    """An optional, host-wide slot keeps a small check moving beside live services."""
    regular = usage(policy, active, configs)
    used = sum(regular.values())
    if used < policy["parallel"] and regular[profile] < policy["per_project"]:
        return "regular"
    if (
        policy.get("quick_slot")
        and used == len(active)
        and used <= policy["parallel"]
        and regular[profile] <= policy["per_project"]
        and short_check(preset, needs)
        and any(
            row["profile"] == profile
            and cfg["kind"] == "service"
            and row["state"] == "running"
            and not row["target"]
            and healthy(row)
            for row, cfg in zip(active, configs, strict=True)
        )
    ):
        return "quick"
    return None


def within_limit(policy, rows, profile):
    regular = usage(policy, rows, (json.loads(row["config"]) for row in rows))
    used = sum(regular.values())
    return (
        len(rows) - used <= int(policy.get("quick_slot", False))
        and used <= policy["parallel"]
        and regular[profile] <= policy["per_project"]
    )


def guidance(note, *, grouped=False):
    if note.startswith("colima_"):
        from joongi_hub.workspace_colima import WAIT

        return WAIT.get(note, "Colima 연결을 확인하세요.")
    if note == "checkout_changed":
        return "프로젝트 폴더가 바뀌었습니다. 작업 경로와 실행 구성을 다시 확인하세요."
    if note == "pod_evicted":
        return "k3s가 Pod를 퇴거시켰습니다. 노드의 가용 자원과 이벤트를 확인하세요."
    if note == "job_failed":
        return "k3s 작업이 실패했습니다. 어느 단계에서 실패했는지 Pod 상태와 이벤트를 확인하세요."
    if note == "kubernetes_resource_changed":
        return "k3s 리소스의 UID가 바뀌었습니다. 같은 이름으로 다시 만든 리소스는 남겨 둡니다."
    if note == "workload_spec_changed":
        return "클러스터의 작업 구성이 바뀌어 실행을 중단했습니다."
    if note == "waiting_for_pod":
        return "k3s가 작업 Pod를 준비 중입니다."
    if note == "waiting_for_scheduler":
        return "k3s에서 Pod를 실행할 노드를 기다립니다. 노드 여유와 요청량을 확인하세요."
    if note == "waiting_for_readiness" and grouped:
        return "실행 단계가 준비될 때까지 기다립니다."
    if note == "job_deadline_exceeded":
        return "k3s 작업 기한이 지났습니다. 마지막 단계와 실행 시간을 확인하세요."
    if note == "step_start_failed":
        return "컨테이너를 시작하지 못했습니다. 이미지와 시작 명령을 확인하세요."
    if note == "step_image_unavailable":
        return "단계에 필요한 이미지가 없습니다. k3s 노드의 로컬 이미지와 digest를 확인하세요."
    if note == "step_retry":
        return "k3s가 서비스 시작을 재시도합니다. 이미지와 준비 검사 설정을 확인하세요."
    if note == "step_start_blocked":
        return "다음 단계를 시작할 수 없습니다. 실행 권한과 남은 시간을 확인하세요."
    if note == "checking_completion":
        return "마지막 검사의 종료 시각과 실행 결과를 확인합니다."
    if note in ("readiness_failed", "step_exited", "step_failed"):
        return {
            "readiness_failed": "준비 검사에 실패했습니다. 시작 명령과 검사 설정을 확인하세요.",
            "step_exited": "검사에 필요한 서비스가 먼저 종료되었습니다.",
            "step_failed": "마지막 검사 명령이 실패했습니다.",
        }[note]
    if note in RETRYABLE:
        return "k3s의 가용량이나 측정값을 기다리는 중입니다. 대기 기한까지 다시 확인합니다."
    if note in {"namespace_quota_exceeded", "node_capacity_exceeded"}:
        return (
            "요청이 k3s의 전체 한도를 넘습니다. 실행 구성을 "
            "줄이거나 클러스터 관리자가 한도를 조정해야 합니다."
        )
    if note == "resource_ownership_unconfirmed":
        return (
            "작업 생성 시 기록한 ID와 일치하지 않아 회수를 중단했습니다. "
            "실행 관리자에서 원래 컨테이너와 네트워크를 확인하세요."
        )
    if note == "waiting_for_protected_job":
        return "오래 기다린 작업에 필요한 자리를 남겨 두었습니다. 같은 요청을 다시 보내지 마세요."
    if note == "awaiting_dispatch":
        return "현재 실행 조건을 충족해 다음 배정을 기다리고 있습니다."
    if note in {"memory_pressure", "swap_pressure", "io_pressure"}:
        resource = {
            "memory_pressure": "메모리",
            "swap_pressure": "스왑",
            "io_pressure": "디스크 입출력",
        }
        return f"{resource[note]} 부하가 높아 새 작업을 보류했습니다. 부하가 줄면 다시 확인합니다."
    if note == "concurrency_limit":
        if grouped:
            return "자리가 나면 대기 정책에 따라 배정합니다. 사용 중인 서비스를 먼저 확인하세요."
        return (
            "다른 작업이 끝날 때까지 기다리세요. 서비스가 자리를 모두 차지하면 "
            "API·DB와 테스트를 steps 구성 하나로 요청하세요."
        )
    if note == "gpu_budget":
        return "GPU 사용률이 내려가거나 다른 작업이 GPU 슬롯을 반환할 때까지 기다리세요."
    if note == "gpu_capacity_unknown":
        return "GPU 사용량을 측정할 수 있는지 확인하세요. 같은 요청을 다시 보내지 마세요."
    if note.endswith("_budget"):
        return (
            "다른 예약이 끝나면 다시 계산합니다. 계속 부족하면 구성의 CPU·메모리·저장 "
            "용량을 줄이거나 소유자에게 예산 조정을 요청하세요."
        )
    if note == "host_port_reserved":
        return (
            "포트를 사용 중입니다. 자동 포트 할당을 사용하거나 기존 예약이 끝날 때까지 기다리세요."
        )
    if note in {"awaiting_worker", "worker_sample_stale"}:
        return (
            "실행 관리자가 상태를 갱신하면 다시 판단합니다. 갱신되지 "
            "않으면 worker 실행 상태를 확인하세요."
        )
    if note == "cleanup_retry":
        return "회수 확인 전까지 예약이 유지됩니다. Docker 또는 클러스터 연결을 확인하세요."
    return None
