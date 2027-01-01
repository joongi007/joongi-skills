"""Opt-in, project-scoped execution with a host-wide persistent queue."""

import argparse
import copy
import hashlib
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import threading
import time
import uuid
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager, suppress
from pathlib import Path
from typing import NoReturn

from joongi_hub import (
    colima_probe,
    environment,
    execution,
    kube_forward,
    kube_guard,
    kube_objects,
    kube_resources,
    workspace_access,
    workspace_claims,
    workspace_colima,
    workspace_databases,
    workspace_disk_watch,
    workspace_disks,
    workspace_footprint,
    workspace_forecast,
    workspace_inputs,
    workspace_metrics,
    workspace_pressure,
    workspace_queue,
    workspace_scheduling,
    workspace_sessions,
    workspace_slots,
    workspace_wakeup,
    worktrees,
)
from joongi_hub import (
    workspace_disk_budget as disk,
)
from joongi_hub.catalog_preferences import safe_path
from joongi_hub.credential_lock import CredentialLock
from joongi_hub.errors import RpcError
from joongi_hub.profiles import Projects
from joongi_hub.workspace_runtime import (
    HostPortInUse,
    KubeConfigChanged,
    Runtime,
    failed_start,
    finished_in_time,
    host_sample,
    job_timeout,
    kube_credentials,
)
from joongi_hub.workspace_volumes import (
    VOLUMES,
    VolumeScanLimit,
    checked_directory,
    existing_volumes,
    measure,
    require_ignored,
    volume_path,
)

ACTIVE = ("queued", "starting", "running", "cleaning")
RESERVED = ACTIVE[1:]
KEYS = ("cpu_millicores", "memory_mib", "disk_mib")
NAME = r"[a-z][a-z0-9-]{0,23}"
ITEM = r"[0-9a-f]{20}"
RUNTIME_ERRORS = (OSError, ValueError, TypeError, KeyError, subprocess.SubprocessError)
DEFAULTS = {
    **workspace_scheduling.OPTIONS,
    **disk.OPTIONS,
    "cpu_millicores": 4000,
    "memory_mib": 4096,
    "disk_mib": 20480,
    "cpu_reserve": 1000,
    "memory_reserve": 2048,
    "disk_reserve": 10240,
    "parallel": 4,
    "per_project": 2,
    "quick_slot": True,
    "queue_seconds": 14400,
    "gpu_slots": 0,
    "gpu_max_busy_percent": 35,
    "storage_paths": [],
    "windows_drives": [],
    "maintenance": None,
    "cache_preview": True,
    "pause_new": False,
    "auto_worker": False,
    "agent_sessions": False,
    "auto_modules": False,
    "observability": False,
    "routing": False,
    "infrastructure": False,
}
NAMES = (
    "hub_workspace_status",
    "hub_workspace_submit",
    "hub_workspace_stop",
    "hub_workspace_volumes",
)


def fail(message) -> NoReturn:
    raise RpcError(-32602, message)


def shape(value, fields, required=()):
    if not isinstance(value, dict) or set(value) - set(fields) or set(required) - set(value):
        fail("지원하는 필드와 필수 값을 확인하세요.")
    return value


def integer(value, low, high):
    if type(value) is not int or not low <= value <= high:
        fail(f"{low}~{high} 사이의 정수를 지정하세요.")
    return value


def identifier(value, pattern=NAME):
    if not isinstance(value, str) or not re.fullmatch(pattern, value):
        fail("지원하는 이름 형식을 확인하세요.")
    return value


def absolute(value):
    if not isinstance(value, str) or not Path(value).is_absolute():
        fail("절대 경로를 지정하세요.")
    return Path(value)


def load_small(path):
    with path.open("rb") as stream:
        data = stream.read(65537)
    if len(data) > 65536:
        fail("설정 파일은 64KiB까지 지원합니다.")
    return data


def get_policy(value):
    policy = {**DEFAULTS, **shape(value, DEFAULTS)}
    if "quick_slot" not in value and {"parallel", "per_project"}.intersection(value):
        # Existing or explicitly chosen hard limits never acquire an extra slot implicitly.
        policy["quick_slot"] = False
    for key in (*KEYS, "cpu_reserve", "memory_reserve", "disk_reserve"):
        integer(policy[key], 0 if key.endswith("_reserve") else 1, 2**24)
    for key in ("parallel", "per_project"):
        integer(policy[key], 1, 16)
    integer(policy["queue_seconds"], 60, 86400)
    integer(policy["aging_seconds"], 0, 86400)
    if policy["scheduling"] not in ("fair", "protected"):
        fail("대기 정책은 fair 또는 protected 중에서 선택하세요.")
    if policy["shadow"] and not policy["observability"]:
        fail("정책을 비교하려면 실측을 켜세요. 실행 순서는 바뀌지 않습니다.")
    for name in (
        "workspace_state_mib",
        "project_disk_mib",
        "wsl_limit_mib",
        "wsl_vhd_limit_mib",
        "disk_resume_mib",
    ):
        integer(policy[name], 0, 2**24)
    if type(policy["require_disk_quota"]) is not bool:
        fail("쓰기 상한 검증 여부를 true 또는 false로 지정하세요.")
    integer(policy["gpu_slots"], 0, 1)
    integer(policy["gpu_max_busy_percent"], 0, 95)
    if any(
        type(policy[key]) is not bool
        for key in (
            "pause_new",
            "auto_worker",
            "quick_slot",
            "pressure_guard",
            "shadow",
            "agent_sessions",
            "auto_modules",
            "cache_preview",
            "observability",
            "routing",
            "infrastructure",
        )
    ):
        fail("모듈과 일시 중지, 자동 실행은 true 또는 false로 지정하세요.")
    if policy["agent_sessions"]:
        policy["auto_worker"] = True
    for key in ("storage_paths", "windows_drives"):
        if not isinstance(policy[key], list) or len(policy[key]) > 8:
            fail("저장 위치나 Windows 드라이브를 최대 8개 지정하세요.")
    for directory in policy["storage_paths"]:
        if not absolute(directory).is_dir():
            fail("존재하는 저장 디렉터리를 지정하세요.")
    for drive in policy["windows_drives"]:
        identifier(drive, r"[A-Z]:")
    if policy["maintenance"] is not None:
        cleanup = shape(
            policy["maintenance"],
            (
                "docker_socket",
                "builder",
                "cache_mib",
                "images_after_days",
                "cache_days",
            ),
            ("docker_socket",),
        )
        absolute(cleanup["docker_socket"])
        if "builder" in cleanup:
            identifier(cleanup["builder"], r"joongi-[a-z0-9][a-z0-9-]{0,39}")
            integer(cleanup.get("cache_mib", 8192), 512, 2**20)
            integer(cleanup.get("cache_days", 7), 1, 365)
        if "images_after_days" in cleanup:
            integer(cleanup["images_after_days"], 1, 365)
    return policy


def configure_kube(preset, raw):
    namespace = identifier(raw.get("namespace"), r"joongi-[a-z][a-z0-9-]{0,39}")
    path = absolute(raw.get("kubeconfig"))
    context = identifier(raw.get("context"), r"[a-zA-Z0-9_.-]{1,80}")
    try:
        digest, _ = kube_credentials(path, context, namespace)
    except ValueError as exc:
        raise RpcError(-32602, str(exc)) from exc
    preset.update(
        kubeconfig=str(path),
        kubeconfig_hash=digest,
        context=context,
        namespace=namespace,
    )


def get_preset(value, root):
    raw = shape(
        value,
        (
            "backend",
            "kind",
            "components",
            "keep_running",
            "stop_on_disk_pressure",
            "seconds",
            "disk_mib",
            "level",
            "docker_socket",
            "kubeconfig",
            "context",
            "namespace",
            "gpu",
            "network",
            "database",
            "rls",
            "database_client",
            "script_language",
            "share_with",
            "steps",
            "adaptive",
        ),
        ("backend", "kind", "components"),
    )
    backend, kind = raw["backend"], raw["kind"]
    if backend not in ("compose", "k3s") or kind not in ("service", "job"):
        fail("compose 또는 k3s와 service 또는 job을 선택하세요.")
    level = raw.get("level", "quick")
    if level not in ("quick", "affected", "full"):
        fail("검사 범위는 quick, affected, full 중에서 선택하세요.")
    if type(raw.get("gpu", False)) is not bool:
        fail("gpu는 true 또는 false로 지정하세요.")
    preset = {
        "backend": backend,
        "kind": kind,
        "level": level,
        "disk_mib": integer(raw.get("disk_mib", 512), 128, 2**20),
        "seconds": integer(raw.get("seconds", 3600 if kind == "service" else 600), 15, 86400),
        "components": {},
        "gpu": int(raw.get("gpu", False)),
    }
    if backend == "compose":
        if set(raw) & {"kubeconfig", "context", "namespace"}:
            fail("Compose 구성에는 클러스터 설정을 넣지 마세요.")
        socket = absolute(raw.get("docker_socket", "/var/run/docker.sock"))
        preset["docker_socket"] = str(socket)
        if "steps" in raw:
            network = raw.get("network", "isolated")
            if network != "isolated":
                fail("여러 단계의 작업은 격리된 내부 네트워크만 사용합니다.")
        else:
            network = raw.get("network", "none" if kind == "job" else "default")
            if network not in ("default", "none"):
                fail("Compose network는 default 또는 none으로 지정하세요.")
        preset["network"] = network
    else:
        if "network" in raw or "docker_socket" in raw:
            fail("k3s 네트워크는 namespace의 NetworkPolicy에서 설정하세요.")
        configure_kube(preset, raw)
    if "share_with" in raw:
        peers = raw["share_with"]
        if (
            kind != "service"
            or level == "full"
            or not isinstance(peers, list)
            or not 1 <= len(peers) <= 32
        ):
            fail("공유할 서비스와 허용할 프로젝트 목록을 확인하세요.")
        preset["share_with"] = [identifier(peer, r"[a-z0-9][a-z0-9-]{0,47}") for peer in peers]
    if "adaptive" in raw:
        if type(raw["adaptive"]) is not bool:
            fail("자동 할당은 true 또는 false로 설정하세요.")
        preset["adaptive"] = raw["adaptive"]
    components = raw["components"]
    if not isinstance(components, dict) or not 1 <= len(components) <= 8:
        fail("구성요소는 1~8개까지 등록할 수 있습니다.")
    if "steps" in raw:
        steps = raw["steps"]
        if (
            kind != "job"
            or not isinstance(steps, list)
            or not 2 <= len(steps) == len(components)
            or not all(isinstance(n, str) for n in steps)
            or set(steps) != set(components)
            or set(raw).intersection(
                {"script_language", "database", "database_client", "share_with"}
            )
        ):
            fail(
                "steps에는 의존 서비스부터 마지막 검사까지 "
                "구성요소 이름을 한 번씩 순서대로 지정하세요."
            )
        preset["steps"] = list(steps)
    elif kind == "job" and len(components) != 1:
        fail("여러 구성요소를 함께 실행하는 작업에는 steps 순서와 준비 검사가 필요합니다.")
    if preset["gpu"] and len(components) != 1:
        fail("GPU 실행 구성은 구성요소 하나를 지정하세요.")
    for name, spec in components.items():
        identifier(name, r"[a-z][a-z0-9-]{0,15}")
        if name == "db-access":
            fail("db-access는 관리형 DB 전용 경로입니다.")
        unit = dict(
            shape(
                spec,
                (
                    "image",
                    "command",
                    "environment",
                    "ready",
                    "cpu_millicores",
                    "memory_mib",
                    "port",
                    "host_port",
                    "hostname",
                    "source",
                    "data",
                    "claim",
                    "pv",
                    "pvc_policy",
                    "pvc_mib",
                    "replicas",
                    "requests",
                    "limits",
                    "disk_mib",
                ),
                ("image",),
            )
        )
        unit["image"] = identifier(unit["image"], r"[a-zA-Z0-9][a-zA-Z0-9./:@_-]{0,199}")
        if backend == "k3s":
            kube_resources.normalize(unit, kind, preset["disk_mib"])
        elif set(unit) & {
            "claim",
            "pv",
            "pvc_policy",
            "pvc_mib",
            "replicas",
            "requests",
            "limits",
            "disk_mib",
        }:
            fail("복제본, requests, limits와 PVC는 k3s에서만 지원합니다.")
        unit["cpu_millicores"] = integer(unit.get("cpu_millicores", 500), 100, 64000)
        unit["memory_mib"] = integer(unit.get("memory_mib", 512), 64, 262144)
        command = unit.get("command", [])
        if (
            not isinstance(command, list)
            or len(command) > 64
            or any(not isinstance(part, str) or len(part) > 512 or "\0" in part for part in command)
        ):
            fail("등록할 명령은 길이가 제한된 문자열 배열이어야 합니다.")
        dependency = name in preset.get("steps", [])[:-1]
        if dependency:
            ready = unit.get("ready")
            if (
                not isinstance(ready, list)
                or not 1 <= len(ready) <= 32
                or any(
                    not isinstance(arg, str) or not arg or len(arg) > 512 or "\0" in arg
                    for arg in ready
                )
            ):
                fail("의존 서비스마다 ready에 준비 상태를 확인할 명령 배열을 지정하세요.")
        elif "ready" in unit:
            fail("ready는 steps에서 마지막 검사보다 먼저 시작하는 서비스에만 지정합니다.")
        if "steps" in preset and (
            (backend == "k3s" and not re.fullmatch(r".+@sha256:[a-f0-9]{64}", unit["image"]))
            or set(unit).intersection({"data", "host_port", "hostname"})
            or not dependency
            and "port" in unit
        ):
            fail(
                "일회성 작업은 외부 포트와 영속 데이터 없이 실행합니다. "
                "k3s 이미지는 digest로 고정하세요."
            )
        variables = unit.get("environment", {})
        if not isinstance(variables, dict) or len(variables) > 32:
            fail("환경변수는 32개까지 등록합니다.")
        for key, content in variables.items():
            identifier(key, r"[A-Za-z_][A-Za-z0-9_]{0,63}")
            if not isinstance(content, str) or len(content) > 512 or "\0" in content:
                fail("환경변수 값을 확인하세요.")
        if "port" in unit:
            integer(unit["port"], 1, 65535)
        if "host_port" in unit:
            if unit["host_port"] != "auto":
                integer(unit["host_port"], 1024, 65535)
            if kind != "service" or "port" not in unit or preset.get("network") == "none":
                fail("host_port에는 네트워크를 쓸 수 있는 서비스와 내부 port가 필요합니다.")
        if "hostname" in unit:
            identifier(unit["hostname"], r"[a-z][a-z0-9-]{0,39}\.localhost")
            if "host_port" not in unit:
                fail("로컬 도메인에는 host_port가 필요합니다.")
        if "source" in unit:
            if not isinstance(unit["source"], str) or not unit["source"] or "\0" in unit["source"]:
                fail("소스 폴더의 상대 경로를 확인하세요.")
            relative = Path(unit["source"])
            source = root / relative
            if (
                backend != "compose"
                or relative.is_absolute()
                or ".." in relative.parts
                or not relative.parts
                or any(
                    part
                    in {
                        ".git",
                        ".local",
                        ".ssh",
                        ".aws",
                        ".kube",
                        ".codex",
                        ".claude",
                        ".docker",
                        ".gnupg",
                    }
                    for part in relative.parts
                )
                or source.resolve() != source
                or not source.is_dir()
            ):
                fail("소스 mount는 Compose에서 프로젝트 내부의 일반 하위 디렉터리로 지정하세요.")
        if "data" in unit:
            identifier(unit["data"], r"/(?:[a-zA-Z0-9_-]+/)*[a-zA-Z0-9_-]+")
            if kind != "service" or unit["data"] in {"/tmp", "/workspace"}:
                fail("영속 볼륨은 서비스에 별도 경로로 지정하세요.")
            if backend == "k3s":
                identifier(unit.get("claim"), r"[a-z0-9][a-z0-9-]{0,62}")
            unit["data_scope"] = "project"
        preset["components"][name] = unit
    if "steps" in preset:
        internal = [u["port"] for u in preset["components"].values() if "port" in u]
        if len(internal) != len(set(internal)):
            fail("한 작업의 의존 서비스에는 서로 다른 내부 포트를 지정하세요.")
    claims = [u["claim"] for u in preset["components"].values() if "claim" in u]
    if len(claims) != len(set(claims)):
        fail("구성요소마다 다른 PVC를 사용하세요.")
    if "rls" in raw:
        if raw.get("database") != "postgres17":
            fail("RLS는 PostgreSQL 17 공유 테이블에서 선택하세요.")
        spec = shape(raw["rls"], ("table", "tenant_column"), ("table", "tenant_column"))
        for value in spec.values():
            identifier(value, r"[a-z][a-z0-9_]{0,39}")
        if spec["tenant_column"] in (
            "id",
            "payload",
            "tableoid",
            "xmin",
            "xmax",
            "cmin",
            "cmax",
            "ctid",
        ):
            fail("테넌트 열 이름이 예약된 열과 겹칩니다.")
        preset["rls"] = dict(spec)
    if "database" in raw:
        engine = identifier(raw["database"])
        if (
            engine not in workspace_databases.ENGINES
            or not preset.get("share_with")
            or list(components) != ["db"]
        ):
            fail("공유 DB는 postgres17 또는 valkey8과 db 구성요소가 필요합니다.")
        port, data = workspace_databases.ENGINES[engine]
        unit = preset["components"]["db"]
        if (
            set(unit)
            - {
                "image",
                "cpu_millicores",
                "memory_mib",
                "port",
                "data",
                "data_scope",
                "host_port",
                "replicas",
                "requests",
                "disk_mib",
                "claim",
                "pv",
                "pvc_mib",
                "pvc_policy",
            }
            or unit.get("data") != data
            or unit.get("port") != port
            or not unit.get("host_port")
            or unit.get("pvc_policy") == "temporary"
        ):
            fail("공유 DB의 이미지, 포트와 데이터 경로를 확인하세요.")
        if not re.fullmatch(
            r"postgres:17(?:\.[0-9]+)?-alpine(?:@sha256:[0-9a-f]{64})?"
            if engine == "postgres17"
            else r"valkey/valkey:8(?:\.[0-9]+){0,2}-alpine(?:@sha256:[0-9a-f]{64})?",
            unit["image"],
        ):
            fail("지원하는 로컬 공식 Alpine 이미지 태그를 확인하세요.")
        if "@sha256:" not in unit["image"]:
            fail("공유 DB는 검증한 공식 이미지의 digest까지 지정하세요.")
        if len(set(preset["share_with"])) != len(preset["share_with"]):
            fail("공유 대상이 중복됐습니다.")
        preset["database"] = engine
    if "script_language" in raw or "database_client" in raw:
        script = "script_language" in raw
        unit = next(iter(preset["components"].values()))
        if (
            not environment.eligible(preset)
            or raw.get("keep_running")
            or script
            and (
                kind != "job"
                or "database_client" in raw
                or unit.get("command")
                or unit.get("environment")
                or level != "quick"
                or preset["seconds"] > 600
            )
        ):
            fail(
                "전용 격리 구성과 고정된 이미지 digest를 사용하세요."
                " 가변 소스·데이터·포트는 사용할 수 없습니다."
            )
        if script:
            preset["script_language"] = identifier(raw["script_language"], r"(?:python|node)")
        else:
            if "db" in components:
                fail("DB 클라이언트의 이름으로 db를 쓸 수 없습니다.")
            preset["database_client"] = identifier(
                raw["database_client"], r"[a-z0-9][a-z0-9-]{0,47}/[a-z][a-z0-9-]{0,23}"
            )
    if preset.get("adaptive") and (
        len(components) != 1 or next(iter(preset["components"].values())).get("replicas", 1) != 1
    ):
        fail("자동 할당은 단일 구성요소만 지원합니다.")
    if preset.get("share_with") and not all("host_port" in unit for unit in components.values()):
        fail("공유 서비스에 로컬 포트를 지정하세요.")
    if type(raw.get("stop_on_disk_pressure", False)) is not bool:
        fail("stop_on_disk_pressure는 true 또는 false여야 합니다.")
    if raw.get("stop_on_disk_pressure"):
        if not workspace_disk_watch.disposable(preset):
            fail("디스크 부족 시 자동 중지는 데이터 볼륨과 DB 연결이 없는 단일 검사만 지원합니다.")
        preset["stop_on_disk_pressure"] = True
    if type(raw.get("keep_running", False)) is not bool:
        fail("keep_running은 true 또는 false여야 합니다.")
    if raw.get("keep_running"):
        if any(u.get("pvc_policy") == "temporary" for u in preset["components"].values()):
            fail("상시 서비스에는 임시 PVC를 사용하지 마세요.")
        if kind != "service" or raw.get("share_with") or preset.get("gpu"):
            fail("상시 실행은 GPU와 공유가 없는 개발 서비스만 지원합니다.")
        preset["keep_running"] = True
    ports = [
        unit["host_port"]
        for unit in preset["components"].values()
        if "host_port" in unit and unit["host_port"] != "auto"
    ]
    hosts = [unit["hostname"] for unit in preset["components"].values() if "hostname" in unit]
    if len(hosts) != len(set(hosts)):
        fail("구성요소의 로컬 도메인은 서로 달라야 합니다.")
    if len(ports) != len(set(ports)):
        fail("실행 구성의 구성요소는 서로 다른 host_port를 사용해야 합니다.")
    return preset


