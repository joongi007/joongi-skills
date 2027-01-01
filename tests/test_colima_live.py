"""Independent checks for a disposable, already booted GitHub-hosted Colima VM."""

import http.client
import json
import os
import secrets
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from functools import partial
from pathlib import Path
from unittest.mock import patch

from joongi_hub import colima_probe, compose_objects, kube_probe, workspace
from joongi_hub.errors import RpcError
from joongi_hub.local_auth import local_token
from joongi_hub.workspace import Workspace, entry, tick
from joongi_hub.workspace_runtime import Runtime, host_sample
from joongi_hub.workspace_volumes import volume_path
from tests import test_hub, test_workspace_live
from tests.fixtures.k3s import Cluster

POLICY = {
    "cpu_reserve": 0,
    "memory_reserve": 128,
    "disk_reserve": 512,
    "parallel": 3,
    "routing": True,
    "observability": True,
}
UNIT = {"image": test_workspace_live.PY, "cpu_millicores": 100, "memory_mib": 64}
SERVE = """
import http.server, os
from pathlib import Path
assert not Path('/var/run/secrets/kubernetes.io/serviceaccount').exists()
marker = os.environ['CASE']
if 'SOURCE' in os.environ:
    assert Path('/workspace/marker').read_text() == marker
os.chdir(os.environ['OUTPUT'])
with open('index.html', 'x') as stream:
    stream.write(marker)
http.server.HTTPServer(('', 17893), http.server.SimpleHTTPRequestHandler).serve_forever()
"""


def service(profile, *, backend=None, source=False, port="auto", data=False, claim=None):
    unit = {
        **UNIT,
        "command": ["python3", "-I", "-B", "-c", SERVE],
        "environment": {"CASE": profile, "OUTPUT": "/data" if data else "/tmp"},
        "port": 17893,
        "host_port": port,
    }
    if source:
        unit["source"] = "src"
        unit["environment"]["SOURCE"] = "1"
    if data:
        unit.update(data="/data", **(claim or {}))
    if backend:
        unit["requests"] = {"cpu_millicores": 25, "memory_mib": 32}
    return {
        **(backend or {"backend": "compose"}),
        "kind": "service",
        "disk_mib": 128,
        "components": {"web": unit},
    }


def measured(samples, *args, **kwargs):
    """Observe real samples without an extra probe or a change to the admission input."""
    sample = host_sample(*args, **kwargs)
    if not sample.get("error"):
        samples.append((sample.get("cpu_host_millicores"), sample.get("cpu_vm_millicores")))
    return sample


