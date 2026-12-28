"""Kubernetes resource requests, replica-aware reservations and admission budgets."""

import re
import time
from datetime import datetime
from decimal import ROUND_CEILING, ROUND_FLOOR, Decimal, InvalidOperation

from joongi_hub.errors import RpcError

KEYS = {"cpu_millicores": "cpu", "memory_mib": "memory", "disk_mib": "ephemeral-storage"}
RANGE = {"cpu_millicores": (100, 64000), "memory_mib": (64, 262144), "disk_mib": (16, 2**20)}
UNITS = {
    "": 1,
    "m": Decimal(".001"),
    "u": Decimal(".000001"),
    "n": Decimal(".000000001"),
    **{x: 1000 ** (i + 1) for i, x in enumerate("kMGTPE")},
    **{x + "i": 1024 ** (i + 1) for i, x in enumerate("KMGTPE")},
}


RETRYABLE = frozenset(
    {
        "node_capacity",
        "node_metrics_stale",
        "node_metrics_unknown",
        "namespace_quota",
        "quota_unknown",
    }
)


class AdmissionError(ValueError):
    """Codes are suitable for an owner and never include kubectl output."""

    def __init__(self, reason):
        self.reason = reason
        super().__init__(reason)


def require(condition, reason="cluster_policy_unverified"):
    if not condition:
        raise AdmissionError(reason)


def quantity(value, resource, *, upper=True):
    match = re.fullmatch(r"(\d+(?:\.\d+)?)([a-zA-Z]{0,2})", str(value))
    if not match or match[2] not in UNITS or len(match[1]) > 32:
        raise AdmissionError("unknown_quantity")
    try:
        factor = (
            1000
            if resource == "cpu"
            else 1
            if resource
            in (
                "pods",
                "nvidia.com/gpu",
                "persistentvolumeclaims",
                "services",
                "secrets",
                "count/jobs.batch",
                "count/deployments.apps",
            )
            else Decimal(1) / 1048576
        )
        scaled = Decimal(match[1]) * UNITS[match[2]] * factor
        return int(scaled.to_integral_value(rounding=ROUND_CEILING if upper else ROUND_FLOOR))
    except InvalidOperation:
        raise AdmissionError("unknown_quantity") from None


def normalize(unit, kind, disk):
    from joongi_hub.workspace import identifier, integer, shape

    limits = shape(unit.pop("limits", {}), KEYS)
    if set(limits) & set(unit):
        raise RpcError(-32602, "limits와 같은 이름의 상한을 중복 지정하지 마세요.")
    unit.update(limits)
    requests = shape(unit.get("requests", {}), KEYS)
    for k, (lo, hi) in RANGE.items():
        default = {"cpu_millicores": 500, "memory_mib": 512, "disk_mib": disk}[k]
        unit[k] = integer(unit.get(k, default), lo, hi)
        if k in requests:
            integer(requests[k], 1, unit[k])
    unit["replicas"] = integer(unit.get("replicas", 1), 1, 16 if kind == "service" else 1)
    if (
        "data" not in unit and any(k in unit for k in ("claim", "pvc_mib", "pvc_policy", "pv"))
    ) or ("data" in unit and unit["replicas"] != 1):
        raise RpcError(-32602, "PVC는 복제본이 하나인 서비스의 데이터 경로에 지정하세요.")
    if "data" in unit:
        policy = unit.get("pvc_policy", "existing")
        if policy not in ("existing", "retain", "temporary"):
            raise RpcError(-32602, "PVC 수명은 existing, retain, temporary 중에서 선택하세요.")
        if policy != "existing":
            identifier(unit.get("pv"), r"[a-z0-9][a-z0-9.-]{0,125}")
            integer(unit.get("pvc_mib"), 16, 2**20)
        elif "pv" in unit:
            raise RpcError(-32602, "이미 연결된 PVC의 PV는 직접 지정할 수 없습니다.")
        else:
            integer(unit.get("pvc_mib"), 16, 2**20)


def totals(preset, requests=False):
    result = dict.fromkeys(KEYS, 0)
    result["gpu_slots"] = 0
    for unit in preset["components"].values():
        copies = unit.get("replicas", 1)
        for key in KEYS:
            maximum = unit.get(key, preset["disk_mib"])
            result[key] += copies * (
                unit.get("requests", {}).get(key, maximum) if requests else maximum
            )
        result["gpu_slots"] += copies * preset.get("gpu", 0)
        result["disk_mib"] += unit.get("pvc_mib", 0)
    return result