def resources(preset):
    return kube_resources.totals(preset)


def preset_revision(config, registration, binding=None):
    snapshot = json.dumps([config, registration, binding], sort_keys=True)
    return hashlib.sha256(snapshot.encode()).hexdigest()[:24]


def descriptors(*, with_hub=True):
    job_id = "Send id only. Copy 20 lowercase hex digits (조사 제외). "
    status_hint = (
        job_id + "Returns immediately. Read state, note, schedule.next_check. "
        "Only forecast gives a start range. "
    )
    wait_hint = "Queued = accepted. Never resubmit. Check hub_workspace_status(id)."
    fields: list[tuple[str, dict, list]] = [
        (
            status_hint + "{} lists jobs. For active URLs use hub_workspace_capacity. "
            "For approvals use hub_environment status.",
            {"id": {"type": "string"}},
            [],
        ),
        (
            "제출은 hub_workspace_capacity({}) 후 한 번만. "
            "Use preset, capacity revision and fresh request_id, "
            "even for reuse. One submit covers ALL steps including tests. Full jobs need reason. "
            "If credential_scope, first call hub_environment(action=prepare,preset) "
            "once without bindings. "
            "Only script_language accepts script. Only limits_supported accepts limits. "
            "Wait up to 15s for ports. Check session_cleanup, keep_running and actual endpoints. "
            + wait_hint,
            {
                "preset": {"type": "string"},
                "revision": {"type": "string", "pattern": "^[a-f0-9]{24}$"},
                "reason": {"type": "string"},
                "request_id": {
                    "type": "string",
                    "pattern": "^[a-zA-Z0-9_.-]{1,80}$",
                    "description": "New ASCII job ID, distinct from permit. "
                    "Reuse on identical retry.",
                },
                "additional_after": {
                    "type": "string",
                    "pattern": "^" + ITEM + "$",
                    "description": "Explicit parallel check only. "
                    "Latest active job ID for this preset. New request_id.",
                },
                "permit": {
                    "type": "string",
                    "description": "Explicit approval: hub_environment request_id. "
                    "Omit for session grants.",
                },
                "script": {
                    "type": "string",
                    "maxLength": 32768,
                    "description": "Omit unless script_language is set. "
                    "No secrets, network or mounts.",
                },
                "wait_seconds": {"type": "integer", "minimum": 0, "maximum": 15},
                "limits": {
                    "type": "object",
                    "properties": {
                        "cpu_millicores": {"type": "integer", "minimum": 100},
                        "memory_mib": {"type": "integer", "minimum": 64},
                    },
                    "additionalProperties": False,
                    "minProperties": 1,
                },
            },
            ["preset"],
        ),
        (
            "Only on request. Check hub_workspace_status(id) first. "
            "대기 중일 때만 취소하려면 if_state='queued'. "
            "Send id only for unconditional stops. Keeps persistent data.",
            {"id": {"type": "string"}, "if_state": {"type": "string", "enum": ["queued"]}},
            ["id"],
        ),
        ("Show this project's workspace storage, including inactive persistent volumes.", {}, []),
    ]
    if not with_hub:
        fields[0] = (
            status_hint + "{} lists jobs. For ports and CPU limits use hub_workspace_capacity.",
            fields[0][1],
            [],
        )
        props = fields[1][1]
        props.pop("permit")
        props["request_id"]["description"] = "New ASCII request ID. Reuse for identical retries."
        fields[1] = (
            "Submit approved work once using hub_workspace_capacity revision. Covers all steps. "
            "Full jobs need reason. No credentials. Only script_language accepts script. "
            + wait_hint,
            props,
            ["preset", "revision", "request_id"],
        )
    return [
        {
            "name": name,
            "description": description,
            "annotations": {"readOnlyHint": index in (0, 3)},
            "inputSchema": {
                "type": "object",
                "properties": props,
                "required": required,
                "additionalProperties": False,
            },
        }
        for index, (name, (description, props, required)) in enumerate(
            zip(NAMES, fields, strict=True)
        )
    ]


class WorkspaceConnection(workspace_inputs.ReceiptConnection):
    """Finalize any external approval only after all SQLite writes have succeeded."""

    reserve_credential: Callable[[], None] | None = None


