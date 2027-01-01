"""Owner-reviewed workspace edits. MCP can propose, but never apply, a change."""

import hashlib
import json
import time
import uuid

from joongi_hub import (
    environment,
    execution,
    kube_guard,
    workspace_claims,
    workspace_disks,
    workspace_imports,
    workspace_retention,
    worktrees,
)
from joongi_hub import workspace_disk_budget as disk
from joongi_hub.errors import RpcError
from joongi_hub.profiles import Projects
from joongi_hub.workspace import (
    DEFAULTS,
    fail,
    get_policy,
    identifier,
    preset_revision,
    resources,
    shape,
)

TOOL = "hub_workspace_configure"


def descriptor(project):
    field = "presets" if project else "policy"
    hint = (
        'Use {"presets":{"dev":{"backend":"compose","kind":"service",'
        '"components":{"api":{"image":"app:dev"}}}}}. '
        "Named presets replace only those names. Use local images and no secrets. "
        "For one disposable job use kind=job, steps=[db,api,test] matching components. "
        "Each dependency needs a ready command array. The last runs once after readiness. "
        "Preview local Compose, Kubernetes or Helm YAML with "
        'import_file={format:"helm", path:"values.yaml"} only. '
        "This reads supported settings, never saves or runs "
        "them. k3s needs a dedicated guarded namespace. "
        "release_claim proposes detaching a retained PVC for separate owner review."
        if project
        else 'Use {"policy":{"pause_new":true}} or a partial policy with auto_worker, '
        "agent_sessions, auto_modules, parallel, "
        "per_project, quick_slot (one extra small job), cpu_millicores, memory_mib "
        "or disk_mib. scheduling: protected prevents repeated overtaking, fair restores "
        "default order. aging_seconds=0 is automatic. pressure_guard pauses new launches "
        "under load. shadow compares only (requires observability). Both default off."
    )
    return {
        "name": TOOL,
        "description": "Inspect settings or propose a workspace change for review in 실행 작업. "
        "Omit change to inspect. Poll with proposal_id. Requires owner approval. " + hint,
        "inputSchema": {
            "type": "object",
            "properties": {
                "change": {
                    "type": "object",
                    "properties": {field: {"type": "object"}},
                    "required": [field],
                    "additionalProperties": False,
                },
                "proposal_id": {"type": "string"},
                "withdraw": {"type": "string"},
                **(
                    {
                        "import_file": workspace_imports.PREVIEW_SCHEMA,
                        "release_claim": workspace_claims.SCHEMA,
                        "disk_once": {
                            "type": "object",
                            "description": "Over budget? Propose preset, revision and "
                            "request_id. Wait for approval.",
                        },
                    }
                    if project
                    else {
                        "cleanup": {
                            "type": "object",
                            "description": "Propose preview revision and goal_mib.",
                        }
                    }
                ),
            },
            "additionalProperties": False,
        },
    }


def current(db, workspace, project):
    if not project:
        policy = workspace.setting(db, "policy", DEFAULTS)
        policy.pop("_colima", None)
        return {"policy": {**DEFAULTS, "quick_slot": False, **policy}}
    rows = db.execute(
        "SELECT name, config FROM presets WHERE profile=? AND root=? ORDER BY name",
        (project["id"], project["root"]),
    )
    presets = {}
    for row in rows:
        config = json.loads(row["config"])
        config.pop("_colima_id", None)
        config.pop("kubeconfig_hash", None)
        config.pop("namespace_owner", None)
        config.pop("project_registration", None)
        config.pop("checkout_id", None)
        config.pop("peers", None)
        config.pop("peer_registrations", None)
        config.pop("peer_checkouts", None)
        config.pop("provider_registration", None)
        config["gpu"] = bool(config["gpu"])
        for component in config["components"].values():
            component.pop("data_scope", None)
        presets[row["name"]] = config
    return {"presets": presets}


