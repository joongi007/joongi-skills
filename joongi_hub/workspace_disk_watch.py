"""Observe shared disk headroom. A device delta is not proof of a job's writes."""

import json
import time

from joongi_hub import workspace_disk_budget as disk

CONFIRM_SECONDS = 5
STOP = "disk_floor_stop"


def disposable(preset):
    return (
        preset["kind"] == "job"
        and len(preset["components"]) == 1
        and not any(
            unit.get("data") or unit.get("replicas", 1) != 1
            for unit in preset["components"].values()
        )
        and not any(
            preset.get(k) for k in ("steps", "database", "database_client", "keep_running", "peers")
        )
    )


def warning(remaining, boundary, reserved):
    if remaining is None or remaining >= reserved:
        return None
    critical = remaining < 0
    return {
        "state": "critical" if critical else "tight",
        "boundary": boundary,
        "floor_deficit_mib": max(0, -remaining),
        "reservation_gap_mib": reserved - remaining,
        "next": (
            "보호 여유 또는 WSL 상한을 넘었습니다. 새 배정을 보류합니다. "
            "실행 중인 작업과 다른 앱의 사용량을 확인하세요."
            if critical
            else "남은 여유보다 기존 예약이 큽니다. 새 배정은 여유가 회복되면 재검토합니다."
        ),
    }


def can_observe(sample):
    # A full metadata store blocks admission but does not invalidate a fresh disk measurement.
    return sample.get("error") in (None, "state_size_limit", "state_size_unknown")


def observe_job(workspace, db, item, sample, policy):
    proof = workspace.setting(db, "ddisk:" + item["id"])
    probe = sample.get("_disks")
    if (
        not proof
        or not probe
        or not can_observe(sample)
        or sample.get("_disk_policy") != proof["policy"]
        or proof["policy"] != disk.signature(policy)
        or proof["devices"] != disk.devices(probe)
        or disk.obsolete(db, sample)
    ):
        return
    initial = proof.get("initial_room_mib")
    remaining, boundary = disk.physical(policy, probe)
    if remaining is None or initial is None:
        return
    drop = initial - remaining
    if remaining < 0 or drop > item["allocation"]["disk_mib"]:
        item["disk_watch"] = {
            "boundary": boundary,
            "floor_deficit_mib": max(0, -remaining),
            "headroom_drop_mib": max(0, drop),
            "message": "시작 이후 공용 저장 공간의 변화입니다. "
            "다른 앱의 사용량도 포함될 수 있습니다.",
        }


def respond(workspace, db, policy, sample):
    """At most one opted-in check per two fresh critical observations. Never stop services."""
    probe = sample.get("_disks")
    if (
        not probe
        or not can_observe(sample)
        or sample.get("_disk_policy") != disk.signature(policy)
        or disk.obsolete(db, sample)
    ):
        db.execute("DELETE FROM setting WHERE key='disk_critical'")
        return
    remaining, boundary = disk.physical(policy, probe)
    if remaining is None or remaining >= 0:
        db.execute("DELETE FROM setting WHERE key='disk_critical'")
        return
    at = probe["sampled_at"]
    now = {
        "devices": disk.devices(probe),
        "boundary": boundary,
        "policy": disk.signature(policy),
        "limiting": disk.limiting_device(probe, boundary)["id"],
    }
    previous = workspace.setting(db, "disk_critical", {})
    first = previous.get("at", 0)
    if (
        not (0 <= at - first <= disk.MAX_AGE and 0 <= time.time() - first <= disk.MAX_AGE)
        or previous.get("scope") != now
        or first <= workspace.setting(db, "disk_released_at", -1)
    ):
        workspace.save(db, "disk_critical", {"at": at, "scope": now})
        return
    if at - first < CONFIRM_SECONDS:
        return
    if db.execute("SELECT 1 FROM jobs WHERE state='cleaning' LIMIT 1").fetchone():
        return
    for row in db.execute(
        "SELECT id,config FROM jobs WHERE state='running' AND target IS NULL "
        "AND started<=? ORDER BY started DESC,id",
        (first,),
    ):
        preset = json.loads(row["config"])
        if not preset.get("stop_on_disk_pressure") or not disposable(preset):
            continue
        proof = workspace.setting(db, "ddisk:" + row["id"])
        if not proof or proof["devices"] != now["devices"] or proof["policy"] != now["policy"]:
            continue
        db.execute(
            "UPDATE jobs SET target='cancelled',state='cleaning',note=? "
            "WHERE id=? AND state='running' AND target IS NULL",
            (STOP, row["id"]),
        )
        workspace.save(db, "cause:" + row["id"], STOP)
        db.execute("DELETE FROM setting WHERE key='disk_critical'")
        break