class Workspace:
    def __init__(self, directory):
        self.directory = Path(directory) / "workspace"
        self.path = self.directory / "jobs.sqlite3"
        from joongi_hub.components import installed

        self.with_hub = "hub" in installed()
        self.hub_memory = workspace_metrics.HubMemory()

    @contextmanager
    def db(self, *, write=True):
        safe_path(self.path)
        if write:
            self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        db = sqlite3.connect(
            self.path if write else self.path.absolute().as_uri() + "?mode=ro",
            uri=not write,
            timeout=10,
            factory=WorkspaceConnection,
        )
        db.row_factory = sqlite3.Row
        try:
            if not write:
                try:
                    db.execute("BEGIN")
                    yield db
                finally:
                    db.rollback()
                return
            os.chmod(self.path, 0o600)
            db.executescript("""
                CREATE TABLE IF NOT EXISTS setting (key TEXT PRIMARY KEY, value TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS presets (profile TEXT NOT NULL, root TEXT NOT NULL,
                    name TEXT NOT NULL, config TEXT NOT NULL, PRIMARY KEY(profile, name));
                CREATE TABLE IF NOT EXISTS jobs (id TEXT PRIMARY KEY, profile TEXT NOT NULL,
                    root TEXT NOT NULL, name TEXT NOT NULL, config TEXT NOT NULL, request TEXT,
                    why TEXT, state TEXT NOT NULL, note TEXT NOT NULL, created REAL NOT NULL,
                    started REAL, finished REAL, log TEXT, target TEXT);
                CREATE TABLE IF NOT EXISTS reuses (
                    profile TEXT NOT NULL, root TEXT NOT NULL, request TEXT NOT NULL,
                    job TEXT NOT NULL, why TEXT NOT NULL, requested_limits TEXT NOT NULL,
                    PRIMARY KEY(profile,root,request));
                CREATE INDEX IF NOT EXISTS reused_job ON reuses(job);
            """)
            db.execute("BEGIN IMMEDIATE")
            try:
                with db:
                    events = workspace_queue.watch(db)
                    yield db
                    disk.mark_release(db, events)
                    signal = workspace_queue.record(db, events)
                    token = self.setting(db, "worker_wake") if signal else None
                    if db.reserve_credential is not None:
                        db.reserve_credential()
                db.new_inputs = None
                workspace_wakeup.notify(token)
            finally:
                # A queued script can be cancelled without ever starting a worker.
                if db.total_changes or db.new_inputs:
                    with suppress(sqlite3.Error), db:
                        db.execute("BEGIN IMMEDIATE")
                        # Reattach only our own file identities after an aborted job insert.
                        pending_inputs: dict[str, list] = db.new_inputs or {}
                        for identity, stamp in pending_inputs.items():
                            workspace_queue.save(db, "spool:" + identity, stamp)
                        try:
                            workspace_inputs.sweep(self, db)
                        except (OSError, RpcError):
                            self.save(db, "input_cleanup_pending", True)
                        else:
                            db.execute("DELETE FROM setting WHERE key='input_cleanup_pending'")
        finally:
            db.close()

    @contextmanager
    def detaching(self, project):
        if not self.path.exists():
            yield
            return
        # A detached ID can have records from several roots after a legacy re-registration.
        scope = (project["id"],)
        with self.db() as db:
            workspace_claims.available(self, db, project)
            rows = db.execute("SELECT * FROM jobs WHERE finished IS NULL").fetchall()
            for row in rows:
                if row["profile"] == project["id"]:
                    if row["state"] != "queued":
                        fail(
                            "공용 범위의 실행 작업에서 이 프로젝트의 이전 환경을 중지하고 "
                            "정리가 끝난 뒤 다시 등록하세요."
                        )
                    db.execute(
                        "UPDATE jobs SET state='cancelled',note='registration_changed',"
                        "finished=? WHERE id=?",
                        (time.time(), row["id"]),
                    )
                else:
                    key = "lease:" + row["id"]
                    leases = self.setting(db, key, {})
                    remaining = {
                        k: v for k, v in leases.items() if k.split(":")[0] != project["id"]
                    }
                    if remaining != leases:
                        self.save(db, key, remaining)
                        if not remaining:
                            finish_lease(db, row)
            disk.invalidate(db, project["id"])
            db.execute("DELETE FROM presets WHERE profile=?", scope)
            db.execute("DELETE FROM reuses WHERE profile=?", scope)
            db.execute("DELETE FROM setting WHERE key=?", ("workspace-review:" + project["id"],))
            # Keep history but detach logs and request IDs from future registrations.
            db.execute(
                "UPDATE jobs SET root='' WHERE profile=? AND root<>'' AND finished IS NOT NULL",
                scope,
            )
            yield

    def enabled(self, project):
        if not project or not self.path.is_file():
            return False
        with self.db(write=False) as db:
            return bool(
                db.execute(
                    "SELECT 1 FROM presets WHERE profile=? AND root=?",
                    (project["id"], project["root"]),
                ).fetchone()
            )

    @staticmethod
    def has_volume_directory(project):
        if not project:
            return False
        root = Path(project["root"])
        directory = root / VOLUMES / project["id"]
        try:
            return directory.is_dir() and checked_directory(root, directory).is_dir()
        except (OSError, RuntimeError, ValueError):
            return False

    @staticmethod
    def setting(db, key, default=None):
        row = db.execute("SELECT value FROM setting WHERE key=?", (key,)).fetchone()
        return json.loads(row["value"]) if row else default

    @staticmethod
    def save(db, key, value):
        if key == "policy":
            previous_policy = Workspace.setting(db, "policy", DEFAULTS)
            # Only the owner CLI can change the private VM binding, never a policy proposal.
            if "_colima" not in value and "_colima" in previous_policy:
                value = {**value, "_colima": previous_policy["_colima"]}
            if value.get("_colima"):
                if value.get("maintenance") or value.get("gpu_slots"):
                    fail("Colima에서는 전용 빌더 정리와 GPU 예약을 지원하지 않습니다.")
            elif "_colima" in value:
                value = {k: v for k, v in value.items() if k != "_colima"}
            if value != previous_policy:
                db.execute("DELETE FROM setting WHERE key='cache_auto'")
                Workspace.save(db, "cache_generation", uuid.uuid4().hex)
                key_global = "workspace-review:@global"
                review = Workspace.setting(db, key_global, {})
                if "cleanup" in review and review.get("status") == "pending":
                    Workspace.save(db, key_global, {**review, "status": "expired"})
            if disk.signature(previous_policy) != disk.signature(value):
                disk.invalidate(db)
                db.execute(
                    "DELETE FROM setting WHERE key IN ("
                    "'disk_pressure','pressure_checked_at','disk_observation','disk_critical')"
                )
            if value.get("scheduling") != "protected":
                db.execute("DELETE FROM setting WHERE key='protected_job'")
            if not value.get("observability"):
                db.execute("DELETE FROM setting WHERE key='queue_worker'")
                capacity = Workspace.setting(db, "capacity", {})
                if "_memory_usage" in capacity:
                    capacity.pop("_memory_usage")
                    Workspace.save(db, "capacity", capacity)
        if key.startswith("lease:"):
            previous = Workspace.setting(db, key, {})
            expired = {h for h, t in previous.items() if t <= time.time() or h not in value}
            if expired:
                workspace_databases.end_clients(db, key[6:], expired)
        db.execute("INSERT OR REPLACE INTO setting VALUES (?, ?)", (key, json.dumps(value)))

    def configure(self, project, value):
        with self.db() as db:
            self.save_config(db, project, value)
            auto = "policy" in value and self.setting(db, "policy", {}).get("auto_worker")
        if auto:
            self.wake()
        return self.status(project)

    def save_config(self, db, project, value, *, merge=False):
        workspace_claims.available(self, db, project)
        presets = shape(value, ("policy", "presets"), ("presets",))["presets"]
        if not isinstance(presets, dict) or not 1 <= len(presets) <= 24:
            fail("프로젝트마다 1~24개의 실행 구성을 등록하세요.")
        configs = {
            identifier(name): get_preset(raw, Path(project["root"]))
            for name, raw in presets.items()
        }
        _, registration = Projects(self.directory.parent).registration(project["id"])
        vm = self.setting(db, "policy", {}).get("_colima")
        for name, preset in configs.items():
            workspace_colima.setup_preset(vm, preset, presets[name], project["root"])
            preset["project_registration"] = registration
            preset["checkout_id"] = worktrees.identity(project["root"])
            if preset["backend"] == "k3s":
                preset["namespace_owner"] = kube_guard.identity(project, registration)
            if "share_with" in preset:
                identities = Projects(self.directory.parent).registrations()
                if any(
                    peer not in identities or peer == project["id"] for peer in preset["share_with"]
                ):
                    fail("공유 대상은 등록된 다른 프로젝트로 지정하세요.")
                if preset.get("database"):
                    preset["provider_registration"] = identities[project["id"]][1]
                preset["peers"] = {peer: identities[peer][0] for peer in preset["share_with"]}
                preset["peer_checkouts"] = {
                    peer: worktrees.identity(path) for peer, path in preset["peers"].items()
                }
                preset["peer_registrations"] = {
                    peer: identities[peer][1] for peer in preset["share_with"]
                }
        if "policy" in value:
            self.save(db, "policy", get_policy(value["policy"]))
        previous = db.execute(
            "SELECT name,config FROM presets WHERE profile=? AND root=?",
            (project["id"], project["root"]),
        ).fetchall()
        for row in previous:
            new = configs.get(row["name"])
            old = json.loads(row["config"])
            if (
                new
                and (old.get("database") or new.get("database"))
                and (
                    old.get("database"),
                    old.get("peers"),
                    peer_identity(old),
                    old.get("rls"),
                    old["backend"],
                )
                != (
                    new.get("database"),
                    new.get("peers"),
                    peer_identity(new),
                    new.get("rls"),
                    new["backend"],
                )
            ):
                fail(
                    "DB 종류, RLS, 허용 프로젝트나 실행 환경이 "
                    "달라지면 새 구성 이름과 볼륨을 사용하세요."
                )
            if new and old["backend"] == new["backend"]:
                for name, unit in new["components"].items():
                    existing = old["components"].get(name, {})
                    if (
                        new["backend"] == "compose"
                        and existing.get("data")
                        and not existing.get("data_scope")
                    ):
                        unit.pop("data_scope", None)
        root = Path(project["root"])
        for preset_name, preset in configs.items():
            for component, unit in preset["components"].items():
                if unit.get("data_scope") == "project":
                    target = volume_path(root, project["id"], preset_name, component)
                    try:
                        checked_directory(root, target)
                        require_ignored(root, target)
                    except ValueError as exc:
                        raise RpcError(-32602, str(exc)) from exc
        before = {r["name"]: json.loads(r["config"]) for r in previous}
        after = {**before, **configs} if merge else configs
        if after != before:
            disk.invalidate(
                db, project["id"], changed={k for k in before if before[k] != after.get(k)}
            )
        if merge:
            if len({row["name"] for row in previous} | configs.keys()) > 24:
                fail("프로젝트마다 최대 24개까지 등록할 수 있습니다.")
            db.execute(
                "DELETE FROM presets WHERE profile=? AND root<>?", (project["id"], project["root"])
            )
        else:
            db.execute("DELETE FROM presets WHERE profile=?", (project["id"],))
        db.executemany(
            "INSERT OR REPLACE INTO presets VALUES (?, ?, ?, ?)",
            [
                (project["id"], project["root"], name, json.dumps(config))
                for name, config in configs.items()
            ],
        )

    def insights(self, project):
        if not self.path.is_file():
            return []
        with self.db(write=False) as db:
            if not self.setting(db, "policy", {}).get("observability"):
                return []
            result = []
            condition = "WHERE profile=? AND root=?" if project else ""
            scope = (project["id"], project["root"]) if project else ()
            for spec in db.execute(
                "SELECT * FROM presets " + condition + " ORDER BY profile,name LIMIT 96", scope
            ):
                config = json.loads(spec["config"])
                result.append(
                    {
                        "profile": spec["profile"],
                        "preset": spec["name"],
                        "backend": config["backend"],
                        **history(db, spec, config),
                    }
                )
            return result

    def shared(self, project):
        if not project or not self.path.is_file():
            return []
        with self.db(write=False) as db:
            if not self.setting(db, "policy", {}).get("infrastructure"):
                return []
            identities = Projects(self.directory.parent).registrations()
            projects = {k: v[0] for k, v in identities.items()}
            if projects.get(project["id"]) != project["root"]:
                return []
            result = []
            for row in db.execute("SELECT * FROM presets ORDER BY profile,name"):
                config = json.loads(row["config"])
                if not shared_owner(config, row, identities) or not shared_with(
                    config, project["id"], identities
                ):
                    continue
                item = {
                    "service": row["profile"] + "/" + row["name"],
                    "state": "idle",
                    "revision": preset_revision(row["config"], identities[row["profile"]][1]),
                }
                active = db.execute(
                    "SELECT * FROM jobs WHERE profile=? AND root=? AND name=? AND finished IS NULL",
                    (row["profile"], row["root"], row["name"]),
                ).fetchone()
                if active and original(active) == row["config"]:
                    leases = self.setting(db, "lease:" + active["id"], {})
                    who = workspace_sessions.identity({"agent_sessions": True}, project, leases)
                    until = workspace_sessions.expires(active, leases.get(who, 0))
                    item["other_sessions"] = sum(
                        key != who
                        and key.split(":")[0] == project["id"]
                        and workspace_sessions.expires(active, expiry) > time.time()
                        for key, expiry in leases.items()
                    )
                    item["state"] = active["state"]
                    if until > time.time():
                        item.update(
                            expires=until, endpoints=self.public(db, active).get("endpoints", [])
                        )
                result.append(item)
            return result

    def lease(self, project, service, action, revision=None, *, actor=None):
        if (
            not project
            or not isinstance(service, str)
            or action not in ("acquire", "release")
            or service.count("/") != 1
        ):
            fail("프로젝트에서 공유 서비스와 작업을 선택하세요.")
        provider, name = service.split("/")
        owner = Projects(self.directory.parent).get(provider)
        if Projects(self.directory.parent).get(project["id"])["root"] != project["root"]:
            fail("프로젝트 경로를 확인하세요.")
        result = self.submit(
            owner, name, consumer=(project, action), revision=revision, actor=actor
        )
        if result.get("state") in ("queued", "starting", "running", "cleaning", "released"):
            self.wake()
        return result

    def volumes(self, project):
        root = Path(project["root"])
        profile = project["id"]
        scope = (profile, str(root))
        presets, jobs = [], []
        if self.path.is_file():
            with self.db(write=False) as db:
                presets = db.execute(
                    "SELECT name,config FROM presets WHERE profile=? AND root=?", scope
                ).fetchall()
                jobs = db.execute(
                    "SELECT name,config,state FROM jobs WHERE profile=? AND root=? "
                    "ORDER BY finished IS NULL DESC, created DESC LIMIT 128",
                    scope,
                ).fetchall()
        records: dict = {}
        held = set()
        for row in [*presets, *jobs]:
            preset = json.loads(row["config"])
            for component, unit in preset["components"].items():
                if component == "db-access" or not unit.get("data"):
                    continue
                storage = (
                    "project"
                    if unit.get("data_scope") == "project"
                    else "legacy-pvc"
                    if preset["backend"] == "k3s"
                    else "legacy-docker"
                )
                key = (row["name"], component, storage)
                records.setdefault(key, unit["data"])
                if "state" in row.keys() and row["state"] in RESERVED:
                    held.add(key)
        limited = False
        try:
            for preset_name, component in existing_volumes(root, profile):
                records.setdefault((preset_name, component, "project"), None)
            scan_error = None
        except VolumeScanLimit:
            limited = True
            scan_error = None
        except (OSError, RuntimeError, ValueError):
            scan_error = "project_volume_paths_unavailable"
        deadline = time.monotonic() + 0.75
        result = []
        for preset_name, component, storage in sorted(
            records, key=lambda key: (key not in held, key)
        )[:128]:
            item = {
                "protected": True,
                "owner": "project",
                "regenerable": False,
                "last_used": None,
                "expires": None,
                "measured_at": time.time(),
                "preset": preset_name,
                "component": component,
                "storage": storage,
                "mount": records[(preset_name, component, storage)],
                "workspace_active": (preset_name, component, storage) in held,
            }
            if storage == "project":
                directory = volume_path(root, profile, preset_name, component)
                item.update(measure(root, directory, deadline))
                item["path"] = directory.relative_to(root).as_posix()
            else:
                item.update(status="engine_managed", bytes=None)
            result.append(item)
        return {
            "profile": profile,
            "volumes": result,
            "error": scan_error,
            "partial": limited
            or bool(scan_error)
            or len(records) > 128
            or any(item["status"] == "partial" for item in result),
        }

    def apply_policy(self, value):
        policy = get_policy(value)
        with self.db() as db:
            self.save(db, "policy", policy)
        self.wake()
        return self.status()

    @staticmethod
    def expired(row, config):
        return (
            not config.get("keep_running")
            and row["started"] is not None
            and time.time() >= row["started"] + config["seconds"]
        )

    @staticmethod
    def queue_expired(row, policy, now=None):
        stamp = time.time() if now is None else now
        return row["state"] == "queued" and row["created"] < stamp - policy["queue_seconds"]

    @staticmethod
    def public(db, row, details=False, *, context=None):
        item = {
            key: row[key]
            for key in ("id", "name", "state", "note", "created", "started", "finished")
        }
        config = json.loads(row["config"])
        item.update(
            profile=row["profile"],
            backend=config["backend"],
            kind=config["kind"],
            level=config["level"],
            allocation=resources(effective(config)),
            keep_running=config.get("keep_running", False),
        )
        replaced = (
            config.get("checkout_id")
            and (details or not row["finished"])
            and not checkout_matches(config, row["root"])
        )
        if replaced and row["state"] in ("queued", "starting", "running"):
            item["note"] = "checkout_changed"
        elif row["state"] in ("starting", "running") and not row["target"]:
            if Workspace.expired(row, config):
                item["note"] = (
                    "checking_completion"
                    if config["kind"] == "job"
                    else "lease_expired_or_runtime_missing"
                )
            elif (
                row["state"] == "running"
                and not row["note"]
                and time.time() - Workspace.setting(db, "check:" + row["id"], 0) > 45
            ):
                item["note"] = "worker_sample_stale"
        if (
            config["kind"] == "service"
            and row["state"] == "running"
            and not row["target"]
            and not item["note"]
        ):
            item["endpoints"] = (
                [
                    endpoint(
                        unit,
                        config.get("_ports", {}).get(name, unit.get("host_port")),
                        bool(config.get("peers")),
                    )
                    for name, unit in config["components"].items()
                    if "host_port" in unit
                    and (
                        (unit["host_port"] != "auto" and not config.get("_colima_id"))
                        or name in config.get("_ports", {})
                    )
                ]
                if config["backend"] == "compose" or config.get("_ports")
                else [
                    f"jh-{row['id']}-{name}.{config['namespace']}.svc:{unit['port']}"
                    for name, unit in config["components"].items()
                    if "port" in unit
                ]
            )
        if config.get("stop_on_disk_pressure"):
            item["stop_on_disk_pressure"] = True
        if row["state"] == "running":
            sample = (
                context.get("_disk_sample")
                if context is not None
                else Workspace.setting(db, "capacity")
            )
            if sample and "_disks" in sample:
                workspace_disk_watch.observe_job(
                    Workspace, db, item, sample, Workspace.setting(db, "policy", DEFAULTS)
                )
        if row["state"] == "cleaning":
            item["cleanup"] = "pending"
            if cause := Workspace.setting(db, "cause:" + row["id"]):
                reason, _, step = cause.partition(":")
                item["original_note"] = reason
                if step in config.get("steps", ()):
                    item["failed_step"] = step
        elif row["finished"] is not None:
            if outcome := Workspace.setting(db, "clean:" + row["id"]):
                item["cleanup"] = outcome
        volumes = [u for u in config["components"].values() if u.get("data")]
        if volumes:
            item["retains_data"] = True
            if any(u.get("pvc_policy") == "temporary" for u in volumes):
                item["retained_pv"] = True
        if item["note"].startswith(
            ("step_retry:", "step_image_unavailable:", "waiting_for_readiness:")
        ):
            field = (
                "failed_step"
                if row["target"] == "failed" or row["state"] == "failed"
                else "waiting_step"
            )
            item["note"], item[field] = item["note"].split(":", 1)
        if item["note"].startswith(
            (
                "readiness_failed:",
                "step_exited:",
                "step_failed:",
                "step_start_failed:",
                "job_deadline_exceeded:",
            )
        ):
            item["note"], item["failed_step"] = item["note"].split(":", 1)
        if row["state"] == "running" and Workspace.setting(db, "policy", {}).get("observability"):
            points = Workspace.setting(db, "stats:" + row["id"], {}).get("points", [])
            if points and time.time() - points[-1]["time"] <= 45:
                item["usage"] = {
                    k: points[-1][k]
                    for k in ("time", "cpu_millicores", "memory_mib")
                    if k in points[-1]
                }
        if "steps" in config:
            item["steps"] = config["steps"]
            if item.get("failed_step"):
                item["step_evidence"] = (
                    "확인된 것은 실패 단계뿐입니다. 다른 단계의 성공·완료 여부는 알 수 없습니다."
                )
        if config.get("_quick_slot"):
            item["quick_slot"] = True
        if row["state"] == "queued":
            policy = Workspace.setting(db, "policy", DEFAULTS)
            if context is None:
                context = schedule_context(db, policy, predict=False)
            if not replaced:
                item["note"] = workspace_scheduling.current_reason(
                    item["note"], policy, context.get("capacity") or {}
                )
            if (
                uses_project_disk(config)
                and (context.get("available") or {}).get("disk_mib") is not None
            ):
                available = context["available"].copy()
                project_free = None if replaced else visible_project_disk(db, row, policy, context)
                available["disk_mib"] = (
                    None
                    if project_free is None
                    else max(0, min(available["disk_mib"], project_free))
                )
                context = {**context, "available": available}
            item["schedule"] = workspace_queue.live(db, row, policy, item["note"], context)
            if not replaced and config.get("adaptive") and policy.get("observability"):
                planned = admission_preset(db, row, config)
                if planned.get("_limits"):
                    item["schedule"]["adaptive_allocation"] = resources(effective(planned))
            item["queued_before"] = db.execute(
                "SELECT count(*) FROM jobs WHERE state='queued' AND profile=? AND root=? "
                "AND (created,id)<(?,?)",
                (row["profile"], row["root"], row["created"], row["id"]),
            ).fetchone()[0]
        if hint := workspace_slots.guidance(item["note"], grouped="steps" in config):
            item["guidance"] = hint
        if row["state"] == "queued" and not replaced and context.get("available") is not None:
            active = context.get("_disk_reservations")
            if active:
                rows, allocations, raw = active
                grant = disk.granted_job(db, row, policy)
                project_free = (
                    context.get("project_disks", {}).get(row["root"])
                    if uses_project_disk(config)
                    else None
                )
                view = disk.for_job(
                    policy,
                    raw,
                    rows,
                    allocations,
                    row["profile"],
                    grant,
                    requested=item["allocation"]["disk_mib"],
                    project_free=project_free,
                )
                schedule = item["schedule"]
                if view and schedule.get("available") is not None:
                    visible = schedule["available"].copy()
                    if not uses_project_disk(config) or project_free is not None:
                        visible["disk_mib"] = view["available_mib"]
                        if view.get("shortfall_mib"):
                            schedule["disk_shortfall_mib"] = view["shortfall_mib"]
                        if view.get("resume_shortfall_mib"):
                            schedule["resume_shortfall_mib"] = view["resume_shortfall_mib"]
                    schedule["available"] = visible
        if (
            row["state"] == "queued"
            and (item["schedule"].get("available") or {}).get("disk_mib") is None
        ):
            item["schedule"]["disk_status"] = (
                "미측정 · 부족량 미확인. 재제출하지 마세요. "
                f"hub_workspace_capacity(storage={{preset:'{row['name']}'}})로 조회하세요."
            )
        if item["note"] in disk.WAIT:
            item["guidance"] = disk.WAIT[item["note"]]
        if item["note"] in workspace_colima.WAIT:
            item["guidance"] = workspace_colima.WAIT[item["note"]]
        if (
            row["state"] == "queued"
            and item["note"] in ("cpu_millicores_budget", "colima_cpu_millicores_budget")
            and policy.get("_colima")
        ):
            needs = item["schedule"].get("adaptive_allocation", item["allocation"])
            item["guidance"] = workspace_colima.cpu_guidance(
                policy, context.get("capacity"), needs["cpu_millicores"]
            )
        if item["note"] in (
            "disk_limit_exceeded",
            "disk_quota_unverified",
            "disk_approval_expired",
            "wsl_limit_exceeded",
        ):
            item["guidance"] = "작업을 시작하지 않았습니다. 디스크 상한과 일회성 승인을 확인하세요."
        if details:
            if Workspace.setting(db, "policy", {}).get("observability"):
                observed = Workspace.setting(db, "queue:" + row["id"])
                if observed and "sleep" in observed:
                    item["timeline"] = workspace_queue.timeline(observed)
            item["log"] = None if replaced else row["log"]
        return item

    def status(self, project=None, identity=None):
        if not self.path.is_file():
            if identity is not None:
                fail("이 범위에서 해당 실행 작업을 찾을 수 없습니다.")
            from joongi_hub.workspace_settings import scope_info

            return {
                "enabled": False,
                **scope_info(self, project),
                **workspace_colima.public({}, {}),
            }
        with self.db(write=False) as db:
            if identity is not None:
                row = self.find(db, project, identity)
                context = None
                if row["state"] == "queued":
                    policy = self.setting(db, "policy", DEFAULTS)
                    context = schedule_context(db, policy)
                result = self.public(db, row, True, context=context)
                result["session_cleanup"] = row["finished"] is None and bool(
                    self.setting(db, "agent:" + row["id"])
                )
                return result
            scope = (project["id"], project["root"]) if project else ()
            condition = "WHERE profile=? AND root=?" if project else ""
            presets = db.execute(
                "SELECT * FROM presets " + condition + " ORDER BY profile,name", scope
            ).fetchall()
            linked = {}
            if project:
                _, registration = Projects(self.directory.parent).registration(project["id"])
                state = environment.workspace_vault(self.directory.parent, project).state()
                linked = {
                    name: [item.get("ref"), state.get("env_epoch", 0)]
                    for name, item in state.get("environments", {}).items()
                    if item["mode"] in ("compose", "k3s")
                }
            policy = self.setting(db, "policy", DEFAULTS)
            binding = policy.get("_colima", {}).get("id")
            outdated = {
                (row["profile"], row["name"])
                for row in presets
                if json.loads(row["config"]).get("_colima_id") != binding
            }
            choices = [
                {
                    "name": row["name"],
                    "profile": row["profile"],
                    **(
                        {
                            "revision": preset_revision(
                                row["config"], registration, linked.get(row["name"])
                            )
                        }
                        if project
                        else {}
                    ),
                    **{key: spec[key] for key in ("backend", "kind", "level", "seconds")},
                    "resources": resources(spec),
                    "requests": kube_resources.totals(spec, requests=True),
                    "components": {
                        k: {
                            j: v
                            for j, v in u.items()
                            if j
                            in {
                                "cpu_millicores",
                                "memory_mib",
                                "disk_mib",
                                "requests",
                                "replicas",
                                "pvc_mib",
                                "pvc_policy",
                                "port",
                                "host_port",
                            }
                        }
                        for k, u in spec["components"].items()
                    },
                    **({"steps": spec["steps"]} if "steps" in spec else {}),
                    "credential_delivery": row["name"] in linked,
                    **{
                        k: spec[k]
                        for k in (
                            "script_language",
                            "database",
                            "database_client",
                            "rls",
                            "stop_on_disk_pressure",
                        )
                        if k in spec
                    },
                    "limits_supported": row["name"] not in linked
                    and len(spec["components"]) == 1
                    and not any(spec.get(k) for k in ("peers", "database", "adaptive")),
                    "ports": {
                        k: u["host_port"] for k, u in spec["components"].items() if "host_port" in u
                    },
                    "keep_running": spec.get("keep_running", False),
                }
                for row in presets
                if (row["profile"], row["name"]) not in outdated
                for spec in [json.loads(row["config"])]
                if not spec.get("checkout_id") or checkout_matches(spec, row["root"])
            ]
            changed = bool(project and len(choices) + len(outdated) < len(presets))
            blocked = []
            if not self.with_hub:
                blocked = [p["name"] for p in choices if p["credential_delivery"]]
                choices = [p for p in choices if not p["credential_delivery"]]
            jobs = db.execute(
                "SELECT * FROM jobs "
                + condition
                + " ORDER BY finished IS NULL DESC, rowid DESC LIMIT 120",
                scope,
            ).fetchall()
            counts = dict(
                db.execute(
                    "SELECT state,count(*) FROM jobs "
                    + condition
                    + (" AND " if condition else " WHERE ")
                    + "finished IS NULL GROUP BY state",
                    scope,
                )
            )
            context = schedule_context(
                db, policy, predict=any(j["state"] == "queued" for j in jobs)
            )
            sample = context["capacity"]
            stats = None
            if policy.get("observability"):
                with suppress(sqlite3.Error, ValueError, KeyError, TypeError):
                    stats = workspace_queue.statistics(db, workspace_queue.past(db, project))
            return {
                "enabled": bool(choices),
                **workspace_colima.public(policy, self.setting(db, "colima_state", {})),
                **({"colima_reconfigure": len(outdated)} if outdated else {}),
                **({"queue_stats": stats} if stats else {}),
                "cache_in_progress": bool(self.setting(db, "cache_in_progress")),
                "input_cleanup_pending": self.setting(db, "input_cleanup_pending", False)
                or workspace_inputs.unverified(self, db),
                **(
                    {
                        "namespace_owner": kube_guard.identity(project, registration),
                        "automation": execution.settings(
                            environment.workspace_vault(
                                self.directory.parent, project
                            ).hub.state_dir
                        )["mode"],
                    }
                    if project
                    else {}
                ),
                "presets": choices,
                **(
                    {
                        "checkout_changed": True,
                        "guidance": workspace_slots.guidance("checkout_changed"),
                    }
                    if changed
                    else {}
                ),
                **({"requires_hub": blocked} if blocked else {}),
                "policy": {
                    key: value
                    for key, value in {
                        **workspace_scheduling.OPTIONS,
                        **disk.OPTIONS,
                        **policy,
                    }.items()
                    if key not in {"storage_paths", "windows_drives", "maintenance", "_colima"}
                },
                "capacity": sample,
                "active_counts": counts,
                "hub_memory": self.hub_memory.sample(policy.get("observability", False)),
                "maintenance": self.setting(db, "maintenance") if not project else None,
                "jobs": [
                    {
                        **self.public(db, row, context=context),
                        "session_cleanup": bool(holders) and row["finished"] is None,
                        "session_count": len(holders) if row["finished"] is None else 0,
                    }
                    for row in jobs
                    for holders in [self.setting(db, "agent:" + row["id"], {})]
                ],
            }

    def pause(self, paused):
        if type(paused) is not bool or not self.path.is_file():
            fail("작업 관리 설정과 일시 중지 여부를 확인하세요.")
        with self.db() as db:
            policy = self.setting(db, "policy", DEFAULTS)
            self.save(db, "policy", {**policy, "pause_new": paused})
        if not paused:
            self.wake()
        return {"paused": paused}

    @staticmethod
    def find(db, project, identity):
        identifier(identity, ITEM)
        if project:
            row = db.execute(
                "SELECT * FROM jobs WHERE id=? AND profile=? AND root=?",
                (identity, project["id"], project["root"]),
            ).fetchone()
        else:
            row = db.execute("SELECT * FROM jobs WHERE id=?", (identity,)).fetchone()
        if not row:
            fail("이 범위에서 해당 실행 작업을 찾을 수 없습니다.")
        return row

    @staticmethod
    def check_parallel(db, scope, preset, additional_after):
        """Serialize an extra public job against the active request the caller actually saw."""
        current = db.execute(
            "SELECT id,state,config FROM jobs WHERE profile=? AND root=? AND name=? "
            "AND finished IS NULL ORDER BY rowid DESC LIMIT 1",
            (*scope, preset),
        ).fetchone()
        if current is None:
            if additional_after is not None:
                fail("앞선 검사가 끝났습니다. 목록을 확인하고 새로 요청하세요.")
            return
        if json.loads(current["config"])["kind"] != "job":
            fail("같은 이름의 서비스가 남아 있습니다. 종료와 정리가 끝난 뒤 검사하세요.")
        if additional_after != current["id"]:
            raise RpcError(
                -32602,
                f"{preset} 검사가 이미 접수되었습니다({current['id']}). "
                "새 요청은 접수하지 않았습니다. hub_workspace_status로 상태를 확인하세요.",
                {
                    "reason": "already_active",
                    "execution": "not_started",
                    "existing_id": current["id"],
                    "existing_state": current["state"],
                },
            )

    def submit(
        self,
        project,
        preset,
        reason="",
        request_id=None,
        limits=None,
        *,
        consumer=None,
        revision=None,
        actor=None,
        permit=None,
        script=None,
        task_id=None,
        worktree=None,
        check_existing=False,
        additional_after=None,
    ):
        worktrees.ensure_scope(project, requested=worktree)
        identifier(preset)
        if request_id is not None:
            identifier(request_id, r"[a-zA-Z0-9_.-]{1,80}")
        if not isinstance(reason, str) or len(reason) > 240:
            fail("사유는 240자까지 지정할 수 있습니다.")
        scope = (project["id"], project["root"])
        with self.db() as db:
            projects = Projects(self.directory.parent)
            current, registration = projects.registration(project["id"])
            if current["root"] != project["root"] or (
                consumer and projects.get(consumer[0]["id"])["root"] != consumer[0]["root"]
            ):
                fail("프로젝트 경로가 바뀌었습니다. 새 연결을 확인하세요.")
            spec = db.execute(
                "SELECT config FROM presets WHERE profile=? AND root=? AND name=?", (*scope, preset)
            ).fetchone()
            if not spec:
                fail("이 프로젝트에 등록된 실행 구성을 선택하세요.")
            config = json.loads(spec["config"])
            if (
                config.get("checkout_id")
                and not (consumer and consumer[1] == "release")
                and config["checkout_id"] != worktrees.identity(project["root"])
            ):
                fail(worktrees.MESSAGE)
            if additional_after is not None:
                identifier(additional_after, ITEM)
                if config["kind"] != "job" or not request_id or not revision:
                    fail("추가 검사에는 최신 revision과 새로운 request_id가 필요합니다.")
            if config.get("steps") and (not request_id or not revision):
                fail("단계별 검사에는 최신 revision과 요청별 request_id를 지정하세요.")
            if config.get("project_registration", registration) != registration:
                fail("등록이 바뀌었습니다. 소유자가 실행 구성을 다시 검토해야 합니다.")
            if not (consumer and consumer[1] == "release"):
                workspace_claims.available(self, db, project)
                vault = environment.workspace_vault(self.directory.parent, project)
                execution.allowed(vault.hub.state_dir)
            if "script_language" in config:
                if (
                    not request_id
                    or not isinstance(script, str)
                    or not script.strip()
                    or len(script.encode()) > 32768
                    or "\0" in script
                ):
                    fail("격리 검사에는 요청 ID와 32 KiB 이하의 독립 스크립트가 필요합니다.")
                config["_script_digest"] = hashlib.sha256(script.encode()).hexdigest()
            elif script is not None:
                fail("등록한 격리 검사에서만 스크립트를 받을 수 있습니다.")
            ref = environment.workspace_ref(self.directory.parent, project, preset, config=config)
            if revision is not None and revision != preset_revision(
                spec["config"], registration, ref
            ):
                fail("실행 구성이나 변수 연결이 바뀌었습니다. 새로고침 후 다시 확인하세요.")
            if ref:
                if not self.with_hub:
                    fail("인증정보를 연결한 구성은 Hub를 함께 설치해야 실행할 수 있습니다.")
                if limits or consumer or not environment.eligible(config):
                    fail("비밀 연결 구성과 실행 조건을 다시 확인하세요.")
                config["_env_ref"] = ref
            if not (consumer and consumer[1] == "release"):
                vm = self.setting(db, "policy", {}).get("_colima")
                if not vm and sys.platform == "darwin":
                    fail(workspace_colima.WAIT["colima_not_configured"])
                workspace_colima.validate_preset(vm, config, project["root"])
            if permit is not None and (not ref or not isinstance(permit, str) or len(permit) != 43):
                fail("이 실행 구성에서 받은 승인 ID만 사용하세요.")
            proof = environment.digest(permit) if permit else None
            if (
                (ref or script is not None or config.get("database_client"))
                and actor is not None
                and (not revision or not request_id)
            ):
                fail(
                    "격리 검사나 인증정보 사용에는 최신 revision과 작업별 request_id가 필요합니다."
                )
            policy = self.setting(db, "policy", DEFAULTS)
            if limits is not None:
                shape(limits, ("cpu_millicores", "memory_mib"))
                if (
                    not limits
                    or len(config["components"]) != 1
                    or config.get("adaptive")
                    or config.get("peers")
                    or config.get("database")
                ):
                    fail("일반 단일 구성에서만 CPU·메모리를 줄일 수 있습니다.")
                unit = next(iter(config["components"].values()))
                config["_limits"] = {
                    k: integer(
                        v,
                        max(
                            unit.get("requests", {}).get(k, 0), 100 if k == "cpu_millicores" else 64
                        ),
                        unit[k],
                    )
                    for k, v in limits.items()
                }
            if config.get("database_client"):
                who = workspace_sessions.identity({**policy, "agent_sessions": True}, project)
                try:
                    provider = workspace_databases.provider(self, db, project, config, who)
                except ValueError:
                    fail("먼저 hub_infra_lease로 공유 DB를 임대하고 준비 상태를 확인하세요.")
                config.update(_provider=provider["id"], _holder=who)
            if consumer:
                peer, action = consumer
                if not policy.get("infrastructure") or not shared_with(
                    config, peer["id"], projects.registrations(), releasing=action == "release"
                ):
                    fail("이 프로젝트에 공유된 서비스가 아닙니다.")
            if not (consumer and action == "release") and not allowed(config, policy):
                fail("공용 설정에서 필요한 모듈을 먼저 켜세요.")
            if config["level"] == "full" and len(reason.strip()) < 8:
                fail("전수 검사에는 실행이 필요한 이유를 8자 이상 적어 주세요.")
            if request_id:
                previous = db.execute(
                    "SELECT j.*, r.why AS reused_why, r.requested_limits "
                    "FROM jobs j LEFT JOIN reuses r ON r.job=j.id AND r.request=? "
                    "WHERE j.profile=? AND j.root=? AND (j.request=? OR r.job IS NOT NULL)",
                    (request_id, *scope, request_id),
                ).fetchone()
                if previous:
                    once = self.setting(db, "donce:" + previous["id"])
                    if once and once.get("requester") != disk.requester(actor):
                        fail("일회성 예산은 제안한 연결에서만 사용할 수 있습니다.")
                    reused = previous["reused_why"] is not None
                    expected_limits = (
                        json.loads(previous["requested_limits"])
                        if reused
                        else json.loads(previous["config"]).get("_limits")
                    )
                    if (
                        previous["name"] != preset
                        or self.setting(db, "after:" + previous["id"]) != additional_after
                        or previous["reused_why" if reused else "why"] != reason
                        or any(
                            json.loads(previous["config"]).get(k) != config.get(k)
                            for k in ("_script_digest", "_holder", "_provider")
                        )
                        or original(previous) != spec["config"]
                        or json.loads(previous["config"]).get("_env_ref") != ref
                        or (not config.get("adaptive") and expected_limits != limits)
                    ):
                        fail("같은 요청 ID의 실행 구성이나 사유가 다릅니다.")
                    if ref or config.get("_script_digest") or config.get("database_client"):
                        session = workspace_sessions.current.get()
                        expected = session.id if session else "cli" if actor == "cli" else None
                        if actor is not None and (
                            not expected or self.setting(db, "start:" + previous["id"]) != expected
                        ):
                            fail("이 세션의 요청 ID로 상태를 확인하세요.")
                        return self.public(db, previous)
                    if (
                        not previous["target"]
                        and previous["finished"] is None
                        and not self.queue_expired(previous, policy)
                        and not self.expired(previous, json.loads(previous["config"]))
                    ):
                        workspace_sessions.attach(
                            self, db, previous, project, policy, task_id=task_id
                        )
                    return self.public(db, previous)
            if config["kind"] == "job" and (check_existing or additional_after is not None):
                self.check_parallel(db, scope, preset, additional_after)
            if not (consumer and action == "release"):
                if issue := workspace_footprint.guard(self, policy):
                    fail(disk.WAIT[issue])
            if request_id and (approval := self.setting(db, disk.approved_key(project))):
                if (
                    approval["request_id"] == request_id
                    and approval["expires"] > time.time()
                    and (
                        approval["preset"] != preset
                        or approval["requester"] != disk.requester(actor)
                    )
                ):
                    fail("이 요청 ID는 다른 실행 구성 또는 세션의 일회성 예산에 연결돼 있습니다.")
            if (
                actor is not None
                and (config.get("database") or config.get("database_client"))
                and not (consumer and action == "release")
            ):
                if not revision:
                    fail("공유 DB를 사용하려면 최신 revision을 지정하세요.")
                other = peer if consumer else project
                if config.get("database_client"):
                    other = projects.get(provider["profile"])
                if not delegated_database_allowed(self, project, other):
                    return {
                        "status": "owner_required",
                        "execution": "not_started",
                        "reason": "manual_database",
                        "instructions": "Manual mode. The owner must lease "
                        "and launch in the project dashboard. " + execution.HOLD,
                    }
                config["_delegated_db"] = other["id"]
            if config["kind"] == "service":
                previous = db.execute(
                    "SELECT * FROM jobs WHERE profile=? AND root=? AND name=? AND finished IS NULL",
                    (*scope, preset),
                ).fetchone()
                if previous:
                    if json.loads(previous["config"])["kind"] != "service":
                        fail("같은 이름의 검사가 남아 있습니다. 종료와 정리가 끝난 뒤 시작하세요.")
                    if any(
                        config.get(k) != json.loads(previous["config"]).get(k)
                        for k in ("_holder", "_provider")
                    ):
                        fail("다른 세션의 DB 클라이언트는 재사용할 수 없습니다.")
                    if limits and json.loads(previous["config"]).get("_limits") != limits:
                        fail("이미 다른 한도로 실행 중입니다. 할당량을 확인하세요.")
                    if (
                        original(previous) != spec["config"]
                        or previous["target"]
                        or json.loads(previous["config"]).get("_env_ref") != ref
                    ):
                        fail("환경 구성이 변경됐거나 중지 중입니다. 정리가 끝난 뒤 시작하세요.")
                    if not (consumer and action == "release"):
                        if self.queue_expired(previous, policy):
                            fail("대기 시간이 끝났습니다. 정리 후 다시 요청하세요.")
                        if self.expired(previous, json.loads(previous["config"])):
                            fail("서비스 실행 시간이 끝났습니다. 정리 후 다시 요청하세요.")
                    if consumer:
                        return self.update_lease(db, previous, peer, action)
                    if ref and actor is not None:
                        with vault.lock:
                            permit_key = workspace_access.permission(
                                vault,
                                vault.state(),
                                preset,
                                actor,
                                ref[0],
                                proof,
                                job=previous["id"],
                                existing=True,
                            )
                        if not permit_key or permit_key != json.loads(previous["config"]).get(
                            "_grant"
                        ):
                            fail("다른 승인을 사용 중인 환경입니다. 기존 작업의 상태를 확인하세요.")
                    if self.setting(db, "lease:" + previous["id"]) is not None:
                        fail("다른 프로젝트에 임대한 서비스입니다.")
                    if request_id:
                        if (
                            db.execute(
                                "SELECT count(*) FROM reuses WHERE job=?", (previous["id"],)
                            ).fetchone()[0]
                            >= 4096
                        ):
                            fail(
                                "이 서비스의 재사용 기록이 가득 찼습니다. "
                                "상태를 조회하거나 서비스를 다시 시작하세요."
                            )
                        db.execute(
                            "INSERT INTO reuses(profile,root,request,job,why,requested_limits) "
                            "VALUES(?,?,?,?,?,?)",
                            (*scope, request_id, previous["id"], reason, json.dumps(limits)),
                        )
                    workspace_sessions.attach(self, db, previous, project, policy, task_id=task_id)
                    if request_id and (issue := workspace_footprint.guard(self, policy, db=db)):
                        fail(disk.WAIT[issue])
                    return self.public(db, previous)
            if consumer and action == "release":
                fail("사용 중인 공유 서비스가 없습니다.")
            policy = self.setting(db, "policy", DEFAULTS)
            requested = resources(effective(copy.deepcopy(config)))
            disk_grant = disk.match_grant(
                self,
                db,
                project,
                registration,
                preset,
                revision,
                request_id,
                requested["disk_mib"],
                policy,
                bool(limits or script or consumer),
                actor,
            )
            blocked = disk.fixed(
                policy, requested["disk_mib"], disk_grant, platform=workspace_disks.platform_name()
            )
            if blocked:
                raise RpcError(-32602, blocked["guidance"], blocked)
            exceeded = [
                f"{key} {amount} > {policy[key]}"
                for key, amount in requested.items()
                if key != "disk_mib" and amount > policy[key]
            ]
            if exceeded:
                hint = workspace_scheduling.adjustment(config, policy)
                raise RpcError(
                    -32602,
                    "이 구성의 요구량이 호스트에서 설정한 상한을 넘습니다. "
                    + ", ".join(exceeded)
                    + ". "
                    + hint["guidance"],
                    hint,
                )
            if db.execute("SELECT count(*) FROM jobs WHERE finished IS NULL").fetchone()[0] >= 96:
                fail("대기열이 가득 찼습니다.")
            identity = uuid.uuid4().hex[:20]
            if ref and actor is not None:
                with vault.lock:
                    state = vault.state()
                    grant = workspace_access.permission(vault, state, preset, actor, ref[0], proof)
                    if grant and policy.get("observability"):
                        terms = state["execution_grants"][grant]
                        if not terms["jobs"] and "approval_seconds" in terms:
                            self.save(
                                db,
                                "queue:" + identity,
                                {"approval_seconds": terms["approval_seconds"]},
                            )
                if not grant:
                    return {
                        "status": "approval_required",
                        "execution": "not_started",
                        "preset": preset,
                        "reason": "credential_scope",
                        "next_tool": "hub_environment",
                        "arguments": {"action": "prepare", "preset": preset},
                        "instructions": "Send exactly arguments once. No request_id or bindings. "
                        "Use the returned approval ID as permit after approval. " + execution.HOLD,
                    }
                config["_grant"] = grant
            if disk_grant:
                disk.consume(db, disk_grant, identity)
            if additional_after is not None:
                self.save(db, "after:" + identity, additional_after)
            if script is not None:
                workspace_inputs.save(self, db, identity, script)
            db.execute(
                "INSERT INTO jobs(id,profile,root,name,config,request,why,state,note,created) "
                "VALUES(?,?,?,?,?,?,?,?,?,?)",
                (
                    identity,
                    *scope,
                    preset,
                    json.dumps(config),
                    request_id,
                    reason,
                    "queued",
                    "awaiting_worker",
                    time.time(),
                ),
            )
            row = self.find(db, project, identity)
            if policy.get("_colima", {}).get("managed"):
                self.save(db, "colima_used", policy["_colima"]["id"])
            if consumer:
                result = self.update_lease(db, row, peer, action, new=True)
                if issue := workspace_footprint.guard(self, policy, db=db):
                    fail(disk.WAIT[issue])
                return result
            if actor == "cli" and not workspace_sessions.current.get():
                self.save(db, "start:" + identity, "cli")
            workspace_sessions.attach(self, db, row, project, policy, new=True, task_id=task_id)
            if issue := workspace_footprint.guard(self, policy, db=db):
                fail(disk.WAIT[issue])
            result = self.public(db, row)
            if ref and actor is not None:
                expected = config["_grant"]
                reference = ref[0]

                def reserve_credential():
                    # A failed final COMMIT is ambiguous. Do not restore a consumed approval.
                    if issue := workspace_footprint.guard(self, policy, db=db):
                        fail(disk.WAIT[issue])
                    with vault.lock:
                        reserved = workspace_access.permission(
                            vault, vault.state(), preset, actor, reference, expected, job=identity
                        )
                        if reserved != expected:
                            fail("인증정보 승인이 변경됐습니다. 작업을 접수하지 않았습니다.")

                db.reserve_credential = reserve_credential
            return result

    def update_lease(self, db, row, peer, action, new=False):
        key = "lease:" + row["id"]
        leases = self.setting(db, key)
        if leases is None and not new:
            fail("소유자가 직접 실행한 서비스는 임대할 수 없습니다.")
        leases = {k: v for k, v in (leases or {}).items() if v > time.time()}
        policy = self.setting(db, "policy", DEFAULTS)
        if workspace_sessions.current.get():
            policy = {**policy, "agent_sessions": True}
        who = workspace_sessions.holder(policy, peer, leases, activate=action == "acquire")
        if action == "release":
            if who not in leases:
                fail("현재 세션에서 사용 중인 공유 서비스가 없습니다.")
            del leases[who]
        else:
            until = time.time() + (workspace_sessions.TTL if ":" in who else 1800)
            leases[who] = workspace_sessions.expires(row, until)
            if leases[who] <= time.time():
                fail("서비스 실행 시간이 끝났습니다. 정리 후 다시 요청하세요.")
        self.save(db, key, leases)
        if not leases:
            finish_lease(db, row)
        return {
            "state": row["state"] if action == "acquire" else "released",
            "expires": leases.get(who),
            "endpoints": self.public(db, row).get("endpoints", []) if action == "acquire" else [],
        }

    def cancel_submission(self, project, task_id):
        if not project or not self.path.exists():
            return
        with self.db() as db:
            entries = db.execute(
                "SELECT jobs.*,value FROM jobs JOIN setting ON key='owner:'||jobs.id "
                "WHERE profile=? AND root=? AND finished IS NULL",
                (project["id"], project["root"]),
            )
            for row in entries:
                owners = json.loads(row["value"])
                if task_id not in owners.values():
                    continue
                who = next(key for key, owner in owners.items() if owner == task_id)
                del owners[who]
                self.save(db, "owner:" + row["id"], owners)
                if who != "@single":
                    key = "agent:" + row["id"]
                    holders = self.setting(db, key, {})
                    if who not in holders:
                        return
                    del holders[who]
                    self.save(db, key, holders)
                    if holders:
                        return
                result = self._stop(db, project, row)
                break
            else:
                return
        if result["state"] == "cleaning":
            self.wake()

    def _stop(self, db, project, row):
        identity = row["id"]
        if row["state"] == "queued":
            db.execute(
                "UPDATE jobs SET state='cancelled',note='',finished=? WHERE id=?",
                (time.time(), identity),
            )
        elif row["state"] in RESERVED and not row["target"]:
            target = "stopped" if json.loads(row["config"])["kind"] == "service" else "cancelled"
            db.execute(
                "UPDATE jobs SET target=?,state='cleaning',note='stop_requested' WHERE id=?",
                (target, identity),
            )
        return self.public(db, self.find(db, project, identity))

    def request_stop(self, project, arguments):
        args = shape(arguments, ("id", "if_state"), ("id",))
        if "if_state" in args and args["if_state"] != "queued":
            fail("대기 중인 작업만 취소하려면 if_state에 queued를 지정하세요.")
        return self.stop(project, args["id"], queued_only="if_state" in args)

    def stop(self, project, identity, *, queued_only=False):
        with self.db() as db:
            row = self.find(db, project, identity)
            # Recheck under the writer lock before releasing even a single session's lease.
            if queued_only and row["state"] != "queued":
                fail("이미 대기 상태를 벗어났습니다. 중지하지 않았습니다. 상태를 다시 확인하세요.")
            session = workspace_sessions.current.get()
            if session:
                key = "agent:" + identity
                holders = self.setting(db, key)
                if holders is not None:
                    who = project["id"] + ":" + session.id
                    if holders.get(who, 0) <= time.time():
                        fail("이 세션에서 시작하거나 사용한 환경만 반납할 수 있습니다.")
                    del holders[who]
                    self.save(db, key, holders)
                    if holders:
                        return {"id": identity, "state": "released", "other_sessions": len(holders)}
                elif self.setting(db, "lease:" + identity) is not None:
                    fail("공유 서비스는 hub_infra_lease로 반납하세요.")
                elif self.setting(db, "start:" + identity) != session.id:
                    fail("이 세션이 시작한 작업만 중지할 수 있습니다.")
            result = self._stop(db, project, row)
        if result["state"] == "cleaning":
            self.wake()
        return result

    def invoke(self, project, tool, arguments, *, task_id=None, active=None, actor=None):
        if not self.enabled(project) and not (
            tool == NAMES[3] and self.has_volume_directory(project)
        ):
            fail("이 프로젝트의 로컬 작업 관리가 설정되지 않았습니다.")
        if tool == NAMES[0]:
            return self.status(project, shape(arguments, ("id",)).get("id"))
        if tool == NAMES[1]:
            args = dict(
                shape(
                    arguments,
                    (
                        "preset",
                        "reason",
                        "request_id",
                        "additional_after",
                        "wait_seconds",
                        "limits",
                        "revision",
                        "permit",
                        "script",
                    ),
                    ("preset",) if self.with_hub else ("preset", "request_id", "revision"),
                )
            )
            if any(
                key in args and args[key] is None
                for key in ("revision", "request_id", "additional_after")
            ):
                fail("실행 구성의 revision과 고유한 request_id를 확인하세요.")
            if not self.with_hub and "permit" in args:
                fail("인증정보를 사용하는 실행은 Hub를 함께 설치하세요.")
            wait = integer(args.pop("wait_seconds", 0), 0, 15)
            if active and not active(task_id):
                fail("이미 종료된 작업입니다.")
            job = self.submit(project, **args, task_id=task_id, actor=actor, check_existing=True)
            if job.get("status") in ("approval_required", "owner_required"):
                return job
            if active and not active(task_id):
                self.cancel_submission(project, task_id)
                fail("이미 종료된 작업입니다.")
            if job["finished"] is None:
                self.wake()
            deadline = time.monotonic() + wait
            while job["state"] in ("queued", "starting") and time.monotonic() < deadline:
                time.sleep(0.25)
                if active and not active(task_id):
                    self.cancel_submission(project, task_id)
                    fail("이미 종료된 작업입니다.")
                job = self.status(project, job["id"])
                job.pop("log", None)
            if "session_cleanup" not in job:
                with self.db(write=False) as db:
                    job["session_cleanup"] = job["finished"] is None and bool(
                        self.setting(db, "agent:" + job["id"])
                    )
            if job["state"] in ("queued", "starting"):
                job["next_tool"] = "hub_workspace_status"
            return job
        if tool == NAMES[3]:
            shape(arguments, ())
            return self.volumes(project)
        return self.request_stop(project, arguments)

    def wake(self):
        with self.db() as db:
            workspace_wakeup.notify(self.setting(db, "worker_wake"))
            if not db.execute("SELECT 1 FROM jobs WHERE finished IS NULL LIMIT 1").fetchone():
                return
            if not self.setting(db, "policy", DEFAULTS)["auto_worker"]:
                return
            now = time.time()
            if now - self.setting(db, "worker_seen", 0) < 90:
                return
            try:
                child = subprocess.Popen(
                    [
                        sys.executable,
                        "-B",
                        "-m",
                        "joongi_hub",
                        "workspace",
                        "--state-dir",
                        str(self.directory.parent),
                        "worker",
                        "--idle-exit",
                    ],
                    cwd=Path(__file__).resolve().parent.parent,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    start_new_session=True,
                )
            except OSError:
                return
            self.save(db, "worker_seen", now)
            # A failed waiter must not roll back a successful launch or invite another submission.
            with suppress(RuntimeError):
                threading.Thread(target=child.wait, daemon=True, name="hub-worker-wait").start()


