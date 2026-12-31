"""Persist a creation intent before contacting the API, then pin each workload UID."""

import json
import uuid

from joongi_hub import kube_guard

MARK = "hub.joongi.io/creation"
ENDPOINTS = {
    "Deployment": ("apis/apps/v1", "deployments"),
    "Job": ("apis/batch/v1", "jobs"),
    "Service": ("api/v1", "services"),
}


class UnconfirmedOwnership(ValueError):
    """Cleanup must retain its reservation until the original object is gone."""


def identity(kind, name):
    return kind + "/" + name


def expected(registry, kind, name):
    key = "svc" if kind == "Service" else kind.lower()
    return registry.get(identity(kind, name), registry.get(key))


def matches(registry, kind, item):
    meta = item["metadata"]
    if not meta.get("uid"):
        return False
    pinned = expected(registry, kind, meta["name"])
    if pinned:
        return pinned == meta["uid"]
    # Only an unacknowledged create may fall back to its original intent.
    return bool(
        registry.get("intent") and meta.get("annotations", {}).get(MARK) == registry["intent"]
    )


def create(runtime, work, objects, verify):
    ids = {"intent": uuid.uuid4().hex}
    if pin := work.get("resource_ids", {}).get("cleanup"):
        ids["cleanup"] = pin
    work["resource_ids"] = ids
    remember = work.get("record_objects", lambda _: None)
    remember(ids)
    for item in sorted(objects, key=lambda i: i["kind"] == "Secret"):
        kind = item["kind"]
        meta = item["metadata"]
        meta["annotations"] = {MARK: ids["intent"]}
        name = meta["name"]
        if kind == "Secret":
            controller = "Job" if work["preset"]["kind"] == "job" else "Deployment"
            parent = name.removesuffix("-input")
            ref = identity(controller, parent)
            # Garbage collection follows this UID even if the create reply is lost.
            meta["ownerReferences"] = [
                {
                    "apiVersion": ENDPOINTS[controller][0].removeprefix("apis/"),
                    "kind": controller,
                    "name": parent,
                    "uid": ids[ref],
                }
            ]
        if verify:
            verify()
        work["admitted"] = True
        uid = runtime.kube(
            work, "create", "-f", "-", "-o", "jsonpath={.metadata.uid}", payload=item
        )
        if not uid:
            raise ValueError("Missing Kubernetes UID")
        if kind != "Secret":
            ids[identity(kind, name)] = uid
            remember(ids)


def fetch(runtime, work, kind, name):
    data = runtime.kube(work, "get", ENDPOINTS[kind][1], name, "--ignore-not-found", "-o", "json")
    return json.loads(data) if data else None


def check_services(runtime, work):
    cfg = work["preset"]
    for component, unit in cfg["components"].items():
        port = unit.get("port")
        if not port:
            continue
        name = f"jh-{work['id']}-{component}"
        item = fetch(runtime, work, "Service", name)
        if not item or not matches(work.get("resource_ids", {}), "Service", item):
            raise ValueError("Service replaced")
        meta = item["metadata"]
        spec = item["spec"]
        labels = {kube_guard.LABEL: work["id"], "app.kubernetes.io/name": name}
        ports = spec["ports"]
        if (
            meta["name"] != name
            or meta.get("deletionTimestamp")
            or meta.get("namespace") != cfg["namespace"]
            or any(meta.get("labels", {}).get(k) != v for k, v in labels.items())
            or spec.get("type") != "ClusterIP"
            or spec.get("selector") != labels
            or spec.get("externalIPs")
            or len(ports) != 1
            or ports[0].get("protocol", "TCP") != "TCP"
            or ports[0].get("port") != port
            or ports[0].get("targetPort") != port
        ):
            raise ValueError("Service changed")


def job_condition(item):
    """Failure takes precedence over a cached exit or a delayed completion condition."""
    complete = None
    for condition in item.get("status", {}).get("conditions", []):
        if condition.get("status") != "True":
            continue
        if condition.get("type") in {"Failed", "FailureTarget"}:
            return condition
        if condition.get("type") == "Complete":
            complete = condition
    return complete


def owned_resource(runtime, work, kind, name, component, *, initial=False):
    """Apply identical ownership and outcome checks before and after a delete request."""
    item = fetch(runtime, work, kind, name)
    if not item:
        return None
    meta = item["metadata"]
    if (
        meta.get("name") != name
        or meta.get("namespace") != work["preset"]["namespace"]
        or not meta.get("uid")
    ):
        raise UnconfirmedOwnership()
    registry = work.setdefault("resource_ids", {})
    pinned = expected(registry, kind, name)
    if pinned and pinned != meta["uid"]:
        work["preserved"] = True
        if kind in {"Deployment", "Job"}:
            work.setdefault("preserved_controllers", set()).add(component)
        return None
    if meta.get("labels", {}).get(kube_guard.LABEL) != work["id"] or not matches(
        registry, kind, item
    ):
        raise UnconfirmedOwnership()
    if not pinned:
        key = identity(kind, name)
        if remember := work.get("pin_uid"):
            remember("kuids:", registry, key, meta["uid"])
        registry[key] = meta["uid"]
    if kind == "Job" and (confirm := work.get("confirm_job")):
        confirm(item, initial and not meta.get("deletionTimestamp"))
    return meta


def stop(runtime, work):
    cfg = work["preset"]
    controller = "Job" if cfg["kind"] == "job" else "Deployment"
    pending = False
    for component, unit in cfg["components"].items():
        if cfg.get("steps") and component != cfg["steps"][-1]:
            continue
        name = f"jh-{work['id']}-{component}"
        kinds = (
            ["Service", controller]
            if controller == "Deployment" and unit.get("port")
            else [controller]
        )
        for kind in kinds:
            meta = owned_resource(runtime, work, kind, name, component, initial=True)
            if not meta:
                continue
            if not meta.get("deletionTimestamp"):
                api, resource = ENDPOINTS[kind]
                path = f"/{api}/namespaces/{cfg['namespace']}/{resource}/{name}"
                runtime.kube(
                    work,
                    "delete",
                    "--raw",
                    path,
                    "-f",
                    "-",
                    payload={
                        "apiVersion": "v1",
                        "kind": "DeleteOptions",
                        "preconditions": {"uid": meta["uid"]},
                        "propagationPolicy": "Foreground",
                    },
                )
            pending |= bool(owned_resource(runtime, work, kind, name, component))
    if pending:
        raise ValueError("Waiting for Kubernetes cleanup")
