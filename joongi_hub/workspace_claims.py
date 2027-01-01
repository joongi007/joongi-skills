"""Review and detach only inactive Hub-created retained claims. Never remove the PV or data."""

import json
import re
import subprocess
import time
from contextlib import contextmanager

from joongi_hub import kube_guard, kube_volumes
from joongi_hub.errors import RpcError
from joongi_hub.workspace_runtime import Runtime

SCHEMA = {
    "type": "object",
    "properties": {"preset": {"type": "string"}, "component": {"type": "string"}},
    "required": ["preset", "component"],
    "additionalProperties": False,
}


def validate(project, target):
    from joongi_hub.workspace import identifier, shape

    if not project:
        raise RpcError(-32602, "PVC가 속한 프로젝트를 먼저 선택하세요.")
    shape(target, ("preset", "component"), ("preset", "component"))
    identifier(target["preset"])
    identifier(target["component"], r"[a-z][a-z0-9-]{0,15}")


def lock(project):
    return "claim-maintenance:" + project["id"]


def available(workspace, db, project):
    if workspace.setting(db, lock(project), 0) > time.time():
        raise RpcError(
            -32043, "이 프로젝트에서 PVC 상태를 확인하고 있습니다. 잠시 뒤 다시 시도하세요."
        )


@contextmanager
def reserve(workspace, project, revision, target, proposal_id):
    from joongi_hub import workspace_colima
    from joongi_hub.workspace_settings import scope_info, state

    validate(project, target)
    with workspace.db() as db:
        available(workspace, db, project)
        key, _, current, pending = state(workspace, db, project)
        if current != revision or (
            proposal_id
            and (
                not pending
                or pending["id"] != proposal_id
                or pending["status"] != "pending"
                or pending.get("change") != {"release_claim": target}
            )
        ):
            raise RpcError(-32602, "제안이나 실행 구성이 변경됐습니다. 다시 확인하세요.")
        scope = project["id"], project["root"]
        row = db.execute(
            "SELECT config FROM presets WHERE profile=? AND root=? AND name=?",
            (*scope, target["preset"]),
        ).fetchone()
        cfg = json.loads(row["config"]) if row else {}
        unit = cfg.get("components", {}).get(target["component"], {})
        if (
            cfg.get("namespace_owner") != scope_info(workspace, project)["namespace_owner"]
            or unit.get("pvc_policy") != "retain"
        ):
            raise RpcError(-32602, "이 프로젝트에서 만든 retain PVC만 해제할 수 있습니다.")
        vm = workspace.setting(db, "policy", {}).get("_colima")
        workspace_colima.validate_preset(vm, cfg, project["root"])
        if vm and workspace_colima.blocked(workspace, db):
            raise RpcError(-32602, "Colima VM을 먼저 시작하세요.")
        for item in db.execute(
            "SELECT config FROM jobs WHERE profile=? AND root=? AND finished IS NULL", scope
        ):
            other = json.loads(item["config"])
            if other.get("namespace") == cfg["namespace"] and any(
                u.get("claim") == unit["claim"] for u in other["components"].values()
            ):
                raise RpcError(-32602, "이 PVC를 사용하는 작업부터 종료하세요.")
        until = time.time() + 180
        workspace.save(db, lock(project), until)
    try:
        if vm:
            workspace_colima.probe.verify(vm)
        yield (
            {
                "preset": cfg,
                "name": target["preset"],
                "root": project["root"],
                "profile": project["id"],
            },
            unit,
            until,
        )
    finally:
        with workspace.db() as db:
            if workspace.setting(db, lock(project)) == until:
                db.execute("DELETE FROM setting WHERE key=?", (lock(project),))


def review(workspace, project, revision, target, proposal_id=None, uid=None):
    from joongi_hub.workspace_settings import state

    runtime = Runtime()
    try:
        with reserve(workspace, project, revision, target, proposal_id) as (job, unit, until):
            ns = job["preset"]["namespace"]
            owner = job["preset"]["namespace_owner"]
            meta = json.loads(runtime.kube(job, "get", "ns", ns, "-o", "json"))["metadata"]
            if meta["labels"].get(kube_guard.OWNER) != owner or meta.get("deletionTimestamp"):
                raise ValueError
            location = kube_volumes.location(job, target["component"])
            runtime.check_project_pvc(job, unit["claim"], location, unit["pvc_mib"])
            live = kube_volumes.find(runtime, job, unit["claim"])
            labels = live["metadata"]["labels"]
            if (
                labels.get(kube_guard.OWNER) != owner
                or labels.get("hub.joongi.io/lifetime") != "retain"
                or live["spec"]["volumeName"] != unit["pv"]
            ):
                raise ValueError
            pods = json.loads(runtime.kube(job, "get", "pods", "-o", "json"))["items"]
            if any(
                v.get("persistentVolumeClaim", {}).get("claimName") == unit["claim"]
                for pod in pods
                for v in pod["spec"].get("volumes", [])
            ):
                raise RpcError(-32602, "사용 중인 Pod가 있습니다. 종료 후 다시 확인하세요.")
            identity = live["metadata"]["uid"]
            if not uid:
                return {
                    "uid": identity,
                    "claim": unit["claim"],
                    "pv": unit["pv"],
                    "namespace": ns,
                    "pvc_mib": unit["pvc_mib"],
                    "revision": revision,
                    "status": "review_required",
                    "notice": "PVC만 해제합니다. 원본 데이터와 PV는 "
                    "남습니다. 재사용은 관리자가 준비해야 합니다.",
                }
            if (
                not isinstance(uid, str)
                or not re.fullmatch("[0-9a-f-]{36}", uid)
                or uid != identity
            ):
                raise ValueError
            with workspace.db(write=False) as db:
                key, _, current, pending = state(workspace, db, project)
                if (
                    current != revision
                    or workspace.setting(db, lock(project)) != until
                    or time.time() + 45 >= until
                    or (
                        proposal_id
                        and (
                            not pending
                            or pending["id"] != proposal_id
                            or pending["status"] != "pending"
                        )
                    )
                ):
                    raise ValueError
            if job["preset"].get("_colima_id"):
                from joongi_hub import workspace_colima

                with workspace.db(write=False) as db:
                    vm = workspace.setting(db, "policy", {}).get("_colima")
                workspace_colima.validate_preset(vm, job["preset"], job["root"])
                workspace_colima.probe.verify(vm)
            kube_volumes.remove(runtime, job, unit, uid)
            if proposal_id:
                with workspace.db() as db:
                    current = workspace.setting(db, key)
                    if current and current["id"] == proposal_id:
                        current.pop("change", None)
                        workspace.save(db, key, {**current, "status": "accepted"})
            return {"status": "detached", "data_deleted": False}
    except (ValueError, OSError, TypeError, AttributeError, KeyError, subprocess.SubprocessError):
        raise RpcError(
            -32602, "PVC 상태를 확인하세요. UID·PV·프로젝트 경로가 일치해야 합니다."
        ) from None
    finally:
        runtime.close()