def endpoint(unit, port, shared):
    host = unit.get("hostname", "127.0.0.1")
    return f"{host}:{port}" if shared else f"http://{host}:{port}"


def allowed(config, policy):
    routing = any(
        u.get("host_port") == "auto" or "hostname" in u for u in config["components"].values()
    )
    return (
        config.get("_colima_id") == policy.get("_colima", {}).get("id")
        and (not routing or policy.get("routing"))
        and (
            not (config.get("peers") or config.get("database_client"))
            or policy.get("infrastructure")
        )
        and (not config.get("adaptive") or policy.get("observability"))
    )


def finish_lease(db, row):
    if row["state"] == "queued":
        db.execute(
            "UPDATE jobs SET state='cancelled',finished=?,note='lease_released' WHERE id=?",
            (time.time(), row["id"]),
        )
    elif row["state"] in ("running", "starting"):
        db.execute(
            "UPDATE jobs SET state='cleaning',target='stopped',note='lease_released' WHERE id=?",
            (row["id"],),
        )


def peer_identity(config):
    return config.get("peer_registrations", {key: "legacy" for key in config.get("peers", {})})


def shared_owner(config, row, identities):
    account = identities.get(row["profile"])
    return bool(
        account
        and account[0] == row["root"]
        and account[1] == config.get("project_registration", account[1])
        and (not config.get("checkout_id") or checkout_matches(config, row["root"]))
    )


