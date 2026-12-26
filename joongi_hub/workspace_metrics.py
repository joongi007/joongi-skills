"""Bounded Compose and k3s telemetry. Store counters, never container inspection data."""

import hashlib
import http.client
import json
import math
import re
import socket
import statistics
import subprocess
import threading
import time
from pathlib import Path

MIB = 1024 * 1024
WINDOW = 720


class Engine(http.client.HTTPConnection):
    def __init__(self, path):
        super().__init__("localhost", timeout=1)
        self.path = path

    def connect(self):
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(1)
        self.sock.connect(self.path)


def counters(raw):
    memory = raw["memory_stats"]
    cpu = raw["cpu_stats"]
    io = raw.get("blkio_stats", {}).get("io_service_bytes_recursive") or []
    return {
        "memory_mib": math.ceil(memory["usage"] / MIB),
        "cpu": cpu["cpu_usage"]["total_usage"],
        "throttled": cpu.get("throttling_data", {}).get("throttled_periods"),
        **{
            op: sum(i["value"] for i in io if i["op"].lower() == op)
            for op in ("read", "write")
            if io
        },
    }


def collect(runtime, job):
    ids = runtime.docker(job, "ps", "--quiet").split()
    if len(ids) != len(job["preset"]["components"]):
        raise ValueError("incomplete")
    samples = []
    for identity in sorted(ids):
        if not re.fullmatch("[0-9a-f]{12,64}", identity):
            raise ValueError("invalid container")
        client = Engine(job["preset"]["docker_socket"])
        try:
            client.request("GET", f"/containers/{identity}/stats?stream=false&one-shot=true")
            response = client.getresponse()
            if response.status != 200:
                raise ValueError("stats unavailable")
            samples.append(counters(json.loads(response.read(524288))))
        finally:
            client.close()
    result = {
        k: sum(s[k] for s in samples)
        for k in samples[0]
        if all(s.get(k) is not None for s in samples)
    }
    return {
        **result,
        "time": time.time(),
        "group": hashlib.sha256(str(sorted(ids)).encode()).hexdigest()[:16],
    }


