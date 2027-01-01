"""Explicit opt-in only. Real Linux runtimes with disposable projects and a fake keyring."""

import hashlib
import json
import os
import secrets
import socket
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from joongi_hub import (
    environment,
    execution,
    secret_manager,
    workspace_databases,
    workspace_settings,
)
from joongi_hub.errors import RpcError
from joongi_hub.service import Hub
from joongi_hub.workspace import entry, tick
from joongi_hub.workspace_runtime import Runtime
from tests.fixtures.credential_store import test_store as fake_store
from tests.fixtures.k3s import Cluster
from tests.test_workspace import sample

BACKEND = os.getenv("JOONGI_TEST_DISPOSABLE_BACKEND")
PY = "python:3.13-alpine@sha256:2dafa4c95926379dcc636436837cce19e084c7c42cf65f141e011529febca06e"
PG = "postgres:17.12-alpine@sha256:a77aa70e641402a21411b92b721c58d10f23b50ae5fdd2333efd22d166e1e5f7"
VK = (
    "valkey/valkey:8.1.11-"
    "alpine@sha256:2602ace2be6569bc2bbb06f873776516ab9089821525be34f4305c67eb9db02a"
)


def command(conn, *values):
    body = "*" + str(len(values)) + "\r\n" + "".join(f"${len(x)}\r\n{x}\r\n" for x in values)
    conn.sendall(body.encode())
    return conn.recv(4096).split(b"\r\n")[0]


class DisposableWorkspace(unittest.TestCase):
    """A fresh Hub, projects and credential store for each disposable runtime."""

    cluster: Cluster
    state_timeout = 100

    def prepare_workspace(self, *, directory=None, private_directory=None):
        tmp = tempfile.TemporaryDirectory(dir=directory)
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.private = private_directory or self.root
        self.hub = Hub(
            self.private / "skills", self.private / "state", credential_store_factory=fake_store
        )
        self.addCleanup(self.hub.close)
        replace = patch.object(workspace_databases, "CredentialStore", fake_store)
        replace.start()
        self.addCleanup(replace.stop)
        self.ws = self.hub.workspace
        self.runtime = Runtime()
        self.projects = {}
        for key in ("svc", "one", "two"):
            root = self.root / key
            root.mkdir()
            subprocess.run(["git", "init", "-q", str(root)], check=True, capture_output=True)
            (root / ".gitignore").write_text("/.local/\n")
            self.projects[key] = self.hub.projects.put({"id": key, "root": str(root)})
        self.svc = self.projects["svc"]

    def advance(self):
        tick(self.ws, self.runtime, sample())

    def cleanup(self):
        with self.ws.db() as db:
            jobs = db.execute("SELECT * FROM jobs WHERE finished IS NULL").fetchall()
        for row in sorted(jobs, key=lambda r: r["profile"] == "svc"):
            if row["started"]:
                work = entry(row)
                with self.ws.db(write=False) as db:
                    work["resource_ids"] = self.ws.setting(db, "kuids:" + row["id"], {})
                    work["claim_ids"] = self.ws.setting(db, "claim:" + row["id"], {})
                self.runtime.stop(work)
        self.runtime.close()

    def wait(self, job, wanted, project=None):
        project = project or self.svc
        deadline = time.monotonic() + self.state_timeout
        while time.monotonic() < deadline:
            self.advance()
            state = self.ws.status(project, job["id"])
            if (
                BACKEND == "k3s"
                and state["state"] == "cleaning"
                and wanted == "succeeded"
                and not state["finished"]
            ):
                exit_code = self.cluster.admin(
                    "-n",
                    self.cluster.namespace(project["id"]),
                    "get",
                    "pods",
                    "-l",
                    "io.joongi.workspace=" + job["id"],
                    "-o",
                    "jsonpath={.items[*].status.containerStatuses[*].state.terminated.exitCode}",
                )
                if exit_code and exit_code != "0":
                    self.fail("Disposable client process exited with code " + exit_code)
            if state["state"] == wanted and not state.get("note"):
                return state
            if state["finished"]:
                self.assertEqual(state["state"], wanted, state["note"])
                return state
            time.sleep(0.4)
        self.fail("Timed out: " + state["state"] + " " + state["note"])


