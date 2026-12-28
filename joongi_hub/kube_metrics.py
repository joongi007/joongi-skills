"""Pod metrics without nodes/proxy, exec, host mounts or container environment inspection."""

import hashlib
import json
import re
import time
from datetime import datetime
from pathlib import Path

from joongi_hub.kube_guard import LABEL
from joongi_hub.kube_resources import quantity, require


def throttle(uid, identity, qos, root=Path("/sys/fs/cgroup")):
    """Read only known local cgroup v2 layouts, and only the owned container's counter."""
    if not re.fullmatch("[a-f0-9-]{36}", uid) or not re.fullmatch(
        "containerd://[a-f0-9]{64}", identity
    ):
        return None
    code = identity.split("//", 1)[1]
    if qos not in ("Guaranteed", "Burstable", "BestEffort"):
        return None
    group = qos.lower() if qos != "Guaranteed" else ""
    sub = "kubepods" + ("-" + group if group else "")
    paths = [
        root / "kubepods" / group / ("pod" + uid) / code,
        root
        / "kubepods.slice"
        / (sub + ".slice" if group else "")
        / (sub + "-pod" + uid.replace("-", "_") + ".slice")
        / ("cri-containerd-" + code + ".scope"),
    ]
    for path in paths:
        try:
            data = (path / "cpu.stat").read_text(encoding="ascii")
        except OSError:
            continue
        value = re.search(r"^nr_throttled (\d+)$", data, re.M)
        if value:
            return int(value[1])
    return None


def collect(runtime, job):
    config = job["preset"]
    ns = config["namespace"]
    selector = LABEL + "=" + job["id"]
    pods = json.loads(runtime.kube(job, "get", "pods", "-l", selector, "-o", "json"))["items"]
    api = f"/apis/metrics.k8s.io/v1beta1/namespaces/{ns}/pods"
    raw = json.loads(
        runtime.kube(job, "get", "--raw", api + "?labelSelector=" + LABEL + "%3D" + job["id"])
    )
    data = {
        item["metadata"]["name"]: item
        for item in raw["items"]
        if item["metadata"]["namespace"] == ns
    }
    now = time.time()
    items = {}
    expected = {key: unit.get("replicas", 1) for key, unit in config["components"].items()}
    for pod in pods:
        meta = pod["metadata"]
        status = pod["status"]
        name = meta["name"]
        uid = meta["uid"]
        require(
            meta["namespace"] == ns
            and meta["labels"][LABEL] == job["id"]
            and not meta.get("deletionTimestamp")
            and status["phase"] == "Running"
            and name not in items
        )
        live = data[name]
        measured = datetime.fromisoformat(live["timestamp"].replace("Z", "+00:00")).timestamp()
        statuses = status["containerStatuses"] + status.get("initContainerStatuses", [])
        names = {v["name"]: v for v in statuses}
        count = len(config["components"]) if config.get("steps") else 1
        require(
            -1 <= now - measured <= 75
            and len(live["containers"]) == len(statuses) == len(names) == count
        )
        for sample in live["containers"]:
            key = sample["name"]
            info = names[key]
            label = name + "/" + key if count > 1 else name
            require(label not in items)
            require(key in expected and key == info["name"] and "running" in info["state"])
            started = info["state"]["running"]["startedAt"]
            require(measured >= datetime.fromisoformat(started.replace("Z", "+00:00")).timestamp())
            expected[key] -= 1
            ident = info["containerID"]
            kills = info.get("lastState", {}).get("terminated", {}).get("reason") == "OOMKilled"
            items[label] = {
                "time": measured,
                "component": key,
                "group": hashlib.sha256((uid + ident).encode()).hexdigest()[:16],
                "cpu_millicores": quantity(sample["usage"]["cpu"], "cpu"),
                "memory_mib": quantity(sample["usage"]["memory"], "memory"),
                "restarts": int(info["restartCount"]),
                "oom": int(kills),
            }
            counter = throttle(uid, ident, status.get("qosClass"))
            if counter is not None:
                items[label]["throttled"] = counter
    require(items and not any(expected.values()))
    points = list(items.values())
    keys = ("memory_mib", "cpu_millicores", "restarts", "oom", "throttled")
    combined = {k: sum(v[k] for v in points) for k in keys if all(k in v for v in points)}
    combined.update(
        time=min(v["time"] for v in points),
        group=hashlib.sha256(json.dumps(sorted(v["group"] for v in points)).encode()).hexdigest()[
            :16
        ],
        pods=items,
    )
    return combined
