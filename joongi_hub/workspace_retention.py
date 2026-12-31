"""Bounded, owner-reviewed reclamation of private, expired BuildKit cache records."""

import hashlib
import json
import re
import sqlite3
import time
import uuid
from contextlib import suppress

from joongi_hub import workspace_build_cache, workspace_disks
from joongi_hub import workspace_disk_budget as disk
from joongi_hub.credential_lock import CredentialLock
from joongi_hub.errors import RpcError
from joongi_hub.workspace import DEFAULTS, RUNTIME_ERRORS, Runtime, fail, integer, shape

MIB = 1024**2
BATCH = 8
TTL = 900
REVIEW = "workspace-review:@global"
DENY = {
    "personal_files": "사용자 파일은 대상에서 제외합니다.",
    "database_volumes": "실행 종료 후에도 DB와 볼륨을 보존합니다.",
    "images": "이미지 생성일과 라벨만으로 소유자나 마지막 사용을 알 수 없습니다.",
    "hub_state": "설정·작업 기록·백업·인증정보는 정리하지 않습니다.",
}
FAULTS = (*RUNTIME_ERRORS, RuntimeError, sqlite3.Error, RpcError)


def fingerprint(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, allow_nan=False).encode()).hexdigest()


def base(goal):
    return {
        "goal_mib": goal,
        "estimated_bytes": 0,
        "candidates": [],
        "excluded": DENY,
        "state": "not_configured",
        "execution": "not_started",
        "auto_enabled": False,
        "auto_limits": None,
        "impact": "삭제하면 다시 빌드해야 합니다. 영속 데이터는 지우지 않습니다.",
    }


def eligible(db):
    return not db.execute(
        "SELECT 1 FROM jobs WHERE finished IS NULL AND "
        "(state!='queued' OR note NOT IN ('disk_mib_budget','wsl_disk_budget',"
        "'project_disk_budget','disk_pressure','cache_cleanup')) LIMIT 1"
    ).fetchone()


def _limits(auth, policy):
    """Older approvals without explicit per-run limits grant no permission."""
    if (
        not isinstance(auth, dict)
        or not policy.get("maintenance")
        or policy.get("cache_preview", True) is not True
        or auth.get("policy") != fingerprint(policy)
        or not isinstance(auth.get("identity"), str)
        or not auth["identity"]
        or not isinstance(auth.get("approval_id"), str)
        or not re.fullmatch("[0-9a-f]{32}", auth["approval_id"])
        or type(auth.get("goal_mib")) is not int
        or not 1 <= auth["goal_mib"] <= 2**24
        or type(auth.get("max_records")) is not int
        or not 1 <= auth["max_records"] <= BATCH
        or type(auth.get("max_bytes")) is not int
        or not 1 <= auth["max_bytes"] <= auth["goal_mib"] * MIB
    ):
        return None
    return {key: auth[key] for key in ("goal_mib", "max_records", "max_bytes")}


def _review(workspace, db):
    from joongi_hub import workspace_settings

    proposal = workspace_settings.state(workspace, db, None)[3]
    return proposal if proposal and proposal.get("cleanup") else None


def auto_enabled(workspace, db, policy):
    if not _limits(workspace.setting(db, "cache_auto"), policy):
        return False
    review = _review(workspace, db)
    return not workspace.setting(db, "cache_in_progress") and (
        not review or review["status"] not in ("pending", "executing")
    )


def select(cache, config, goal, limits=None):
    """Use whole records within the floor, goal and owner's per-run caps."""
    spare = max(0, cache["used_bytes"] - config.get("cache_mib", 8192) * MIB)
    budget = min(spare, goal * MIB)
    count = BATCH
    if limits:
        budget = min(budget, limits["max_bytes"])
        count = min(count, limits["max_records"])
    chosen = []
    for item in sorted(
        cache["entries"], key=lambda e: (e["last_used"], e["uses"], -e["size_bytes"], e["id"])
    ):
        amount = item["size_bytes"]
        if type(amount) is not int or not 0 < amount <= budget:
            continue
        chosen.append(item)
        budget -= amount
        if not budget or len(chosen) >= count:
            break
    return chosen


def _target_revision(details, goal, issued, target):
    return fingerprint([issued, goal, details["generation"], details["policy"], target])[:24]


def _revision(details, goal, issued):
    # One read-only token: issue time, Docker-only check, then complete candidate check.
    target = workspace_build_cache.container_binding(details["binding"]["identity"])
    digest = fingerprint(
        [issued, goal, details["generation"], details["binding"], details["chosen"]]
    )
    return f"{issued:016x}" + _target_revision(details, goal, issued, target) + digest[:24]