def shared_with(config, peer, identities, *, releasing=False):
    if peer not in identities or identities[peer] != (
        config.get("peers", {}).get(peer),
        peer_identity(config).get(peer),
    ):
        return False
    expected = config.get("peer_checkouts", {}).get(peer)
    if releasing or not expected:
        return True
    try:
        return worktrees.identity(identities[peer][0]) == expected
    except (OSError, RpcError):
        return False


def original(row):
    config = json.loads(row["config"])
    config.pop("_env_ref", None)
    config.pop("_grant", None)
    config.pop("_provider", None)
    config.pop("_holder", None)
    config.pop("_delegated_db", None)
    config.pop("_script_digest", None)
    config.pop("_ports", None)
    config.pop("_limits", None)
    config.pop("_quick_slot", None)
    return json.dumps(config)


def effective(config):
    if "_limits" in config:
        next(iter(config["components"].values())).update(config["_limits"])
    return config


def history(db, spec, config):
    records = []
    for row in db.execute(
        (
            "SELECT id,state,config FROM jobs WHERE profile=? AND root=? AND "
            "name=? AND (finished IS NULL OR finished>=?) "
            "ORDER BY finished IS NULL DESC, finished DESC LIMIT 16"
        ),
        (spec["profile"], spec["root"], spec["name"], time.time() - 604800),
    ):
        if original(row) == spec["config"]:
            values = Workspace.setting(db, "stats:" + row["id"], {})
            values["memory_limit_mib"] = resources(effective(json.loads(row["config"])))[
                "memory_mib"
            ]
            records.append((row["state"], values))
    since = time.time() - 604800
    result = workspace_metrics.summarize(records, resources(config), since=since)
    if config["backend"] == "k3s":
        result["pods"] = []
        if records:
            state, last = records[0]
            for name, pod in last.get("pods", {}).items():
                component = pod["last"]["component"]
                summary = workspace_metrics.summarize(
                    [(state, pod)], config["components"][component], since=since
                )
                result["pods"].append(
                    {
                        "name": name,
                        "container": component,
                        "stats": summary["stats"],
                        "flags": summary["flags"],
                    }
                )
        if (
            len(config["components"]) > 1
            or next(iter(config["components"].values())).get("replicas", 1) > 1
        ):
            result["recommended"] = None
        elif result["recommended"]:
            requests = next(iter(config["components"].values())).get("requests", {})
            result["recommended"] = {
                k: max(v, requests.get(k, 0)) for k, v in result["recommended"].items()
            }
    return result


def admission_preset(db, row, preset):
    """Use the same measured limits for queue display, comparison and reservation."""
    if preset.get("adaptive") and "_limits" not in preset:
        suggestion = history(db, row, preset)["recommended"]
        if suggestion:
            req = next(iter(preset["components"].values())).get("requests", {})
            limits = {k: max(v, req.get(k, 0)) for k, v in suggestion.items()}
            return {**preset, "_limits": limits}
    return preset


def entry(row):
    prefix = hashlib.sha256(f"{row['profile']}:{row['root']}:{row['name']}".encode()).hexdigest()[
        :20
    ]
    return {
        **dict(row),
        "preset": effective(json.loads(row["config"])),
        "volume_prefix": "jh-" + prefix,
    }


def headroom(policy, sample, reservations, key, active=()):
    return workspace_pressure.headroom(policy, sample, reservations, key, active)


def capacity_left(policy, sample, totals, active):
    left = {key: headroom(policy, sample, totals, key, active) for key in KEYS}
    gpu = sample.get("gpu")
    left["gpu_slots"] = (
        max(0, policy["gpu_slots"] - sum(t["gpu_slots"] for t in totals))
        if type(gpu) in (int, float) and 0 <= gpu <= policy["gpu_max_busy_percent"]
        else 0
    )
    return left


def schedule_context(db, policy, *, predict=True):
    sample = Workspace.setting(db, "capacity")
    previous = workspace_scheduling.held(db)
    view = {"capacity": None, "protected_job": previous.get("id")}
    if predict and policy.get("shadow"):
        heartbeat = Workspace.setting(db, "worker_seen", 0)
        if not heartbeat or not 0 <= time.time() - heartbeat <= 45:
            view["worker_inactive"] = True
    if not sample:
        return view
    now = time.time()
    capacity = {k: v for k, v in sample.items() if not k.startswith("_")}
    if (
        policy.get("_colima")
        and not sample.get("error")
        and not colima_probe.current(sample, policy["_colima"])
    ):
        capacity["error"] = "colima_capacity_unknown"
    if not 0 <= now - sample["sampled_at"] <= 45:
        capacity = {
            "sampled_at": sample["sampled_at"],
            "error": "worker_sample_stale",
            "gpu": "unknown",
        }
    if "_disks" in sample and workspace_disk_watch.can_observe(capacity):
        capacity.update(
            disk_on_hold=Workspace.setting(db, "disk_pressure", False),
            disk_platform=sample["_disks"]["platform"],
        )
        if disk.obsolete(db, sample) or not disk.fresh(sample["_disks"]):
            capacity["error"] = "disk_measurement_pending"
        elif sample.get("_disk_policy") != disk.signature(policy):
            capacity["error"] = "disk_location_changed"
    if not policy.get("pressure_guard"):
        capacity.pop("pressure_reason", None)
        capacity.pop("pressure", None)
    view["capacity"] = capacity
    if not workspace_disk_watch.can_observe(capacity):
        return view
    rows = db.execute(
        "SELECT id,profile,root,name,created,started,finished,config,state,note,target,request "
        "FROM jobs WHERE finished IS NULL ORDER BY created,id"
    ).fetchall()
    active = [r for r in rows if r["state"] in RESERVED]
    totals = [resources(effective(json.loads(r["config"]))) for r in active]
    if "_disks" in sample:
        view["_disk_sample"] = sample
        remaining, boundary = disk.physical(policy, sample["_disks"])
        if alert := workspace_disk_watch.warning(
            remaining, boundary, sum(t["disk_mib"] for t in totals)
        ):
            capacity["disk_watch"] = alert
    if capacity.get("error"):
        return view
    left = capacity_left(policy, sample, totals, active)
    view["_disk_reservations"] = (active, totals, sample)
    capacity["available"] = {key: left[key] for key in KEYS}
    visible = left.copy()
    if type(sample.get("gpu")) not in (int, float):
        visible["gpu_slots"] = None
    view["available"] = visible
    if (
        not predict
        or view.get("worker_inactive")
        or not policy.get("observability")
        or not policy.get("shadow")
        or policy["pause_new"]
        or capacity.get("pressure_reason")
        or capacity.get("disk_on_hold")
        or Workspace.setting(db, "cache_in_progress")
        or workspace_scheduling.released_since(db, previous, sample["sampled_at"])
        or len(rows) > workspace_forecast.MAX_JOBS
        or not any(row["state"] == "queued" for row in rows)
    ):
        return view
    # A comparison may time out. It must never update queue order, limits or job state.
    deadline = time.monotonic() + workspace_forecast.TIME_BUDGET
    records = []
    for row in rows:
        if time.monotonic() > deadline:
            return view
        if row["state"] == "running" and Workspace.public(db, row)["note"]:
            return view
        if Workspace.setting(db, "donce:" + row["id"]):
            # The shadow simulation cannot promise start times for expiring exceptions.
            return view
        timing = Workspace.setting(db, "queue:" + row["id"], {})
        item = dict(row)
        if row["state"] == "queued":
            item["config"] = admission_preset(db, row, json.loads(row["config"]))
        item.update(
            protected=row["id"] == previous.get("id"),
            draining=previous.get("draining") if row["id"] == previous.get("id") else None,
            overtakes=timing.get("overtakes", 0),
            retry_at=Workspace.setting(db, "retry:" + row["id"], 0),
        )
        if row["started"] is not None and "start_sleep" in timing:
            item["elapsed_seconds"] = workspace_queue.interval(
                row["started"], now, timing["start_sleep"], workspace_queue.asleep()
            )[0]
        records.append(item)
    with suppress(sqlite3.Error, ValueError, KeyError, TypeError, TimeoutError):
        view["predictions"] = workspace_forecast.observe(
            policy,
            left,
            records,
            workspace_queue.past(db, deadline=deadline),
            now=now,
            deadline=deadline,
        )
    return view