def requirements(unit, preset):
    limits = {
        name: str(unit.get(key, preset["disk_mib"])) + ("m" if key == "cpu_millicores" else "Mi")
        for key, name in KEYS.items()
    }
    if preset.get("gpu"):
        limits["nvidia.com/gpu"] = "1"
    requests = dict(limits)
    requests.update(
        {
            KEYS[k]: str(v) + ("m" if k == "cpu_millicores" else "Mi")
            for k, v in unit.get("requests", {}).items()
        }
    )
    return {"requests": requests, "limits": limits}


def same_limits(actual, required):
    """Accept equivalent quantities, including 1000m/1 and 1024Mi/1Gi."""
    if not isinstance(actual, dict) or actual.keys() != required.keys():
        return False
    try:
        for field, bounds in required.items():
            values = actual[field]
            if not isinstance(values, dict) or values.keys() != bounds.keys():
                return False
            for key, expected in bounds.items():
                if any(
                    quantity(values[key], key, upper=up) != quantity(expected, key, upper=up)
                    for up in (True, False)
                ):
                    return False
        return True
    except AdmissionError:
        return False


def check_budget(preset, quotas, nodes, metrics, *, claims=(), secret=False):
    # Quotas are admission snapshots. The apiserver and scheduler make the final decision.
    require(len(nodes) == 1, "single_node_required")
    node = nodes[0]
    require(
        not node["spec"].get("unschedulable")
        and any(
            v.get("type") == "Ready" and v.get("status") == "True"
            for v in node["status"]["conditions"]
        ),
        "node_unavailable",
    )
    need = {
        "pods": 1
        if preset.get("steps")
        else sum(u.get("replicas", 1) for u in preset["components"].values()),
        "persistentvolumeclaims": len(claims),
        "requests.storage": sum(claims),
        "services": sum(
            1 for u in preset["components"].values() if "port" in u and preset["kind"] == "service"
        ),
        "secrets": int(secret),
        "count/jobs.batch": int(preset["kind"] == "job"),
        "count/deployments.apps": len(preset["components"]) if preset["kind"] == "service" else 0,
    }
    for kind in ("requests", "limits"):
        planned = totals(preset, requests=kind == "requests")
        planned["disk_mib"] -= sum(u.get("pvc_mib", 0) for u in preset["components"].values())
        for k, name in {**KEYS, "gpu_slots": "nvidia.com/gpu"}.items():
            need[kind + "." + name] = planned[k]
            if kind == "requests":
                need[name] = planned[k]
    capacity = node["status"]["allocatable"]
    require(
        len(metrics) == 1 and metrics[0]["metadata"]["name"] == node["metadata"]["name"],
        "node_metrics_unknown",
    )
    measured = datetime.fromisoformat(metrics[0]["timestamp"].replace("Z", "+00:00")).timestamp()
    require(-1 <= time.time() - measured <= 75, "node_metrics_stale")
    for name in (*KEYS.values(), "pods", "nvidia.com/gpu"):
        used = quantity(metrics[0]["usage"][name], name) if name in ("cpu", "memory") else 0
        limit = quantity(capacity.get(name, 0), name, upper=False)
        require(need[name] <= limit, "node_capacity_exceeded")
        require(used + need[name] <= limit, "node_capacity")
    require(
        any(
            {"requests.cpu", "requests.memory", "limits.cpu", "limits.memory", "pods"}
            <= set(q["spec"]["hard"])
            and not q["spec"].get("scopes")
            and not q["spec"].get("scopeSelector")
            for q in quotas
        ),
        "quota_missing",
    )
    for quota in quotas:
        status = quota.get("status", {})
        require(
            status.get("hard") and quota["spec"]["hard"] == status["hard"] and "used" in status,
            "quota_unknown",
        )
        for name in status["hard"]:
            if not need.get(name):
                continue
            resource = name.split(".", 1)[1] if name.startswith(("requests.", "limits.")) else name
            require(name in status["used"], "quota_unknown")
            require(
                need[name] <= quantity(status["hard"][name], resource, upper=False),
                "namespace_quota_exceeded",
            )
            free = quantity(status["hard"][name], resource, upper=False) - quantity(
                status["used"][name], resource
            )
            require(need[name] <= free, "namespace_quota")
    return need