def _issued(revision):
    if not isinstance(revision, str) or not re.fullmatch("[0-9a-f]{64}", revision):
        fail("유효한 미리보기를 선택하세요.")
    issued = int(revision[:16], 16)
    now = int(time.time() * 1_000_000)
    if not issued <= now < issued + TTL * 1_000_000:
        fail("미리보기가 만료됐습니다. 다시 미리 보세요.")
    return issued


def _approved_view(report, details, revision):
    # Check expiry again after the builder round trip and any SQLite lock wait.
    issued = _issued(revision)
    if (
        not details
        or not report["candidates"]
        or revision != _revision(details, report["goal_mib"], issued)
    ):
        fail("정리할 수 있는 대상이 없거나 변경됐습니다. 다시 미리 보세요.")
    return {
        "revision": revision,
        "expires": issued / 1_000_000 + TTL,
        **{
            k: report[k]
            for k in ("goal_mib", "estimated_bytes", "candidates", "builder_id", "impact")
        },
    }


def inspect(workspace, project, goal, runtime, *, limits=None, revision=None, expected=None):
    report = base(integer(goal, 1, 2**24))
    if project:
        report["state"] = "owner_scope_required"
        return report, None
    if not workspace.path.is_file():
        return report, None
    with workspace.db(write=False) as db:
        policy = workspace.setting(db, "policy", DEFAULTS)
        generation = workspace.setting(db, "cache_generation")
        config = policy.get("maintenance")
        auth = workspace.setting(db, "cache_auto")
        busy = workspace.setting(db, "cache_in_progress")
        report.update(
            last_run=workspace.setting(db, "maintenance"),
            auto_configured=bool(auth),
            auto_limits=_limits(auth, policy),
        )
        if busy or not eligible(db):
            report["state"] = "active_jobs" if not busy else "cleaning"
            if busy:
                report.update(execution="executing", in_flight=busy.get("in_flight", True))
            return report, None
    if policy.get("cache_preview", True) is not True:
        report["state"] = "disabled"
        return report, None
    if not config or not config.get("builder"):
        return report, None
    details = {"policy": policy, "generation": generation, "config": config}

    def check_target(target):
        if revision is not None:
            if _target_revision(details, goal, _issued(revision), target) != revision[16:40]:
                return False
        with workspace.db(write=False) as db:
            return (
                _policy_ok(workspace, db, details)
                and not workspace.setting(db, "cache_in_progress")
                and auth == workspace.setting(db, "cache_auto")
                and (not limits or auto_enabled(workspace, db, policy))
            )

    try:
        cache = workspace_build_cache.scan(
            runtime, config, expected=expected, check_target=check_target
        )
        chosen = select(cache, config, goal, limits)
    except FAULTS:
        report["state"] = "unavailable"
        return report, None
    details.update(
        binding={"policy": fingerprint(policy), "identity": cache["identity"]}, chosen=chosen
    )
    with workspace.db(write=False) as db:
        if (
            workspace.setting(db, "cache_in_progress")
            or auth != workspace.setting(db, "cache_auto")
            or not _policy_ok(workspace, db, details)
        ):
            return {**base(goal), "state": "unavailable"}, None
    issued = int(time.time() * 1_000_000)
    report.update(
        state="preview",
        revision=_revision(details, goal, issued),
        expires=issued / 1_000_000 + TTL,
        estimated_bytes=sum(item["size_bytes"] for item in chosen),
        candidates=[
            {
                "ref": fingerprint(item["id"])[:12],
                "bytes": item["size_bytes"],
                "last_used": item["last_used"],
                "uses": item["uses"],
                "references": 0,
                "expired_at": item["last_used"] + config.get("cache_days", 7) * 86400,
                "owner": "dedicated_builder_unconfirmed",
                "dedicated_confirmed": False,
                "regenerable": None,
            }
            for item in chosen
        ],
        cache_excluded=cache["excluded"],
        private_bytes=cache["used_bytes"],
        target_mib=config.get("cache_mib", 8192),
        measured_at=issued / 1_000_000,
        auto_enabled=bool(report["auto_limits"] and auth["identity"] == cache["identity"]),
        builder_id=fingerprint(cache["identity"])[:12],
    )
    return report, details


def preview(workspace, project, goal):
    return inspect(workspace, project, goal, Runtime())[0]


