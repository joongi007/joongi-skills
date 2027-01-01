"""Disk admission. Measure free blocks after release, never count predicted cleanup."""

import hashlib
import json
import math
import time
from pathlib import Path

from joongi_hub import workspace_queue, workspace_sessions

OPTIONS = {
    "project_disk_mib": 0,
    "workspace_state_mib": 0,
    "wsl_limit_mib": 0,
    "wsl_vhd_limit_mib": 0,
    "disk_resume_mib": 0,
    "require_disk_quota": False,
}
MAX_AGE = 45
RETRYABLE = {
    "colima_capacity_unknown",
    "colima_cpu_millicores_budget",
    "colima_memory_mib_budget",
    "colima_identity_changed",
    "colima_unavailable",
    "colima_cluster_unavailable",
    "disk_measurement_pending",
    "disk_pressure",
    "disk_mib_budget",
    "wsl_disk_budget",
    "wsl_capacity_unknown",
    "state_size_limit",
    "state_size_unknown",
    "project_disk_budget",
    "project_disk_unknown",
}
WAIT = {
    "disk_measurement_pending": "작업 종료 후 새 용량 측정이 필요합니다.",
    "disk_location_changed": "저장 장치나 설정이 바뀌었습니다. 저장 위치를 다시 확인하세요.",
    "disk_pressure": "보호 여유와 재개 여유가 확보되면 다시 확인합니다.",
    "state_size_unknown": "작업 기록의 크기를 확인할 수 없습니다.",
    "state_size_limit": "작업 기록용 예산을 소진했습니다. 기록과 보관 정책을 확인하세요.",
    "cache_cleanup": "기존 캐시 정리가 끝나면 다시 측정합니다.",
    "wsl_capacity_unknown": "WSL 배포판 또는 VHDX 크기를 확인할 수 없습니다.",
    "wsl_disk_budget": "WSL 사용량과 Windows 드라이브 여유를 다시 확인합니다.",
}


def signature(policy):
    keys = (*OPTIONS, "disk_mib", "disk_reserve", "storage_paths", "windows_drives")
    data = {k: policy.get(k, OPTIONS.get(k)) for k in keys}
    if vm := policy.get("_colima"):
        data["colima"] = vm["id"]
    return hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()


def mark_release(db, events):
    if any(
        started is not None and finished is not None for _, _, _, _, started, finished, _ in events
    ):
        workspace_queue.save(db, "disk_released_at", time.time())


def obsolete(db, sample, *, include_ties=False):
    disks = sample.get("_disks")
    if disks is None:
        return False
    when = disks.get("sampled_at", 0)
    checked = workspace_queue.read(db, "pressure_checked_at", -1)
    if when <= workspace_queue.read(db, "disk_released_at", -1):
        return True
    return when <= checked if include_ties else when < checked


def devices(probe):
    # Compare every protected role as well as the set of mounted volumes.
    return sorted([d["id"], sorted(d["roles"])] for d in probe["devices"])


def fresh(probe):
    when = probe.get("sampled_at")
    return (
        type(when) in (float, int)
        and math.isfinite(when)
        and 0 <= time.time() - when <= MAX_AGE
        and bool(probe.get("devices"))
    )


def limiting_device(probe, boundary):
    if probe.get("colima") and boundary in {"colima_host", "colima_vm"}:
        return min(
            (d for d in probe["devices"] if _guest(d) == (boundary == "colima_vm")),
            key=lambda d: d["free_mib"],
        )
    if boundary in ("wsl_used", "wsl_vhd_length"):
        return next(d for d in probe["devices"] if "wsl_root" in d["roles"])
    return min(probe["devices"], key=lambda d: d["free_mib"])


def _guest(device):
    return any(role in {"colima_root", "colima_k3s", "colima_docker"} for role in device["roles"])