def baseline(history, now, mib, group):
    """Compare four five-minute floors after warm-up, within one uninterrupted run."""
    trend = history.get("trend")
    if not trend or trend["group"] != group or not 0 <= now - trend["last"] <= 90:
        trend = {"group": group, "start": now, "bins": []}
        history["trend"] = trend
    trend["last"] = now
    index = int((now - trend["start"]) // 300)
    if not index:
        return None
    bins = trend["bins"]
    if not bins or bins[-1]["index"] != index:
        bins.append({"index": index, "floor": mib, "count": 0})
        del bins[:-5]
    bins[-1]["floor"] = min(mib, bins[-1]["floor"])
    bins[-1]["count"] += 1
    if len(bins) < 5 or any(b["count"] < 4 for b in bins[:-1]):
        return None
    floors = [b["floor"] for b in bins[:-1]]
    rise = floors[-1] - floors[0]
    if rise < max(32, floors[0] * 0.2) or any(
        a >= b for a, b in zip(floors, floors[1:], strict=False)
    ):
        return None
    return {"floor_mib": floors, "rise_mib": rise, "window_minutes": 20, "observed_at": now}


class HubMemory:
    """Sample only the serving process on status reads, with no background polling."""

    def __init__(self):
        self.history = {}
        self.lock = threading.Lock()

    def sample(self, enabled):
        with self.lock:
            if not enabled:
                self.history.clear()
                return None
            now = time.time()
            last = self.history.get("sample", {})
            if 0 <= now - last.get("time", 0) < 15:
                return last
            try:
                status = Path("/proc/self/status").read_text(encoding="ascii", errors="replace")
                match = re.search(r"^VmRSS:\s+(\d+) kB$", status, re.M)
                if not match:
                    return None
                rss = math.ceil(int(match[1]) / 1024)
            except OSError:
                return None
            growth = baseline(self.history, now, rss, "hub")
            result = {"time": now, "rss_mib": rss, "growth": growth}
            self.history["sample"] = result
            return result


def record(history, current):
    old = history.get("last", {})
    elapsed = current["time"] - old.get("time", 0)
    if old and elapsed <= 0:
        return history
    if "pods" in current:
        current = dict(current)
        pods = current.pop("pods")
        # A pod has exactly one workload container. Drop departed replicas and cap each series.
        history["pods"] = {
            name: record(history.get("pods", {}).get(name, {}), item) for name, item in pods.items()
        }
    point = {"memory_mib": current["memory_mib"], "time": current["time"]}
    for key in ("cpu_millicores", "restarts", "oom"):
        if key in current:
            point[key] = current[key]
    if 0 < elapsed <= 90 and old.get("group") == current["group"]:
        for key, field, scale in (
            ("cpu", "cpu_millicores", 1e6),
            ("read", "read_kib_s", 1024),
            ("write", "write_kib_s", 1024),
            ("throttled", "throttled_periods", 1),
        ):
            if key in old and key in current and current[key] >= old[key]:
                point[field] = round(
                    (current[key] - old[key]) / scale / (1 if key == "throttled" else elapsed), 2
                )
    history["growth"] = baseline(history, current["time"], current["memory_mib"], current["group"])
    history["last"] = current
    history["points"] = (history.get("points", []) + [point])[
        -(90 if "component" in current else WINDOW) :
    ]
    return history


def distribution(values):
    ordered = sorted(values)
    return {
        "count": len(values),
        "min": ordered[0],
        "mean": round(statistics.mean(values), 2),
        "p50": statistics.median(ordered),
        "p95": ordered[math.ceil(len(values) * 0.95) - 1],
        "max": ordered[-1],
    }


def summarize(records, limits, *, since=None):
    points = [
        p
        for _, history in records
        for p in history.get("points", [])
        if since is None or p.get("time", 0) >= since
    ]
    stats = {
        k: distribution([p[k] for p in points if k in p])
        for k in sorted({k for p in points for k in p if k != "time"})
    }
    peak = stats.get("memory_mib", {}).get("max", 0)
    last = max((p.get("time", 0) for p in points), default=0)
    flags = []
    growth = next(
        (
            h["growth"]
            for _, h in records
            if h.get("growth") and (since is None or h["growth"]["observed_at"] >= since)
        ),
        None,
    )
    if growth:
        flags.append("memory_growth")
    if "restarts" in stats:
        if stats["restarts"]["max"]:
            flags.append("restarted")
        if stats["oom"]["max"]:
            flags.append("oom_killed")
        if stats.get("throttled_periods", {}).get("count", 0) < 10:
            flags.append("throttling_unknown")
        if any(
            s == "running" and time.time() - v.get("last", {}).get("time", 0) > 90
            for s, v in records
        ):
            flags.append("metrics_stale")
    if len(points) < 12 or stats.get("cpu_millicores", {}).get("count", 0) < 10:
        flags.append("insufficient_samples")
    if any(state == "failed" for state, _ in records):
        flags.append("failed_run")
    if stats.get("throttled_periods", {}).get("max", 0) > 0:
        flags.append("cpu_throttled")
    if any(
        p.get("memory_mib", 0) >= history.get("memory_limit_mib", limits["memory_mib"]) * 0.9
        for _, history in records
        for p in history.get("points", [])
        if since is None or p.get("time", 0) >= since
    ):
        flags.append("memory_pressure")
    recommended = None
    if not flags:
        cpu = stats["cpu_millicores"]
        recommended = {
            "cpu_millicores": min(
                limits["cpu_millicores"],
                max(100, math.ceil(max(cpu["p95"] * 1.25, cpu["max"]) / 100) * 100),
            ),
            "memory_mib": min(limits["memory_mib"], max(128, math.ceil(peak * 1.3 / 64) * 64)),
        }
    return {
        "samples": len(points),
        "growth": growth,
        "stats": stats,
        "peak_memory_mib": peak if points else None,
        "last_sample": last or None,
        "flags": flags,
        "recommended": recommended,
        "limits": limits,
    }


def capture(workspace, runtime, job):
    try:
        with workspace.db(write=False) as db:
            if not workspace.setting(db, "policy", {}).get("observability"):
                return
            key = "stats:" + job["id"]
            history = workspace.setting(db, key, {})
            if time.time() - history.get("last", {}).get("time", 0) < 14:
                return
        if job["preset"]["backend"] == "k3s":
            from joongi_hub import kube_metrics

            current = kube_metrics.collect(runtime, job)
        else:
            current = collect(runtime, job)
        with workspace.db() as db:
            if workspace.setting(db, "policy", {}).get("observability"):
                workspace.save(db, key, record(history, current))
    except (
        OSError,
        ValueError,
        TypeError,
        KeyError,
        AttributeError,
        subprocess.SubprocessError,
        http.client.HTTPException,
        OverflowError,
    ):
        # Monitoring must never change workload health.
        return