def prepare(workspace, project, target):
    if project:
        fail("공용 범위에서만 전용 빌드 캐시를 정리할 수 있습니다.")
    shape(target, ("goal_mib", "revision"), ("goal_mib", "revision"))
    goal = integer(target["goal_mib"], 1, 2**24)
    _issued(target["revision"])
    report, details = inspect(workspace, None, goal, Runtime(), revision=target["revision"])
    return _approved_view(report, details, target["revision"])


def _policy_ok(workspace, db, details):
    return (
        workspace.setting(db, "policy", DEFAULTS) == details["policy"]
        and workspace.setting(db, "cache_generation") == details["generation"]
        and eligible(db)
    )


def report_deltas(before, after):
    """Free-space changes are observations, not attributable reclaimed bytes."""
    if not before or not after or before["platform"] != after["platform"]:
        return None

    def index(probe):
        return {(d["id"], tuple(sorted(d["roles"]))): d["free_mib"] for d in probe["devices"]}

    a, b = index(before), index(after)
    if (
        not a
        or a.keys() != b.keys()
        or len(a) != len(before["devices"])
        or len(b) != len(after["devices"])
        or not before["sampled_at"] <= after["sampled_at"]
    ):
        return None
    return [{"roles": list(k[1]), "free_change_mib": b[k] - v} for k, v in a.items()]


def probe(workspace, policy):
    try:
        sample = workspace_disks.probe(workspace.directory, policy)
        if (
            not isinstance(sample, dict)
            or not disk.fresh(sample)
            or any(type(d["free_mib"]) is not int or d["free_mib"] < 0 for d in sample["devices"])
            or not report_deltas(sample, sample)
        ):
            return None
        return sample
    except FAULTS:
        return None


def _invalidate_preview(workspace, db):
    workspace.save(db, "cache_generation", uuid.uuid4().hex)
    review = workspace.setting(db, REVIEW)
    if review and review.get("cleanup") and review["status"] == "pending":
        workspace.save(db, REVIEW, {**review, "status": "expired"})


def invalidate(workspace, db):
    """Revoke both the recurring permission and previous previews atomically."""
    db.execute("DELETE FROM setting WHERE key='cache_auto'")
    _invalidate_preview(workspace, db)


def _record(workspace, db, report):
    if report["state"] == "completed":
        _invalidate_preview(workspace, db)
    else:
        invalidate(workspace, db)
    workspace.save(db, "maintenance", report)
    workspace.save(db, "disk_released_at", time.time())
    db.execute("DELETE FROM setting WHERE key='cache_in_progress'")
    if report.get("proposal_id"):
        review = workspace.setting(db, REVIEW)
        if review and review["id"] == report["proposal_id"]:
            review.update(status=report["state"], outcome=report)
            workspace.save(db, REVIEW, review)


def _lock(workspace):
    return CredentialLock(workspace.directory / "cache.lock", timeout=0)


def recover(workspace):
    """Never retry an interrupted command. Keep only verified counts."""
    with suppress(RpcError):
        with _lock(workspace), workspace.db() as db:
            if report := workspace.setting(db, "cache_in_progress"):
                report.update(
                    checked_at=time.time(),
                    state="interrupted",
                    observed=None,
                    unconfirmed=report.get("in_flight", True),
                    in_flight=False,
                )
                _record(workspace, db, report)
                return report
    return None


def _finish(workspace, report, state, before=None, after=None):
    report.update(
        checked_at=time.time(),
        state=state,
        observed=report_deltas(before, after),
        unconfirmed=state == "unconfirmed" or report["in_flight"],
        in_flight=False,
    )
    with workspace.db() as db:
        if workspace.setting(db, "cache_in_progress", {}).get("run_id") != report["run_id"]:
            fail("캐시 정리 실행 기록이 바뀌어 결과를 확인할 수 없습니다.")
        _record(workspace, db, report)
    return report


def _skipped():
    return {
        "checked_at": time.time(),
        "state": "skipped",
        "removed": 0,
        "removed_record_bytes": 0,
        "observed": None,
        "unconfirmed": False,
    }