def validate_shape(project, change):
    if len(json.dumps(change, ensure_ascii=False, allow_nan=False).encode("utf-8")) > 65536:
        fail("설정 변경은 64 KiB까지 가능합니다.")
    if project:
        items = shape(change, ("presets",), ("presets",))["presets"]
        if not isinstance(items, dict) or not 1 <= len(items) <= 24:
            fail("추가하거나 교체할 실행 구성을 지정하세요.")
        for name, preset in items.items():
            identifier(name)
            if not isinstance(preset, dict):
                fail("실행 구성은 객체로 지정하세요.")
    else:
        policy = shape(change, ("policy",), ("policy",))["policy"]
        if not policy:
            fail("바꿀 공용 정책을 지정하세요.")
        shape(policy, DEFAULTS)


def state(workspace, db, project):
    scope = [project["id"], project["root"]] if project else []
    key = "workspace-review:" + (project["id"] if project else "@global")
    config = current(db, workspace, project)
    # An existing form can add any registered peer, including one not in the old preset.
    identities = Projects(workspace.directory.parent).registrations() if project else {}
    checkouts = {}
    for name, (root, _) in identities.items():
        try:
            checkouts[name] = worktrees.identity(root)
        except (OSError, ValueError, RuntimeError, RpcError):
            checkouts[name] = None
    vm = workspace.setting(db, "policy", {}).get("_colima")
    revision = hashlib.sha256(
        json.dumps([scope, config, identities, checkouts, vm and vm["id"]], sort_keys=True).encode()
    ).hexdigest()
    proposal = workspace.setting(db, key)
    if proposal and proposal["scope"] != scope:
        proposal = None
    if proposal and (
        proposal["status"] == "pending" or (proposal["status"] == "accepted" and "once" in proposal)
    ):
        if (
            proposal["expires"] <= time.time()
            or (
                "once" in proposal
                and proposal["status"] == "accepted"
                and workspace.setting(db, disk.approved_key(project))
                != {
                    **proposal["once"],
                    "requester": proposal.get("requester"),
                    "expires": proposal["expires"],
                    "proposal_id": proposal["id"],
                }
            )
            or ("once" not in proposal and proposal["revision"] != revision)
            or ("once" in proposal and not valid_target(workspace, db, project, proposal))
        ):
            proposal = {**proposal, "status": "expired"}
            if "once" in proposal:
                # A delivered expiration must survive a transient mount or checkout change.
                workspace.save(db, key, proposal)
                db.execute("DELETE FROM setting WHERE key=?", (disk.approved_key(project),))
    return key, config, revision, proposal


def scope_info(workspace, project):
    directory = workspace.directory.parent
    info = {}
    if project:
        projects = Projects(directory)
        current, registration = projects.registration(project["id"])
        if project["root"] != current["root"]:
            fail("프로젝트가 변경됐습니다.")
        directory = projects.state_directory(project, registration)
        info["namespace_owner"] = kube_guard.identity(project, registration)
    return {**info, "automation": execution.settings(directory)["mode"]}


def valid_target(workspace, db, project, proposal):
    # A disk request cannot add peers. Only its own registration and binding can expire it.
    try:
        return proposal["once"] == once_details(
            workspace, db, project, proposal["change"]["disk_once"]
        )
    except (OSError, ValueError, RuntimeError, RpcError):
        return False