def physical(policy, probe):
    """Return remaining growth before active reservations, and its limiting boundary."""
    if not fresh(probe):
        return None, "disk_measurement_pending"
    disks = probe["devices"]
    if any(type(d.get("free_mib")) is not int or d["free_mib"] < 0 for d in disks):
        return None, "disk_measurement_pending"
    if vm := policy.get("_colima"):
        required = {"hub", "colima_host", "colima_root", "colima_docker"}
        if vm["kubernetes"]:
            required.add("colima_k3s")
        if (
            probe.get("colima") != vm["id"]
            or time.time() - probe["sampled_at"] > 15
            or not required <= {role for d in disks for role in d["roles"]}
            or not all(
                "colima_host" not in d["roles"] and "hub" not in d["roles"]
                for d in disks
                if _guest(d)
            )
        ):
            return None, "colima_capacity_unknown"
        return min(
            (d["free_mib"] - policy["disk_reserve"], "colima_vm" if _guest(d) else "colima_host")
            for d in disks
        )
    if probe.get("colima"):
        return None, "disk_location_changed"
    tightest = limiting_device(probe, "filesystem")
    boundary = (
        "windows" if set(tightest["roles"]).intersection({"windows", "wsl_host"}) else "filesystem"
    )
    options = [(tightest["free_mib"] - policy["disk_reserve"], boundary)]
    if probe["platform"] == "wsl":
        guest = [d for d in disks if "wsl_root" in d["roles"]]
        if len(guest) != 1 or not any(
            set(d["roles"]).intersection({"windows", "wsl_host"}) for d in disks
        ):
            return None, "wsl_capacity_unknown"
        for key, used, label in (
            ("wsl_limit_mib", guest[0].get("used_mib"), "wsl_used"),
            ("wsl_vhd_limit_mib", probe.get("wsl_vhd_mib"), "wsl_vhd_length"),
        ):
            if policy.get(key):
                if type(used) is not int or used < 0:
                    return None, "wsl_capacity_unknown"
                options.append((policy[key] - used, label))
    return min(options)


def observation(policy, probe, remaining):
    # Only admission-equivalent results can share evidence. Do not persist device serials.
    value = [signature(policy), devices(probe), remaining]
    if probe.get("colima"):
        value.append(sorted([d["id"], d["free_mib"]] for d in probe["devices"]))
    return hashlib.sha256(json.dumps(value).encode()).hexdigest()


def equivalent(db, policy, probe):
    """A concurrent probe with the same or later timestamp confirmed the same boundary."""
    sampled_at = probe.get("sampled_at", 0)
    checked_at = workspace_queue.read(db, "pressure_checked_at", -1)
    if (
        not fresh(probe)
        or sampled_at <= workspace_queue.read(db, "disk_released_at", -1)
        or not sampled_at <= checked_at <= time.time()
    ):
        return False
    remaining, _ = physical(policy, probe)
    return remaining is not None and workspace_queue.read(db, "disk_observation") == [
        checked_at,
        observation(policy, probe, remaining),
    ]


def should_hold(remaining, margin, held):
    return bool(margin and (remaining <= 0 or (held and remaining < margin)))


def refresh(db, policy, sample):
    """Hysteresis uses measured space only. Reservations are always checked separately."""
    if "_disks" not in sample or sample.get("error"):
        return sample
    data = sample["_disks"]
    if obsolete(db, sample):
        return {**sample, "error": "disk_measurement_pending"}
    if sample.get("_disk_policy", signature(policy)) != signature(policy):
        return {**sample, "error": "disk_location_changed"}
    remaining, reason = physical(policy, data)
    if remaining is None:
        return {**sample, "error": reason}
    if data.get("colima") and data["sampled_at"] == workspace_queue.read(db, "pressure_checked_at"):
        if not equivalent(db, policy, data):
            return {**sample, "error": "disk_measurement_pending"}
    margin = policy.get("disk_resume_mib", 0)
    held = workspace_queue.read(db, "disk_pressure", False)
    if data["sampled_at"] > workspace_queue.read(db, "pressure_checked_at", -1):
        workspace_queue.save(db, "pressure_checked_at", data["sampled_at"])
        workspace_queue.save(
            db, "disk_observation", [data["sampled_at"], observation(policy, data, remaining)]
        )
    hold = should_hold(remaining, margin, held)
    if hold != held:
        workspace_queue.save(db, "disk_pressure", hold)
    return {**sample, "_disk_held": hold, "_disk_policy": signature(policy)}


