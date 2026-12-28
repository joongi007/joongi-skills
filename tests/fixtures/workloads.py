"""Disposable three-process workload. No dependencies, downloads or real credentials."""

import http.client
import json
import re
import secrets
import subprocess
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from joongi_hub.workspace import tick
from joongi_hub.workspace_runtime import Runtime
from tests.test_workload_steps import new_worktrees
from tests.test_workspace import sample

DB = """
import os, socket, sqlite3, resource
db=sqlite3.connect('/tmp/sample.db')
db.execute('create table if not exists sample(id integer primary key,value text)')
db.execute('insert or ignore into sample values (1,?)',(os.environ['CASE'],))
db.commit()
s=socket.create_server(('0.0.0.0',17891))
while True:
 c,_=s.accept()
 with c:
  key=db.execute('select value from sample').fetchone()[0]
  try:
   c.sendall(f'{key} {resource.getrusage(0).ru_maxrss}'.encode())
  except ConnectionError:
   continue
"""
API = """
import os, socket, resource
from http.server import BaseHTTPRequestHandler,HTTPServer
class API(BaseHTTPRequestHandler):
 def do_GET(self):
  with socket.create_connection((os.environ['DB'],17891),2) as c:
   data=c.makefile("rb").read(128)
  self.send_response(200)
  self.end_headers()
  self.wfile.write(data+b' '+str(resource.getrusage(0).ru_maxrss).encode())
HTTPServer(('0.0.0.0',17892),API).serve_forever()
"""
CHECK = """
import os, resource, urllib.request
with urllib.request.urlopen('http://'+os.environ['API']+':17892/',timeout=10) as r:
 key,db,api=r.read().decode().split()
 assert key==os.environ['CASE']
print('JH_METRIC',int(db),int(api),resource.getrusage(0).ru_maxrss,flush=True)
"""
READY = {
    "db": "import socket; assert socket.create_connection(('127.0.0.1',17891),2).recv(128)",
    "api": "import urllib.request; assert urllib.request.urlopen('http://127.0.0.1:17892/',timeout=2).read()",
}


def workload(backend, image, identity):
    def host(name):
        return name if backend["backend"] == "compose" else "127.0.0.1"

    components = {}
    for name, program, env in (
        ("db", DB, {"CASE": identity}),
        ("api", API, {"DB": host("db")}),
        ("test", CHECK, {"API": host("api"), "CASE": identity}),
    ):
        components[name] = {
            "image": image,
            "command": ["python3", "-c", program],
            "environment": env,
            "memory_mib": 128,
            "cpu_millicores": 250,
        }
        if name in READY:
            components[name]["ready"] = ["python3", "-c", READY[name]]
    return {
        **backend,
        "kind": "job",
        "steps": ["db", "api", "test"],
        "components": components,
        "seconds": 120,
        "disk_mib": 128,
    }


def invoke(hub, name, **args):
    result = hub.rpc(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": name, "arguments": args},
        },
        {"version": "2025-11-25", "ready": True, "local_owner": True, "owner": "stdio-fixture"},
    )
    if "error" in result:
        raise AssertionError(result["error"]["message"])
    return json.loads(result["result"]["content"][0]["text"])


def remaining(case, jobs, backend):
    left = 0
    for row in jobs:
        if backend == "compose":
            for cmd in (["ps", "-aq"], ["network", "ls", "-q"], ["volume", "ls", "-q"]):
                value = subprocess.check_output(
                    [
                        "docker",
                        "--host",
                        "unix:///var/run/docker.sock",
                        *cmd,
                        "--filter",
                        "label=com.docker.compose.project=jh-" + row["id"],
                    ],
                    timeout=15,
                )
                left += len(value.splitlines())
        else:
            names = case.cluster.admin(
                "-n",
                case.cluster.namespace(row["profile"]),
                "get",
                "deployments,replicasets,jobs,pods,services,pvc",
                "-l",
                "io.joongi.workspace=" + row["id"],
                "-o",
                "name",
            )
            left += len(names.splitlines())
    return left


