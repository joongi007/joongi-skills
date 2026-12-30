"""Owner-reviewed workspace edits. MCP can propose, but never apply, a change."""

import hashlib
import json
import time
import uuid

from joongi_hub import execution, kube_guard, workspace_claims, workspace_imports, worktrees
from joongi_hub.errors import RpcError
from joongi_hub.profiles import Projects
from joongi_hub.workspace import DEFAULTS, fail, get_policy, identifier, shape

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
                **(
                    {
                        "import_file": workspace_imports.PREVIEW_SCHEMA,
                        "release_claim": workspace_claims.SCHEMA,
                    }
                    if project
                    else {}
                ),
            },
            "additionalProperties": False,
        },
    }


def current(db, workspace, project):
    if not project:
        policy = workspace.setting(db, "policy", DEFAULTS)
        return {"policy": {**DEFAULTS, "quick_slot": False, **policy}}
    rows = db.execute(
        "SELECT name, config FROM presets WHERE profile=? AND root=? ORDER BY name",
        (project["id"], project["root"]),
    )
    presets = {}
    for row in rows:
        config = json.loads(row["config"])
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
    revision = hashlib.sha256(
        json.dumps([scope, config, identities, checkouts], sort_keys=True).encode()
    ).hexdigest()
    proposal = workspace.setting(db, key)
    if proposal and proposal["scope"] != scope:
        proposal = None
    if proposal and proposal["status"] == "pending":
        if proposal["expires"] <= time.time() or proposal["revision"] != revision:
            proposal = {**proposal, "status": "expired"}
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


def request(workspace, project, args):
    shape(args, ("change", "proposal_id", "import_file", "release_claim"))
    if len(args) > 1:
        fail("설정 제안과 결과 확인은 따로 요청하세요.")
    if "import_file" in args:
        return workspace_imports.preview(project, args["import_file"])
    if "change" in args:
        validate_shape(project, args["change"])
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
            "input_cleanup_pending": status.get("input_cleanup_pending", False),
            "presets": presets,
            **{k: status[k] for k in ("checkout_changed", "guidance") if k in status},
            **({"requires_hub": blocked} if blocked else {}),
            "jobs": len(status.get("jobs", [])),
            "hub_memory": status.get("hub_memory"),
        }
    with workspace.db() as db:
        key, _, revision, proposal = state(workspace, db, project)
        if project and "change" in args:
            workspace_claims.available(workspace, db, project)
        if "proposal_id" in args:
            if not proposal or proposal["id"] != args["proposal_id"]:
                fail("이 범위에서 해당 제안을 찾을 수 없습니다.")
        elif proposal and proposal["status"] == "pending":
            if proposal["change"] != args["change"]:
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
            workspace.save(db, key, proposal)
        result = {"proposal_id": proposal["id"], "status": proposal["status"]}
        if proposal["status"] == "pending":
            result["review"] = (
                "관리 화면에서 같은 범위의 실행 작업 → 설정과 제안을 여세요. 15분 안에 검토하세요."
            )
        return result


def owner(workspace, project, body=None):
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
                "pending": pending,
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
            change = pending["change"]
            pending.pop("change")
            pending["status"] = "accepted" if decision == "accept" else "rejected"
            workspace.save(db, key, pending)
        if decision == "reject":
            return {"saved": False}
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