def balance(
    policy,
    remaining,
    boundary,
    reserved,
    *,
    requested=None,
    project_used=None,
    project_free=None,
    grant=None,
    held=False,
    shared_limit=None,
):
    """Keep deficits signed until comparing the request, including the protected floor."""
    physical_limits = {boundary: remaining - reserved}
    if project_free is not None:
        physical_limits["project_filesystem"] = project_free
    physical_key = min(physical_limits, key=physical_limits.__getitem__)
    constraints = {"shared": (shared_limit or ceiling(policy, grant)) - reserved, **physical_limits}
    if project_used is not None:
        constraints["project"] = project_limit(policy, grant) - project_used
    tight = min(constraints, key=constraints.__getitem__)
    margin = policy.get("disk_resume_mib", 0)
    paused = should_hold(remaining, margin, held)
    result = {
        "available_mib": 0 if paused else max(0, constraints[tight]),
        "boundary": "resume_margin" if paused else tight,
        "physical_boundary": physical_key,
        "physical_available_mib": max(0, physical_limits[physical_key]),
    }
    if project_free is not None:
        result["project_free_after_reserve_mib"] = max(0, project_free)
    if paused:
        result["resume_shortfall_mib"] = margin - remaining
    if requested is not None:
        result["physical_shortfall_mib"] = max(0, requested - physical_limits[physical_key])
        missing = max(requested - constraints[tight], result.get("resume_shortfall_mib", 0))
        if missing > 0:
            result["shortfall_mib"] = missing
    return result


def measured_balance(policy, sample, reserved, **options):
    if sample.get("error") or sample.get("disk_mib") is None:
        return None
    remaining = sample["disk_mib"] - policy["disk_reserve"]
    boundary = "filesystem"
    if "_disks" in sample:
        limit, source = physical(policy, sample["_disks"])
        if limit is None:
            return None
        if limit <= remaining:
            remaining, boundary = limit, source
    return balance(
        policy, remaining, boundary, reserved, held=sample.get("_disk_held", False), **options
    )


def room(policy, sample, reserved, *, ceiling=None):
    view = measured_balance(policy, sample, reserved, shared_limit=ceiling)
    return view["available_mib"] if view else None


def residents(db):
    """Keep a running directory mount on the device checked at admission, even after a remount."""
    return db.execute(
        "SELECT j.*,s.value AS disk_proof FROM jobs j "
        "LEFT JOIN setting s ON s.key='ddisk:'||j.id "
        "WHERE j.state IN ('starting','running','cleaning') ORDER BY j.rowid"
    ).fetchall()


def project_reserved(active, totals, profile):
    return sum(
        t["disk_mib"] for r, t in zip(active, totals, strict=True) if r["profile"] == profile
    )


def ceiling(policy, grant=None):
    return max(policy["disk_mib"], (grant or {}).get("disk_mib", 0))


def project_limit(policy, grant=None):
    return max(
        policy.get("project_disk_mib", 0) or policy["disk_mib"], (grant or {}).get("disk_mib", 0)
    )


def fixed(policy, needed, grant=None, *, platform=None):
    if policy.get("require_disk_quota"):
        return {
            "reason": "disk_quota_unverified",
            "execution": "not_started",
            "guidance": "이 저장소의 쓰기 상한을 검증할 수 없습니다. 격리 저장소를 확인하세요.",
        }
    if platform == "wsl":
        caps = [
            policy.get(key) for key in ("wsl_limit_mib", "wsl_vhd_limit_mib") if policy.get(key)
        ]
        if caps and needed > min(caps):
            return {
                "reason": "wsl_limit_exceeded",
                "execution": "not_started",
                "requested_mib": needed,
                "limit_mib": min(caps),
                "shortfall_mib": needed - min(caps),
                "guidance": "요청량이 WSL 보호 한도 자체를 초과합니다. "
                "다른 저장 위치나 작업 범위를 검토하세요.",
            }
    limit = min(ceiling(policy, grant), project_limit(policy, grant))
    if needed > limit:
        return {
            "reason": "disk_limit_exceeded",
            "execution": "not_started",
            "requested_mib": needed,
            "limit_mib": limit,
            "shortfall_mib": needed - limit,
            "guidance": f"디스크 상한을 {needed - limit} MiB 초과합니다. 대기로 해결되지 않습니다. "
            "다른 저장소나 이번 작업에만 쓸 예산을 검토하세요.",
        }
    return None


def for_job(policy, sample, active, totals, profile, grant=None, **options):
    return measured_balance(
        policy,
        sample,
        sum(t["disk_mib"] for t in totals),
        project_used=project_reserved(active, totals, profile),
        grant=grant,
        **options,
    )


def available(policy, sample, active, totals, profile, grant=None):
    view = for_job(policy, sample, active, totals, profile, grant)
    return view["available_mib"] if view else None


def deferred(policy, sample, needs, free):
    if free is None:
        return "disk_measurement_pending"
    if sample.get("_disk_held"):
        return "disk_pressure"
    if needs > free:
        if "_disks" in sample:
            limit, source = physical(policy, sample["_disks"])
            if source.startswith("wsl_") and limit is not None and needs > limit:
                return "wsl_disk_budget"
        return "disk_mib_budget"
    return None


