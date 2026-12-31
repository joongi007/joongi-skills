"""Small, local admission records on the worker's existing SQLite transaction."""

import json
import time
from collections import defaultdict

from joongi_hub import kube_resources, workspace_metrics, workspace_scheduling

RETAIN_CHANGES = 32
REASONS = kube_resources.RETRYABLE | {
    "awaiting_dispatch",
    "awaiting_worker",
    "capacity_unknown",
    "checkout_changed",
    "concurrency_limit",
    "cpu_millicores_budget",
    "disk_mib_budget",
    "gpu_budget",
    "gpu_capacity_unknown",
    "host_port_reserved",
    "io_pressure",
    "memory_mib_budget",
    "memory_pressure",
    "paused_by_owner",
    "project_disk_budget",
    "project_disk_unknown",
    "swap_pressure",
    "waiting_for_protected_job",
    "windows_capacity_unknown",
    "worker_sample_stale",
    "disk_measurement_pending",
    "disk_location_changed",
    "disk_pressure",
    "wsl_capacity_unknown",
    "wsl_disk_budget",
}


def read(db, key, fallback=None):
    row = db.execute("SELECT value FROM setting WHERE key=?", (key,)).fetchone()
    return json.loads(row[0]) if row else fallback


def save(db, key, value):
    db.execute("INSERT OR REPLACE INTO setting VALUES (?,?)", (key, json.dumps(value)))


def queue_state(db):
    return {
        row[0]: json.loads(row[1])
        for row in db.execute(
            "SELECT id,value FROM jobs JOIN setting ON key='queue:'||id WHERE state='queued'"
        )
    }


def overtake(db, order, picked, progress):
    """Count later reservations once, including when observation is disabled."""
    for row in order:
        if row["created"] >= picked["created"]:
            break
        record = progress.get(row["id"], {})
        record["overtakes"] = record.get("overtakes", 0) + 1
        save(db, "queue:" + row["id"], record)


def asleep():
    # CLOCK_BOOTTIME includes suspend and CLOCK_MONOTONIC does not.
    if not hasattr(time, "CLOCK_BOOTTIME"):
        return 0.0
    try:
        return round(max(0, time.clock_gettime(time.CLOCK_BOOTTIME) - time.monotonic()), 2)
    except OSError:
        return 0.0


def interval(start, end, before, after):
    duration = max(0.0, end - start)
    slept = min(duration, max(0.0, after - before))
    return round(duration - slept, 3), round(slept, 3)


def watch(db):
    """All state writers (including session expiry and cleanup) use this transaction."""
    events = []

    def changed(identity, state, note, created, started, finished):
        events.append((identity, state, note, created, started, finished, time.time()))

    db.create_function("queue_change", 6, changed)
    for action, clause in (
        ("INSERT", ""),
        ("UPDATE OF state,note", "WHEN old.state<>new.state OR old.note<>new.note"),
    ):
        db.execute(
            f"CREATE TEMP TRIGGER track_{action.split()[0]} AFTER {action} ON main.jobs {clause} "
            "BEGIN SELECT queue_change(new.id,new.state,new.note,new.created,new.started,"
            "new.finished); END"
        )
    return events


def record(db, events):
    """Keep live counters only until dispatch, unless the owner requested history."""
    if not events:
        return False
    monitor = read(db, "policy", {}).get("observability", False)
    offset = asleep() if monitor else 0
    signal = False
    for identity, state, note, created, started, finished, at in events:
        signal |= bool(
            finished is not None
            or state == "cleaning"
            and note != "cleanup_retry"
            or state == "queued"
            and note == "awaiting_worker"
        )
        key = "queue:" + identity
        if not monitor:
            if state != "queued":
                db.execute("DELETE FROM setting WHERE key=?", (key,))
            continue
        data = read(db, key, {})
        if "sleep" not in data:
            data.update(sleep=offset, changes=[])
        if state == "queued":
            reason = note if note in REASONS else "other"
            if data.get("eligible") is not None and reason != "awaiting_dispatch":
                end_eligible(data, at, offset)
            if reason == "awaiting_dispatch" and "eligible" not in data:
                data["eligible"] = [at, offset]
            if not data["changes"] or data["changes"][-1][1] != reason:
                data["changes"] = (data["changes"] + [[at, reason]])[-RETAIN_CHANGES:]
            if "reserved" in data:
                data["retries"] = data.get("retries", 0) + 1
                for name in ("reserved", "wait_seconds", "suspended_seconds", "start_sleep"):
                    data.pop(name, None)
        else:
            end_eligible(data, at, offset)
            if "wait_seconds" not in data:
                end = started if started is not None else at
                wait, idle = interval(created, end, data["sleep"], offset)
                data.update(wait_seconds=wait, suspended_seconds=idle)
            if started is not None:
                data.setdefault("reserved", started)
                data.setdefault("start_sleep", offset)
            if state == "running":
                data.setdefault("ready", at)
            if state == "cleaning" or finished is not None:
                data.setdefault("terminal", min(at, finished) if finished is not None else at)
            if finished is not None:
                data["released"] = finished
                if started is not None:
                    duration, idle = interval(started, finished, data["start_sleep"], offset)
                    data["elapsed_seconds"] = duration
                    data["suspended_seconds"] += idle
                stats = read(db, "stats:" + identity, {})
                values = stats.get("points", [])
                data["peak_memory_mib"] = stats.get("peak_memory_mib") or max(
                    (p["memory_mib"] for p in values), default=None
                )
                data["oom"] = bool(data.get("oom") or stats.get("oom")) or any(
                    p.get("oom", 0) > 0 for p in values
                )
        save(db, key, data)
    return signal