def once_details(workspace, db, project, target):
    if not project:
        fail("프로젝트에서 일회성 디스크 예산을 제안하세요.")
    fields = ("preset", "revision", "request_id")
    shape(target, fields, fields)
    preset = identifier(target["preset"])
    identifier(target["revision"], r"[a-f0-9]{24}")
    identifier(target["request_id"], r"[a-zA-Z0-9_.-]{1,80}")
    actual, registration = Projects(workspace.directory.parent).registration(project["id"])
    if actual["root"] != project["root"]:
        fail("현재 프로젝트의 실행 구성을 다시 확인하세요.")
    row = db.execute(
        "SELECT config FROM presets WHERE profile=? AND root=? AND name=?",
        (project["id"], project["root"], preset),
    ).fetchone()
    if not row:
        fail("등록된 실행 구성을 선택하세요.")
    config = json.loads(row[0])
    ref = environment.workspace_ref(workspace.directory.parent, project, preset, config=config)
    if (
        preset_revision(row[0], registration, ref) != target["revision"]
        or config["kind"] != "job"
        or config.get("script_language")
        or config.get("project_registration", registration) != registration
        or (
            config.get("checkout_id")
            and config["checkout_id"] != worktrees.identity(project["root"])
        )
    ):
        fail("현재 등록된 고정 작업과 최신 revision이 필요합니다.")
    if db.execute(
        "SELECT 1 FROM jobs WHERE profile=? AND root=? AND request=? UNION ALL "
        "SELECT 1 FROM reuses WHERE profile=? AND root=? AND request=?",
        (project["id"], project["root"], target["request_id"]) * 2,
    ).fetchone():
        fail("이미 접수한 요청입니다. 해당 작업을 조회하세요.")
    policy = workspace.setting(db, "policy", DEFAULTS)
    amount = resources(config)["disk_mib"]
    issue = disk.fixed(policy, amount, platform=workspace_disks.platform_name())
    if not issue or issue["reason"] != "disk_limit_exceeded":
        fail("고정 디스크 예산을 넘는 경우에만 예외를 제안할 수 있습니다.")
    return {
        **target,
        "disk_mib": amount,
        "limit_mib": issue["limit_mib"],
        "extra_mib": issue["shortfall_mib"],
        "seconds": config["seconds"],
        "profile": project["id"],
        "root": project["root"],
        "registration": registration,
        "policy": disk.signature(policy),
    }


def proposal_status(proposal):
    result = {"proposal_id": proposal["id"], "status": proposal["status"]}
    if proposal["status"] == "pending":
        result.update(
            expires=proposal["expires"],
            review="실행 작업 → 설정과 제안에서 15분 안에 검토하세요.",
        )
    if "cleanup" in proposal:
        result["cleanup"] = proposal["cleanup"]
        result["execution"] = proposal.get("outcome", {}).get(
            "state", "executing" if proposal["status"] == "executing" else "not_started"
        )
        if "outcome" in proposal:
            result["outcome"] = proposal["outcome"]
    if "once" in proposal:
        target = proposal["once"]
        result["origin"] = proposal["requester"].split(":")[0]
        result["disk_once"] = {
            key: target[key]
            for key in (
                "preset",
                "revision",
                "request_id",
                "disk_mib",
                "extra_mib",
                "seconds",
                "limit_mib",
            )
        }
        result["expires"] = proposal["expires"]
        result["execution"] = "not_started"
        if proposal["status"] == "accepted":
            result["next_step"] = (
                "제안한 연결에서 원래 요청 ID와 revision으로 기한 안에 한 번만 접수하세요."
            )
        if proposal["status"] == "consumed":
            result.pop("execution")
            result["job_id"] = proposal["job_id"]
            result["next_step"] = "이 ID로 hub_workspace_status를 확인하세요. 다시 제출하지 마세요."
    return result