@unittest.skipUnless(
    os.getenv("GITHUB_ACTIONS") == "true"
    and os.getenv("RUNNER_ENVIRONMENT") == "github-hosted"
    and os.getenv("JOONGI_TEST_COLIMA") == "1",
    "requires the disposable GitHub-hosted Colima profile",
)
class ColimaLive(test_workspace_live.DisposableWorkspace, test_hub.HttpHubFixture):
    state_timeout = (
        180 if sys.platform == "darwin" else test_workspace_live.DisposableWorkspace.state_timeout
    )

    def setUp(self):
        from joongi_hub import workspace_colima

        profile = os.environ["JOONGI_COLIMA_PROFILE"]
        self.assertRegex(profile, r"^jh-[a-f0-9]{8}$")
        base = Path(os.environ["COLIMA_HOME"])
        expected = Path.home().resolve() / ("." + profile) / ".colima"
        self.assertTrue(base == expected == base.resolve(strict=True))
        self.assertTrue(Path(os.getenv("LIMA_HOME", base / "_lima")) == base / "_lima")
        self.share = Path(os.environ["JOONGI_COLIMA_SHARE"]).resolve(strict=True)
        self.runner = Path(os.environ["RUNNER_TEMP"]).resolve(strict=True)
        self.assertTrue(
            self.runner == self.share.parent and self.share.name.startswith("jh-share-")
        )
        self.assertTrue(Path(os.environ["DOCKER_CONFIG"]).resolve().is_relative_to(self.runner))
        self.assertFalse(Path(tempfile.gettempdir()).resolve().is_relative_to(self.share))
        private = tempfile.TemporaryDirectory(dir=self.runner)
        self.addCleanup(private.cleanup)
        self.prepare_workspace(directory=self.share, private_directory=Path(private.name))
        workspace_colima.attach(self.ws, profile, self.share, kubernetes=True)
        self.ws.apply_policy(POLICY)
        self.cpu_samples: list[tuple[int, int]] = []
        self.rechecks: list[tuple[int, int]] = []
        observe = patch.object(workspace, "host_sample", partial(measured, self.rechecks))
        observe.start()
        self.addCleanup(observe.stop)
        self.addCleanup(self.cleanup)

    def advance(self):
        with self.ws.db(write=False) as db:
            policy = self.ws.setting(db, "policy")
        tick(self.ws, self.runtime, measured(self.cpu_samples, self.ws.directory, policy))

    def cleanup(self):
        try:
            with self.ws.db(write=False) as db:
                jobs = db.execute("SELECT * FROM jobs").fetchall()
                vm = self.ws.setting(db, "policy")["_colima"]
            # On a test failure use the same ownership checks and release path as the worker.
            pending = [row for row in jobs if row["finished"] is None]
            for row in pending:
                self.ws.stop(self.projects[row["profile"]], row["id"])
            deadline = time.monotonic() + 60
            while pending:
                self.advance()
                pending = [r for r in pending if self.ws.status(None, r["id"])["finished"] is None]
                if pending and time.monotonic() >= deadline:
                    self.fail(f"Unreleased jobs: {len(pending)}")
                if pending:
                    time.sleep(0.4)
            colima_probe.verify(vm)
            for row in jobs:
                self.check_released(entry(row), vm)
        finally:
            try:
                self.runtime.close()
            finally:
                if hasattr(self, "cluster"):
                    self.cluster.close()

    def check_released(self, work, vm):
        # Prove release independently of Hub's terminal status, including cancelled/failed jobs.
        preset = work["preset"]
        if preset["backend"] == "compose":
            self.assertTrue(preset["docker_socket"] == str(colima_probe.socket_path(vm)))
            scope = "label=com.docker.compose.project=jh-" + work["id"]
            for cmd in (("ps", "-aq"), ("network", "ls", "-q"), ("volume", "ls", "-q")):
                found = compose_objects.docker(self.runtime, work, *cmd, "--filter", scope)
                self.assertFalse(bool(found), "Unreleased Compose objects")
        else:
            self.assertEqual(preset["namespace"], self.cluster.namespace(work["profile"]))
            found = self.cluster.admin(
                "-n",
                preset["namespace"],
                "get",
                "deployments,replicasets,jobs,pods,services,pvc",
                "-l",
                "io.joongi.workspace=" + work["id"],
                "-o",
                "name",
            )
            self.assertFalse(bool(found), "Unreleased k3s objects")

    def configure(self, profile, preset):
        project = self.projects[profile]
        self.ws.configure(project, {"presets": {"dev": preset}})
        return project

    def inspect_service(self, project, job):
        state = self.wait(job, "running", project)
        (endpoint,) = state["endpoints"]
        self.assertTrue(endpoint.startswith("http://127.0.0.1:"))
        port = int(endpoint.rsplit(":", 1)[1])
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=3)
            try:
                conn.request("GET", "/")
                response = conn.getresponse()
                self.assertEqual(response.status, 200)
                self.assertTrue(response.read(64) == project["id"].encode())
                return port
            except (OSError, http.client.HTTPException):
                time.sleep(0.3)
            finally:
                conn.close()
        self.fail("The host could not reach the forwarded service")

    def stop_service(self, project, job):
        self.ws.stop(project, job["id"])
        state = self.wait(job, "stopped", project)
        self.assertEqual(state["cleanup"], "released")
        return state

    def restart_worker(self):
        # A separate process must recover using only the persisted state and engine identities.
        directory = self.ws.directory.parent
        self.runtime.close()
        subprocess.run(
            [
                sys.executable,
                "-B",
                "-m",
                "joongi_hub",
                "workspace",
                "--state-dir",
                str(directory),
                "worker",
                "--once",
            ],
            check=True,
            timeout=90,
            capture_output=True,
        )
        self.ws = Workspace(directory)
        self.runtime = Runtime()

    def test_compose(self):
        projects = []
        for profile in ("one", "two"):
            source = self.root / profile / "src"
            source.mkdir()
            (source / "marker").write_text(profile)
            project = self.configure(profile, service(profile, source=True))
            job = self.ws.submit(project, "dev", request_id="same")
            projects.append((project, job))
        first, second = [self.inspect_service(*pair) for pair in projects]
        self.assertNotEqual(first, second)
        self.configure("svc", service("svc", port=first))
        fixed = self.ws.submit(self.svc, "dev")
        self.advance()
        blocked = self.ws.status(self.svc, fixed["id"])
        self.assertEqual((blocked["state"], blocked["note"]), ("queued", "host_port_reserved"))
        self.ws.stop(self.svc, fixed["id"], queued_only=True)
        self.stop_service(*projects[0])
        self.assertEqual(self.inspect_service(*projects[1]), second)
        self.stop_service(*projects[1])

        with socket.socket() as busy:
            busy.bind(("127.0.0.1", 0))
            busy.listen()
            self.configure("svc", service("svc", port=busy.getsockname()[1]))
            job = self.ws.submit(self.svc, "dev")
            self.assertEqual(self.wait(job, "failed")["note"], "host_port_in_use")

        with tempfile.TemporaryDirectory(dir=self.runner) as outside:
            root = Path(outside)
            self.assertFalse(root.is_relative_to(self.share))
            (root / "src").mkdir()
            other = self.hub.projects.put({"id": "outside", "root": str(root)})
            with self.assertRaisesRegex(RpcError, "Colima.*공유"):
                self.ws.configure(other, {"presets": {"dev": service("outside", source=True)}})
            self.assertFalse(self.ws.status(other)["presets"])

    def pod_uid(self, backend, job):
        rows = self.cluster.admin(
            "-n",
            backend["namespace"],
            "get",
            "pods",
            "-l",
            "io.joongi.workspace=" + job["id"],
            "-o",
            "json",
        )
        (pod,) = json.loads(rows)["items"]
        self.assertEqual(pod["spec"]["serviceAccountName"], "jh-workload")
        self.assertIs(pod["spec"]["automountServiceAccountToken"], False)
        (status,) = pod["status"]["containerStatuses"]
        self.assertEqual(status["restartCount"], 0)
        return pod["metadata"]["uid"]

    def test_k3s(self):
        self.cluster = Cluster(self)
        # context() performs the allow/deny/allow NetworkPolicy probe before issuing a token.
        backend = self.cluster.context("one")
        scope = ["-n", backend["namespace"]]
        uid_output = ["-o", "jsonpath={.metadata.uid}"]
        sentinel = self.cluster.admin(
            *scope, "create", "configmap", "unrelated", "--from-literal=owner=fixture", *uid_output
        )
        self.assertTrue(bool(sentinel))
        project = self.configure("one", service("one", backend=backend))
        job = self.ws.submit(project, "dev")
        self.inspect_service(project, job)
        uid = self.pod_uid(backend, job)
        operator = ["--kubeconfig", backend["kubeconfig"], "--context", backend["context"]]
        with self.assertRaises(subprocess.CalledProcessError) as denied:
            self.cluster.admin(*operator, "-n", "default", "get", "pods")
        self.assertTrue("forbidden" in denied.exception.stderr.lower())
        # Exercise server-side quota admission without allocating the oversized Pod.
        probe = kube_probe.pod("too-large", "quota", False)
        probe["spec"]["containers"][0]["resources"]["limits"]["memory"] = "3Gi"
        with self.assertRaises(subprocess.CalledProcessError) as over:
            self.cluster.admin(
                "-n", backend["namespace"], "create", "--dry-run=server", "-f", "-", payload=probe
            )
        self.assertTrue("exceeded quota: jh-budget" in over.exception.stderr.lower())
        self.restart_worker()
        self.inspect_service(project, job)
        self.assertEqual(self.pod_uid(backend, job), uid)
        self.stop_service(project, job)
        self.assertEqual(
            self.cluster.admin(*scope, "get", "configmap", "unrelated", *uid_output), sentinel
        )

    def container_uid(self, project, job):
        with self.ws.db(write=False) as db:
            work = entry(self.ws.find(db, project, job["id"]))
            work["resource_ids"] = self.ws.setting(db, "kuids:" + job["id"])
        recorded = work["resource_ids"]["container/web"]
        self.assertEqual(compose_objects.objects(self.runtime, work), {"web": recorded})
        return recorded

    def test_mixed(self):
        self.cluster = Cluster(self)
        backend = self.cluster.context("two")
        claim = self.cluster.claim("two", "dev", "web", "temporary")
        # Both services fit independently, and concurrency allows both. Only CPU blocks the second.
        self.ws.apply_policy({**POLICY, "cpu_millicores": 100})
        one = self.configure("one", service("one", data=True))
        two = self.configure("two", service("two", data=True, backend=backend, claim=claim))
        first = self.ws.submit(one, "dev", request_id="same")
        self.inspect_service(one, first)
        uid = self.container_uid(one, first)
        other = self.ws.submit(two, "dev", request_id="same")
        self.assertNotEqual(first["id"], other["id"])
        live = self.ws.status(one, first["id"])
        # Only this worker reaches a closed Unix socket. Run the real Docker client,
        # identity checks and recovery while other clients remain connected to the VM.
        with tempfile.TemporaryDirectory(dir="/tmp") as directory:
            closed = Path(directory).resolve() / "offline.sock"
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
                sock.bind(str(closed))
            with patch.object(colima_probe, "socket_path", return_value=closed):
                self.advance()
            offline = self.ws.status(one, first["id"])
            self.assertEqual((offline["state"], offline["note"]), ("running", "colima_unavailable"))
            self.assertFalse(offline.get("endpoints"))
            self.assertIsNone(offline["finished"])
            self.assertEqual(offline["allocation"]["cpu_millicores"], 100)
            self.assertIsNone(self.ws.status(two, other["id"])["started"])
        self.inspect_service(one, first)
        restored = self.ws.status(one, first["id"])
        for row in (offline, restored):
            for key in ("id", "started", "allocation"):
                self.assertEqual(row[key], live[key])
        for restarted in (False, True):
            if restarted:
                self.restart_worker()
            blocked = self.ws.status(two, other["id"])
            self.assertEqual(
                (blocked["state"], blocked["note"]), ("queued", "cpu_millicores_budget")
            )
            self.assertIsNone(blocked["started"])
            self.assertEqual(self.container_uid(one, first), uid)
            self.assertEqual(self.ws.submit(two, "dev", request_id="same")["id"], other["id"])
        ended = self.stop_service(one, first)
        self.inspect_service(two, other)
        uid = self.pod_uid(backend, other)
        self.assertEqual(self.ws.submit(two, "dev", request_id="same")["id"], other["id"])
        self.advance()
        self.assertEqual(self.pod_uid(backend, other), uid)
        last = self.stop_service(two, other)
        self.assertLessEqual(ended["timeline"]["released"], last["timeline"]["reserved"])
        self.assertEqual(len(self.ws.status()["jobs"]), 2)
        for project in (one, two):
            path = volume_path(project["root"], project["id"], "dev", "web")
            self.assertTrue((path / "index.html").read_text() == project["id"])

    def panel(self, path="", body=None, profile="one"):
        headers = {
            "X-Hub-Token": self.server.token,
            "X-Hub-Profile": profile,
        }
        if profile != "global":
            headers["X-Hub-Registration"] = self.hub.scoped(profile).registration
        method = "GET" if body is None else "POST"
        code, _, raw = self.request(method, "/api/v1/workspace" + path, body, headers)
        self.assertEqual(code, 200)
        return json.loads(raw)

    def mcp(self, name, args, *, profile="one", denied=False):
        headers = {
            "Authorization": "Bearer " + local_token(self.hub.state_dir, profile),
            "X-Joongi-Connection": self.connection,
        }
        body = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {
                "name": "hub_workspace_" + name,
                "arguments": args,
                "_meta": {"io.modelcontextprotocol/protocolVersion": test_hub.MODERN},
            },
        }
        code, _, raw = self.request("POST", "/mcp/projects/" + profile, body, headers)
        self.assertEqual(code, 200)
        reply = json.loads(raw)
        if denied:
            self.assertEqual(reply["error"]["code"], -32602)
            self.assertTrue("이 세션" in reply["error"]["message"])
            return
        return json.loads(reply["result"]["content"][0]["text"])

    def check_status(self, job, state, note=""):
        owner = self.panel("?id=" + job["id"])
        agent = self.mcp("status", {"id": job["id"]})
        for row in (owner, agent):
            self.assertEqual((row["id"], row["state"], row["note"]), (job["id"], state, note))

    def test_control(self):
        self.server = test_hub.HubServer(("127.0.0.1", 0), self.hub)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.connection = secrets.token_urlsafe(32)
        unit = {**UNIT, "command": ["python3", "-c", "import time; time.sleep(180)"]}
        task = {"backend": "compose", "kind": "job", "disk_mib": 128, "components": {"app": unit}}
        proposal = self.mcp("configure", {"change": {"presets": {"check": task}}})
        review = self.panel("/settings")
        self.assertEqual(proposal["status"], "pending")
        self.assertEqual(review["pending"]["id"], proposal["proposal_id"])
        self.assertIsNone(self.panel("/settings", profile="two")["pending"])
        self.assertFalse(self.panel()["presets"])
        decision = {
            "decision": "accept",
            "revision": review["revision"],
            "id": review["pending"]["id"],
        }
        self.assertTrue(self.panel("/settings", decision)["saved"])
        result = self.mcp("configure", {"proposal_id": proposal["proposal_id"]})
        self.assertEqual(result["status"], "accepted")
        revision = self.panel()["presets"][0]["revision"]
        self.assertEqual(self.mcp("configure", {})["presets"][0]["revision"], revision)
        args = {"preset": "check", "revision": revision}
        self.panel("/pause", {"paused": True}, profile="global")
        job = self.mcp("submit", {**args, "request_id": "agent"})
        self.advance()
        self.check_status(job, "queued", "paused_by_owner")
        self.panel("/pause", {"paused": False}, profile="global")
        self.wait(job, "running", self.projects["one"])
        self.check_status(job, "running")
        self.panel("/stop", {"id": job["id"]})
        self.wait(job, "cancelled", self.projects["one"])
        self.check_status(job, "cancelled")

        self.panel("/pause", {"paused": True}, profile="global")
        owner = self.panel("/submit", {**args, "request_id": "owner"})
        self.advance()
        self.check_status(owner, "queued", "paused_by_owner")
        # The session can read this job, but only its owner can cancel it.
        self.mcp("stop", {"id": owner["id"]}, denied=True)
        self.check_status(owner, "queued", "paused_by_owner")
        self.panel("/stop", {"id": owner["id"], "if_state": "queued"})
        self.check_status(owner, "cancelled")