def project_disk_available(root, active, totals, reserve, *, measured=False):
    device = Path(root).stat().st_dev
    available = shutil.disk_usage(root).free // 1024**2 - reserve
    for row, allocation in zip(active, totals, strict=True):
        # With independent host evidence, only project mounts consume this extra boundary.
        # Older aggregate samples cannot distinguish the runtime volume from this device.
        if measured and "config" in row.keys() and not uses_project_disk(json.loads(row["config"])):
            continue
        proof = row["disk_proof"] if "disk_proof" in row.keys() else None
        mounted = json.loads(proof).get("root") if proof else None
        try:
            if (mounted if mounted is not None else Path(row["root"]).stat().st_dev) != device:
                continue
        except OSError:
            pass
        available -= allocation["disk_mib"]
    return available


def uses_project_disk(preset):
    return any(unit.get("data_scope") == "project" for unit in preset["components"].values())


def visible_project_disk(db, row, policy, context):
    """Resolve a queued volume's own filesystem, once per visible project and response."""
    root = row["root"]
    cached = context.setdefault("project_disks", {})
    if root not in cached:
        active = disk.residents(db)
        allocations = [resources(effective(json.loads(r["config"]))) for r in active]
        try:
            raw = context.get("_disk_reservations", (None, None, {}))[2]
            spare = project_disk_available(
                root, active, allocations, policy["disk_reserve"], measured=bool(raw.get("_disks"))
            )
            cached[root] = spare
        except OSError:
            cached[root] = None
    return cached[root]


def protect_project_disk(guard, root, *, measured=False):
    """A host-wide budget can be larger than the filesystem containing this volume."""
    if not guard or not uses_project_disk(guard.preset):
        return None
    try:
        device = Path(root).stat().st_dev
        remaining = project_disk_available(
            root,
            guard.residents,
            [resources(p) for p in guard.configs],
            guard.policy["disk_reserve"],
            measured=measured,
        )
        return device, max(0, remaining - guard.needs["disk_mib"])
    except OSError:
        return None, 0


def fits_project_disk(hold, root, needs):
    if hold is None or needs["disk_mib"] <= hold[1]:
        return True
    try:
        return hold[0] is not None and Path(root).stat().st_dev != hold[0]
    except OSError:
        return False


def candidate(db, policy, sample, projects, *, defer_fixed=False, inspect_only=False):
    rows = db.execute("SELECT * FROM jobs WHERE state='queued' ORDER BY created,id").fetchall()
    active = disk.residents(db)
    active_presets = [effective(json.loads(row["config"])) for row in active]
    totals = [resources(preset) for preset in active_presets]
    active_ports = {
        unit["host_port"]
        for preset in active_presets
        for unit in preset["components"].values()
        if "host_port" in unit and unit["host_port"] != "auto"
    }
    active_ports.update(
        port for preset in active_presets for port in preset.get("_ports", {}).values()
    )
    pending_fixed = any(
        row["state"] == "starting" and isinstance(unit.get("host_port"), int)
        for row, preset in zip(active, active_presets, strict=True)
        for unit in preset["components"].values()
    )
    unknown_ports = any(
        u.get("host_port") == "auto"
        and (
            name not in p.get("_ports", {})
            or r["note"]
            or time.time() - Workspace.setting(db, "check:" + r["id"], 0) > 45
        )
        for r, p in zip(active, active_presets, strict=True)
        for name, u in p["components"].items()
    )
    retries = {
        row["key"][6:]: json.loads(row["value"])
        for row in db.execute("SELECT key,value FROM setting WHERE key LIKE 'retry:%'")
    }
    now = time.time()
    for queued in rows:
        identity = queued["id"]
        if identity in retries and retries[identity] <= now and queued["note"] in disk.RETRYABLE:
            del retries[identity]
            db.execute("DELETE FROM setting WHERE key=?", ("retry:" + identity,))

    progress = workspace_queue.queue_state(db)
    sweeping = Workspace.setting(db, "cache_in_progress")
    previous = workspace_scheduling.held(db)
    left = capacity_left(policy, sample, totals, active)
    guard = None
    disk_hold = None

    def healthy(service):
        return not Workspace.public(db, service)["note"]

    for row in workspace_scheduling.priority(rows, active, policy, retries, progress, now):
        approved = db.execute(
            "SELECT config FROM presets WHERE profile=? AND root=? AND name=?",
            (row["profile"], row["root"], row["name"]),
        ).fetchone()
        if (
            projects.get(row["profile"]) != row["root"]
            or not approved
            or approved["config"] != original(row)
        ):
            db.execute(
                "UPDATE jobs SET state='cancelled',note='registration_changed',finished=? "
                "WHERE id=?",
                (time.time(), row["id"]),
            )
            continue
        preset = json.loads(row["config"])
        if not allowed(preset, policy):
            db.execute(
                "UPDATE jobs SET state='cancelled',note='module_disabled',finished=? WHERE id=?",
                (time.time(), row["id"]),
            )
            continue
        if Workspace.queue_expired(row, policy, now):
            db.execute(
                "UPDATE jobs SET state='failed',note='queue_expired',finished=? WHERE id=?",
                (now, row["id"]),
            )
            continue
        if retries.get(row["id"], 0) > now:
            continue
        preset = admission_preset(db, row, preset)
        needs = resources(effective(copy.deepcopy(preset)))
        grant = disk.granted_job(db, row, policy)
        blocked = disk.fixed(
            policy,
            needs["disk_mib"],
            grant,
            platform=sample.get("_disks", {}).get("platform") or workspace_disks.platform_name(),
        )
        if blocked or grant is False:
            note = "disk_approval_expired" if grant is False else blocked["reason"]
            db.execute(
                "UPDATE jobs SET state='failed',note=?,finished=? WHERE id=?",
                (note, time.time(), row["id"]),
            )
            continue
        reason = "paused_by_owner" if policy["pause_new"] else sample.get("error")
        if (
            not reason
            and policy.get("_colima")
            and not colima_probe.current(sample, policy["_colima"])
        ):
            reason = "colima_capacity_unknown"
        if not reason and sweeping:
            reason = "cache_cleanup"
        if not reason and policy.get("pressure_guard"):
            reason = sample.get("pressure_reason")
        if not reason and not 0 <= time.time() - sample["sampled_at"] <= 45:
            reason = "worker_sample_stale"
        slot = workspace_slots.choose(
            policy,
            row["profile"],
            preset,
            needs,
            active,
            active_presets,
            healthy=healthy,
        )
        if not reason and not slot and policy.get("scheduling") != "protected":
            reason = "concurrency_limit"
        if not reason and any(
            isinstance(u.get("host_port"), int) for u in preset["components"].values()
        ):
            if defer_fixed:
                # Preserve this position for the second pass after port discovery.
                return None
            if unknown_ports:
                reason = "host_port_reserved"
        if (
            not reason
            and pending_fixed
            and any(u.get("host_port") == "auto" for u in preset["components"].values())
        ):
            reason = "host_port_reserved"
        if not reason and any(
            unit.get("host_port") in active_ports for unit in preset["components"].values()
        ):
            reason = "host_port_reserved"
        if not reason and any(
            unit.get("hostname")
            in {u.get("hostname") for p in active_presets for u in p["components"].values()}
            for unit in preset["components"].values()
            if "hostname" in unit
        ):
            reason = "host_port_reserved"
        if not reason and not slot:
            reason = "concurrency_limit"
        if not reason and needs["gpu_slots"]:
            if sample.get("gpu") == "unknown" or sample.get("gpu") is None:
                reason = "gpu_capacity_unknown"
            elif (
                sample["gpu"] > policy["gpu_max_busy_percent"]
                or sum(r["gpu_slots"] for r in totals) + needs["gpu_slots"] > policy["gpu_slots"]
            ):
                reason = "gpu_budget"
        if not reason:
            for key in KEYS:
                if key == "disk_mib":
                    if not 0 <= time.time() - sample["sampled_at"] <= 45:
                        reason = "worker_sample_stale"
                        break
                    spare = disk.available(policy, sample, active, totals, row["profile"], grant)
                    reason = disk.deferred(policy, sample, needs[key], spare)
                    break
                available = left[key]
                if available is None:
                    reason = "capacity_unknown"
                    break
                if needs[key] > available:
                    reason = key + "_budget"
                    break
        if not reason and uses_project_disk(preset):
            try:
                available = project_disk_available(
                    row["root"],
                    active,
                    totals,
                    policy["disk_reserve"],
                    measured=bool(sample.get("_disks")),
                )
                if needs["disk_mib"] > available:
                    reason = "project_disk_budget"
            except OSError:
                reason = "project_disk_unknown"
        # Filesystem and slot checks may outlive the ten-second memory evidence.
        if not reason and sample.get("_memory_usage"):
            left["memory_mib"] = headroom(policy, sample, totals, "memory_mib", active)
            if left["memory_mib"] is None or needs["memory_mib"] > left["memory_mib"]:
                reason = "memory_mib_budget"
        if (
            reason
            and not guard
            and row["id"] not in retries
            and workspace_scheduling.aged(
                policy, now - row["created"], progress.get(row["id"], {}).get("overtakes", 0)
            )
            and (
                not needs["gpu_slots"]
                or (
                    type(sample.get("gpu")) in (float, int)
                    and sample["gpu"] <= policy["gpu_max_busy_percent"]
                )
            )
        ):
            guard = workspace_scheduling.protect(
                row,
                preset,
                needs,
                reason,
                {
                    **policy,
                    "disk_mib": disk.ceiling(policy, grant),
                    "project_disk_mib": disk.project_limit(policy, grant),
                },
                previous,
                active,
                active_presets,
                totals,
                left,
                healthy,
            )
            disk_hold = protect_project_disk(
                guard, row["root"], measured=bool(sample.get("_disks"))
            )
        if (
            row["id"] == previous.get("id")
            and not guard
            and reason in {"memory_mib_budget", "cpu_millicores_budget", "disk_mib_budget"}
            and workspace_scheduling.released_since(db, previous, sample["sampled_at"])
        ):
            # Preserve priority until the worker has sampled the freed host resources.
            db.execute("UPDATE jobs SET note='awaiting_worker' WHERE id=?", (row["id"],))
            return None
        if (
            not reason
            and guard
            and (
                not guard.fits(row, preset, needs, slot)
                or (
                    uses_project_disk(preset)
                    and not fits_project_disk(disk_hold, row["root"], needs)
                )
            )
        ):
            reason = "waiting_for_protected_job"
        # If the final backfill check outlasts the evidence, reassess from the head.
        if not reason and guard and sample.get("_memory_usage"):
            if headroom(policy, sample, totals, "memory_mib", active) != left["memory_mib"]:
                workspace_scheduling.remember(db, previous, guard)
                return None
        start = time.time()
        if not reason and not 0 <= start - sample["sampled_at"] <= 45:
            reason = "worker_sample_stale"
        if (
            not reason
            and policy.get("_colima")
            and not colima_probe.current(sample, policy["_colima"])
        ):
            reason = "colima_capacity_unknown"
        location = None
        if not reason and "_disks" in sample:
            try:
                location = disk.proof(
                    sample, row["root"] if uses_project_disk(preset) else None, policy
                )
                if not disk.fresh(sample["_disks"]):
                    reason = "disk_measurement_pending"
            except OSError:
                reason = "project_disk_unknown"
        if not reason and inspect_only:
            reason = "awaiting_dispatch"
        if reason:
            if reason != row["note"]:
                db.execute("UPDATE jobs SET note=? WHERE id=?", (reason, row["id"]))
            continue
        if Workspace.queue_expired(row, policy, start):
            db.execute(
                "UPDATE jobs SET state='failed',note='queue_expired',finished=? WHERE id=?",
                (start, row["id"]),
            )
            continue
        db.execute(
            "UPDATE jobs SET state='starting', started=?, note='launching' WHERE id=?",
            (start, row["id"]),
        )
        workspace_scheduling.remember(db, previous, guard)
        if row["id"] not in retries:
            workspace_queue.overtake(db, rows, row, progress)
        if slot == "quick":
            preset["_quick_slot"] = True
        if "_limits" in preset or slot == "quick":
            db.execute("UPDATE jobs SET config=? WHERE id=?", (json.dumps(preset), row["id"]))
        job = entry(db.execute("SELECT * FROM jobs WHERE id=?", (row["id"],)).fetchone())
        if location is not None:
            job["disk_proof"] = location
            Workspace.save(db, "ddisk:" + row["id"], location)
        return job
    workspace_scheduling.remember(db, previous, guard)
    return None


def persist_recovered_uid(workspace, identity, prefix, previous, name, uid, recovered=None):
    # Compare and pin before DELETE so a restart cannot follow a replacement object.
    key = prefix + identity
    try:
        with workspace.db() as db:
            current = workspace.setting(db, key, {})
            if (
                current != previous
                or not db.execute(
                    "SELECT 1 FROM jobs WHERE id=? AND target IS NOT NULL AND finished IS NULL",
                    (identity,),
                ).fetchone()
            ):
                raise kube_objects.UnconfirmedOwnership()
            workspace.save(db, key, {**current, **(recovered or {}), name: uid})
    except sqlite3.Error as exc:
        raise kube_objects.UnconfirmedOwnership() from exc


def before_step(workspace, job, name):
    # Observe the container again after an ambiguous start. Never issue a second start.
    before_create(workspace, job)
    with workspace.db() as db:
        key = "phase:" + job["id"]
        attempted = workspace.setting(db, key, [])
        if name in attempted:
            return False
        workspace.save(db, key, [*attempted, name])
        return True


def record_cluster_progress(workspace, db, job):
    if job.get("observed_oom") and workspace.setting(db, "policy", {}).get("observability"):
        key = "queue:" + job["id"]
        workspace.save(db, key, {**workspace.setting(db, key, {}), "oom": True})
    if "step_hint" not in job:
        return
    if job.get("exit_record"):
        workspace.save(db, "ended:" + job["id"], job["exit_record"])
        # A finished check supersedes any earlier startup or image warning.
        workspace.save(db, "stage:" + job["id"], "checking_completion")
    elif (hint := job.get("waiting")) and hint != "waiting_for_pod":
        workspace.save(db, "stage:" + job["id"], hint)


def confirm_cluster_result(workspace, runtime, job, item, before_delete):
    """Recheck evidence from both cleanup reads, including across retries."""
    condition = kube_objects.job_condition(item)
    details = {**job, "note": ""}
    if condition and condition["type"] != "Complete":
        reason = failed_start(details) or (
            job_timeout(details) if condition.get("reason") == "DeadlineExceeded" else "job_failed"
        )
    elif (
        before_delete and not condition and job["target"] == "succeeded" and job.get("exit_record")
    ):
        # A Pod can be replaced while the controller is still publishing the result.
        if runtime.check_steps(details, item) != "failed":
            return
        reason = details.get("failure", "job_failed")
    else:
        return
    with workspace.db() as db:
        key = "cause:" + job["id"]
        previous = workspace.setting(db, key, job.get("note"))
        # Cleanup can refine a generic failure but must not erase a specific cause.
        if job["target"] == "failed" and previous not in {
            "",
            "job_failed",
            "lease_expired_or_runtime_missing",
            "job_deadline_exceeded",
        }:
            return
        if previous == "job_deadline_exceeded" and reason == "job_failed":
            return
        changed = db.execute(
            "UPDATE jobs SET target='failed',note=? "
            "WHERE id=? AND target IN ('succeeded','failed')",
            (reason, job["id"]),
        )
        if changed.rowcount:
            workspace.save(db, key, reason)
            job["target"] = "failed"
            job["note"] = reason


