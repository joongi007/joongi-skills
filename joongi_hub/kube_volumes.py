"""Pre-bound local Retain PVs. Only a job's own temporary claim is disposable."""

import json
import time
import uuid
from pathlib import Path

from joongi_hub.kube_guard import LABEL, OWNER
from joongi_hub.kube_resources import quantity
from joongi_hub.workspace_volumes import checked_directory, require_ignored, volume_path


def find(runtime, entry, claim):
    output = runtime.kube(entry, "get", "pvc", claim, "--ignore-not-found", "-o", "json")
    return json.loads(output) if output else None


def location(job, name):
    root = Path(job["root"])
    target = volume_path(root, job["profile"], job["name"], name)
    checked_directory(root, target)
    require_ignored(root, target)
    if not target.is_dir():
        raise ValueError("관리자가 프로젝트 전용 PV 경로를 준비해야 합니다.")
    return target


def ensure(runtime, job, name, unit):
    target = location(job, name)
    claim = unit["claim"]
    mode = unit.get("pvc_policy", "existing")
    if mode != "existing":
        cfg = job["preset"]
        labels = {OWNER: cfg["namespace_owner"], "hub.joongi.io/lifetime": mode}
        if mode == "temporary":
            labels[LABEL] = job["id"]
        current = find(runtime, job, claim)
        if current is None:
            pv = json.loads(runtime.kube(job, "get", "pv", unit["pv"], "-o", "json"))
            spec = pv["spec"]
            if (
                pv["metadata"].get("deletionTimestamp")
                or spec.get("claimRef")
                or spec.get("local", {}).get("path") != str(target)
                or spec.get("persistentVolumeReclaimPolicy") != "Retain"
                or spec.get("volumeMode", "Filesystem") != "Filesystem"
                or pv["status"].get("phase") != "Available"
                or quantity(spec["capacity"]["storage"], "storage", upper=False) != unit["pvc_mib"]
                or (mode == "temporary" and any(target.iterdir()))
            ):
                raise ValueError("로컬 PV 경로, 용량과 소유권을 확인하세요.")
            model = {
                "apiVersion": "v1",
                "kind": "PersistentVolumeClaim",
                "metadata": {"name": claim, "namespace": cfg["namespace"], "labels": labels},
                "spec": {
                    "accessModes": ["ReadWriteOnce"],
                    "volumeName": unit["pv"],
                    "storageClassName": spec.get("storageClassName", ""),
                    "resources": {"requests": {"storage": str(unit["pvc_mib"]) + "Mi"}},
                },
            }
            if mode == "temporary":
                intent = uuid.uuid4().hex
                model["metadata"]["annotations"] = {"hub.joongi.io/intent": intent}
                if callback := job.get("record_claim"):
                    callback(claim, {"intent": intent})
            job["admitted"] = True
            created = json.loads(
                runtime.kube(job, "create", "-f", "-", "-o", "json", payload=model)
            )
            if mode == "temporary":
                created_uid = created["metadata"]["uid"]
                if callback := job.get("record_claim"):
                    callback(claim, created_uid)
                job.setdefault("claim_ids", {})[claim] = created_uid
            for _ in range(20):
                current = find(runtime, job, claim)
                if current and current.get("status", {}).get("phase") == "Bound":
                    break
                time.sleep(0.25)
        if (
            not current
            or (
                mode == "temporary"
                and current["metadata"].get("uid") != job.get("claim_ids", {}).get(claim)
            )
            or current["spec"].get("volumeName") != unit["pv"]
            or any(current["metadata"].get("labels", {}).get(k) != v for k, v in labels.items())
        ):
            raise ValueError("다른 작업의 PVC를 인수할 수 없습니다.")
    return runtime.check_project_pvc(job, claim, target, unit.get("pvc_mib"))


def remove(runtime, job, unit, expected_uid=None):
    cfg = job["preset"]
    pvc = find(runtime, job, unit["claim"])
    if not pvc:
        return
    meta = pvc["metadata"]
    labels = meta.get("labels", {})
    mode = unit["pvc_policy"]
    recovering = mode == "temporary" and isinstance(expected_uid, dict)
    if recovering:
        # Recover a committed create whose reply was lost. Never adopt a namesake.
        intent = expected_uid.get("intent")
        if (
            not intent
            or meta.get("annotations", {}).get("hub.joongi.io/intent") != intent
            or meta.get("namespace") != cfg["namespace"]
            or meta.get("name") != unit["claim"]
        ):
            return
        expected_uid = meta.get("uid")
    if mode == "temporary" and (not expected_uid or meta.get("uid") != expected_uid):
        # A conflicting or recreated claim belongs to another run.
        job["preserved"] = True
        return
    if (
        not meta.get("uid")
        or not cfg.get("namespace_owner")
        or labels.get(OWNER) != cfg["namespace_owner"]
        or labels.get("hub.joongi.io/lifetime") != mode
        or pvc["spec"].get("volumeName") != unit["pv"]
        or (mode == "temporary" and labels.get(LABEL) != job["id"])
        or (mode == "retain" and meta["uid"] != expected_uid)
        or mode not in ("temporary", "retain")
    ):
        raise ValueError("PVC 소유권을 확인할 수 없습니다.")
    if recovering:
        registry = job.setdefault("claim_ids", {})
        if remember := job.get("pin_uid"):
            remember("claim:", registry, unit["claim"], meta["uid"])
        registry[unit["claim"]] = meta["uid"]
    ns = cfg["namespace"]
    path = f"/api/v1/namespaces/{ns}/persistentvolumeclaims/" + unit["claim"]
    runtime.kube(
        job,
        "delete",
        "--raw",
        path,
        "-f",
        "-",
        payload={
            "apiVersion": "v1",
            "kind": "DeleteOptions",
            "preconditions": {"uid": meta["uid"]},
        },
    )
    if find(runtime, job, unit["claim"]):
        raise ValueError("PVC 삭제 완료 대기")