def end_eligible(data, at, offset):
    if start := data.pop("eligible", None):
        seconds, _ = interval(start[0], at, start[1], offset)
        data["dispatch_delay_seconds"] = round(data.get("dispatch_delay_seconds", 0) + seconds, 3)


def timeline(data):
    return {
        k: data[k]
        for k in (
            "reserved",
            "ready",
            "terminal",
            "released",
            "wait_seconds",
            "elapsed_seconds",
            "changes",
            "retries",
            "overtakes",
            "suspended_seconds",
            "dispatch_delay_seconds",
            "approval_seconds",
            "peak_memory_mib",
            "oom",
        )
        if k in data
    }


def past(db, project=None, *, deadline=None):
    condition = "AND profile=? AND root=?" if project else ""
    params = (project["id"], project["root"]) if project else ()
    query = (
        "SELECT id,profile,root,name,created,started,finished,state,config,note,value "
        "FROM jobs JOIN setting ON key='queue:'||id WHERE finished>=? "
        + condition
        + " ORDER BY finished DESC LIMIT 512"
    )
    rows = []
    for row in db.execute(query, (time.time() - 604800, *params)):
        if deadline is not None and time.monotonic() > deadline:
            return []
        data = json.loads(row["value"])
        if "released" not in data:
            continue
        job = dict(row)
        job.pop("value")
        job.update(timeline(data))
        rows.append(job)
    return rows


def summary(rows):
    waits = [r["wait_seconds"] for r in rows if r.get("started") is not None]
    return {
        "count": len(rows),
        "wait_seconds": workspace_metrics.distribution(waits) if waits else None,
        "overtakes": sum(r.get("overtakes", 0) for r in rows),
        "expired": sum(r["note"] == "queue_expired" for r in rows),
        "oom": sum(bool(r.get("oom")) for r in rows),
        "elapsed_seconds": round(
            max(r["finished"] for r in rows) - min(r["created"] for r in rows), 2
        ),
    }


def statistics(db, rows):
    if not rows:
        return None
    groups = defaultdict(list)
    for r in rows:
        preset = json.loads(r["config"])
        level = "service" if preset["kind"] == "service" else preset["level"]
        groups[r["profile"], level].append(r)
    worker = read(db, "queue_worker", {})
    return {
        **summary(rows),
        "groups": [
            {"profile": profile, "level": level, **summary(batch)}
            for (profile, level), batch in sorted(groups.items())
        ],
        **worker,
    }


def live(db, row, policy, note, context=None):
    state = read(db, "queue:" + row["id"], {})
    wait = max(0, int(time.time() - row["created"]))
    hint = workspace_scheduling.next_check(note)
    scope = context or {}
    protection = (
        bool(workspace_scheduling.protection_delay(policy))
        and (scope.get("protected_job") if context else workspace_scheduling.held(db).get("id"))
        == row["id"]
    )
    summary = {
        "wait_seconds": wait,
        "overtakes": state.get("overtakes", 0),
        "protected": protection,
        "protect_after_seconds": workspace_scheduling.protection_delay(policy),
        "next_check": hint,
        "available": scope.get("available"),
    }
    if forecast := scope.get("predictions", {}).get(row["id"]):
        summary["forecast"] = forecast
    elif scope.get("worker_inactive"):
        summary["forecast_reason"] = (
            "작업 관리자가 실행 중인지 확인한 뒤 예상 시간을 다시 조회하세요."
        )
    elif policy.get("shadow"):
        summary["forecast_reason"] = (
            "가용량이나 이력이 부족하거나 시작 조건이 불확실합니다. 시작 시각은 알 수 없습니다."
        )
    else:
        summary["forecast_reason"] = (
            "시작 시각은 정해지지 않았습니다. 순서 비교를 켜고 이력이 쌓이면 범위를 표시합니다."
        )
    summary["wait_meaning"] = "wait_seconds는 이미 기다린 시간입니다."
    return summary