def reconcile(workspace, runtime, row):
    job = entry(row)
    identity = job["id"]
    target = job["target"]
    try:
        config = json.loads(row["config"])
        if config.get("_colima_id"):
            with workspace.db(write=False) as db:
                vm = workspace.setting(db, "policy", {}).get("_colima")
            try:
                colima_probe.check(vm and vm["id"] == config["_colima_id"])
                colima_probe.verify(vm)
            except colima_probe.ERRORS:
                if config["backend"] == "k3s" and getattr(runtime, "forwards", None):
                    kube_forward.stop(runtime, identity)
                raise
        deadline = (
            job["started"] + config["seconds"]
            if not target and not config.get("keep_running") and job["started"] is not None
            else None
        )
        expired = deadline is not None and time.time() >= deadline
        if expired and config["kind"] == "service":
            with workspace.db() as db:
                target = "stopped"
                db.execute(
                    "UPDATE jobs SET state='cleaning',target=COALESCE(target,?),"
                    "note='lease_expired_or_runtime_missing' WHERE id=?",
                    (target, identity),
                )
                target = db.execute("SELECT target FROM jobs WHERE id=?", (identity,)).fetchone()[0]
        with workspace.db(write=False) as db:
            job["measure_outcome"] = workspace.setting(db, "policy", {}).get("observability", False)
            if proof := workspace.setting(db, "ddisk:" + identity):
                job["disk_proof"] = proof
            job["resource_ids"] = workspace.setting(db, "kuids:" + identity, {})
            if config["backend"] == "k3s":
                job["claim_ids"] = workspace.setting(db, "claim:" + identity, {})
                if config.get("steps"):
                    job["exit_record"] = workspace.setting(db, "ended:" + identity)
                    job["step_hint"] = workspace.setting(db, "stage:" + identity)
                    if target in {"succeeded", "failed"}:
                        job["confirm_job"] = lambda item, initial: confirm_cluster_result(
                            workspace, runtime, job, item, initial
                        )
        job["pin_uid"] = lambda *args: persist_recovered_uid(workspace, identity, *args)
        if config["backend"] == "compose" and config.get("steps"):
            job["before_step"] = lambda name: before_step(workspace, job, name)
        if target:
            runtime.stop(job)
            with workspace.db() as db:
                workspace.save(
                    db, "clean:" + identity, "preserved" if job.get("preserved") else "released"
                )
                if job.get("preserved") and config["backend"] == "k3s" and config.get("steps"):
                    db.execute(
                        "UPDATE jobs SET target='failed',note='kubernetes_resource_changed' "
                        "WHERE id=? AND target='succeeded'",
                        (identity,),
                    )
                db.execute(
                    "UPDATE jobs SET state=target,finished=?,"
                    "note=CASE WHEN ? AND (target<>'failed' OR note='') "
                    "THEN 'kubernetes_resource_changed' "
                    "WHEN note IN ('stop_requested', 'cleanup_retry',"
                    " 'resource_ownership_unconfirmed',"
                    "'kubeconfig_changed') THEN ? ELSE note END WHERE id=?",
                    (
                        time.time(),
                        bool(job.get("preserved")),
                        workspace.setting(db, "cause:" + identity, ""),
                        identity,
                    ),
                )
            return
        if config.get("database_client"):
            try:
                workspace_databases.validate(workspace, job, runtime)
            except (OSError, subprocess.SubprocessError, KubeConfigChanged, json.JSONDecodeError):
                raise
            except (RpcError, *RUNTIME_ERRORS):
                with workspace.db() as db:
                    db.execute(
                        "UPDATE jobs SET state='cleaning',target='stopped',"
                        "note='database_lease_ended' WHERE id=?",
                        (identity,),
                    )
                return
        if job["preset"].get("_env_ref"):
            try:
                ref = environment.workspace_ref(
                    workspace.directory.parent,
                    {"id": row["profile"], "root": row["root"]},
                    row["name"],
                )
            except (RpcError, *RUNTIME_ERRORS):
                ref = None
            if ref and config.get("_grant"):
                try:
                    vault = environment.workspace_vault(
                        workspace.directory.parent, {"id": row["profile"], "root": row["root"]}
                    )
                    with vault.lock:
                        workspace_access.valid(vault, vault.state(), job)
                except (RpcError, *RUNTIME_ERRORS):
                    ref = None
            if ref != job["preset"]["_env_ref"]:
                with workspace.db() as db:
                    db.execute(
                        "UPDATE jobs SET state='cleaning',target='stopped',"
                        "note='credentials_changed' WHERE id=?",
                        (identity,),
                    )
                return
        job["observe_only"] = expired
        try:
            current = runtime.state(job)
        except (RpcError, kube_resources.AdmissionError):
            if not config.get("steps"):
                raise
            current = "failed"
            job["failure"] = "step_start_blocked"
        except RUNTIME_ERRORS:
            if deadline is None or time.time() < deadline:
                raise
            current = "missing"
        if deadline is not None and time.time() >= deadline:
            if current in {"running", "starting"} and job.get("observed_terminal"):
                current = job["observed_terminal"]
            if current != "failed" and not (
                current == "succeeded" and finished_in_time(job, deadline)
            ):
                if failure := failed_start(job):
                    current = "failed"
                    job["failure"] = failure
                elif (
                    current != "missing"
                    and job["preset"]["backend"] == "k3s"
                    and config.get("steps")
                ):
                    current = "failed"
                    job["failure"] = job_timeout(job)
                else:
                    current = "missing"
        if current == "running":
            if any(
                u.get("host_port") == "auto"
                or (u.get("host_port") and (config["backend"] == "k3s" or config.get("_colima_id")))
                for u in config["components"].values()
            ):
                ports = runtime.ports(job)
                if config.get("_colima_id") and config["backend"] == "compose":
                    colima_probe.forwarded(vm, set(ports.values()))
                if ports != config.get("_ports"):
                    config["_ports"] = ports
                    with workspace.db() as db:
                        db.execute(
                            "UPDATE jobs SET config=? WHERE id=?", (json.dumps(config), identity)
                        )
            with suppress(*RUNTIME_ERRORS):
                workspace_metrics.capture(workspace, runtime, job)
        if current == "missing":
            current = (
                "stopped"
                if job["preset"]["kind"] == "service" and job["state"] == "running"
                else "failed"
            )
            note = "lease_expired_or_runtime_missing"
        else:
            note = job.get("failure", "")
        if current in {"succeeded", "failed", "stopped"}:
            log = None
            with suppress(*RUNTIME_ERRORS):
                if not any(
                    config.get(k)
                    for k in ("database", "_env_ref", "database_client", "_script_digest")
                ):
                    log = runtime.logs(job)[-8192:]
            with workspace.db() as db:
                record_cluster_progress(workspace, db, job)
                db.execute(
                    "UPDATE jobs SET state='cleaning',target=?,note=?,log=? "
                    "WHERE id=? AND target IS NULL",
                    (current, note, log, identity),
                )
        else:
            with workspace.db() as db:
                workspace.save(db, "check:" + identity, time.time())
                record_cluster_progress(workspace, db, job)
                db.execute(
                    "UPDATE jobs SET state=?,note=? WHERE id=? AND target IS NULL",
                    (
                        current,
                        job.get("waiting", "waiting_for_readiness")
                        if current == "starting"
                        else "",
                        identity,
                    ),
                )
    except RUNTIME_ERRORS as exc:
        note = "cleanup_retry" if target else "runtime_unavailable"
        if isinstance(exc, colima_probe.Unavailable) and not target:
            note = exc.reason
        if isinstance(exc, KubeConfigChanged):
            note = "kubeconfig_changed"
        if isinstance(exc, kube_objects.UnconfirmedOwnership):
            note = "resource_ownership_unconfirmed"
        with workspace.db() as db:
            if (
                target
                and row["note"]
                not in (
                    "stop_requested",
                    "cleanup_retry",
                    "resource_ownership_unconfirmed",
                    "kubeconfig_changed",
                )
                and workspace.setting(db, "cause:" + identity) is None
            ):
                workspace.save(db, "cause:" + identity, row["note"])
            db.execute("UPDATE jobs SET note=? WHERE id=?", (note, identity))


def prune_history(db):
    db.execute("DELETE FROM jobs WHERE finished < ?", (time.time() - 7 * 86400,))
    db.execute(
        "DELETE FROM jobs WHERE id IN (SELECT id FROM jobs WHERE finished IS NOT NULL "
        "ORDER BY finished DESC LIMIT -1 OFFSET 512)"
    )
    db.execute("DELETE FROM reuses WHERE job NOT IN (SELECT id FROM jobs)")
    db.execute(
        "DELETE FROM setting WHERE (key LIKE 'stats:%' OR key LIKE "
        "'lease:%' OR key LIKE 'agent:%' OR key LIKE 'check:%' OR key LIKE 'donce:%' "
        "OR key LIKE 'ddisk:%' OR key LIKE 'after:%' "
        "OR key LIKE 'owner:%' OR key LIKE 'start:%' OR key LIKE 'claim:%' OR key LIKE 'kuids:%' "
        "OR key LIKE 'retry:%' OR key LIKE 'clean:%' OR key LIKE 'cause:%' OR key LIKE 'phase:%' "
        "OR key LIKE 'ended:%' OR key LIKE 'stage:%' OR key LIKE 'queue:%') "
        "AND substr(key,7) NOT IN (SELECT id FROM jobs)"
    )


def admission_sample(workspace, db, sample, policy):
    """Publish the same sample used for admission, including a standalone reservation."""
    prior = workspace.setting(db, "capacity", {})
    if vm := policy.get("_colima"):
        observed = prior.get("sampled_at", 0)
        if sample.get("sampled_at", 0) < observed <= time.time():
            # An older callback must never lower the last verified observation time.
            return {**sample, "error": "colima_capacity_unknown"}
        if not sample.get("error") and not colima_probe.current(sample, vm, prior):
            sample = {
                **sample,
                "error": "colima_capacity_unknown",
                "sampled_at": min(time.time(), sample.get("sampled_at", 0)),
            }
    elif sample["sampled_at"] < prior.get("sampled_at", 0) <= time.time():
        sample = prior
    if "_memory_usage" in sample and not policy.get("observability"):
        sample = sample.copy()
        sample.pop("_memory_usage")
    sample = disk.refresh(db, policy, sample)
    if issue := workspace_footprint.guard(workspace, policy):
        sample = {**sample, "error": issue}
    if prior != sample:
        workspace.save(db, "capacity", sample)
    return sample


def tick(workspace, runtime, sample):
    with workspace.db() as db:
        policy = workspace.setting(db, "policy", DEFAULTS)
        sample = admission_sample(workspace, db, sample, policy)
        workspace_disk_watch.respond(workspace, db, policy, sample)
        db.execute(
            "UPDATE jobs SET state='failed',note='queue_expired',finished=? "
            "WHERE state='queued' AND created<?",
            (time.time(), time.time() - workspace.setting(db, "policy", DEFAULTS)["queue_seconds"]),
        )
        prune_history(db)
        identities = Projects(workspace.directory.parent).registrations()
        registered = {k: v[0] for k, v in identities.items()}
        for row in db.execute("SELECT * FROM jobs WHERE finished IS NULL").fetchall():
            config = json.loads(row["config"])
            if (
                not row["target"]
                and config.get("checkout_id")
                and not checkout_matches(config, row["root"])
            ):
                finish_lease(db, row)
                db.execute("UPDATE jobs SET note='checkout_changed' WHERE id=?", (row["id"],))
                continue
            workspace_sessions.reap(workspace, db, row, registered)
            leases = workspace.setting(db, "lease:" + row["id"])
            if leases is None:
                continue
            approved = db.execute(
                "SELECT config FROM presets WHERE profile=? AND root=? AND name=?",
                (row["profile"], row["root"], row["name"]),
            ).fetchone()
            shared_config = (
                json.loads(row["config"])
                if approved and original(row) == approved["config"]
                else {}
            )
            if not shared_owner(shared_config, row, identities):
                shared_config = {}
            valid = {
                k: v
                for k, v in leases.items()
                if shared_with(shared_config, k.split(":")[0], identities) and v > time.time()
            }
            if not workspace.setting(db, "policy", {}).get("infrastructure"):
                valid = {}
            if valid != leases:
                workspace.save(db, "lease:" + row["id"], valid)
            if (
                registered.get(row["profile"]) != row["root"]
                or not workspace.setting(db, "policy", {}).get("infrastructure")
                or not any(v > time.time() for v in valid.values())
            ):
                finish_lease(db, row)
        rows = db.execute(
            "SELECT * FROM jobs WHERE state IN ('starting','running','cleaning')"
        ).fetchall()
    projects = {
        project["id"]: project["root"] for project in Projects(workspace.directory.parent).list()
    }
    # Health checks and launches use separate bounded executors. An unreachable runtime
    # cannot hold up admission while another project still fits the reserved host budget.
    with (
        ThreadPoolExecutor(max_workers=4) as health,
        ThreadPoolExecutor(max_workers=2) as launches,
    ):
        checks = [health.submit(reconcile, workspace, runtime, row) for row in rows]
        # Refresh Compose port assignments before starting fixed-port jobs.
        dynamic_ports = any(
            u.get("host_port") == "auto"
            for row in rows
            for u in json.loads(row["config"])["components"].values()
        )
        work = reserve_launches(workspace, sample, projects, 2, defer_fixed=dynamic_ports)
        running = [launches.submit(launch, workspace, runtime, job) for job in work]
        for check in checks:
            check.result()
        if len(work) < 2:
            for job in reserve_launches(workspace, sample, projects, 2 - len(work)):
                running.append(launches.submit(launch, workspace, runtime, job))
        for start in running:
            start.result()
    with workspace.db(write=False) as db:
        if disk.obsolete(db, sample):
            return bool(db.execute("SELECT 1 FROM jobs WHERE state='queued' LIMIT 1").fetchone())
    if len(running) == 2:
        with workspace.db() as db:
            if not db.execute("SELECT 1 FROM jobs WHERE state='queued' LIMIT 1").fetchone():
                return False
            policy = workspace.setting(db, "policy", DEFAULTS)
            sample = admission_sample(workspace, db, sample, policy)
            candidate(db, policy, sample, projects, inspect_only=True)
            return bool(
                db.execute(
                    "SELECT 1 FROM jobs WHERE state='queued' AND note='awaiting_dispatch' LIMIT 1"
                ).fetchone()
            )
    return False


def reserve_launches(workspace, sample, projects, limit, *, defer_fixed=False):
    ready = []
    with workspace.db() as db:
        policy = workspace.setting(db, "policy", DEFAULTS)
        if policy.get("_colima") and workspace_colima.blocked(workspace, db):
            return []
        sample = admission_sample(workspace, db, sample, policy)
        for _ in range(limit):
            job = candidate(db, policy, sample, projects, defer_fixed=defer_fixed)
            if not job:
                break
            ready.append(job)
    return ready


def delegated_database_allowed(workspace, project, initiator):
    for scope in (project, initiator) if project["id"] != initiator["id"] else (project,):
        vault = environment.workspace_vault(workspace.directory.parent, scope)
        if execution.allowed(vault.hub.state_dir) == "manual":
            return False
    return True


@contextmanager
def preflight_disk(workspace, job):
    """Probe outside the lock, then read the reservation and its observation together."""
    if "disk_proof" not in job:
        with workspace.db(write=False) as db:
            yield db, None
        return
    with workspace.db(write=False) as db:
        current = workspace.setting(db, "policy", DEFAULTS)
    verify_capacity = bool(current.get("_colima")) and not (
        job.get("creation_started") or job.get("admitted")
    )
    # Concurrent workers can finish probes out of order. Never retry a create command.
    for _ in range(3):
        try:
            if verify_capacity:
                evidence = workspace_pressure.observe(workspace, current, host_sample)
            else:
                evidence = {"_disks": workspace_disks.probe(workspace.directory, current)}
            with workspace.db() as db:
                if disk.signature(workspace.setting(db, "policy", DEFAULTS)) != disk.signature(
                    current
                ):
                    issue = "disk_location_changed"
                elif verify_capacity:
                    evidence = admission_sample(workspace, db, evidence, current)
                    issue = evidence.get("error")
                # Coarse clocks can assign the same timestamp to conflicting probes.
                elif disk.obsolete(db, evidence, include_ties=True):
                    if not disk.equivalent(db, current, evidence["_disks"]):
                        continue
                    issue = None
                else:
                    # Commit pressure before a wait or rejection can roll back the hold.
                    issue = disk.refresh(db, current, evidence).get("error")
        except RUNTIME_ERRORS:
            raise kube_resources.AdmissionError("disk_measurement_pending") from None
        if issue:
            raise kube_resources.AdmissionError(issue)
        with workspace.db(write=False) as db:
            if not disk.equivalent(db, current, evidence["_disks"]):
                continue
            yield db, evidence["_disks"]
            return
    raise kube_resources.AdmissionError("disk_measurement_pending")


def check_colima_reservation(workspace, db, policy, active, allocations, job):
    latest = workspace.setting(db, "capacity", {})
    kube_resources.require(
        not workspace_colima.blocked(workspace, db)
        and not latest.get("error")
        and not (policy.get("pressure_guard") and latest.get("pressure_reason"))
        and colima_probe.current(latest, policy["_colima"]),
        "colima_capacity_unknown",
    )
    others = [r for r in active if r["id"] != job["id"]]
    spent = [a for r, a in zip(active, allocations, strict=True) if r["id"] != job["id"]]
    requested = resources(effective(job["preset"]))
    for key in ("memory_mib", "cpu_millicores"):
        room = headroom(policy, latest, spent, key, others)
        kube_resources.require(
            room is not None and room >= requested[key], "colima_" + key + "_budget"
        )


