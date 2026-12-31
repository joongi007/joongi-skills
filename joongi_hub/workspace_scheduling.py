"""Queue priority and conservative backfill, independent of the runtime adapter."""

import json
from collections import Counter
from dataclasses import dataclass

from joongi_hub import workspace_slots

OPTIONS = {
    "scheduling": "fair",
    "aging_seconds": 0,
    "pressure_guard": False,
    "shadow": False,
}


def protection_delay(policy):
    if policy.get("scheduling") != "protected":
        return 0
    ttl = policy["queue_seconds"]
    return min(ttl // 2, policy.get("aging_seconds") or min(900, ttl // 4))


def aged(policy, wait_seconds, overtakes):
    delay = protection_delay(policy)
    return bool(
        delay
        and overtakes
        and wait_seconds >= delay
        and (overtakes >= 3 or wait_seconds >= min(2 * delay, policy["queue_seconds"] * 0.8))
    )


def priority(rows, active, policy, retries, progress, now):
    counts = Counter(r["profile"] for r in active)

    def key(row):
        last = retries.get(row["id"], 0)
        if last:
            # Retries follow their own cooldown. A missing node cannot hold host resources.
            return (2 if last > now - 30 else 0, last, row["created"])
        if aged(policy, now - row["created"], progress.get(row["id"], {}).get("overtakes", 0)):
            return (-1, row["created"], row["id"])
        return (1, counts[row["profile"]], row["created"])

    return sorted(rows, key=key)


def connections(preset):
    ports = set(preset.get("_ports", {}).values())
    hosts = set()
    for unit in preset["components"].values():
        if isinstance(unit.get("host_port"), int):
            ports.add(unit["host_port"])
        if "hostname" in unit:
            hosts.add(unit["hostname"])
    return ports, hosts


def conflict(preset, ports, hosts):
    requested, names = connections(preset)
    if ports and any(
        unit.get("host_port") == "auto" and name not in preset.get("_ports", {})
        for name, unit in preset["components"].items()
    ):
        return True
    return not (ports.isdisjoint(requested) and hosts.isdisjoint(names))


@dataclass
class Protection:
    """Keep space after the finite jobs present at protection time have drained."""

    identity: str
    profile: str
    preset: dict
    needs: dict
    draining: list
    residents: list
    configs: list
    remaining: dict
    project_remaining: int
    policy: dict
    healthy: object

    def fits(self, row=None, preset=None, needs=None, slot=None):
        rows = self.residents
        configs = self.configs
        extra = needs["disk_mib"] if row is not None and self.profile == row["profile"] else 0
        if extra + self.needs["disk_mib"] > self.project_remaining:
            return False
        if row is not None:
            if conflict(preset, *connections(self.preset)):
                return False
            rows = [*rows, {"profile": row["profile"], "state": "starting"}]
            configs = [*configs, {**preset, "_quick_slot": slot == "quick"}]
        return all(
            self.needs[k] + (needs[k] if needs else 0) <= self.remaining[k] for k in self.needs
        ) and bool(
            workspace_slots.choose(
                self.policy,
                self.profile,
                self.preset,
                self.needs,
                rows,
                configs,
                healthy=self.healthy,
            )
        )


def protect(
    row, preset, needs, reason, policy, previous, active, configs, totals, available, healthy
):
    if reason not in {
        "concurrency_limit",
        "memory_mib_budget",
        "cpu_millicores_budget",
        "disk_mib_budget",
        "gpu_budget",
        "project_disk_budget",
        "project_disk_unknown",
        "wsl_disk_budget",
    }:
        return None
    if any(available.get(k) is None for k in needs):
        return None
    # Only the original finite cohort may disappear in our projection. No predicted
    # runtime is a promise, and a service may be renewed by another session.
    prior = previous.get("draining") if previous.get("id") == row["id"] else None
    draining, residents, peers = [], [], []
    remaining = available.copy()
    budget = {key: policy[key] for key in remaining}
    project_remaining = policy.get("project_disk_mib") or policy["disk_mib"]
    for member, config, allocation in zip(active, configs, totals, strict=True):
        if (config["kind"] == "job" or member["state"] == "cleaning") and (
            prior is None or member["id"] in prior
        ):
            draining.append(member["id"])
            for key, amount in allocation.items():
                remaining[key] += amount
        else:
            if member["profile"] == row["profile"]:
                project_remaining -= allocation["disk_mib"]
            residents.append(member)
            peers.append(config)
            for key, amount in allocation.items():
                budget[key] -= amount
    if not draining:
        return None
    for key in remaining:
        # A departing job can depress the OS reading as well as hold a reservation.
        # Protect its successor, but lend none of that unproven headroom to backfill.
        if remaining[key] > available[key]:
            remaining[key] = max(remaining[key], needs[key])
        remaining[key] = min(remaining[key], budget[key])
    guard = Protection(
        row["id"],
        row["profile"],
        preset,
        needs,
        draining,
        residents,
        peers,
        remaining,
        project_remaining,
        policy,
        healthy,
    )
    return guard if guard.fits() else None


def held(db):
    state = db.execute("SELECT value FROM setting WHERE key='protected_job'").fetchone()
    return json.loads(state[0]) if state else {}


def released_since(db, previous, sampled_at):
    """A release can change OS headroom before the worker's sample cache expires."""
    return any(
        db.execute(
            "SELECT 1 FROM jobs WHERE id=? AND finished>?", (identity, sampled_at)
        ).fetchone()
        for identity in previous.get("draining", ())
    )


def remember(db, previous, guard):
    if guard:
        current = {"id": guard.identity, "draining": guard.draining}
        if previous != current:
            db.execute(
                "INSERT OR REPLACE INTO setting VALUES('protected_job',?)", (json.dumps(current),)
            )
    elif previous:
        db.execute("DELETE FROM setting WHERE key='protected_job'")


def current_reason(note, policy, capacity):
    """Hide obsolete holds between a policy change and the next worker tick."""
    if policy["pause_new"]:
        return "paused_by_owner"
    if (
        capacity.get("error") == "disk_measurement_pending"
        and capacity.get("disk_on_hold")
        and note == "disk_pressure"
    ):
        return note
    if capacity.get("error"):
        return capacity["error"]
    if policy.get("pressure_guard") and capacity.get("pressure_reason"):
        return capacity["pressure_reason"]
    if (
        note == "paused_by_owner"
        or (note == "waiting_for_protected_job" and not protection_delay(policy))
        or (
            note in {"memory_pressure", "swap_pressure", "io_pressure"}
            and not policy.get("pressure_guard")
        )
    ):
        return "awaiting_worker"
    return note


def next_check(note):
    from joongi_hub.workspace_disk_budget import WAIT

    if note in WAIT:
        return WAIT[note]
    if note == "paused_by_owner":
        return "소유자가 새 작업 실행을 재개하면 확인합니다."
    if note == "waiting_for_protected_job":
        return "오래 기다린 작업이 시작하거나 필요한 자원이 확보되면 확인합니다."
    if note in {"memory_pressure", "swap_pressure", "io_pressure"}:
        return "메모리나 디스크 부하가 낮아지면 다시 확인합니다."
    if note == "gpu_budget":
        return "GPU 사용률이 낮아지거나 GPU 슬롯이 반환되면 확인합니다."
    if note == "gpu_capacity_unknown":
        return "GPU 사용량을 확인할 수 있을 때 다시 판단합니다. 측정 설정을 확인하세요."
    if note.startswith("host_port"):
        return "포트가 반환되면 확인합니다. 고정 포트가 필요 없다면 자동 할당을 검토하세요."
    if note == "concurrency_limit" or note.endswith("_budget"):
        return "작업이 끝나거나 가용 자원이 갱신되면 확인합니다."
    if note in {"awaiting_worker", "worker_sample_stale"}:
        return "작업 관리자가 새로 측정하면 확인합니다. 계속 기다리면 관리자 실행 상태를 보세요."
    if note.startswith(("node_", "quota_", "namespace_")):
        return "k3s 노드와 네임스페이스의 여유를 다시 확인합니다."
    return "작업 관리자가 다음 배정 때 확인합니다."


def adjustment(config, policy):
    """Offer only per-replica reductions that the existing submission API can accept."""
    hint: dict = {
        "execution": "not_started",
        "guidance": "구성별 요구량을 줄이거나 공용 설정에서 소유자에게 상한 조정을 요청하세요.",
    }
    if len(config["components"]) != 1 or any(
        config.get(k) for k in ("adaptive", "peers", "database", "_env_ref")
    ):
        return hint
    unit = next(iter(config["components"].values()))
    copies = unit.get("replicas", 1)
    if (
        unit.get("disk_mib", config["disk_mib"]) * copies + unit.get("pvc_mib", 0)
        > policy["disk_mib"]
        or config.get("gpu", 0) * copies > policy["gpu_slots"]
    ):
        return hint
    limits = dict(config.get("_limits", {}))
    for key, minimum in (("cpu_millicores", 100), ("memory_mib", 64)):
        maximum = policy[key] // copies
        if maximum < max(minimum, unit.get("requests", {}).get(key, 0)):
            return hint
        if maximum < config.get("_limits", {}).get(key, unit[key]):
            limits[key] = maximum
    if limits and limits != config.get("_limits"):
        hint["suggested_limits"] = limits
        hint["guidance"] = (
            "작업이 시작되지 않았습니다. 필요한 최소 자원을 확인한 후 limits로 줄일 수 있습니다. "
            + json.dumps(limits)
        )
    return hint