def host_memory_mib():
    """Observed Linux host memory includes the runner and other workloads."""
    info = {}
    for row in Path("/proc/meminfo").read_text(encoding="ascii").splitlines():
        key, _, rest = row.partition(":")
        if key in {"MemTotal", "MemAvailable"}:
            info[key] = int(rest.split()[0])
    return round((info["MemTotal"] - info["MemAvailable"]) / 1024, 2)


def measure(case, profiles, count, backend):
    stopped = threading.Event()
    points = []

    def observe():
        while not stopped.wait(0.25):
            points.append(host_memory_mib())

    sampling = True
    try:
        points.append(host_memory_mib())
        with ThreadPoolExecutor(max_workers=1) as pool:
            observer = pool.submit(observe)
            sampling = False
            try:
                stats = run_batch(case, profiles, count, backend)
            finally:
                stopped.set()
            sampling = True
            observer.result()
    except Exception:
        if sampling:
            print(
                "WORKLOAD_FAILURE",
                json.dumps({"backend": backend, "projects": count, "stage": "host_memory"}),
                flush=True,
            )
        raise
    stats.update(host_baseline_mib=points[0], host_peak_mib=max(points), host_samples=len(points))
    print("WORKLOAD_RESULT", json.dumps(stats, sort_keys=True), flush=True)


class KubeTrace:
    """Record stage times on this synthetic workload without extra kubectl calls."""

    def __init__(self, kube):
        self.kube = kube
        self.by_job = {}
        self.lock = threading.Lock()

    def __call__(self, entry, *args, **kwargs):
        if args[:2] not in (("get", "job"), ("get", "pods"), ("get", "jobs")):
            return self.kube(entry, *args, **kwargs)
        start = time.monotonic()
        try:
            data = self.kube(entry, *args, **kwargs)
            if args[1] == "jobs":
                items = [json.loads(data)] if data else []
            else:
                items = json.loads(data)["items"]
        except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as error:
            self.record(entry, start, {"read_error": type(error).__name__})
            raise
        if not items:
            empty = {"last_empty": args[1]}
            if args[1] == "jobs":
                empty["cleanup_job"] = None
            self.record(entry, start, empty)
        for item in items:
            status = item.get("status", {})
            fields = {
                "created": item["metadata"].get("creationTimestamp"),
                "started": status.get("startTime"),
            }
            fields.update(
                {
                    condition["type"]: condition.get("lastTransitionTime")
                    for condition in status.get("conditions", [])
                    if condition.get("status") == "True"
                    and condition["type"] in {"PodScheduled", "Failed", "FailureTarget", "Complete"}
                }
            )
            for container in [
                *status.get("initContainerStatuses", []),
                *status.get("containerStatuses", []),
            ]:
                if container["name"] not in READY and container["name"] != "test":
                    continue
                phase, times = next(iter(container.get("state", {}).items()), ("unknown", {}))
                fields[container["name"]] = [
                    phase,
                    container.get("started"),
                    container.get("restartCount"),
                    times.get("reason"),
                    times.get("startedAt"),
                    times.get("finishedAt"),
                ]
            self.record(entry, start, {"cleanup_job" if args[1] == "jobs" else args[1]: fields})
        return data

    def record(self, entry, start, fields):
        with self.lock:
            row = self.by_job.setdefault(entry["id"], {})
            if "cleanup_job" in fields:
                reads = row.setdefault("cleanup_reads", [])
                row["cleanup_count"] = row.get("cleanup_count", 0) + 1
                current = fields.pop("cleanup_job")
                if not reads or reads[-1] != current:
                    reads.append(current)
                # Keep the first read, failure evidence and final observation across retries.
                if len(reads) > 3:
                    failure = {"Failed", "FailureTarget"}.intersection(reads[1] or {})
                    del reads[2 if failure else 1]
            row.update(fields)
            row["max_read_s"] = max(row.get("max_read_s", 0), round(time.monotonic() - start, 2))


