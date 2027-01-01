"""Workspace admission, profile boundaries and adapter contracts without a GPU."""

import copy
import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from joongi_hub.errors import RpcError
from joongi_hub.local_auth import authenticate_local, local_token
from joongi_hub.service import Hub
from joongi_hub.upstream import MODERN
from joongi_hub.workspace import DEFAULTS, NAMES, Workspace, entry, get_preset, tick
from joongi_hub.workspace_runtime import (
    LABEL,
    HostPortInUse,
    Runtime,
    compose_model,
    host_sample,
    kubernetes_model,
)
from joongi_hub.workspace_volumes import checked_directory, volume_path
from tests import test_hub

CAPACITY = {
    "cpu_millicores": 8000,
    "memory_mib": 16000,
    "disk_mib": 30000,
    "gpu": "unknown",
}


def sample(**values):
    return {**CAPACITY, "sampled_at": time.time(), **values}


class Backend:
    def __init__(self):
        self.states = {}
        self.started = []
        self.unavailable = False

    def state(self, job):
        return self.states.get(job["id"], "missing")

    def start(self, job):
        self.started.append(job["id"])
        self.states[job["id"]] = "running"

    def stop(self, job):
        if self.unavailable:
            raise OSError("offline")
        self.states.pop(job["id"], None)

    def logs(self, job):
        return "test result"


class WorkspaceTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory(dir=os.getenv("JOONGI_TEST_WORKSPACE_TEMP_ROOT"))
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()
        self.hub = Hub(self.root / "skills", self.root / "state")
        self.addCleanup(self.hub.close)
        self.workspace = self.hub.workspace
        self.runtime = Backend()
        presets = {
            "dev": {
                "backend": "compose",
                "docker_socket": str(self.root / "fixture.sock"),
                "kind": "service",
                "components": {"web": {"image": "fixture:v1", "port": 80, "host_port": 19090}},
            },
            "test": {
                "backend": "compose",
                "docker_socket": str(self.root / "fixture.sock"),
                "kind": "job",
                "level": "full",
                "components": {"test": {"image": "fixture:v1"}},
            },
        }
        self.config: dict = {"presets": presets}
        self.a = self.project("alpha")
        self.b = self.project("beta")

    def project(self, name):
        root = self.root / name
        root.mkdir()
        subprocess.run(["git", "-C", str(root), "init", "-q"], check=True)
        (root / ".gitignore").write_text(".local/\n", encoding="utf-8")
        return self.hub.projects.put({"id": name, "root": str(root)})

    def status(self, job):
        return self.workspace.status(self.a, job["id"])

    def run_tick(self, **capacity):
        tick(self.workspace, self.runtime, sample(**capacity))

    def test_expiry_and_unavailable_ports_hide_stale_addresses(self):
        self.config["presets"]["dev"]["components"]["web"]["host_port"] = "auto"
        self.workspace.configure(self.a, self.config)
        self.workspace.apply_policy({"routing": True})
        self.runtime.ports = lambda job: {"web": 20001}
        job = self.workspace.submit(self.a, "dev")
        self.run_tick()
        self.run_tick()
        self.assertEqual(self.status(job)["endpoints"], ["http://127.0.0.1:20001"])
        self.runtime.ports = lambda job: {"web": 20002}
        self.config["presets"]["dev"]["components"]["web"]["host_port"] = 20002
        self.workspace.configure(self.b, self.config)
        other = self.workspace.submit(self.b, "dev")
        self.run_tick()
        self.assertEqual(self.status(job)["endpoints"], ["http://127.0.0.1:20002"])
        self.assertEqual(self.workspace.status(self.b, other["id"])["note"], "host_port_reserved")
        with patch.object(self.runtime, "state", side_effect=OSError("offline")):
            self.run_tick()
            self.assertFalse(self.status(job).get("endpoints"))
            with self.workspace.db() as db:
                db.execute("UPDATE jobs SET started=1 WHERE id=?", (job["id"],))
            self.runtime.unavailable = True
            self.run_tick()
            self.assertEqual(self.status(job)["state"], "cleaning")
            self.assertEqual(self.status(job)["note"], "cleanup_retry")
            self.runtime.unavailable = False
            self.run_tick()
            self.assertEqual(self.status(job)["state"], "stopped")

    def test_cancelled_task_releases_only_its_own_session(self):
        from joongi_hub import workspace_sessions as sessions

        self.workspace.configure(self.a, self.config)
        a, b = sessions.Session(self.workspace), sessions.Session(self.workspace)
        self.addCleanup(a.close)
        self.addCleanup(b.close)
        with patch.object(self.workspace, "wake"):
            self.workspace.apply_policy({"agent_sessions": True})
            for session, task in ((a, "first"), (b, "second")):
                token = sessions.current.set(session)
                try:
                    job = self.workspace.submit(self.a, "dev", task_id=task)
                finally:
                    sessions.current.reset(token)
            self.workspace.cancel_submission(self.a, "first")
            self.assertEqual(self.workspace.status(self.a)["jobs"][0]["session_count"], 1)
            b.close()
            self.assertEqual(self.status(job)["state"], "cancelled")
            self.assertFalse(self.runtime.started)

    def test_reused_project_does_not_inherit_old_share_or_request(self):
        from joongi_hub import workspace_settings as settings

        self.config["presets"]["dev"]["share_with"] = ["beta"]
        self.workspace.apply_policy({"infrastructure": True})
        self.workspace.configure(self.a, self.config)
        self.assertEqual(len(self.workspace.shared(self.b)), 1)
        proposal = settings.request(self.workspace, self.a, {"change": self.config})
        revision = settings.owner(self.workspace, self.a)["revision"]
        self.hub.projects.delete("beta")
        self.b = self.hub.projects.put({"id": "beta", "root": self.b["root"]})
        self.assertEqual(self.workspace.shared(self.b), [])
        with self.assertRaises(RpcError):
            settings.owner(
                self.workspace,
                self.a,
                {"revision": revision, "decision": "accept", "id": proposal["proposal_id"]},
            )
        with self.assertRaises(RpcError):
            self.workspace.lease(self.b, "alpha/dev", "acquire")

    def test_submit_and_lease_recheck_the_displayed_preset_in_the_queue_transaction(self):
        self.workspace.apply_policy({"infrastructure": True})
        dev = self.config["presets"]["dev"]
        dev["share_with"] = ["beta"]
        self.workspace.configure(self.a, self.config)
        revision = self.workspace.status(self.a)["presets"][0]["revision"]
        peer = self.workspace.shared(self.b)[0]
        dev["components"]["web"]["memory_mib"] = 1024
        self.workspace.configure(self.a, self.config)
        with self.assertRaises(RpcError):
            self.workspace.invoke(self.a, NAMES[1], {"preset": "dev", "revision": revision})
        with self.assertRaises(RpcError):
            self.workspace.lease(self.b, peer["service"], "acquire", revision=peer["revision"])
        self.assertEqual(self.workspace.status(self.a)["jobs"], [])
        current = self.workspace.status(self.a)["presets"][0]["revision"]
        job = self.workspace.submit(self.a, "dev", revision=current)
        self.assertEqual(job["allocation"]["memory_mib"], 1024)

    def test_legacy_removal_cannot_revive_workspace_or_token(self):
        projects = self.hub.projects
        token = local_token(self.hub.state_dir, "beta")
        keep = local_token(self.hub.state_dir, "alpha")
        self.workspace.configure(self.b, self.config)
        job = self.workspace.submit(self.b, "dev")
        # Simulate a previous release that deleted just the project list entry.
        projects.path.write_text(json.dumps([self.a]), encoding="utf-8")
        self.b = projects.put(self.b)
        self.assertIsNone(authenticate_local(self.hub.state_dir, token, "beta"))
        self.assertEqual(authenticate_local(self.hub.state_dir, keep, "alpha"), keep)
        self.assertFalse(self.workspace.enabled(self.b))
        self.assertEqual(self.workspace.status(None, job["id"])["state"], "cancelled")
        with self.assertRaises(RpcError):
            self.workspace.status(self.b, job["id"])

    def test_orphaned_workload_can_be_stopped_before_reusing_an_id(self):
        self.workspace.configure(self.b, self.config)
        job = self.workspace.submit(self.b, "dev")
        self.run_tick()
        projects = self.hub.projects
        projects.path.write_text(json.dumps([self.a]), encoding="utf-8")
        with self.assertRaises(RpcError):
            projects.put(self.b)
        self.assertNotIn("beta", projects.registrations())
        self.workspace.stop(None, job["id"])
        self.run_tick()
        self.assertFalse(self.workspace.enabled(projects.put(self.b)))

    def test_active_service_prevents_orphan_on_project_edit(self):
        self.config["presets"]["dev"]["keep_running"] = True
        self.workspace.configure(self.a, self.config)
        job = self.workspace.submit(self.a, "dev")
        self.run_tick()
        with self.assertRaises(RpcError):
            self.hub.projects.delete("alpha")
        with self.assertRaises(RpcError):
            self.hub.projects.put({"id": "alpha", "root": self.b["root"]})
        self.workspace.stop(self.a, job["id"])
        self.run_tick()
        self.hub.projects.delete("alpha")
        self.assertFalse(self.workspace.enabled(self.a))

    def test_active_volumes_outrank_completed_history_and_never_list_db_access(self):
        dev = self.config["presets"]["dev"]
        dev["components"]["web"]["data"] = "/data"
        self.workspace.configure(self.a, self.config)
        job = self.workspace.submit(self.a, "dev")
        self.run_tick()
        self.run_tick()
        with self.workspace.db() as db:
            for i in range(129):
                db.execute(
                    "INSERT INTO jobs(id,profile,root,name,config,state,note,created,finished) "
                    "SELECT ?,profile,root,name,config,'stopped','',created+1,created+2 "
                    "FROM jobs WHERE id=?",
                    (f"{i:020x}", job["id"]),
                )
        path = volume_path(Path(self.a["root"]), "alpha", "dev", "web")
        (path.parent / "db-access").mkdir(parents=True)
        volumes = self.workspace.volumes(self.a)["volumes"]
        self.assertTrue(any(v["component"] == "web" and v["workspace_active"] for v in volumes))
        self.assertFalse(any(v["component"] == "db-access" for v in volumes))
        dev["components"]["db-access"] = dev["components"].pop("web")
        with self.assertRaises(RpcError):
            self.workspace.configure(self.a, self.config)

    def test_inactive_http_clients_cannot_extend_or_inherit_a_local_lease(self):
        from joongi_hub.workspace_sessions import TTL, Session, current

        self.config["presets"]["dev"]["share_with"] = ["beta"]
        self.workspace.configure(self.a, self.config)
        self.workspace.apply_policy({"infrastructure": True})
        self.workspace.lease(self.b, "alpha/dev", "acquire")
        session = Session(self.workspace, remote=True)
        with patch.object(self.workspace, "wake"):
            token = current.set(session)
            try:
                self.assertNotIn("expires", self.workspace.shared(self.b)[0])
                self.workspace.lease(self.b, "alpha/dev", "acquire")
                self.assertIn("expires", self.workspace.shared(self.b)[0])
                start = time.time()
                with patch("time.time", return_value=start + TTL - 10):
                    session.touch()
                with patch("time.time", return_value=start + TTL + 1):
                    session.refresh(False)
                    self.assertIn("expires", self.workspace.shared(self.b)[0])
                with patch("time.time", return_value=start + 2 * TTL + 1):
                    session.touch()
                    session.refresh(False)
                self.assertNotIn("expires", self.workspace.shared(self.b)[0])
            finally:
                current.reset(token)
                session.close()
        self.assertIn("expires", self.workspace.shared(self.b)[0])

    @unittest.skipUnless(os.name == "posix", "Private spool requires POSIX")
    def test_changed_scripts_are_idempotent_and_clear_on_cancel_without_worker(self):
        from joongi_hub.workspace_sessions import Session, current
        from tests.test_workspace_live import PY

        cfg = {
            "backend": "compose",
            "kind": "job",
            "script_language": "python",
            "components": {"check": {"image": PY}},
        }
        self.workspace.configure(self.a, {"presets": {"lint": cfg}})
        session = Session(self.workspace, pure_stdio=True)
        token = current.set(session)
        try:
            with patch.object(self.workspace, "wake"):
                args = {
                    "preset": "lint",
                    "actor": "writer",
                    "request_id": "id0",
                    "script": "assert True",
                }
                with self.assertRaises(RpcError):
                    self.workspace.submit(self.a, **args)
                args["revision"] = self.workspace.status(self.a)["presets"][0]["revision"]
                for i in range(100):
                    args.update(request_id=f"check-{i}", script=f"assert {i}>=0")
                    accepted = self.workspace.submit(self.a, **args)
                    self.assertEqual(accepted["state"], "queued")
                    self.assertEqual(self.workspace.submit(self.a, **args)["id"], accepted["id"])
                    self.assertEqual(
                        self.workspace.stop(self.a, accepted["id"])["state"], "cancelled"
                    )
                stale = self.workspace.submit(self.a, **{**args, "request_id": "stale"})
                with patch("joongi_hub.workspace_inputs.sweep", side_effect=PermissionError):
                    result = self.workspace.stop(self.a, stale["id"])
                    self.assertEqual(result["state"], "cancelled")
                    self.assertTrue(self.workspace.status(self.a)["input_cleanup_pending"])
                self.workspace.submit(self.a, **{**args, "request_id": "leaving"})
                self.assertFalse(self.workspace.status(self.a)["input_cleanup_pending"])
                session.close()
                self.assertFalse(list((self.workspace.directory / "inputs").iterdir()))
        finally:
            current.reset(token)
            session.close()

    def test_lease_revocation_and_distinct_browser_owner(self):
        from joongi_hub.workspace_sessions import Session, current

        self.config["presets"]["dev"]["share_with"] = ["beta"]
        self.workspace.configure(self.a, self.config)
        self.workspace.apply_policy({"infrastructure": True, "agent_sessions": True})
        session = Session(self.workspace)
        with patch.object(self.workspace, "wake"):
            token = current.set(session)
            try:
                self.workspace.lease(self.b, "alpha/dev", "acquire")
                self.run_tick()
                self.run_tick()
                self.assertIn("expires", self.workspace.shared(self.b)[0])
            finally:
                current.reset(token)
            try:
                browser = self.workspace.shared(self.b)[0]
                self.assertNotIn("expires", browser)
                self.assertEqual(browser["other_sessions"], 1)
                with self.assertRaises(RpcError):
                    self.workspace.lease(self.b, "alpha/dev", "release")
                self.config["presets"]["dev"].pop("share_with")
                self.workspace.configure(self.a, self.config)
                self.run_tick()
                self.assertFalse(self.runtime.states)
            finally:
                session.close()

    def test_submit_limits_are_bounded_and_used_for_admission(self):
        self.workspace.configure(self.a, self.config)
        for limits in ({"cpu_millicores": 501}, {"memory_mib": 513}, {"port": 90}, {}):
            with self.assertRaises(RpcError):
                self.workspace.submit(self.a, "dev", limits=limits)
        job = self.workspace.invoke(
            self.a,
            NAMES[1],
            {"preset": "dev", "limits": {"cpu_millicores": 250, "memory_mib": 128}},
        )
        self.run_tick(cpu_millicores=1300, memory_mib=2300)
        self.run_tick()
        self.assertEqual(self.status(job)["state"], "running")
        self.assertEqual(self.status(job)["allocation"]["memory_mib"], 128)
        with self.assertRaises(RpcError):
            self.workspace.submit(self.a, "dev", limits={"memory_mib": 150})

    def test_tightening_limits_checks_all_reserved_jobs_before_create(self):
        from joongi_hub.kube_resources import AdmissionError
        from joongi_hub.workspace import before_create, reserve_launches

        self.workspace.configure(self.a, self.config)
        self.workspace.apply_policy({"parallel": 2, "per_project": 2})
        self.workspace.submit(self.a, "dev")
        self.workspace.submit(self.a, "test", "full validation")
        reserved = reserve_launches(self.workspace, sample(), {"alpha": self.a["root"]}, 2)
        self.assertEqual(len(reserved), 2)
        for job in reserved:
            before_create(self.workspace, job)
        self.workspace.apply_policy({"parallel": 1, "per_project": 1})
        for job in reserved:
            with self.assertRaisesRegex(AdmissionError, "policy_changed"):
                before_create(self.workspace, job)

    def test_managed_bridges_keep_local_work_until_stdio_closes(self):
        from joongi_hub.__main__ import serve_stdio
        from joongi_hub.workspace_sessions import TTL, current

        hub = self.hub.scoped("alpha")
        self.workspace.apply_policy({"agent_sessions": True, "auto_modules": True})
        self.workspace.configure(self.a, self.config)
        held = []

        def exchange(scope, bridge, profile, context):
            owner = context["owner"]
            session = current.get()
            held.append(session)
            self.assertFalse(session.remote)
            result = scope.invoke("hub_workspace_capacity", {}, actor=owner)
            self.assertNotIn("auto_enable", json.loads(result["content"][0]["text"]))
            job = self.workspace.submit(self.a, "dev", actor=owner)
            held.append(job["id"])
            session.last_request -= TTL + 1
            session.refresh(False)
            with self.workspace.db(write=False) as db:
                holders = self.workspace.setting(db, "agent:" + job["id"])
                self.assertTrue(holders.get("alpha:" + session.id, 0) > time.time())

        with (
            patch.object(self.workspace, "wake"),
            patch("joongi_hub.__main__._serve_stdio", side_effect=exchange),
        ):
            serve_stdio(hub, object(), "alpha")
        self.assertTrue(held[0].done.is_set())
        self.assertIsNone(current.get())
        with self.workspace.db(write=False) as db:
            self.assertFalse(self.workspace.setting(db, "agent:" + held[1]))

    def test_auto_worker_process_is_reaped_without_blocking_the_request(self):
        self.workspace.configure(self.a, self.config)
        self.workspace.apply_policy({"auto_worker": True})
        waiting = threading.Event()
        release = threading.Event()
        wait_threads: list[threading.Thread] = []

        def wait_for_exit():
            wait_threads.append(threading.current_thread())
            waiting.set()
            release.wait(timeout=5)

        with patch("joongi_hub.workspace.subprocess.Popen") as spawn:
            spawn.return_value.wait.side_effect = wait_for_exit
            try:
                self.workspace.invoke(self.a, NAMES[1], {"preset": "dev"})
                self.assertTrue(waiting.wait(2))
                self.assertIsNot(wait_threads[0], threading.current_thread())
                self.workspace.wake()
                spawn.assert_called_once()
                spawn.return_value.wait.assert_called_once_with()
            finally:
                release.set()

    def test_failed_waiter_still_reports_and_remembers_the_accepted_request(self):
        self.workspace.configure(self.a, self.config)
        self.workspace.apply_policy({"auto_worker": True})
        with (
            patch("joongi_hub.workspace.subprocess.Popen") as spawn,
            patch.object(threading.Thread, "start", side_effect=RuntimeError("thread limit")),
        ):
            job = self.workspace.invoke(self.a, NAMES[1], {"preset": "dev"})
            self.assertEqual(job["state"], "queued")
            self.workspace.wake()
            spawn.assert_called_once()
        self.assertEqual(self.status(job)["state"], "queued")

    def test_protected_session_does_not_enable_worker_implicitly(self):
        self.workspace.configure(self.a, self.config)
        job = self.workspace.submit(self.a, "dev")
        with self.workspace.db() as db:
            self.workspace.save(db, "agent:" + job["id"], {"alpha:fixture": time.time() + 60})
        with patch("joongi_hub.workspace.subprocess.Popen") as start:
            self.workspace.wake()
            start.assert_not_called()

    def test_session_owners_and_auto_port(self):
        from joongi_hub.workspace_sessions import Session, current

        hub = self.hub.scoped("alpha")
        self.workspace.apply_policy({"agent_sessions": True, "auto_modules": True})
        self.config["presets"]["dev"]["components"]["web"]["host_port"] = "auto"
        self.workspace.configure(self.a, self.config)
        self.runtime.ports = lambda job: {"web": 17331}

        def call(name, **args):
            return json.loads(hub.invoke(name, args)["content"][0]["text"])

        self.assertNotIn("auto_enable", call("hub_workspace_capacity"))
        with patch.object(self.workspace, "wake"):
            a, b = Session(self.workspace, pure_stdio=True), Session(self.workspace)
            token = current.set(a)
            try:
                self.assertIn("routing", call("hub_workspace_capacity")["auto_enable"])
                self.assertEqual(
                    call("hub_module_propose", module="routing", enabled=True)["status"], "active"
                )
                self.assertEqual(
                    call("hub_module_propose", module="infrastructure", enabled=True)["status"],
                    "pending",
                )
                job = call(NAMES[1], preset="dev")
                self.run_tick()
                self.run_tick()
                current.set(b)
                self.assertEqual(call(NAMES[1], preset="dev")["id"], job["id"])
                a.close()
                self.run_tick()
                self.assertEqual(
                    call("hub_workspace_capacity")["active"][0]["endpoints"],
                    ["http://127.0.0.1:17331"],
                )
                b.close()
                self.run_tick()
                self.assertEqual(self.status(job)["state"], "stopped")
            finally:
                current.reset(token)
                a.close()
                b.close()

    def test_http_sessions_cannot_inherit_stdio_or_stop_owner_work(self):
        hub = self.hub.scoped("alpha")
        self.workspace.configure(self.a, self.config)
        self.workspace.apply_policy({"auto_modules": True})

        def call(actor, name, **args):
            return json.loads(hub.invoke(name, args, actor=actor)["content"][0]["text"])

        self.assertNotIn("auto_enable", call("http-a", "hub_workspace_capacity"))
        self.assertEqual(
            call("http-a", "hub_module_propose", module="routing", enabled=True)["status"],
            "pending",
        )
        owner = self.workspace.submit(self.a, "dev")
        self.assertEqual(call("http-a", NAMES[1], preset="dev")["id"], owner["id"])
        with self.assertRaises(RpcError):
            call("http-a", NAMES[2], id=owner["id"])
        self.workspace.stop(self.a, owner["id"])
        job = call("http-a", NAMES[1], preset="dev")
        with self.assertRaises(RpcError):
            call("http-b", NAMES[2], id=job["id"])
        self.assertEqual(call("http-a", NAMES[2], id=job["id"])["state"], "cancelled")

    def test_expired_session_and_kept_service(self):
        from joongi_hub.workspace_sessions import Session, current

        self.workspace.apply_policy({"agent_sessions": True})
        self.config["presets"]["dev"]["keep_running"] = True
        self.workspace.configure(self.a, self.config)
        with patch.object(self.workspace, "wake"):
            agent = Session(self.workspace)
            token = current.set(agent)
            try:
                kept = self.workspace.submit(self.a, "dev")
                queued = self.workspace.submit(self.a, "test", "full validation")
                with self.workspace.db() as db:
                    self.workspace.save(db, "agent:" + queued["id"], {"alpha:" + agent.id: 1})
                self.run_tick()
                self.assertEqual(self.status(queued)["state"], "cancelled")
                agent.close()
                self.run_tick()
                self.assertEqual(self.status(kept)["state"], "running")
            finally:
                current.reset(token)
                agent.close()

    def test_modules_readonly_discovery_and_owner_consent(self):
        from joongi_hub import workspace_settings as settings

        hub = self.hub.scoped("alpha")

        def call(name, **kwargs):
            return json.loads(hub.invoke(name, kwargs)["content"][0]["text"])

        tools = {t["name"]: t for t in hub.tools()}
        for name in ("hub_workspace_capacity", "hub_list_servers", "hub_read_skill", "hub_status"):
            self.assertTrue(tools[name]["annotations"]["readOnlyHint"])
        self.assertNotIn("hub_workspace_insights", tools)
        self.assertFalse(call("hub_workspace_capacity")["modules"]["observability"]["enabled"])
        proposal = call("hub_module_propose", module="observability", enabled=True)
        self.assertEqual(proposal["status"], "pending")
        self.assertFalse(call("hub_workspace_capacity")["modules"]["observability"]["enabled"])
        with self.assertRaises(RpcError):
            call("hub_module_propose", module="observability", enabled=True, decision="accept")
        with self.assertRaises(RpcError):
            call("hub_module_propose", module="auto_worker", enabled=True)
        current = settings.owner(self.workspace, None)
        settings.owner(
            self.workspace,
            None,
            dict(decision="accept", revision=current["revision"], id=proposal["proposal_id"]),
        )
        self.assertEqual(
            call("hub_module_propose", proposal_id=proposal["proposal_id"])["status"], "accepted"
        )
        self.assertEqual(call("hub_workspace_insights"), [])
        self.assertIn("hub_workspace_insights", {t["name"] for t in hub.tools()})
        with self.assertRaises(RpcError):
            call("hub_workspace_capacity", change={})

    def test_session_shared_service_released_after_last_client(self):
        from joongi_hub.workspace_sessions import Session, current

        self.config["presets"]["dev"]["share_with"] = ["beta"]
        self.workspace.configure(self.a, self.config)
        self.workspace.apply_policy({"infrastructure": True, "agent_sessions": True})
        with patch.object(self.workspace, "wake"):
            a, b = Session(self.workspace), Session(self.workspace)
            token = current.set(a)
            try:
                self.workspace.lease(self.b, "alpha/dev", "acquire")
                current.set(b)
                self.workspace.lease(self.b, "alpha/dev", "acquire")
                self.run_tick()
                a.close()
                self.run_tick()
                self.assertEqual(self.workspace.shared(self.b)[0]["state"], "running")
                b.close()
                self.run_tick()
                self.assertEqual(self.workspace.shared(self.b)[0]["state"], "idle")
            finally:
                current.reset(token)
                a.close()
                b.close()

    def test_shared_lease_and_auto_port(self):
        dev = self.config["presets"]["dev"]
        dev["share_with"] = ["beta"]
        dev["components"]["web"].update(host_port="auto", hostname="test.localhost")
        self.workspace.configure(self.a, self.config)

        def request(project, action="acquire"):
            return self.workspace.lease(project, "alpha/dev", action)

        with self.assertRaises(RpcError):
            request(self.b)
        self.workspace.apply_policy(dict(infrastructure=True, routing=True))
        with self.assertRaises(RpcError):
            request(self.a)
        self.assertEqual(request(self.b)["state"], "queued")
        self.runtime.ports = lambda job: {"web": 15499}
        self.run_tick()
        self.run_tick()
        self.assertEqual(request(self.b)["endpoints"], ["test.localhost:15499"])
        self.assertEqual(len(self.runtime.started), 1)
        self.assertEqual(self.workspace.shared(self.b)[0]["service"], "alpha/dev")
        self.assertNotIn("log", request(self.b))
        self.assertEqual(request(self.b, "release")["state"], "released")
        self.run_tick()
        self.assertFalse(self.runtime.states)
        request(self.b)
        with patch("joongi_hub.workspace.time.time", return_value=time.time() + 1801):
            self.run_tick()
        self.assertFalse(self.runtime.states)

    def test_worker_exit_and_policy_activation_wake_existing_queue(self):
        from joongi_hub.workspace import _run_worker, worker
        from joongi_hub.workspace_settings import owner

        def run_once():
            if sys.platform.startswith("linux"):
                worker(self.workspace, once=True)
                return
            with self.assertRaisesRegex(RpcError, "Linux"):
                worker(self.workspace, once=True)
            _run_worker(self.workspace, self.runtime, once=True, idle_exit=False)

        self.workspace.configure(self.a, self.config)
        with (
            patch("joongi_hub.workspace.subprocess.Popen") as popen,
            patch(
                "joongi_hub.workspace.host_sample",
                return_value={"sampled_at": time.time(), "error": "capacity_unknown"},
            ),
        ):
            self.workspace.apply_policy({"auto_worker": True})
            run_once()
            self.workspace.invoke(self.a, NAMES[1], {"preset": "dev"})
            self.assertEqual(popen.call_count, 1)
            self.workspace.apply_policy({"auto_worker": False})
            run_once()
            revision = owner(self.workspace, None)["revision"]
            owner(
                self.workspace,
                None,
                {
                    "revision": revision,
                    "decision": "save",
                    "change": {"policy": {"agent_sessions": True}},
                },
            )
            self.assertEqual(popen.call_count, 2)

    def test_shared_session_can_return_after_policy_change_and_never_outlives_job(self):
        from joongi_hub.workspace_sessions import Session, current

        service = self.config["presets"]["dev"]
        service.update(share_with=["beta"], seconds=15)
        service["components"]["web"]["host_port"] = "auto"
        self.workspace.configure(self.a, self.config)
        self.runtime.ports = lambda job: {"web": 18088}
        self.workspace.apply_policy(dict(infrastructure=True, routing=True, agent_sessions=True))
        with patch.object(self.workspace, "wake"):
            session = Session(self.workspace)
            token = current.set(session)
            try:
                self.workspace.lease(self.b, "alpha/dev", "acquire")
                self.run_tick()
                self.run_tick()
                session.refresh(False)
                self.workspace.apply_policy({"infrastructure": True})
                access = self.workspace.shared(self.b)[0]
                self.assertLessEqual(access["expires"], time.time() + 15)
                self.assertTrue(access["endpoints"])
                self.assertEqual(
                    self.workspace.lease(self.b, "alpha/dev", "release")["state"], "released"
                )
                self.run_tick()
                self.assertFalse(self.runtime.states)
            finally:
                current.reset(token)
                session.close()

    def test_retired_preset_volumes_still_discoverable_with_scan_warning(self):
        directory = volume_path(Path(self.a["root"]), self.a["id"], "prior", "data")
        for i in range(9):
            (directory.parent / f"unit-{i}").mkdir(parents=True)
        hub = self.hub.scoped("alpha")
        self.assertTrue(hub.search(NAMES[3], kind="tool"))
        self.assertTrue(json.loads(hub.invoke(NAMES[3], {})["content"][0]["text"])["partial"])
        self.assertFalse(self.workspace.enabled(self.a))

    def test_old_samples_do_not_count_toward_new_recommendation(self):
        from joongi_hub.workspace_metrics import record, summarize

        history = {}
        for i in range(16):
            record(history, dict(memory_mib=600, cpu=i * 50000000, group="g", time=100 + i))
        record(history, dict(memory_mib=120, cpu=999999999, group="g", time=700000))
        summary = summarize(
            [("running", history)], {"memory_mib": 800, "cpu_millicores": 2000}, since=500
        )
        self.assertEqual(summary["samples"], 1)
        self.assertEqual(summary["peak_memory_mib"], 120)
        self.assertNotIn("time", summary["stats"])
        self.assertIsNone(summary["recommended"])

    def test_follow_up_after_launch_uses_the_newest_capacity(self):
        from joongi_hub.workspace import reserve_launches

        self.workspace.apply_policy({"parallel": 3, "per_project": 3})
        self.config["presets"]["test"]["components"]["test"]["memory_mib"] = 256
        self.workspace.configure(self.a, self.config)
        for _ in range(3):
            self.workspace.submit(self.a, "test", "release verification")

        def update_capacity(workspace, _runtime, _job):
            self.assertEqual(
                reserve_launches(workspace, sample(memory_mib=2600), {"alpha": self.a["root"]}, 1),
                [],
            )

        with patch("joongi_hub.workspace.launch", side_effect=update_capacity):
            self.assertFalse(tick(self.workspace, self.runtime, sample()))
        queued = [j for j in self.workspace.status()["jobs"] if j["state"] == "queued"]
        self.assertEqual(len(queued), 1)
        self.assertEqual(queued[0]["note"], "memory_mib_budget")
        self.assertEqual(queued[0]["schedule"]["available"]["memory_mib"], 40)

    def test_adjustment_keeps_limits_already_lowered_by_caller(self):
        self.config["presets"]["test"]["components"]["test"].update(
            cpu_millicores=5000, memory_mib=6144
        )
        self.workspace.configure(self.a, self.config)
        with self.assertRaises(RpcError) as caught:
            self.workspace.submit(
                self.a, "test", reason="release verification", limits={"cpu_millicores": 1000}
            )
        limits = caught.exception.data["suggested_limits"]
        self.assertEqual(limits, {"cpu_millicores": 1000, "memory_mib": 4096})
        accepted = self.workspace.submit(
            self.a, "test", reason="release verification", limits=limits
        )
        self.assertEqual(accepted["state"], "queued")

    def test_measured_admission_and_failure_guard(self):
        from joongi_hub.workspace_metrics import distribution, record

        self.assertEqual(distribution(list(range(1, 101)))["p95"], 95)
        self.config["presets"]["dev"]["adaptive"] = True
        self.workspace.configure(self.a, self.config)
        self.workspace.apply_policy({"observability": True})
        first = self.workspace.submit(self.a, "dev")
        self.workspace.stop(self.a, first["id"])
        history = {}
        for i in range(15):
            record(
                history,
                dict(memory_mib=100, cpu=i * 50000000, group="g", time=time.time() - 15 + i),
            )
        with self.workspace.db() as db:
            db.execute("UPDATE jobs SET state='stopped',started=created WHERE id=?", (first["id"],))
            self.workspace.save(db, "stats:" + first["id"], history)
        self.assertEqual(self.workspace.insights(self.a)[0]["recommended"]["memory_mib"], 192)
        self.assertEqual(self.workspace.insights(self.b), [])
        next_job = self.workspace.submit(self.a, "dev")
        self.run_tick(memory_mib=2200)
        waiting = self.status(next_job)
        self.assertEqual(waiting["allocation"]["memory_mib"], 512)
        self.assertEqual(waiting["schedule"]["adaptive_allocation"]["memory_mib"], 192)
        self.run_tick()
        self.assertEqual(self.status(next_job)["allocation"]["memory_mib"], 192)
        self.assertEqual(self.workspace.submit(self.a, "dev")["id"], next_job["id"])
        self.runtime.states[next_job["id"]] = "failed"
        self.run_tick()
        self.run_tick()
        self.assertIsNone(self.workspace.insights(self.a)[0]["recommended"])

    def test_owner_review_is_scoped_expiring_and_cannot_be_self_approved(self):
        from joongi_hub import workspace_settings as settings

        a = self.hub.scoped("alpha")

        def call(args):
            return json.loads(
                a.invoke("hub_call", {"name": settings.TOOL, "arguments": args})["content"][0][
                    "text"
                ]
            )

        self.assertIn(settings.TOOL, [t["name"] for t in a.tools()])
        self.assertEqual(call({})["presets"], [])
        proposal = call({"change": self.config})
        self.assertEqual(proposal["status"], "pending")
        self.assertFalse(self.workspace.enabled(self.a))
        review = settings.owner(self.workspace, self.a)
        self.assertIsNone(settings.owner(self.workspace, self.b)["pending"])
        decision = {
            "revision": review["revision"],
            "id": proposal["proposal_id"],
            "decision": "accept",
        }
        for invalid in (decision, {"change": {"policy": {"parallel": 5}}}):
            with self.assertRaises(RpcError):
                call(invalid)
        with self.assertRaises(RpcError):
            settings.owner(self.workspace, self.b, decision)
        self.assertFalse(self.workspace.enabled(self.a))
        settings.owner(self.workspace, self.a, decision)
        self.assertTrue(self.workspace.enabled(self.a))
        self.assertEqual(call({"proposal_id": proposal["proposal_id"]})["status"], "accepted")
        self.assertNotIn("docker_socket", str(call({})))
        with self.assertRaises(RpcError):
            settings.owner(self.workspace, self.a, decision)
        new = call({"change": self.config})
        with patch("joongi_hub.workspace_settings.time.time", return_value=time.time() + 901):
            self.assertEqual(call({"proposal_id": new["proposal_id"]})["status"], "expired")
        self.assertEqual(self.workspace.status(self.a)["jobs"], [])

    def test_global_proposal_stale_and_partial_update(self):
        from joongi_hub import workspace_settings as settings

        data = {"change": {"policy": {"parallel": 3}}}
        proposal = settings.request(self.workspace, None, data)
        review = settings.owner(self.workspace, None)
        self.workspace.pause(True)
        decision = {
            "revision": review["revision"],
            "id": proposal["proposal_id"],
            "decision": "accept",
        }
        with self.assertRaises(RpcError):
            settings.owner(self.workspace, None, decision)
        data.update(revision=settings.owner(self.workspace, None)["revision"], decision="save")
        settings.owner(self.workspace, None, data)
        policy = self.workspace.status()["policy"]
        self.assertEqual(policy["parallel"], 3)
        self.assertTrue(policy["pause_new"])
        with self.assertRaises(RpcError):
            settings.request(self.workspace, None, {"change": self.config})

    def test_opt_in_mcp_scoping_and_shared_capacity(self):
        a = self.hub.scoped("alpha")
        b = self.hub.scoped("beta")
        self.assertFalse(any(t["name"] in NAMES for t in a.tools()))
        self.workspace.configure(self.a, {**self.config, "policy": {"parallel": 1}})
        self.workspace.configure(self.b, self.config)
        self.assertTrue(all(name in {t["name"] for t in a.tools()} for name in NAMES))
        self.assertFalse(any(t["name"] in NAMES for t in self.hub.tools()))
        hits = a.search("환경 시작", kind="tool")
        self.assertEqual(hits[0]["name"], NAMES[1])
        self.assertIn("inputSchema", a.catalog_item("tool", NAMES[1]))
        self.assertEqual(self.hub.search(NAMES[1], kind="tool"), [])
        dev = json.loads(a.invoke(NAMES[1], {"preset": "dev"})["content"][0]["text"])
        self.assertEqual(self.workspace.submit(self.a, "dev")["id"], dev["id"])
        other = self.workspace.submit(self.b, "dev")
        self.run_tick(disk_mib=1)
        self.assertEqual(self.status(dev)["note"], "disk_mib_budget")
        self.run_tick()
        self.run_tick()
        self.assertEqual(self.status(dev)["endpoints"], ["http://127.0.0.1:19090"])
        self.assertEqual(self.workspace.status(self.b, other["id"])["note"], "concurrency_limit")
        with self.assertRaises(RpcError):
            b.invoke(NAMES[2], {"id": dev["id"]})
        self.workspace.stop(self.a, dev["id"])
        self.runtime.unavailable = True
        self.run_tick()
        self.assertEqual(self.status(dev)["note"], "cleanup_retry")
        self.assertEqual(self.runtime.started, [dev["id"]])
        self.runtime.unavailable = False
        self.run_tick()
        self.assertEqual(self.status(dev)["state"], "stopped")
        self.assertEqual(self.status(dev)["note"], "")
        self.assertEqual(self.runtime.started, [dev["id"], other["id"]])

    def test_job_requires_reason_is_idempotent_and_records_result_after_restart(self):
        self.workspace.configure(self.a, self.config)
        with self.assertRaises(RpcError):
            self.workspace.submit(self.a, "test")
        job = self.workspace.submit(self.a, "test", "migration changed", "job-1")
        restarted = Workspace(self.hub.state_dir)
        self.assertEqual(restarted.submit(self.a, "test", "migration changed", "job-1"), job)
        self.run_tick()
        self.runtime.states[job["id"]] = "succeeded"
        tick(restarted, self.runtime, sample())
        tick(restarted, self.runtime, sample())
        self.assertEqual(restarted.status(self.a, job["id"])["state"], "succeeded")
        self.assertEqual(restarted.status(self.a, job["id"])["log"], "test result")

    def test_gpu_unknown_and_pause_do_not_launch_gpu_work(self):
        config = copy.deepcopy(self.config)
        config["presets"]["test"]["gpu"] = True
        config["policy"] = {"gpu_slots": 1}
        self.workspace.configure(self.a, config)
        job = self.workspace.submit(self.a, "test", "validate full render")
        # Isolate admission policy from wall-clock adjustments during the sample.
        with patch("time.time", return_value=job["created"] + 1) as clock:
            self.run_tick()
            self.assertEqual(self.status(job)["note"], "gpu_capacity_unknown")
            self.workspace.apply_policy({"gpu_slots": 1, "pause_new": True})
            clock.return_value += 1
            self.run_tick(gpu=0)
            self.assertEqual(self.status(job)["note"], "paused_by_owner")
        self.assertEqual(self.runtime.started, [])

    def test_external_fixed_port_conflict_is_actionable_and_releases_capacity(self):
        calls = []
        runtime = Runtime(lambda args, payload: calls.append(args))
        with socket.socket() as held:
            held.bind(("127.0.0.1", 0))
            held.listen()
            unit = self.config["presets"]["dev"]["components"]["web"]
            unit["host_port"] = held.getsockname()[1]
            self.workspace.configure(self.a, self.config)
            first = self.workspace.submit(self.a, "dev")
            tick(self.workspace, runtime, sample())
            info = self.status(first)
            self.assertEqual((info["state"], info["note"]), ("failed", "host_port_in_use"))
            self.assertFalse(info.get("endpoints"))
            self.assertEqual(calls, [])
        second = self.workspace.submit(self.a, "dev")
        with patch(
            "joongi_hub.compose_objects.objects", side_effect=[{}, {}, {"web": "a" * 64}, {}]
        ):
            tick(self.workspace, runtime, sample())
        self.assertNotEqual(second["id"], first["id"])
        self.assertEqual(len(calls), 1)
        self.assertIn("up", calls[0])

    def test_stop_during_port_check_does_not_wait_for_an_unstarted_runtime(self):
        self.workspace.configure(self.a, self.config)
        job = self.workspace.submit(self.a, "dev")
        calls = []

        def concurrent_stop(preset):
            self.workspace.stop(self.a, job["id"])
            raise HostPortInUse

        def offline(*args):
            calls.append(args)
            raise OSError("offline")

        runtime = Runtime(offline)
        with patch("joongi_hub.workspace_runtime.check_fixed_ports", concurrent_stop):
            tick(self.workspace, runtime, sample())
        tick(self.workspace, runtime, sample())
        self.assertEqual(self.status(job)["state"], "stopped")
        self.assertFalse(self.status(job)["note"])
        self.assertEqual(calls, [])

    def test_reserved_port_delays_conflicting_service_without_blocking_tests(self):
        self.workspace.configure(self.a, self.config)
        self.workspace.configure(self.b, self.config)
        first = self.workspace.submit(self.a, "dev")
        conflict = self.workspace.submit(self.b, "dev")
        test = self.workspace.submit(self.b, "test", "parallel test")
        self.run_tick()
        self.assertCountEqual(self.runtime.started, [first["id"], test["id"]])
        self.assertEqual(
            self.workspace.status(self.b, conflict["id"])["note"], "host_port_reserved"
        )
        self.workspace.stop(self.a, first["id"])
        self.run_tick()
        self.assertEqual(self.runtime.started[-1], conflict["id"])

    def test_real_stdio_discovers_tools_and_enqueues_without_starting_runtime(self):
        self.workspace.configure(self.a, self.config)
        requests = [
            {"method": "initialize", "id": 1, "params": {"protocolVersion": "2025-11-25"}},
            {"method": "notifications/initialized"},
            {"method": "tools/list", "id": 2},
            {
                "method": "tools/call",
                "id": 3,
                "params": {"name": NAMES[1], "arguments": {"preset": "dev"}},
            },
        ]
        result = subprocess.run(
            [
                sys.executable,
                "-B",
                "-m",
                "joongi_hub",
                "stdio",
                "--mode",
                "stdio",
                "--state-dir",
                str(self.hub.state_dir),
                "--profile",
                "alpha",
            ],
            input="".join(json.dumps({"jsonrpc": "2.0", **request}) + "\n" for request in requests),
            capture_output=True,
            encoding="utf-8",
            timeout=30,
            check=True,
        )
        replies = {
            reply["id"]: reply["result"] for reply in map(json.loads, result.stdout.splitlines())
        }
        self.assertIn(NAMES[1], replies[1]["instructions"])
        self.assertTrue(
            all(name in {tool["name"] for tool in replies[2]["tools"]} for name in NAMES)
        )
        job = json.loads(replies[3]["content"][0]["text"])
        self.assertEqual(job["state"], "queued")
        self.assertEqual(self.status(job)["note"], "awaiting_worker")
        self.hub.projects.delete("alpha")
        self.run_tick()
        with self.assertRaises(RpcError):
            self.status(job)
        self.assertEqual(self.workspace.status(None, job["id"])["note"], "registration_changed")
        self.assertEqual(self.runtime.started, [])

    def test_windows_sample_uses_passive_data_and_both_disk_boundaries(self):
        response = json.dumps(
            {"memory_mib": 6000, "cpu_millicores": 3000, "disks": [{"id": "D:", "free_mib": 7}]}
        )
        with (
            patch("joongi_hub.workspace_disks.platform_name", return_value="wsl"),
            patch("joongi_hub.workspace_runtime.run", return_value=response) as probe,
        ):
            result = host_sample(self.root, {**DEFAULTS, "windows_drives": ["D:"]})
            self.assertEqual(result["disk_mib"], 7)
            self.assertEqual(result["gpu"], "unknown")
            commands = str(probe.call_args_list).lower()
            self.assertIn("win32_logicaldisk", commands)
            self.assertNotIn("nvidia-smi", commands)
            self.assertNotIn("nvml", commands)
            unknown = host_sample(self.root, {**DEFAULTS, "windows_drives": ["C:"]})
            self.assertEqual(unknown["error"], "windows_capacity_unknown")

    def test_k3s_uses_local_pinned_context_scoped_labels_and_normal_limits(self):
        kubeconfig = self.root / "config"
        kubeconfig.write_text(
            json.dumps(
                {
                    "contexts": [
                        {
                            "name": "test",
                            "context": {
                                "cluster": "test",
                                "namespace": "joongi-test",
                                "user": "test-user",
                            },
                        }
                    ],
                    "clusters": [{"name": "test", "cluster": {"server": "https://127.0.0.1:6443"}}],
                    "users": [{"name": "test-user", "user": {"token": "fixture-only"}}],
                }
            ),
            encoding="utf-8",
        )
        preset = {
            "backend": "k3s",
            "kind": "job",
            "context": "test",
            "namespace": "joongi-test",
            "kubeconfig": str(kubeconfig),
            "components": {"test": {"image": "fixture:v1"}},
        }
        self.workspace.configure(self.a, {"presets": {"verify": preset}})
        job = self.workspace.submit(self.a, "verify")
        with self.workspace.db() as db:
            internal = entry(self.workspace.find(db, self.a, job["id"]))
        model = kubernetes_model(internal)["items"][0]
        pod = model["spec"]["template"]["spec"]
        self.assertEqual(model["metadata"]["labels"][LABEL], job["id"])
        self.assertEqual(pod["containers"][0]["resources"]["limits"]["ephemeral-storage"], "512Mi")
        self.assertFalse(pod["automountServiceAccountToken"])
        with patch("joongi_hub.workspace_runtime.run") as command:
            snapshots = []

            def capture(arguments, _payload):
                snapshots.append(Path(arguments[arguments.index("--kubeconfig") + 1]).read_text())
                return "created" if "create" in arguments else ""

            command.side_effect = capture
            runtime = Runtime(command)
            with patch("joongi_hub.kube_guard.preflight") as check:
                runtime.start(internal)
                check.assert_called_once()
            runtime.stop(internal)
            stop = command.call_args.args[0]
            self.assertIn("jobs", stop)
            self.assertIn("joongi-test", stop)
            self.assertIn(f"jh-{job['id']}-test", stop)
            self.assertEqual(json.loads(snapshots[0])["users"][0]["name"], "workspace")
            self.assertFalse(Path(stop[stop.index("--kubeconfig") + 1]).exists())
            insecure = json.loads(kubeconfig.read_text())
            insecure["users"][0]["user"] = {"exec": {"command": "fixture-command"}}
            kubeconfig.write_text(json.dumps(insecure), encoding="utf-8")
            with self.assertRaises(RpcError):
                get_preset(preset, self.root)
            self.assertEqual(command.call_count, 2)
            kubeconfig.write_text("changed", encoding="utf-8")
            with self.assertRaises(ValueError):
                runtime.start(internal)
        with self.assertRaises(RpcError):
            get_preset({**preset, "namespace": "default"}, self.root)

    def test_compose_jobs_are_offline_and_mcp_cannot_override_execution_fields(self):
        self.workspace.configure(self.a, self.config)
        payload = {"preset": "dev", "cpu_millicores": 10000}
        with self.assertRaises(RpcError):
            self.hub.scoped("alpha").invoke("hub_workspace_submit", payload)
        preset = copy.deepcopy(self.config["presets"]["test"])
        preset["components"]["test"]["source"] = "."
        with self.assertRaises(RpcError):
            get_preset(preset, Path(self.a["root"]))
        job = self.workspace.submit(self.a, "test", "security regression test")
        with self.workspace.db() as db:
            internal = entry(self.workspace.find(db, self.a, job["id"]))
        container = compose_model(internal)["services"]["test"]
        self.assertEqual(container["network_mode"], "none")
        self.assertEqual(container["cap_drop"], ["ALL"])
        self.assertTrue(container["read_only"])

    def test_project_local_volume_can_be_listed_after_removing_its_preset(self):
        root = Path(self.a["root"])
        directory = volume_path(root, "alpha", "retired", "db")
        directory.mkdir(parents=True)
        (directory / "sample").write_bytes(b"data" * 2048)
        self.workspace.configure(self.a, self.config)
        self.workspace.configure(self.b, self.config)
        result = self.hub.scoped("alpha").invoke(NAMES[3], {})
        volumes = json.loads(result["content"][0]["text"])["volumes"]
        self.assertEqual(len(volumes), 1)
        self.assertEqual(volumes[0]["preset"], "retired")
        self.assertFalse(volumes[0]["workspace_active"])
        if sys.platform.startswith("linux"):
            self.assertGreaterEqual(volumes[0]["bytes"], 8192)
        self.assertEqual(self.workspace.volumes(self.b)["volumes"], [])

    def test_project_volume_disk_reservations_are_shared_by_device(self):
        config = copy.deepcopy(self.config)
        config["presets"]["dev"]["components"]["web"]["data"] = "/data"
        self.workspace.configure(self.a, {**config, "policy": {"disk_reserve": 0}})
        config["presets"]["dev"]["components"]["web"]["host_port"] = 19091
        self.workspace.configure(self.b, config)
        first = self.workspace.submit(self.a, "dev")
        second = self.workspace.submit(self.b, "dev")
        with patch("joongi_hub.workspace.shutil.disk_usage") as disk:
            disk.return_value.free = 800 * 1024**2
            self.run_tick()
            self.run_tick()
        self.assertEqual(self.runtime.started, [first["id"]])
        self.assertEqual(self.workspace.status(self.b, second["id"])["note"], "project_disk_budget")

    def test_slow_health_check_does_not_block_another_project_start(self):
        self.workspace.configure(self.a, self.config)
        self.workspace.configure(self.b, self.config)
        first = self.workspace.submit(self.a, "dev")
        self.run_tick()
        second = self.workspace.submit(self.b, "test", "independent test")
        waiting, release, started = threading.Event(), threading.Event(), threading.Event()
        original_start = self.runtime.start
        original_state = self.runtime.state

        def state(job):
            if job["id"] == first["id"]:
                waiting.set()
                release.wait(8)
            return original_state(job)

        def start(job):
            original_start(job)
            if job["id"] == second["id"]:
                started.set()

        with (
            patch.object(self.runtime, "state", side_effect=state),
            patch.object(self.runtime, "start", side_effect=start),
            ThreadPoolExecutor(max_workers=1) as executor,
        ):
            tick = executor.submit(self.run_tick)
            try:
                self.assertTrue(waiting.wait(4))
                self.assertTrue(started.wait(4))
            finally:
                release.set()
            tick.result(timeout=10)

    def test_legacy_docker_volume_keeps_its_storage_on_reconfigure(self):
        cfg = copy.deepcopy(self.config)
        cfg["presets"]["dev"]["components"]["web"]["data"] = "/data"
        self.workspace.configure(self.a, cfg)
        with self.workspace.db() as db:
            row = db.execute(
                "SELECT config FROM presets WHERE profile='alpha' AND name='dev'"
            ).fetchone()
            legacy = json.loads(row["config"])
            legacy["components"]["web"].pop("data_scope")
            db.execute(
                "UPDATE presets SET config=? WHERE profile='alpha' AND name='dev'",
                (json.dumps(legacy),),
            )
        self.workspace.configure(self.a, cfg)
        job = self.workspace.submit(self.a, "dev")
        with self.workspace.db() as db:
            model = compose_model(entry(self.workspace.find(db, self.a, job["id"])))
        self.assertEqual(model["services"]["web"]["volumes"][0]["type"], "volume")
        self.assertEqual(self.workspace.volumes(self.a)["volumes"][0]["storage"], "legacy-docker")

    @unittest.skipUnless(sys.platform.startswith("linux"), "Linux workspace path enforcement")
    def test_project_volume_cannot_follow_external_symlink(self):
        root = Path(self.a["root"])
        outside = self.root / "outside"
        outside.mkdir()
        root.joinpath(".local").symlink_to(outside, target_is_directory=True)
        directory = volume_path(root, "alpha", "dev", "db")
        with self.assertRaises((OSError, ValueError)):
            checked_directory(root, directory, create=True)
        self.assertEqual(list(outside.iterdir()), [])

    @unittest.skipUnless(sys.platform.startswith("linux"), "Linux workspace path enforcement")
    def test_project_volume_requires_a_git_exclude_rule(self):
        root = Path(self.a["root"])
        (root / ".gitignore").unlink()
        directory = volume_path(root, "alpha", "dev", "db")
        with self.assertRaises(ValueError):
            checked_directory(root, directory, create=True)
        self.assertFalse(directory.exists())
        (root / ".gitignore").write_text(".local/\n", encoding="utf-8")
        self.assertEqual(checked_directory(root, directory, create=True), directory)

    def test_k3s_pvc_must_be_bound_to_the_exact_project_directory(self):
        directory = self.root / "pv"
        directory.mkdir()
        workload = {"preset": {"namespace": "joongi-alpha"}}
        claim = {
            "metadata": {"uid": "pvc-id"},
            "spec": {"volumeName": "fixture-pv"},
            "status": {"phase": "Bound"},
        }
        volume = {
            "metadata": {},
            "spec": {
                "claimRef": {"namespace": "joongi-alpha", "name": "database", "uid": "pvc-id"},
                "local": {"path": str(directory)},
                "persistentVolumeReclaimPolicy": "Retain",
            },
        }
        runtime = Runtime()
        with patch.object(runtime, "kube", side_effect=[json.dumps(claim), json.dumps(volume)]):
            runtime.check_project_pvc(workload, "database", directory)
        volume["spec"]["local"]["path"] = str(self.root / "outside")
        with patch.object(runtime, "kube", side_effect=[json.dumps(claim), json.dumps(volume)]):
            with self.assertRaises(ValueError):
                runtime.check_project_pvc(workload, "database", directory)

    @unittest.skipUnless(os.getenv("JOONGI_TEST_WORKSPACE_DOCKER"), "local CPU-only Docker smoke")
    def test_real_compose_cpu_only(self):
        image = os.environ["JOONGI_TEST_WORKSPACE_DOCKER"]
        real = Runtime()
        config = {
            "presets": {
                "dev": {
                    "backend": "compose",
                    "kind": "service",
                    "components": {
                        "holder": {
                            "image": image,
                            "command": [
                                "/bin/sh",
                                "-c",
                                "printf data > /data/marker; exec /bin/sleep 60",
                            ],
                            "cpu_millicores": 100,
                            "memory_mib": 64,
                            "data": "/data",
                        }
                    },
                },
                "test": {
                    "backend": "compose",
                    "kind": "job",
                    "components": {
                        "verify": {
                            "image": image,
                            "command": ["/bin/echo", "cpu-only-ok"],
                            "cpu_millicores": 100,
                            "memory_mib": 64,
                        }
                    },
                },
            },
        }
        self.workspace.configure(self.a, config)
        self.workspace.configure(self.b, {"presets": {"test": config["presets"]["test"]}})
        dev = self.workspace.submit(self.a, "dev")
        job = self.workspace.submit(self.b, "test")
        with self.workspace.db() as db:
            entries = [
                entry(self.workspace.find(db, project, item["id"]))
                for project, item in ((self.a, dev), (self.b, job))
            ]
        directory = volume_path(Path(self.a["root"]), "alpha", "dev", "holder")
        docker = ["docker", "--host", "unix:///var/run/docker.sock"]

        def host_config(workload_id):
            container = subprocess.check_output(
                [*docker, "ps", "-aq", "--filter", f"label={LABEL}={workload_id}"], text=True
            ).strip()
            return json.loads(
                subprocess.check_output(
                    [*docker, "inspect", "--format", "{{json .HostConfig}}", container]
                )
            )

        try:
            tick(self.workspace, real, sample())
            tick(self.workspace, real, sample())
            self.assertEqual(host_config(job["id"])["NetworkMode"], "none")
            deadline = time.monotonic() + 30
            while time.monotonic() < deadline:
                tick(self.workspace, real, sample())
                outcome = self.workspace.status(self.b, job["id"])
                if outcome["state"] == "succeeded":
                    break
                time.sleep(0.25)
            self.assertEqual(self.status(dev)["state"], "running", self.status(dev))
            self.assertEqual(outcome["state"], "succeeded", outcome)
            self.assertIn("cpu-only-ok", outcome["log"])
            limits = host_config(dev["id"])
            self.assertEqual(limits["NanoCpus"], 100_000_000)
            self.assertEqual(limits["Memory"], 64 * 1024**2)
            self.assertEqual(limits["Mounts"][0]["Type"], "bind")
            self.assertEqual(limits["Mounts"][0]["Source"], str(directory))
            self.assertTrue(self.workspace.volumes(self.a)["volumes"][0]["workspace_active"])
            self.workspace.stop(self.a, dev["id"])
            tick(self.workspace, real, sample())
            self.assertEqual(self.status(dev)["state"], "stopped")
            self.assertEqual((directory / "marker").read_text(), "data")
            self.assertFalse(self.workspace.volumes(self.a)["volumes"][0]["workspace_active"])
        finally:
            for workload in entries:
                real.stop(workload)