def before_create(workspace, job):
    """Revalidate after cluster admission and again after reading ephemeral inputs."""
    cfg = job["preset"]
    project = {"root": job["root"], "id": job["profile"]}
    vault = environment.workspace_vault(workspace.directory.parent, project)
    execution.allowed(vault.hub.state_dir)
    if cfg.get("_delegated_db"):
        initiator = Projects(workspace.directory.parent).get(cfg["_delegated_db"])
        kube_resources.require(
            delegated_database_allowed(workspace, project, initiator), "manual_database"
        )
    with preflight_disk(workspace, job) as (db, disk_evidence):
        record = workspace.find(db, project, job["id"])
        policy = workspace.setting(db, "policy", DEFAULTS)
        workspace_colima.validate_preset(policy.get("_colima"), cfg, job["root"])
        grant = disk.granted_job(db, record, policy)
        present = db.execute(
            "SELECT config FROM presets WHERE profile=? AND root=? AND name=?",
            (job["profile"], job["root"], job["name"]),
        ).fetchone()
        active = disk.residents(db)
        allocations = [resources(effective(json.loads(r["config"]))) for r in active]
        if policy.get("_colima") and not (job.get("creation_started") or job.get("admitted")):
            check_colima_reservation(workspace, db, policy, active, allocations, job)
        kube_resources.require(grant is not False, "disk_approval_expired")
        reserved = sum(alloc["disk_mib"] for alloc in allocations)
        kube_resources.require(
            not policy.get("require_disk_quota")
            and reserved <= disk.ceiling(policy, grant)
            and disk.project_reserved(active, allocations, job["profile"])
            <= disk.project_limit(policy, grant),
            "disk_limit_exceeded",
        )
        if issue := workspace_footprint.guard(workspace, policy):
            raise kube_resources.AdmissionError(issue)
        if disk_evidence:
            issue = disk.recheck(
                job["disk_proof"],
                policy,
                disk_evidence,
                reserved,
                job["root"],
                held=workspace.setting(db, "disk_pressure", False),
            )
            kube_resources.require(not issue, issue or "disk_measurement_pending")
            if uses_project_disk(cfg):
                try:
                    spare = project_disk_available(
                        job["root"], active, allocations, policy["disk_reserve"], measured=True
                    )
                except OSError:
                    kube_resources.require(False, "project_disk_unknown")
                else:
                    kube_resources.require(spare >= 0, "project_disk_budget")
        kube_resources.require(
            workspace_slots.within_limit(policy, active, job["profile"])
            and all(
                sum(alloc[k] for alloc in allocations) <= policy[k]
                for k in resources(cfg)
                if k != "disk_mib"
            )
            and record["state"] == "starting"
            and not record["target"]
            and present
            and present[0] == original(record)
            and cfg.get("project_registration", vault.hub.registration) == vault.hub.registration
            and (
                not cfg.get("checkout_id") or cfg["checkout_id"] == worktrees.identity(job["root"])
            )
            and allowed(cfg, policy)
            and not policy["pause_new"]
            and time.time() < record["started"] + cfg["seconds"],
            "policy_changed",
        )
        for kind in ("lease:", "agent:"):
            holders = workspace.setting(db, kind + job["id"])
            if holders is not None:
                kube_resources.require(
                    any(t > time.time() for t in holders.values()), "lease_expired"
                )
        if cfg.get("database_client"):
            workspace_databases.provider(workspace, db, project, cfg, cfg["_holder"])
        if cfg.get("database"):
            identities = Projects(workspace.directory.parent).registrations()
            kube_resources.require(
                cfg.get("provider_registration") == vault.hub.registration
                and all(shared_with(cfg, peer, identities) for peer in cfg["peers"]),
                "registration_changed",
            )
    if cfg.get("_env_ref"):
        kube_resources.require(
            environment.workspace_ref(workspace.directory.parent, project, job["name"])
            == cfg["_env_ref"],
            "credentials_changed",
        )
        with vault.lock:
            workspace_access.valid(vault, vault.state(), job, starting=True)


def checkout_matches(config, root):
    try:
        return config["checkout_id"] == worktrees.identity(root)
    except (OSError, ValueError, RuntimeError, RpcError):
        return False


def launch(workspace, runtime, work):
    with workspace.db() as db:
        row = db.execute("SELECT * FROM jobs WHERE id=?", (work["id"],)).fetchone()
        if not row or row["state"] != "starting" or row["target"]:
            return
        current = db.execute(
            "SELECT config FROM presets WHERE profile=? AND root=? AND name=?",
            (row["profile"], row["root"], row["name"]),
        ).fetchone()
        policy = workspace.setting(db, "policy", DEFAULTS)
        registrations = Projects(workspace.directory.parent).registrations()
        cfg = work["preset"]
        reg = registrations.get(row["profile"])
        if (
            not reg
            or reg[0] != row["root"]
            or cfg.get("project_registration", reg[1]) != reg[1]
            or (cfg.get("checkout_id") and not checkout_matches(cfg, work["root"]))
            or (
                cfg.get("database")
                and (
                    reg[1] != cfg.get("provider_registration")
                    or any(not shared_with(cfg, p, registrations) for p in cfg["peers"])
                )
            )
            or (
                cfg.get("backend") == "k3s"
                and cfg.get("namespace_owner")
                != kube_guard.identity({"id": row["profile"], "root": row["root"]}, reg[1])
            )
        ):
            db.execute(
                "UPDATE jobs SET state='cancelled',finished=?,"
                "note='registration_changed' WHERE id=?",
                (time.time(), work["id"]),
            )
            return
        if (
            not current
            or current["config"] != original(row)
            or not allowed(work["preset"], policy)
            or policy.get("pause_new")
        ):
            db.execute(
                "UPDATE jobs SET state='cancelled',finished=?,note='policy_changed' WHERE id=?",
                (time.time(), work["id"]),
            )
            return
    try:
        vault = environment.workspace_vault(
            workspace.directory.parent, {"id": row["profile"], "root": row["root"]}
        )
        execution.allowed(vault.hub.state_dir)
        options = {}
        if isinstance(runtime, Runtime):
            options["verify"] = lambda: before_create(workspace, work)
            if cfg["backend"] == "k3s":

                def remember_claim(name, uid):
                    with workspace.db() as db:
                        key = "claim:" + work["id"]
                        known = workspace.setting(db, key, {})
                        if (
                            name in known
                            and known[name] != uid
                            and not (isinstance(known[name], dict) and isinstance(uid, str))
                        ):
                            raise ValueError("PVC identity changed")
                        workspace.save(db, key, {**known, name: uid})

                work["record_claim"] = remember_claim

            def record_objects(uids):
                with workspace.db() as db:
                    workspace.save(db, "kuids:" + work["id"], uids)

            work["record_objects"] = record_objects
        if work["preset"].get("_env_ref"):
            options["secrets"] = lambda: environment.workspace_values(
                workspace.directory.parent, work
            )
        elif work["preset"].get("database_client"):
            options["secrets"] = lambda: workspace_databases.client_values(workspace, work, runtime)
        elif work["preset"].get("_script_digest"):
            options["secrets"] = lambda: workspace_inputs.take(workspace, work)
        runtime.start(work, **options)
    except (RpcError, *RUNTIME_ERRORS) as exc:
        reason = exc.reason if isinstance(exc, kube_resources.AdmissionError) else "launch_failed"
        if isinstance(exc, HostPortInUse):
            reason = "host_port_in_use"
        if step := work.get("starting_step"):
            reason = "step_start_failed:" + step
        with workspace.db() as db:
            if (
                not work.get("admitted")
                and isinstance(exc, kube_resources.AdmissionError)
                and (
                    (
                        cfg["backend"] == "k3s"
                        and reason in kube_resources.RETRYABLE
                        and not workspace.setting(db, "kuids:" + work["id"])
                    )
                    or (
                        reason in disk.RETRYABLE
                        and "disk_proof" in work
                        and not work.get("creation_started")
                    )
                )
            ):
                fresh = json.loads(row["config"])
                fresh.pop("_quick_slot", None)
                changed = db.execute(
                    "UPDATE jobs SET state='queued', started=NULL, note=?, config=? "
                    "WHERE id=? AND state='starting' AND target IS NULL",
                    (reason, json.dumps(fresh), work["id"]),
                )
                if changed.rowcount:
                    if reason in disk.RETRYABLE:
                        if cfg["backend"] == "k3s":
                            db.execute("DELETE FROM setting WHERE key=?", ("kuids:" + work["id"],))
                        workspace.save(db, "disk_released_at", time.time())
                        db.execute("DELETE FROM setting WHERE key=?", ("ddisk:" + work["id"],))
                    workspace.save(db, "retry:" + work["id"], time.time() + 5)
                    return
            if work.get("admitted") or (
                not isinstance(exc, (HostPortInUse, kube_resources.AdmissionError))
                and (cfg["backend"] != "k3s" or not isinstance(runtime, Runtime))
            ):
                db.execute(
                    "UPDATE jobs SET state='cleaning',"
                    "target=COALESCE(target,'failed'),note=? WHERE id=?",
                    (reason, work["id"]),
                )
            else:
                db.execute(
                    "UPDATE jobs SET state=COALESCE(target,'failed'),finished=?,"
                    "note=CASE WHEN target IS NULL THEN ? WHEN "
                    "note='stop_requested' THEN '' ELSE note END "
                    "WHERE id=? AND finished IS NULL AND state IN ('starting','cleaning')",
                    (time.time(), reason, work["id"]),
                )


def worker(workspace, once=False, idle_exit=False):
    if sys.platform == "darwin":
        if not workspace.path.is_file():
            fail(workspace_colima.WAIT["colima_not_configured"])
        with workspace.db(write=False) as db:
            if not workspace.setting(db, "policy", {}).get("_colima"):
                fail(workspace_colima.WAIT["colima_not_configured"])
    elif not sys.platform.startswith("linux"):
        fail("Linux·WSL 또는 Colima를 연결한 macOS에서 작업 관리자를 실행하세요.")
    runtime = Runtime()
    with CredentialLock(workspace.directory / "worker.lock"):
        try:
            _run_worker(workspace, runtime, once, idle_exit)
        except BaseException:
            with workspace.db() as db:
                workspace.save(db, "worker_seen", 0)
            raise
        finally:
            with workspace.db() as db:
                for identity, _ in runtime.forwards:
                    workspace.save(db, "check:" + identity, 0)
            runtime.close()


def _run_worker(workspace, runtime, once, idle_exit):
    with workspace_wakeup.listener(workspace, once) as pause:
        _dispatch(workspace, runtime, once, idle_exit, pause)


def _dispatch(workspace, runtime, once, idle_exit, pause):
    from joongi_hub import workspace_retention as retention

    cached = None
    sampled_policy = None
    while True:
        cpu_start = time.process_time()
        with workspace.db() as db:
            policy = workspace.setting(db, "policy", DEFAULTS)
            has_jobs = bool(
                db.execute("SELECT 1 FROM jobs WHERE finished IS NULL LIMIT 1").fetchone()
            )
            last = workspace.setting(db, "maintenance", {}).get("checked_at", 0)
            interrupted = bool(workspace.setting(db, "cache_in_progress"))
            maintenance = (
                not interrupted
                and retention.auto_enabled(workspace, db, policy)
                and time.time() - last > 3600
                and retention.eligible(db)
            )
            if not has_jobs:
                prune_history(db)
            retiring = idle_exit and not has_jobs and not maintenance and not interrupted
            retire_vm = (
                not has_jobs
                and policy.get("_colima", {}).get("managed")
                and workspace.setting(db, "colima_used") == policy["_colima"]["id"]
            )
            if cached and (
                disk.obsolete(db, cached)
                or workspace_scheduling.released_since(
                    db, workspace_scheduling.held(db), cached["sampled_at"]
                )
            ):
                cached = None
            workspace.save(
                db, "worker_seen", 0 if once or (retiring and not retire_vm) else time.time()
            )
        if retire_vm:
            workspace_colima.release(workspace, policy)
            cached = None
            if retiring:
                with workspace.db() as db:
                    if db.execute("SELECT 1 FROM jobs WHERE finished IS NULL LIMIT 1").fetchone():
                        continue
                    workspace.save(db, "worker_seen", 0)
        if retiring:
            return
        if interrupted:
            retention.recover(workspace)
        if has_jobs or once:
            try:
                if has_jobs and (issue := workspace_colima.wake(workspace, policy)):
                    sample = {"sampled_at": time.time(), "error": issue, "gpu": "unknown"}
                    cached = None
                elif (
                    cached
                    and policy == sampled_policy
                    and 0 <= time.time() - cached["sampled_at"] < 5
                ):
                    sample = cached
                else:
                    sample = workspace_pressure.observe(workspace, policy, host_sample)
                    if "_disks" in sample:
                        sample["_disk_policy"] = disk.signature(policy)
                    cached = sample
                    sampled_policy = policy
            except RUNTIME_ERRORS:
                sample = {
                    "sampled_at": time.time(),
                    "error": "capacity_unknown",
                    "gpu": "unknown",
                }
            follow_up = tick(workspace, runtime, sample)
            if has_jobs:
                workspace_colima.release(workspace, policy)
            if policy.get("observability"):
                with workspace.db() as db:
                    if workspace.setting(db, "policy", {}).get("observability"):
                        workspace.save(
                            db,
                            "queue_worker",
                            {"worker_cpu_ms": round((time.process_time() - cpu_start) * 1000, 2)},
                        )
        else:
            follow_up = False
        if maintenance:
            with suppress(RpcError, OSError, sqlite3.Error):
                retention.execute(workspace, runtime)
            cached = None
        if once:
            return
        pause(0.1 if follow_up else (5 if has_jobs else 10))


def register(subparsers, state_dir):
    parser = subparsers.add_parser(
        "workspace", help="Manage approved local development environments and jobs"
    )
    parser.add_argument("--state-dir", type=Path, default=state_dir)
    operations = parser.add_subparsers(dest="operation", required=True)
    workspace_colima.register(operations)
    register_project = operations.add_parser(
        "register", help="Register a new project or worktree without shared skills, servers or keys"
    )
    register_project.add_argument("project")
    register_project.add_argument("root", type=Path)
    capacity = operations.add_parser("capacity")
    capacity.add_argument("--project")
    capacity.add_argument(
        "--storage", help='Read-only storage query as JSON, e.g. {"requested_mib":128}'
    )
    submit = operations.add_parser(
        "submit", help="Queue one reviewed preset. Use capacity to get revision."
    )
    submit.add_argument("project")
    submit.add_argument("preset")
    submit.add_argument("--revision", required=True)
    submit.add_argument("--request-id", required=True)
    submit.add_argument(
        "--additional-after", help="Latest active job ID for an explicit extra check"
    )
    submit.add_argument("--reason", default="")
    submit.add_argument("--wait-seconds", default=0, type=int)
    submit.add_argument("--cpu-millicores", type=int)
    submit.add_argument("--memory-mib", type=int)
    lease = operations.add_parser("lease")
    lease.add_argument("project")
    lease.add_argument("action", choices=["acquire", "release"])
    lease.add_argument("service")
    lease.add_argument("--revision", required=True)
    configure = operations.add_parser("configure")
    configure.add_argument("project")
    configure.add_argument("file", type=Path)
    operations.add_parser("policy").add_argument("file", type=Path)
    status = operations.add_parser("status")
    status.add_argument("--project")
    status.add_argument("--id")
    operations.add_parser("volumes").add_argument("--project", required=True)
    preview = operations.add_parser("preview")
    preview.add_argument("project")
    preview.add_argument("format", choices=("compose", "kubernetes", "helm"))
    preview.add_argument("path")
    claim = operations.add_parser("claim")
    claim.add_argument("project")
    claim.add_argument("preset")
    claim.add_argument("component")
    claim.add_argument("--release-uid")
    claim.add_argument("--revision")
    stop = operations.add_parser("stop")
    stop.add_argument("id")
    stop.add_argument("--if-state", choices=["queued"])
    work = operations.add_parser("worker")
    work.add_argument("--once", action="store_true")
    work.add_argument("--idle-exit", action="store_true", help=argparse.SUPPRESS)


def cli(args):
    state_dir = args.state_dir.expanduser().resolve()
    workspace, projects = Workspace(state_dir), Projects(state_dir)
    try:
        if args.operation == "worker":
            worker(workspace, args.once, args.idle_exit)
            return 0
        if args.operation == "colima":
            print(json.dumps(workspace_colima.cli(workspace, args), ensure_ascii=False))
            return 0
        if args.operation == "register":
            worktrees.ensure_scope({"root": str(args.root.expanduser().resolve())}, cwd=Path.cwd())
        elif getattr(args, "project", None):
            worktrees.ensure_scope(projects.get(args.project), cwd=Path.cwd())
        elif args.operation == "stop" or (args.operation == "status" and args.id):
            with workspace.db(write=False) as db:
                worktrees.ensure_scope(workspace.find(db, None, args.id), cwd=Path.cwd())
        if args.operation == "register":
            response = projects.save_reviewed(
                {"id": args.project, "root": str(args.root.expanduser().resolve())}, None
            )
        elif args.operation in {"submit", "capacity", "lease"}:
            from joongi_hub import workspace_modules

            project = projects.get(args.project) if args.project else None
            if args.operation == "capacity":
                storage = getattr(args, "storage", None)
                query = {}
                if storage is not None:
                    try:
                        query["storage"] = json.loads(storage)
                    except (ValueError, RecursionError):
                        fail("--storage에는 JSON 객체를 입력하세요.")
                response = workspace_modules.invoke(
                    workspace, project, workspace_modules.CAPACITY, query
                )
            elif args.operation == "lease":
                response = workspace_modules.invoke(
                    workspace,
                    project,
                    workspace_modules.LEASE,
                    {
                        "action": args.action,
                        "service": args.service,
                        "revision": args.revision,
                    },
                    actor="cli",
                )
            else:
                limits = {
                    k: getattr(args, k)
                    for k in ("cpu_millicores", "memory_mib")
                    if getattr(args, k) is not None
                }
                response = workspace.invoke(
                    project,
                    NAMES[1],
                    {
                        "preset": args.preset,
                        "revision": args.revision,
                        "request_id": args.request_id,
                        **(
                            {"additional_after": args.additional_after}
                            if getattr(args, "additional_after", None) is not None
                            else {}
                        ),
                        "reason": args.reason,
                        "wait_seconds": args.wait_seconds,
                        **({"limits": limits} if limits else {}),
                    },
                    actor="cli",
                )
        elif args.operation == "configure":
            response = workspace.configure(
                projects.get(args.project), json.loads(load_small(args.file))
            )
        elif args.operation == "claim":
            from joongi_hub.workspace_settings import owner

            project = projects.get(args.project)
            if args.release_uid and not args.revision:
                fail("처음 확인한 revision과 PVC UID를 함께 지정하세요.")
            revision = args.revision or owner(workspace, project)["revision"]
            response = workspace_claims.review(
                workspace,
                project,
                revision,
                {"preset": args.preset, "component": args.component},
                uid=args.release_uid,
            )
        elif args.operation == "preview":
            from joongi_hub.workspace_imports import preview

            response = preview(
                projects.get(args.project), {"format": args.format, "path": args.path}
            )
        elif args.operation == "policy":
            response = workspace.apply_policy(json.loads(load_small(args.file)))
        elif args.operation == "stop":
            response = workspace.stop(
                None, args.id, queued_only=getattr(args, "if_state", None) == "queued"
            )
        elif args.operation == "volumes":
            response = workspace.volumes(projects.get(args.project))
        else:
            response = workspace.status(
                projects.get(args.project) if args.project else None, args.id
            )
        print(json.dumps(response, ensure_ascii=False))
        return 0
    except KeyboardInterrupt:
        return 130
    except RpcError as exc:
        print(exc, file=sys.stderr)
    except (*RUNTIME_ERRORS, sqlite3.Error):
        print("로컬 작업 설정 또는 실행 상태를 읽을 수 없습니다.", file=sys.stderr)
    return 1