@unittest.skipUnless(BACKEND in ("compose", "k3s"), "requires an isolated local runtime")
class LiveWorkspace(DisposableWorkspace):
    def setUp(self):
        self.prepare_workspace()
        self.ws.apply_policy({"infrastructure": True, "routing": True, "observability": True})
        self.backend: dict = {"backend": BACKEND}
        if BACKEND == "k3s":
            self.cluster = Cluster(self)
            self.addCleanup(self.cluster.close)
            self.backend = self.cluster.context("svc")
        self.addCleanup(self.cleanup)

    def internal(self, job):
        with self.ws.db(write=False) as db:
            return entry(self.ws.find(db, self.svc, job["id"]))

    def setup_database(self, engine, rls=False):
        unit = {
            "image": PG if engine == "postgres17" else VK,
            "host_port": "auto",
            "memory_mib": 256,
            "cpu_millicores": 400,
            **dict(zip(("port", "data"), workspace_databases.ENGINES[engine], strict=True)),
        }
        if BACKEND == "k3s":
            unit.update(self.cluster.claim("svc", "store", "db"))
        cfg = {
            **self.backend,
            "kind": "service",
            "database": engine,
            "components": {"db": unit},
            "share_with": ["one", "two"],
        }
        if rls:
            cfg["rls"] = {"table": "messages", "tenant_column": "tenant_id"}
        self.ws.configure(self.svc, {"presets": {"store": cfg}})
        requester = self.projects["one"]
        state_dir = self.hub.scoped("one").state_dir
        execution.change(state_dir, "manual", 0)
        revision = self.ws.shared(requester)[0]["revision"]
        held = self.ws.lease(requester, "svc/store", "acquire", revision, actor="agent")
        self.assertEqual(held["status"], "owner_required")
        self.assertFalse(self.ws.status(self.svc)["jobs"])
        execution.change(state_dir, "auto", 1)
        for name in ("one", "two"):
            self.ws.lease(self.projects[name], "svc/store", "acquire")
        job = self.ws.status(self.svc)["jobs"][0]
        result = self.wait(job, "running")
        accounts = workspace_databases.protected(self.internal(job))["accounts"]
        for account in accounts.values():
            self.assertNotIn(account["password"], json.dumps(self.ws.status(self.svc)))
            self.assertNotIn(account["password"].encode(), self.ws.path.read_bytes())
        return job, int(result["endpoints"][0].rsplit(":", 1)[1]), accounts

    def release(self, job):
        self.ws.lease(self.projects["one"], "svc/store", "release")
        self.assertEqual(self.ws.status(self.svc, job["id"])["state"], "running")
        self.ws.lease(self.projects["two"], "svc/store", "release")
        self.wait(job, "stopped")

    def test_queue_transition_and_release_across_runtimes(self):
        self.ws.apply_policy(
            {
                "parallel": 1,
                "per_project": 1,
                "observability": True,
                "scheduling": "protected",
                "shadow": True,
                "pressure_guard": True,
            }
        )
        check = {
            "image": PY,
            "command": ["python3", "-c", "import time; time.sleep(1)"],
            "cpu_millicores": 150,
            "memory_mib": 96,
        }
        task = {**self.backend, "kind": "job", "components": {"check": check}}
        self.ws.configure(self.svc, {"presets": {"check": task}})
        first = self.ws.submit(self.svc, "check")
        second = self.ws.submit(self.svc, "check")
        tick(self.ws, self.runtime, sample())
        blocked = self.ws.status(self.svc, second["id"])
        self.assertEqual(blocked["state"], "queued")
        self.assertEqual(blocked["note"], "concurrency_limit")
        self.assertIn("forecast_reason", blocked["schedule"])
        timelines = [self.wait(job, "succeeded")["timeline"] for job in (first, second)]
        for times in timelines:
            self.assertLessEqual(times["reserved"], times["terminal"])
            self.assertLessEqual(times["terminal"], times["released"])
            self.assertFalse(times["oom"])
        self.assertLessEqual(timelines[0]["released"], timelines[1]["reserved"])
        self.assertEqual(self.ws.status(self.svc)["queue_stats"]["count"], 2)

    def test_two_worktrees_same_port_separate_storage_and_worker_restart(self):
        from tests.fixtures.workloads import check_worktree_ports

        check_worktree_ports(self, PY)

    def test_concurrent_worktrees_and_three_step_jobs(self):
        from tests.fixtures.workloads import run_matrix

        run_matrix(self, PY)

    def test_isolated_scripts_stop_and_port_conflict(self):
        server = {
            "image": PY,
            "command": ["python3", "-m", "http.server", "7878"],
            "port": 7878,
            "host_port": "auto",
        }
        job = {
            **self.backend,
            "kind": "job",
            "components": {"check": {"image": PY, "memory_mib": 128}},
            "script_language": "python",
        }
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            listener.listen()
            busy = {
                **self.backend,
                "kind": "service",
                "components": {"web": {**server, "host_port": listener.getsockname()[1]}},
            }
            self.ws.configure(self.svc, {"presets": {"busy": busy, "lint": job}})
            conflict = self.ws.submit(self.svc, "busy")
            self.assertEqual(self.wait(conflict, "failed")["note"], "host_port_in_use")
        for n in (1, 2):
            code = (
                "import os, pathlib, subprocess, sys\n"
                "assert not pathlib.Path('/workspace').exists()\n"
                "assert not pathlib.Path('/var/run/secrets/kubernetes.io').exists()\n"
                "assert os.getuid()!=0 and 'BILLING_KEY' not in os.environ\n"
                "subprocess.check_call([sys.executable,'-c','import os; assert os.getuid()!=0'])\n"
                f"assert {n}>0"
            )
            req = {"request_id": f"script-test-{n}", "script": code}
            accepted = self.ws.submit(self.svc, "lint", **req)
            self.assertEqual(accepted["id"], self.ws.submit(self.svc, "lint", **req)["id"])
            self.wait(accepted, "succeeded")
            self.assertNotIn(code.encode(), self.ws.path.read_bytes())
            self.assertFalse((self.ws.directory / "inputs" / accepted["id"]).exists())

    def test_credential_file_bound_to_approved_session_and_image(self):
        private = secrets.token_urlsafe(32)
        checksum = hashlib.sha256(private.encode()).hexdigest()
        check = (
            "import hashlib,os,pathlib,time;"
            "assert 'BILLING_KEY' not in os.environ;"
            "p=pathlib.Path('/run/secrets/BILLING_KEY');"
            f"assert hashlib.sha256(p.read_bytes()).hexdigest()=='{checksum}';"
            "assert not pathlib.Path('/workspace').exists();"
            "print('ready');time.sleep(150)"
        )
        cfg = {
            **self.backend,
            "kind": "service",
            "components": {
                "app": {
                    "image": PY,
                    "command": ["python3", "-I", "-B", "-c", check],
                    "memory_mib": 128,
                }
            },
        }
        if BACKEND == "compose":
            cfg["network"] = "none"
        self.ws.configure(self.svc, {"presets": {"isolate": cfg}})
        hub = self.hub.scoped("svc")
        agent = "isolated-agent"
        env = hub.environments
        hub.secret_manager.manage({"profile": "svc", "action": "enable"})

        def owner(action, **kwargs):
            return env.manage({"action": action, "profile": "svc", "preset": "isolate", **kwargs})

        def submit(key, session=agent):
            current = self.ws.status(self.svc)["presets"][0]
            result = hub.invoke(
                "hub_workspace_submit",
                {"preset": "isolate", "request_id": key, "revision": current["revision"]},
                actor=session,
            )
            return json.loads(result["content"][0]["text"])

        with patch.object(secret_manager, "CredentialStore", fake_store):
            args = {"action": "prepare", "preset": "isolate"}
            req = env.call(args, agent, False)
            identity = environment.digest(req["request_id"])
            snapshot = env.inspect(env.vault.state(), True)["compose"]["isolate"]
            owner(
                "configure",
                id=identity,
                mode=BACKEND,
                remember=True,
                auto=True,
                command=[],
                variables={"BILLING_KEY": {"source": "input", "value": private}},
                workspace_revision=snapshot["revision"],
                lifetime="hour",
                max_uses=2,
            )
            self.assertEqual(env.call(args, agent, False)["remaining"], 2)
            self.assertEqual(submit("other", "independent")["status"], "approval_required")
            first = submit("mount-check")
            timing = self.ws.status(self.svc, first["id"])["timeline"]
            self.assertGreaterEqual(timing["approval_seconds"], 0)
            self.assertEqual(submit("mount-check")["id"], first["id"])
            self.assertEqual(env.call(args, agent, False)["remaining"], 1)
            self.wait(first, "running")
            time.sleep(2)
            self.wait(first, "running")
            owner("cancel_grant", id=identity)
            self.wait(first, "stopped")
            self.assertEqual(submit("after-revoke")["status"], "approval_required")
            self.assertNotIn(private.encode(), self.ws.path.read_bytes())
            self.assertNotIn(private, json.dumps(self.ws.status(self.svc, first["id"])))
            self.assertNotIn(private, json.dumps(hub.secret_manager.view()))
            if BACKEND == "k3s":
                deadline = time.monotonic() + 15
                while self.cluster.admin(
                    "-n",
                    self.backend["namespace"],
                    "get",
                    "secrets",
                    "-l",
                    "io.joongi.workspace=" + first["id"],
                    "-o",
                    "name",
                ):
                    if time.monotonic() > deadline:
                        self.fail("Secret still present after controller deletion")
                    time.sleep(0.3)

    def test_temporary_data_and_release(self):
        unit = {
            "image": PY,
            "command": [
                "python3",
                "-c",
                "from pathlib import Path; import time; "
                "Path('/data/sample').touch(); time.sleep(150)",
            ],
            "data": "/data",
        }
        if BACKEND == "k3s":
            unit.update(self.cluster.claim("svc", "store", "data", "temporary"))
        cfg = {**self.backend, "kind": "service", "components": {"data": unit}}
        self.ws.configure(self.svc, {"presets": {"store": cfg}})
        job = self.ws.submit(self.svc, "store")
        self.wait(job, "running")
        if BACKEND == "k3s":
            # Cleanup must survive a short-lived operator token rotating mid-job.
            path = Path(self.backend["kubeconfig"])
            config = json.loads(path.read_text())
            config["users"][0]["user"]["token"] = self.cluster.admin(
                "-n", self.backend["namespace"], "create", "token", "jh-operator", "--duration=10m"
            )
            path.write_text(json.dumps(config))
        self.ws.stop(self.svc, job["id"])
        self.wait(job, "stopped")
        if BACKEND == "k3s":
            self.assertFalse(
                self.cluster.admin(
                    "-n",
                    self.backend["namespace"],
                    "get",
                    "pvc",
                    unit["claim"],
                    "--ignore-not-found",
                    "-o",
                    "name",
                )
            )
        self.assertTrue(self.ws.volumes(self.svc)["volumes"])

    def test_postgres_rls_and_connection_pool(self):
        import psycopg2
        from psycopg2.pool import SimpleConnectionPool

        job, port, accounts = self.setup_database("postgres17", True)
        self.assertEqual(accounts["one"]["database"], accounts["two"]["database"])
        for who in ("one", "two"):
            account = accounts[who]
            pool = SimpleConnectionPool(
                1, 1, host="127.0.0.1", port=port, connect_timeout=6, **account
            )
            try:
                conn = pool.getconn()
                conn.autocommit = True
                other = accounts["two" if who == "one" else "one"]["user"]
                with conn.cursor() as cur:
                    cur.execute(
                        "select rolsuper,rolbypassrls,current_user=pg_get_userbyid(datdba) "
                        "from pg_roles,pg_database where "
                        "rolname=current_user and datname=current_database()"
                    )
                    self.assertEqual(cur.fetchone(), (False, False, False))
                    cur.execute("INSERT INTO app.messages (payload) VALUES ('{}')")
                    cur.execute("SELECT set_config('test.tenant_id',%s,false)", (other,))
                    cur.execute("SELECT count(*) FROM app.messages")
                    self.assertEqual(cur.fetchone(), (1,))
                    for query in (
                        "INSERT INTO app.messages (payload,tenant_id) VALUES ('{}',%s)",
                        "UPDATE app.messages SET tenant_id=%s",
                    ):
                        with self.assertRaises(psycopg2.errors.InsufficientPrivilege):
                            cur.execute(query, (other,))
                    cur.execute("DISCARD ALL")
                pool.putconn(conn)
                conn = pool.getconn()
                with conn.cursor() as cur:
                    cur.execute("SELECT nullif(current_setting('test.tenant_id',true),'')")
                    self.assertEqual(cur.fetchone(), (None,))
                    cur.execute("SELECT count(*) FROM app.messages WHERE tenant_id<>session_user")
                    self.assertEqual(cur.fetchone(), (0,))
                pool.putconn(conn)
            finally:
                pool.closeall()
        for account in accounts.values():
            conn = psycopg2.connect(host="127.0.0.1", port=port, connect_timeout=6, **account)
            try:
                with conn.cursor() as c:
                    c.execute("SELECT count(*) FROM app.messages")
                    self.assertEqual(c.fetchone(), (1,))
                    c.execute("UPDATE app.messages SET payload='{}' WHERE tenant_id<>session_user")
                    self.assertEqual(c.rowcount, 0)
                    c.execute("DELETE FROM app.messages WHERE tenant_id<>session_user")
                    self.assertEqual(c.rowcount, 0)
            finally:
                conn.close()
        project = self.projects["one"]
        client_backend = self.cluster.context("one") if BACKEND == "k3s" else self.backend

        def run_postgres(sql, key):
            command_line = [
                "/bin/sh",
                "-ec",
                "cd /run/secrets; test ! -e JH_ADMIN; test ! -e JH_BOOTSTRAP; "
                'export PGUSER="$(cat DB_USER)" PGDATABASE="$(cat DB_DATABASE)" '
                'PGPASSWORD="$(cat DB_PASSWORD)" PGHOST="$(cat DB_HOST)" '
                'PGPORT="$(cat DB_PORT)" PGCONNECT_TIMEOUT=3; '
                "for attempt in 1 2 3 4 5; do pg_isready -q -t 3 && break; sleep 1; done; "
                # Execute the insert exactly once. A retry may only check connectivity.
                'test "$(psql -XAtq --set ON_ERROR_STOP=on -c "$1")" = 2',
                "check",
                sql,
            ]
            cfg = {
                **client_backend,
                "kind": "job",
                "database_client": "svc/store",
                "components": {"app": {"image": PG, "command": command_line}},
            }
            self.ws.configure(project, {"presets": {"pgapp": cfg}})
            request = self.ws.submit(project, "pgapp", request_id=key)
            self.wait(request, "succeeded", project)

        count = "SELECT count(*) FROM app.messages"
        run_postgres("INSERT INTO app.messages(payload) VALUES ('{}'); " + count, "insert-once")
        self.release(job)
        for name in ("one", "two"):
            self.ws.lease(self.projects[name], "svc/store", "acquire")
        restored = self.ws.status(self.svc)["jobs"][0]
        self.wait(restored, "running")
        run_postgres(count, "verify-restored")
        self.release(restored)
        if BACKEND == "k3s":
            target = {"preset": "store", "component": "db"}
            review = workspace_settings.request(self.ws, self.svc, {"release_claim": target})
            change = {
                "revision": workspace_settings.owner(self.ws, self.svc)["revision"],
                "target": target,
                "id": review["proposal_id"],
            }
            check = workspace_settings.owner(
                self.ws, self.svc, {**change, "decision": "inspect_claim"}
            )
            with self.assertRaises(RpcError):
                workspace_settings.owner(
                    self.ws, self.svc, {**change, "decision": "release_claim", "uid": "0" * 36}
                )
            released = workspace_settings.owner(
                self.ws, self.svc, {**change, "decision": "release_claim", "uid": check["uid"]}
            )
            self.assertFalse(released["data_deleted"])
            self.assertEqual(
                self.cluster.admin("get", "pv", check["pv"], "-o", "name"),
                "persistentvolume/" + check["pv"],
            )

    def test_postgres_dedicated(self):
        import psycopg2

        job, port, accounts = self.setup_database("postgres17")
        first, second = accounts.values()
        with self.assertRaises(psycopg2.OperationalError):
            psycopg2.connect(
                host="127.0.0.1",
                port=port,
                connect_timeout=6,
                **{**first, "database": second["database"]},
            )
        conn = psycopg2.connect(host="127.0.0.1", port=port, connect_timeout=6, **first)
        try:
            with conn.cursor() as c, self.assertRaises(psycopg2.errors.InsufficientPrivilege):
                c.execute("create table app.unreviewed(id int)")
        finally:
            conn.close()
        self.release(job)

    def test_valkey_acl_lease_and_retained_restart(self):
        job, port, accounts = self.setup_database("valkey8")

        def check(port, write):
            for who in ("one", "two"):
                mine = accounts[who]
                other = accounts["two" if who == "one" else "one"]
                with socket.create_connection(("127.0.0.1", port), timeout=4) as conn:
                    self.assertEqual(command(conn, "AUTH", mine["user"], mine["password"]), b"+OK")
                    if write:
                        self.assertEqual(
                            command(conn, "SET", mine["prefix"] + "item", "sample"), b"+OK"
                        )
                    self.assertEqual(command(conn, "GET", mine["prefix"] + "item"), b"$6")
                    self.assertTrue(
                        command(conn, "GET", other["prefix"] + "item").startswith(b"-NOPERM")
                    )
                    self.assertTrue(command(conn, "ACL", "WHOAMI").startswith(b"-NOPERM"))

        check(port, True)
        client_backend = self.cluster.context("one") if BACKEND == "k3s" else self.backend
        # Fixed, owner-selected client. Only the client process reads the credential files.
        command_line = [
            "/bin/sh",
            "-ec",
            "cd /run/secrets; test ! -f JH_ACL; test ! -f JH_ADMIN; "
            'export VALKEYCLI_AUTH="$(cat DB_PASSWORD)"; '
            'export REDISCLI_AUTH="$VALKEYCLI_AUTH"; '
            # NetworkPolicy changes and new endpoints can take a moment to converge.
            # A read-only check may wait for the service, never repeat a write.
            "for attempt in 1 2 3 4 5; do "
            'if result="$(timeout 3 valkey-cli --raw --user "$(cat DB_USER)" '
            '-h "$(cat DB_HOST)" -p "$(cat DB_PORT)" '
            'GET "$(cat DB_PREFIX)item" 2>/dev/null)"; then '
            'test "$result" = sample || exit 52; exit 0; fi; sleep 1; done; exit 53',
        ]
        client = {
            **client_backend,
            "kind": "job",
            "database_client": "svc/store",
            "components": {"read": {"image": VK, "command": command_line}},
        }
        project = self.projects["one"]
        self.ws.configure(project, {"presets": {"reader": client}})
        revision = self.ws.status(project)["presets"][0]["revision"]
        provider_dir = self.hub.scoped("svc").state_dir
        execution.change(provider_dir, "manual", 0)
        blocked = self.ws.submit(
            project, "reader", request_id="manual", actor="agent", revision=revision
        )
        self.assertEqual(blocked["status"], "owner_required")
        execution.change(provider_dir, "auto", 1)
        queued = self.ws.submit(
            project, "reader", request_id="queued", actor="agent", revision=revision
        )
        execution.change(provider_dir, "manual", 2)
        self.assertEqual(self.wait(queued, "failed", project)["note"], "manual_database")
        execution.change(provider_dir, "auto", 3)
        read = self.ws.submit(project, "reader", request_id="read-own-key")
        self.wait(read, "succeeded", project)
        if BACKEND == "k3s":
            self.runtime.close()
            self.runtime = Runtime()
            reopened = self.wait(job, "running")
            check(int(reopened["endpoints"][0].rsplit(":", 1)[1]), False)
        service = {
            **client,
            "kind": "service",
            "components": {
                "reader": {
                    "image": PY,
                    "command": ["python3", "-c", "import time; time.sleep(150)"],
                }
            },
        }
        if BACKEND == "compose":
            service["network"] = "none"
        self.ws.configure(project, {"presets": {"reader": service}})
        ongoing = self.ws.submit(project, "reader")
        self.wait(ongoing, "running", project)
        self.ws.lease(project, "svc/store", "release")
        self.assertEqual(self.ws.status(project, ongoing["id"])["state"], "cleaning")
        self.ws.lease(project, "svc/store", "acquire")
        self.wait(ongoing, "stopped", project)
        self.ws.lease(project, "svc/store", "release")
        self.assertEqual(self.ws.status(self.svc, job["id"])["state"], "running")
        with self.assertRaises(RpcError):
            self.ws.submit(project, "reader")
        self.ws.lease(self.projects["two"], "svc/store", "release")
        self.wait(job, "stopped")
        for name in ("one", "two"):
            self.ws.lease(self.projects[name], "svc/store", "acquire")
        restarted = self.ws.status(self.svc)["jobs"][0]
        result = self.wait(restarted, "running")
        check(int(result["endpoints"][0].rsplit(":", 1)[1]), False)
        self.release(restarted)