def _claim(workspace, runtime, proposal):
    limits = None
    with workspace.db(write=False) as db:
        if workspace.setting(db, "cache_in_progress"):
            fail("기존 캐시 정리 상태를 먼저 확인하세요.")
        policy = workspace.setting(db, "policy", DEFAULTS)
        auth = workspace.setting(db, "cache_auto")
        if proposal is None:
            limits = _limits(auth, policy)
            last = workspace.setting(db, "maintenance", {}).get("checked_at", 0)
            if (
                not limits
                or not auto_enabled(workspace, db, policy)
                or not eligible(db)
                or (last and time.time() - last <= 3600)
            ):
                return _skipped(), None
            goal = limits["goal_mib"]
        else:
            if proposal != _review(workspace, db) or proposal["status"] != "pending":
                fail("정리 제안이 만료됐거나 이미 처리됐습니다.")
            _issued(proposal["cleanup"]["revision"])
            goal = proposal["cleanup"]["goal_mib"]
    view, details = inspect(
        workspace,
        None,
        goal,
        runtime,
        limits=limits,
        revision=proposal["cleanup"]["revision"] if proposal else None,
        expected=auth["identity"] if limits else None,
    )
    with workspace.db() as db:
        if workspace.setting(db, "cache_in_progress"):
            fail("기존 캐시 정리 상태를 먼저 확인하세요.")
        if proposal is not None:
            if proposal != _review(workspace, db):
                fail("정리 제안이 만료됐거나 이미 처리됐습니다.")
            if view["state"] == "active_jobs" or not eligible(db):
                fail("실행 중인 작업이 끝난 뒤 정리하세요.")
            try:
                reviewed = _approved_view(view, details, proposal["cleanup"]["revision"])
            except RpcError:
                reviewed = None
            if (
                not reviewed
                or proposal["cleanup"] != reviewed
                or (_limits(auth, policy) and not view["auto_enabled"])
                or not _policy_ok(workspace, db, details)
            ):
                # Commit the expiry before reporting it. Only the matching pending
                # review can be retired, so a replacement proposal remains untouched.
                invalidate(workspace, db)
                return {"state": "expired"}, None
            workspace.save(db, REVIEW, {**proposal, "status": "executing"})
        else:
            policy = workspace.setting(db, "policy", DEFAULTS)
            if (
                auth != workspace.setting(db, "cache_auto")
                or not auto_enabled(workspace, db, policy)
                or not eligible(db)
            ):
                return _skipped(), None
            if not details or not view["auto_enabled"] or not _policy_ok(workspace, db, details):
                outcome = {**_skipped(), "state": "unconfirmed", "unconfirmed": True}
                _record(workspace, db, outcome)
                return outcome, None
            if not details["chosen"]:
                outcome = _skipped()
                workspace.save(db, "maintenance", outcome)
                return outcome, None
        report = {
            "run_id": uuid.uuid4().hex,
            "checked_at": time.time(),
            "removed": 0,
            "skipped": 0,
            "state": "executing",
            "in_flight": False,
            "goal_mib": goal,
            "estimated_bytes": view["estimated_bytes"],
            "removed_record_bytes": 0,
            "proposal_id": proposal["id"] if proposal else None,
            "automatic": proposal is None,
        }
        workspace.save(db, "cache_in_progress", report)
    return report, {**details, "auth": auth, "proposal": proposal}


def _allowed(workspace, db, details, report):
    if workspace.setting(db, "cache_in_progress") != report or not _policy_ok(
        workspace, db, details
    ):
        return False
    review = _review(workspace, db)
    if proposal := details["proposal"]:
        expiry = proposal["cleanup"]["expires"]
        return review == {**proposal, "status": "executing"} and expiry - TTL <= time.time() < min(
            expiry, proposal["expires"]
        )
    auth = workspace.setting(db, "cache_auto")
    limits = _limits(auth, details["policy"])
    return bool(
        limits
        and auth == details["auth"]
        and auth["identity"] == details["binding"]["identity"]
        and (not review or review["status"] not in ("pending", "executing"))
        and report["goal_mib"] == limits["goal_mib"]
        and len(details["chosen"]) <= limits["max_records"]
        and report["estimated_bytes"] <= limits["max_bytes"]
    )


def _authorize(workspace, details, report, scan, entry):
    """Reserve exactly one command durably, in the same transaction as the checks."""
    amount = entry["size_bytes"]
    count = report["removed"]
    if (
        report["in_flight"]
        or count >= len(details["chosen"])
        or entry != details["chosen"][count]
        or scan["identity"] != details["binding"]["identity"]
        or entry not in scan["entries"]
        or scan["used_bytes"] - amount < details["config"].get("cache_mib", 8192) * MIB
        or report["removed_record_bytes"] + amount > report["estimated_bytes"]
        or report["estimated_bytes"] > report["goal_mib"] * MIB
    ):
        return False
    with workspace.db() as db:
        if not _allowed(workspace, db, details, report):
            return False
        report["in_flight"] = True
        workspace.save(db, "cache_in_progress", report)
    return True