def request(workspace, project, args, *, actor=None):
    shape(
        args,
        (
            "change",
            "proposal_id",
            "import_file",
            "release_claim",
            "disk_once",
            "withdraw",
            "cleanup",
        ),
    )
    if len(args) > 1:
        fail("설정 제안과 결과 확인은 따로 요청하세요.")
    if "import_file" in args:
        return workspace_imports.preview(project, args["import_file"])
    if "change" in args:
        validate_shape(project, args["change"])
    cleanup = None
    if "cleanup" in args:
        cleanup = workspace_retention.prepare(workspace, project, args["cleanup"])
        args = {"change": args}
    if "disk_once" in args:
        args = {"change": args}
    if "release_claim" in args:
        workspace_claims.validate(project, args["release_claim"])
        args = {"change": args}
    if not args:
        status = workspace.status(project)
        policy = status.get("policy", DEFAULTS)
        presets = status.get("presets", []) if project else []
        blocked = status.get("requires_hub", [])
        if not workspace.with_hub:
            blocked = [*blocked, *(p["name"] for p in presets if p.get("credential_delivery"))]
            presets = [p for p in presets if not p.get("credential_delivery")]
        return {
            **scope_info(workspace, project),
            "scope": project["id"] if project else "global",
            "policy": {
                k: v
                for k, v in policy.items()
                if k not in {"storage_paths", "windows_drives", "maintenance"}
            },
            "capacity": status.get("capacity"),
            **({"colima": status["colima"]} if "colima" in status else {}),
            "input_cleanup_pending": status.get("input_cleanup_pending", False),
            "presets": presets,
            **{k: status[k] for k in ("checkout_changed", "guidance") if k in status},
            **({"requires_hub": blocked} if blocked else {}),
            "jobs": len(status.get("jobs", [])),
            "hub_memory": status.get("hub_memory"),
        }
    with workspace.db() as db:
        key, _, revision, proposal = state(workspace, db, project)
        if proposal and proposal["status"] == "executing" and "change" in args:
            fail("실행 중인 캐시 정리 결과를 먼저 확인하세요.")
        if project and "change" in args:
            workspace_claims.available(workspace, db, project)
        source = disk.requester(actor)
        if "withdraw" in args:
            if (
                (proposal and "once" in proposal and source not in ("owner", proposal["requester"]))
                or not proposal
                or proposal["id"] != args["withdraw"]
                or (
                    proposal["status"] != "pending"
                    and not (proposal["status"] == "accepted" and "once" in proposal)
                )
                or ("once" not in proposal and "cleanup" not in proposal)
            ):
                fail("취소 가능한 디스크 제안을 확인하세요.")
            proposal["status"] = "withdrawn"
            if "once" in proposal:
                db.execute("DELETE FROM setting WHERE key=?", (disk.approved_key(project),))
            workspace.save(db, key, proposal)
            if "cleanup" in proposal:
                workspace_retention.invalidate(workspace, db)
        elif "proposal_id" in args:
            if not proposal or proposal["id"] != args["proposal_id"]:
                fail("이 범위에서 해당 제안을 찾을 수 없습니다.")
        elif proposal and (
            proposal["status"] == "pending"
            or (proposal["status"] == "accepted" and "once" in proposal)
        ):
            if proposal.get("change") != args["change"] or (
                "once" in proposal and source != proposal["requester"]
            ):
                fail("검토 중인 제안을 먼저 처리하세요.")
        else:
            proposal = {
                "id": uuid.uuid4().hex,
                "status": "pending",
                "expires": time.time() + 900,
                "scope": [project["id"], project["root"]] if project else [],
                "change": args["change"],
                "revision": revision,
            }
            if cleanup:
                # A declined or expired manual review must not turn into an automatic delete.
                db.execute("DELETE FROM setting WHERE key='cache_auto'")
                proposal["cleanup"] = cleanup
                proposal["expires"] = min(
                    proposal["expires"], cleanup.get("expires", proposal["expires"])
                )
            if "disk_once" in args["change"]:
                if not source:
                    fail("일회성 예산에는 연결을 유지하는 세션이나 관리 화면이 필요합니다.")
                proposal["requester"] = source
                proposal["once"] = once_details(workspace, db, project, args["change"]["disk_once"])
            workspace.save(db, key, proposal)
        return proposal_status(proposal)