class WorkspaceHttpSecurity(unittest.TestCase):
    directory: Path
    hub: Hub
    setUp = test_hub.HttpHubTest.setUp
    request: Callable[..., tuple[int, dict, bytes]] = test_hub.HttpHubTest.request

    def test_stdio_and_http_read_the_same_protected_queue_as_the_owner(self):
        path = self.directory / "fixture"
        path.mkdir()
        project = self.hub.projects.put({"id": "fixture", "root": str(path)})
        ws = self.hub.workspace
        ws.apply_policy({"scheduling": "protected", "aging_seconds": 90})
        task = {
            "backend": "compose",
            "docker_socket": str(self.directory / "fixture.sock"),
            "kind": "job",
            "components": {"test": {"image": "fixture:v1", "memory_mib": 1024}},
        }
        ws.configure(project, {"presets": {"verify": task}})
        job = ws.submit(project, "verify")
        tick(ws, Backend(), sample(memory_mib=2560))
        owner = ws.status()["jobs"][0]
        self.assertEqual(owner["note"], "memory_mib_budget")
        self.assertEqual(owner["schedule"]["available"]["memory_mib"], 512)
        self.assertEqual(owner["schedule"]["protect_after_seconds"], 90)
        params = {"name": NAMES[0], "arguments": {"id": job["id"]}}
        call = {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": params}
        frames: list[dict] = [
            {"id": 1, "method": "initialize", "params": {"protocolVersion": "2025-11-25"}},
            {"method": "notifications/initialized"},
            call,
        ]
        process = subprocess.run(
            [
                sys.executable,
                "-B",
                "-m",
                "joongi_hub",
                "stdio",
                "--mode",
                "stdio",
                "--state-dir",
                str(self.hub.state_dir),
                "--profile",
                "fixture",
            ],
            input="".join(json.dumps({"jsonrpc": "2.0", **frame}) + "\n" for frame in frames),
            capture_output=True,
            encoding="utf-8",
            timeout=30,
            check=True,
        )
        stdio = json.loads(process.stdout.splitlines()[-1])
        params["_meta"] = {"io.modelcontextprotocol/protocolVersion": MODERN}
        token = local_token(self.hub.state_dir, "fixture")
        status, _, raw = self.request(
            "POST",
            "/mcp/projects/fixture",
            call,
            {"Authorization": "Bearer " + token, "X-Joongi-Connection": "A" * 43},
        )
        self.assertEqual(status, 200)
        for reply in (stdio, json.loads(raw)):
            item = json.loads(reply["result"]["content"][0]["text"])
            for key in ("id", "note", "state", "allocation"):
                self.assertEqual(item[key], owner[key])
            for key, value in owner["schedule"].items():
                if key != "wait_seconds":
                    self.assertEqual(item["schedule"][key], value)
            self.assertNotIn("timeline", item)
            self.assertNotIn("forecast", item["schedule"])

    def test_project_bearer_cannot_stop_another_project_or_use_owner_api(self):
        config = {
            "presets": {
                "verify": {
                    "backend": "compose",
                    "docker_socket": str(self.directory / "fixture.sock"),
                    "kind": "job",
                    "components": {"test": {"image": "fixture:v1"}},
                }
            }
        }
        for name in ("alpha", "beta"):
            path = self.directory / name
            path.mkdir()
            project = self.hub.projects.put({"id": name, "root": str(path)})
            self.hub.workspace.configure(project, config)
        alpha = self.hub.projects.get("alpha")
        job = self.hub.workspace.submit(alpha, "verify")
        token = local_token(self.hub.state_dir, "beta")
        body = {"id": job["id"]}
        for method in ("GET", "POST"):
            status, _, _ = self.request(
                method,
                "/api/v1/workspace/settings",
                body if method == "POST" else None,
                {"X-Hub-Token": token},
            )
            self.assertEqual(status, 403)
        status, _, _ = self.request("POST", "/api/v1/workspace/stop", body, {"X-Hub-Token": token})
        self.assertEqual(status, 403)
        status, _, _ = self.request(
            "POST", "/api/v1/workspace/pause", {"paused": True}, {"X-Hub-Token": token}
        )
        self.assertEqual(status, 403)
        status, _, _ = self.request(
            "POST", "/api/v1/context/revoke", {"id": "sample"}, {"X-Hub-Token": token}
        )
        self.assertEqual(status, 403)
        status, _, _ = self.request("GET", "/api/v1/workspace/files", None, {"X-Hub-Token": token})
        self.assertEqual(status, 403)
        status, _, raw = self.request(
            "POST",
            "/mcp/projects/beta",
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {
                    "name": NAMES[2],
                    "arguments": body,
                    "_meta": {"io.modelcontextprotocol/protocolVersion": MODERN},
                },
            },
            {"Authorization": "Bearer " + token},
        )
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(raw)["error"]["code"], -32043)
        self.assertEqual(json.loads(raw)["error"]["data"]["status"], "connection_required")
        status, _, raw = self.request(
            "POST",
            "/mcp/projects/beta",
            {
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/call",
                "params": {
                    "name": NAMES[2],
                    "arguments": body,
                    "_meta": {"io.modelcontextprotocol/protocolVersion": MODERN},
                },
            },
            {"Authorization": "Bearer " + token, "X-Joongi-Connection": "A" * 43},
        )
        self.assertEqual(json.loads(raw)["error"]["code"], -32602)
        self.assertEqual(self.hub.workspace.status(alpha, job["id"])["state"], "queued")