def run_batch(case, profiles, count, backend):
    key = "run-" + secrets.token_hex(5)

    def submit(hub):
        info = invoke(hub, "hub_workspace_capacity")
        item = next(r for r in info["presets"] if r["name"] == "suite")
        args = {"request_id": key, "preset": "suite", "revision": item["revision"]}
        result = invoke(hub, "hub_workspace_submit", **args)
        case.assertEqual(invoke(hub, "hub_workspace_submit", **args)["id"], result["id"])
        return result["id"]

    start = time.monotonic()
    trace_kube = KubeTrace(case.runtime.kube)
    stage = "prepare"
    ids, rows, transitions = [], [], {}
    try:
        scopes = [case.hub.scoped(k) for k in profiles[:count]]
        before = case.ws.path.stat().st_size
        stage = "submit"
        with ThreadPoolExecutor(max_workers=count) as pool:
            ids = list(pool.map(submit, scopes))
        case.assertEqual(len(set(ids)), count)
        peak = 0
        finished = []
        transitions = {identity: [] for identity in ids}
        # Each pair has its own 120s execution limit. Queueing consumes batch time only.
        timeout = 60 + 120 * ((count + 1) // 2)
        stage = "execute"
        while time.monotonic() - start < timeout:
            with patch.object(case.runtime, "kube", trace_kube):
                tick(case.ws, case.runtime, sample())
            rows = [case.ws.status(None, identity) for identity in ids]
            for row in rows:
                trace = transitions[row["id"]]
                point = [
                    row["state"],
                    row.get("note") or "",
                    row.get("waiting_step") or row.get("failed_step") or "",
                ]
                if len(trace) < 16 and (not trace or trace[-1][1:] != point):
                    trace.append([round(time.monotonic() - start, 2), *point])
            active = [r for r in rows if r["started"] and not r["finished"]]
            peak = max(peak, len(active))
            case.assertLessEqual(len(active), 2)
            finished = [r for r in rows if r["finished"]]
            if len(finished) == count:
                break
            # Use the worker's normal observation cadence on single-node k3s.
            time.sleep(5 if backend == "k3s" else 0.3)
        case.assertEqual(len(finished), count, [(r["state"], r["note"]) for r in rows])
        elapsed = time.monotonic() - start
        memory = []
        for hub, identity in zip(scopes, ids, strict=True):
            stage = "status"
            status = invoke(hub, "hub_workspace_status", id=identity)
            evidence = {k: status.get(k) for k in ("note", "failed_step", "started", "finished")}
            evidence["transitions_s"] = transitions[identity]
            case.assertEqual(status["state"], "succeeded", evidence)
            stage = "metrics"
            values = re.findall(r"JH_METRIC (\d+) (\d+) (\d+)", status["log"] or "")
            case.assertEqual(len(values), 1)
            memory.append(sum(map(int, values[0])) / 1024)
        stage = "replay"
        case.assertEqual(set(ids), {submit(h) for h in scopes})
        stage = "cleanup"
        for row in finished:
            case.assertEqual(row.get("cleanup"), "released")
        leftovers = remaining(case, finished, backend)
        case.assertEqual(leftovers, 0)
        roots = [case.projects[p]["root"] for p in profiles[:count]]
        retained = sum(
            p.stat().st_size
            for root in roots
            for p in (Path(root) / ".local").rglob("*")
            if p.is_file()
        )
        case.assertEqual(retained, 0)
        stats = {
            "backend": backend,
            "projects": count,
            "finished": len(finished),
            "peak_reservations": peak,
            "wall_s": round(elapsed, 2),
            "transitions_s": list(transitions.values()),
            "reserved_s": [round(r["finished"] - r["started"], 2) for r in finished],
            "wait_s": [round(r["started"] - r["created"], 2) for r in finished],
            "end_to_end_s": [round(r["finished"] - r["created"], 2) for r in finished],
            "max_process_peak_sum_mib": round(max(memory), 2),
            "leftover_objects": leftovers,
            "released": sum(r.get("cleanup") == "released" for r in finished),
            "project_data_bytes": retained,
            "sqlite_file_growth_bytes": case.ws.path.stat().st_size - before,
        }
        return stats
    except Exception:
        print(
            "WORKLOAD_FAILURE",
            json.dumps(
                {
                    "stage": stage,
                    "backend": backend,
                    "projects": count,
                    "transitions_s": list(transitions.values()),
                    "elapsed_s": round(time.monotonic() - start, 2),
                    "cleanup": [r.get("cleanup") for r in rows],
                    "k3s": [trace_kube.by_job.get(identity) for identity in ids]
                    if backend == "k3s"
                    else [],
                }
            ),
            flush=True,
        )
        raise


def check_worktree_ports(case, image):
    # Same repository, service and request names. Each checkout must have its own data.
    backend = case.backend["backend"]
    jobs = []
    for name, path in zip(("first", "second"), new_worktrees(case.root), strict=True):
        project = case.hub.projects.put({"id": name, "root": str(path)})
        case.projects[name] = project
        opts = case.backend if backend == "compose" else case.cluster.context(name)
        service = {
            "image": image,
            "host_port": "auto",
            "port": 17893,
            "command": [
                "python3",
                "-c",
                "from pathlib import Path;import http.server,os;"
                "os.chdir('/tmp');Path('index.html').write_text(os.environ['CASE']);"
                "http.server.HTTPServer(('',17893),http.server.SimpleHTTPRequestHandler).serve_forever()",
            ],
            "environment": {"CASE": name},
        }
        case.ws.configure(
            project,
            {"presets": {"dev": {**opts, "kind": "service", "components": {"web": service}}}},
        )
        app = case.hub.scoped(name)
        cfg = invoke(app, "hub_workspace_capacity")["presets"][0]
        args = {"preset": "dev", "request_id": "same", "revision": cfg["revision"]}
        job = invoke(app, "hub_workspace_submit", **args)
        case.assertEqual(job["id"], invoke(app, "hub_workspace_submit", **args)["id"])
        jobs.append((project, job))

    def inspect(project, job):
        state = case.wait(job, "running", project)
        port = int(state["endpoints"][0].rsplit(":", 1)[1])
        deadline = time.monotonic() + 20
        while True:
            connection = http.client.HTTPConnection("127.0.0.1", port, timeout=3)
            try:
                connection.request("GET", "/")
                case.assertEqual(connection.getresponse().read(), project["id"].encode())
                return port
            except (OSError, http.client.HTTPException):
                if time.monotonic() > deadline:
                    raise
                time.sleep(0.2)
            finally:
                connection.close()

    ports = [inspect(*pair) for pair in jobs]
    case.assertNotEqual(*ports)
    case.runtime.close()
    case.runtime = Runtime()
    for k, (project, job) in enumerate(jobs):
        if k:
            inspect(project, job)
        case.ws.stop(project, job["id"])
        case.wait(job, "stopped", project)
        case.assertEqual(remaining(case, [{"profile": project["id"], "id": job["id"]}], backend), 0)


def run_matrix(case, image):
    backend = case.backend["backend"]
    profiles = ["left", "right", "one", "two", "svc"]
    for name, path in zip(profiles[:2], new_worktrees(case.root), strict=True):
        case.projects[name] = case.hub.projects.put({"id": name, "root": str(path)})
    case.ws.apply_policy({"memory_mib": 768, "parallel": 2, "per_project": 2})
    for name in profiles:
        options = (
            case.backend if backend == "compose" or name == "svc" else case.cluster.context(name)
        )
        request = workload(options, image, name)
        case.ws.configure(case.projects[name], {"presets": {"suite": request}})
    for count in (1, 3, 5):
        measure(case, profiles, count, backend)