def proof(sample, project_root, policy=None):
    if "_disks" not in sample:
        return None
    return {
        "devices": devices(sample["_disks"]),
        **({"initial_room_mib": physical(policy, sample["_disks"])[0]} if policy else {}),
        "policy": sample["_disk_policy"],
        "root": Path(project_root).stat().st_dev if project_root else None,
    }


def recheck(proof, policy, probe, reserved, root, *, held=False):
    if proof["policy"] != signature(policy) or proof["devices"] != devices(probe):
        return "disk_location_changed"
    if proof["root"] is not None and Path(root).stat().st_dev != proof["root"]:
        return "disk_location_changed"
    remaining, reason = physical(policy, probe)
    if remaining is None:
        return reason
    if held:
        return "disk_pressure"
    if remaining < reserved:
        return "wsl_disk_budget" if reason.startswith("wsl_") else "disk_mib_budget"
    return None


def approved_key(project):
    return "disk-approval:" + project["id"]


def requester(actor):
    session = workspace_sessions.current.get()
    if session:
        return "mcp:" + hashlib.sha256(session.id.encode()).hexdigest()
    if actor is None:
        return "owner"
    if actor == "cli":
        return "cli"
    # A transport without a stable session cannot claim a one-time exception.
    return None


def invalidate(db, profile=None, *, changed=None):
    """Don't restore approval by toggling the policy or a preset back to its old value."""
    scope = (profile,) if profile else ()
    if profile:
        db.execute("DELETE FROM setting WHERE key=?", ("disk-approval:" + profile,))
    else:
        db.execute("DELETE FROM setting WHERE key LIKE 'disk-approval:%'")
    for key, raw in db.execute(
        "SELECT key,value FROM setting WHERE key LIKE 'workspace-review:%'"
        + (" AND key='workspace-review:'||?" if profile else ""),
        scope,
    ).fetchall():
        proposal = json.loads(raw)
        if "once" in proposal and proposal["status"] in ("pending", "accepted"):
            workspace_queue.save(db, key, {**proposal, "status": "expired"})
    for key, raw in db.execute(
        "SELECT key,value FROM jobs JOIN setting ON key='donce:'||id "
        "WHERE state IN ('queued','starting')" + (" AND profile=?" if profile else ""),
        scope,
    ).fetchall():
        grant = json.loads(raw)
        if changed is None or grant["preset"] in changed:
            workspace_queue.save(db, key, {**grant, "revoked": True})


def match_grant(
    workspace,
    db,
    project,
    registration,
    preset,
    revision,
    request_id,
    amount,
    policy,
    modified,
    actor,
):
    from joongi_hub import workspace_settings

    if not request_id or not revision or modified:
        return None
    grant = workspace_queue.read(db, approved_key(project))
    if not grant or grant["expires"] <= time.time():
        return None
    _, _, _, review = workspace_settings.state(workspace, db, project)
    source = requester(actor)
    if not review or review["status"] != "accepted" or not source:
        return None
    expected = {
        "proposal_id": review["id"],
        "requester": source,
        "profile": project["id"],
        "root": project["root"],
        "registration": registration,
        "preset": preset,
        "revision": revision,
        "request_id": request_id,
        "disk_mib": amount,
        "policy": signature(policy),
    }
    if all(grant.get(k) == v for k, v in expected.items()):
        return grant
    return None


def consume(db, grant, identity):
    # The job and one-shot grant live in the same BEGIN IMMEDIATE transaction.
    key = "workspace-review:" + grant["profile"]
    proposal = workspace_queue.read(db, key)
    if proposal and proposal["id"] == grant["proposal_id"]:
        proposal.update(status="consumed", job_id=identity)
        workspace_queue.save(db, key, proposal)
    db.execute("DELETE FROM setting WHERE key=?", ("disk-approval:" + grant["profile"],))
    workspace_queue.save(db, "donce:" + identity, grant)


def granted_job(db, row, policy):
    grant = workspace_queue.read(db, "donce:" + row["id"])
    if not grant:
        return None
    if (
        grant.get("revoked")
        or (row["state"] in ("queued", "starting") and grant["expires"] <= time.time())
        or grant["policy"] != signature(policy)
        or grant["profile"] != row["profile"]
        or grant["root"] != row["root"]
        or grant["preset"] != row["name"]
        or grant["request_id"] != row["request"]
    ):
        return False
    return grant