def owner(workspace, project, body=None):
    if isinstance(body, dict) and body.get("decision") == "propose_storage":
        shape(body, ("decision", "disk_once", "cleanup"))
        if len(body) != 2:
            fail("일회성 디스크 예산이나 캐시 미리보기를 선택하세요.")
        return request(workspace, project, {k: v for k, v in body.items() if k != "decision"})
    if isinstance(body, dict) and body.get("decision") == "recover_cleanup":
        shape(body, ("decision",))
        if project or not workspace.path.is_file():
            fail("공용 설정에서 중단된 정리 기록을 확인하세요.")
        with workspace.db(write=False) as db:
            if not workspace.setting(db, "cache_in_progress"):
                fail("진행 중인 정리가 없습니다.")
        workspace_retention.recover(workspace)
        with workspace.db(write=False) as db:
            return {"in_progress": bool(workspace.setting(db, "cache_in_progress"))}
    if isinstance(body, dict) and body.get("decision") in (
        "apply_cleanup",
        "enable_cleanup",
        "disable_cleanup",
    ):
        return workspace_retention.owner(workspace, project, body)
    if isinstance(body, dict) and body.get("decision") == "withdraw":
        shape(body, ("decision", "id"), ("id",))
        return request(workspace, project, {"withdraw": body["id"]})
    if isinstance(body, dict) and body.get("decision") in ("inspect_claim", "release_claim"):
        shape(body, ("decision", "id", "revision", "target", "uid"), ("revision", "target"))
        release = body["decision"] == "release_claim"
        if release != bool(body.get("uid")):
            fail("PVC와 UID를 먼저 확인하세요.")
        return workspace_claims.review(
            workspace, project, body["revision"], body["target"], body.get("id"), body.get("uid")
        )
    if isinstance(body, dict) and body.get("decision") == "import":
        shape(body, ("decision", "import_file"), ("import_file",))
        return workspace_imports.preview(project, body["import_file"])
    with workspace.db() as db:
        key, config, revision, proposal = state(workspace, db, project)
        pending = proposal if proposal and proposal["status"] == "pending" else None
        if body is None:
            return {
                "revision": revision,
                "current": config,
                "pending": {k: v for k, v in pending.items() if k != "requester"}
                if pending
                else None,
                "cache_auto": bool(workspace.setting(db, "cache_auto")) if not project else False,
                "disk_review": proposal_status(proposal)
                if proposal and ("once" in proposal or "cleanup" in proposal)
                else None,
                **scope_info(workspace, project),
            }
        if project:
            workspace_claims.available(workspace, db, project)
        shape(body, ("revision", "decision", "id", "change"), ("revision", "decision"))
        if body["revision"] != revision:
            fail("설정이 변경됐습니다. 다시 열어 확인하세요.")
        decision = body["decision"]
        if decision == "save":
            shape(body, ("revision", "decision", "change"), ("change",))
            change = body["change"]
        else:
            shape(body, ("revision", "decision", "id"), ("id",))
            if decision not in ("accept", "reject") or not pending or pending["id"] != body["id"]:
                raise RpcError(-32602, "유효한 제안을 다시 확인하세요.")
            if decision == "accept" and "cleanup" in pending:
                fail("전용 빌더와 정리 대상을 확인하세요.")
            change = pending["change"]
            if "once" not in pending:
                pending.pop("change")
            pending["status"] = "accepted" if decision == "accept" else "rejected"
            workspace.save(db, key, pending)
        if decision == "reject":
            if pending and "cleanup" in pending:
                workspace_retention.invalidate(workspace, db)
            return {"saved": False}
        if decision == "accept" and pending and "once" in pending:
            details = once_details(workspace, db, project, change["disk_once"])
            if details != pending["once"]:
                fail("실행 구성 또는 디스크 한도가 바뀌었습니다.")
            workspace.save(
                db,
                disk.approved_key(project),
                {
                    **details,
                    "expires": pending["expires"],
                    "proposal_id": pending["id"],
                    "requester": pending["requester"],
                },
            )
            return {"saved": True, **proposal_status(pending)}
        validate_shape(project, change)
        if project:
            workspace.save_config(db, project, change, merge=True)
        else:
            updates = change["policy"]
            merged = {**config["policy"], **updates}
            if updates.get("observability") is False and "shadow" not in updates:
                merged["shadow"] = False
            if "quick_slot" not in updates and {"parallel", "per_project"}.intersection(updates):
                merged.pop("quick_slot", None)
            policy = get_policy(merged)
            workspace.save(db, "policy", policy)
    if not project:
        workspace.wake()
    return {"saved": True}