def execute(workspace, runtime, *, proposal=None):
    """The lock serializes cleanup. A durable marker blocks dispatch across crashes."""
    with _lock(workspace):
        report, details = _claim(workspace, runtime, proposal)
        if not details:
            if report["state"] == "expired":
                fail("정리 대상이 바뀌었거나 확인할 수 없어 제안이 만료됐습니다. 다시 미리 보세요.")
            return report
        before = probe(workspace, details["policy"])
        if not before:
            return _finish(workspace, report, "unconfirmed")
        after = None

        def authorize(scan, entry):
            return _authorize(workspace, details, report, scan, entry)

        try:
            for item in details["chosen"]:
                with workspace.db(write=False) as db:
                    allowed = _allowed(workspace, db, details, report)
                removed = allowed and workspace_build_cache.remove(
                    runtime,
                    details["config"],
                    details["binding"]["identity"],
                    item,
                    authorize=authorize,
                )
                if removed is False:
                    report["in_flight"] = False
                    report["skipped"] = len(details["chosen"]) - report["removed"]
                    state = "partial" if report["removed"] else "skipped"
                    break
                if removed is not True or not report["in_flight"]:
                    raise ValueError("정리 실행 여부를 확인할 수 없습니다.")
                with workspace.db() as db:
                    if workspace.setting(db, "cache_in_progress") != report:
                        fail("캐시 정리 실행 기록이 변경됐습니다.")
                    report["in_flight"] = False
                    report["removed"] += 1
                    report["removed_record_bytes"] += item["size_bytes"]
                    workspace.save(db, "cache_in_progress", report)
                after = probe(workspace, details["policy"])
                deltas = report_deltas(before, after)
                if not deltas:
                    return _finish(workspace, report, "unconfirmed")
                if any(d["free_change_mib"] >= report["goal_mib"] for d in deltas):
                    report["skipped"] = len(details["chosen"]) - report["removed"]
                    report["stop_reason"] = "goal_met"
                    state = "completed"
                    break
            else:
                state = "completed"
        except FAULTS:
            state = "partial" if report["removed"] else "unconfirmed"
            after = probe(workspace, details["policy"])
        return _finish(workspace, report, state, before, after)


def owner(workspace, project, body):
    if project:
        fail("공용 범위에서 전용 빌더를 검토하세요.")
    decision = body["decision"]
    if decision == "disable_cleanup":
        shape(body, ("decision",))
        with workspace.db() as db:
            busy = workspace.setting(db, "cache_in_progress")
            invalidate(workspace, db)
        return {
            "auto_enabled": False,
            "in_progress": bool(busy),
            "in_flight": bool(busy and busy.get("in_flight", True)),
            "state": "stopping" if busy else "disabled",
        }
    if body.get("dedicated") is not True:
        fail("Hub 전용 빌더인지 확인해야 합니다.")
    if decision == "enable_cleanup":
        fields = ("decision", "dedicated", "goal_mib", "revision")
        shape(body, fields, fields)
        goal = integer(body["goal_mib"], 1, 2**24)
        _issued(body["revision"])
        view, details = inspect(workspace, None, goal, Runtime(), revision=body["revision"])
        with workspace.db() as db:
            approved = _approved_view(view, details, body["revision"])
            if workspace.setting(db, "cache_in_progress") or not _policy_ok(workspace, db, details):
                fail("구성 또는 후보가 바뀌었습니다. 다시 미리 보세요.")
            review = _review(workspace, db)
            if review and review["status"] in ("pending", "executing"):
                fail("검토 중인 수동 정리 제안을 먼저 처리하세요.")
            limits = {
                "goal_mib": goal,
                "max_records": len(approved["candidates"]),
                "max_bytes": approved["estimated_bytes"],
            }
            _invalidate_preview(workspace, db)
            workspace.save(
                db,
                "cache_auto",
                {
                    **details["binding"],
                    **limits,
                    "approval_id": uuid.uuid4().hex,
                },
            )
        return {"auto_enabled": True, "auto_limits": limits}
    shape(body, ("decision", "dedicated", "id"), ("id",))
    with workspace.db(write=False) as db:
        proposal = _review(workspace, db)
        if (
            decision != "apply_cleanup"
            or not proposal
            or proposal["id"] != body["id"]
            or proposal["status"] != "pending"
        ):
            fail("유효한 캐시 정리 제안을 선택하세요.")
    return execute(workspace, Runtime(), proposal=proposal)
