"""Admission, recovery and scope contracts shared by Compose and single-node k3s."""

import copy
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from joongi_hub import (
    compose_objects,
    kube_guard,
    kube_resources,
    workspace_imports,
    workspace_sessions,
    workspace_settings,
    worktrees,
)
from joongi_hub.errors import RpcError
from joongi_hub.kube_objects import UnconfirmedOwnership
from joongi_hub.service import Hub
from joongi_hub.workspace import Workspace, entry, get_preset, reserve_launches, tick
from joongi_hub.workspace_runtime import Runtime, checked_steps, compose_model, kubernetes_model
from tests.test_workspace import Backend, sample


def unit():
    return {"image": "check@sha256:" + "a" * 64, "cpu_millicores": 250, "memory_mib": 256}


def suite(backend=None):
    return {
        **(backend or {"backend": "compose"}),
        "kind": "job",
        "steps": ["db", "api", "test"],
        "disk_mib": 128,
        "components": {
            "api": {**unit(), "port": 8080, "ready": ["ready-api"]},
            "test": unit(),
            "db": {**unit(), "port": 5432, "ready": ["ready-db"]},
        },
    }


def new_worktrees(parent):
    a = parent / "primary"
    b = parent / "branch"
    subprocess.run(["git", "init", "-q", str(a)], check=True)
    (a / ".gitignore").write_text(".local/\n")
    subprocess.run(["git", "-C", str(a), "add", ".gitignore"], check=True)
    subprocess.run(
        [
            "git",
            "-C",
            str(a),
            "-c",
            "user.email=fixture@example.org",
            "-c",
            "user.name=Fixture",
            "-c",
            "commit.gpgsign=false",
            "commit",
            "-qm",
            "fixture",
        ],
        check=True,
    )
    subprocess.run(["git", "-C", str(a), "worktree", "add", "-q", "--detach", str(b)], check=True)
    return a, b


class WorkloadTests(unittest.TestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.root = Path(root.name).resolve()
        self.hub = Hub(self.root / "skills", self.root / "state")
        self.addCleanup(self.hub.close)
        self.ws = self.hub.workspace
        self.backend = Backend()

    def compose(self):
        return {"backend": "compose", "docker_socket": str(self.root / "docker.sock")}

    def project(self, name, folder=None):
        folder = folder or self.root / name
        folder.mkdir(exist_ok=True)
        project = self.hub.projects.put({"id": name, "root": str(folder)})
        service = {**self.compose(), "kind": "service", "components": {"app": unit()}}
        self.ws.configure(
            project,
            {
                "presets": {
                    "api": service,
                    "db": service,
                    "check": {**service, "kind": "job"},
                    "suite": suite(self.compose()),
                }
            },
        )
        return project

    def submit(self, project, request="test-1"):
        preset = next(p for p in self.ws.status(project)["presets"] if p["name"] == "suite")
        return self.ws.submit(project, "suite", revision=preset["revision"], request_id=request)

    def run_ticks(self, count=3):
        for _ in range(count):
            tick(self.ws, self.backend, sample())

    def test_api_db_leave_room_for_small_quick_test(self):
        p = self.project("one")
        for name in ("api", "db"):
            self.ws.submit(p, name)
        self.run_ticks()
        first = self.ws.submit(p, "check")
        second = self.ws.submit(p, "check")
        self.run_ticks()
        self.assertTrue(self.ws.status(p, first["id"])["quick_slot"])
        self.assertEqual(self.ws.status(p, second["id"])["note"], "concurrency_limit")
        self.backend.states[first["id"]] = "succeeded"
        self.run_ticks(5)
        self.assertEqual(self.ws.status(p, second["id"])["state"], "running")
        self.assertEqual(len(self.backend.states), 3)

    def test_four_live_services_and_four_checks_share_one_extra_slot(self):
        projects = [self.project("p" + str(i)) for i in range(4)]
        services = [self.ws.submit(p, "api") for p in projects]
        self.run_ticks(4)
        checks = [self.ws.submit(p, "check") for p in projects]
        for _ in range(20):
            self.run_ticks(1)
            active = [j["id"] for j in checks if j["id"] in self.backend.states]
            self.assertLessEqual(len(active), 1)
            for identity in active:
                self.backend.states[identity] = "succeeded"
        self.assertEqual(set(self.backend.states), {j["id"] for j in services})
        self.assertEqual(len(self.backend.started), 8)
        self.assertEqual({self.ws.status(None, j["id"])["state"] for j in checks}, {"succeeded"})

    def test_no_extra_slot_when_owner_sets_hard_limits_or_cpu_is_full(self):
        p = self.project("one")
        self.ws.apply_policy({"parallel": 1, "per_project": 1})
        self.ws.submit(p, "api")
        self.run_ticks()
        job = self.ws.submit(p, "check")
        self.run_ticks()
        self.assertEqual(self.ws.status(p, job["id"])["note"], "concurrency_limit")
        self.ws.apply_policy({"parallel": 1, "quick_slot": True, "cpu_millicores": 300})
        self.run_ticks()
        self.assertEqual(self.ws.status(p, job["id"])["note"], "cpu_millicores_budget")
        with self.assertRaisesRegex(RpcError, "cpu_millicores 750 > 300"):
            self.submit(p)

    def test_two_checkouts_retries_and_cleanup_use_one_host_budget(self):
        roots = new_worktrees(self.root)
        a, b = (self.project(name, path) for name, path in zip(("a", "b"), roots, strict=True))
        self.ws.apply_policy({"memory_mib": 1024})
        first = self.submit(a)
        self.assertEqual(first["id"], self.submit(a)["id"])
        second = self.submit(b)
        self.assertNotEqual(first["id"], second["id"])
        self.assertEqual(first["allocation"]["memory_mib"], 768)
        self.run_ticks()
        self.assertEqual(self.ws.status(b, second["id"])["note"], "memory_mib_budget")
        self.backend.states[first["id"]] = "succeeded"
        self.backend.unavailable = True
        self.ws = Workspace(self.hub.state_dir)
        self.run_ticks()
        blocked = self.ws.status(a, first["id"])
        self.assertEqual((blocked["state"], blocked["note"]), ("cleaning", "cleanup_retry"))
        self.assertEqual(self.backend.started, [first["id"]])
        self.backend.unavailable = False
        self.run_ticks()
        self.assertEqual(self.ws.status(a, first["id"])["state"], "succeeded")
        self.assertEqual(self.submit(a)["id"], first["id"])
        self.assertEqual(self.backend.started, [first["id"], second["id"]])
        self.ws.stop(b, second["id"])
        self.run_ticks()
        self.assertFalse(self.backend.states)

    def test_wrong_checkout_does_not_reuse_a_service_or_project_identity(self):
        a, b = new_worktrees(self.root)
        project = self.project("app", a)
        with self.assertRaisesRegex(RpcError, "worktree"):
            self.ws.submit(project, "api", worktree=str(b))
        with self.assertRaisesRegex(RpcError, "worktree"):
            worktrees.ensure_scope(project, cwd=b)
        args = [
            sys.executable,
            "-I",
            "-B",
            "-c",
            "import sys;sys.path.insert(0,sys.argv.pop(1));from joongi_hub.__main__ "
            "import main;raise SystemExit(main())",
            str(Path(__file__).resolve().parents[1]),
            "stdio",
            "--state-dir",
            str(self.hub.state_dir),
            "--profile",
            "app",
        ]
        result = subprocess.run(
            args,
            cwd=b,
            capture_output=True,
            env=os.environ | {"PYTHONUTF8": "1"},
            input=b"",
            timeout=15,
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(b"worktree", result.stderr)
        self.assertEqual(self.ws.status(project)["jobs"], [])
        job = self.ws.submit(project, "check")
        prefix = args[: args.index("stdio")] + ["workspace", "--state-dir", str(self.hub.state_dir)]
        for command in (["stop", job["id"]], ["configure", "app", str(self.root / "ignored.json")]):
            result = subprocess.run(
                [*prefix, *command],
                cwd=b,
                capture_output=True,
                env=os.environ | {"PYTHONUTF8": "1"},
                timeout=15,
            )
            self.assertIn(b"worktree", result.stderr, result.stderr)
        self.assertEqual(self.ws.status(project, job["id"])["state"], "queued")
        a.rename(self.root / "old")
        a.mkdir()
        with self.assertRaisesRegex(RpcError, "worktree"):
            self.ws.submit(project, "api")

    def test_compose_and_k3s_compete_in_same_queue(self):
        a, b = self.project("a"), self.project("b")
        self.ws.apply_policy({"memory_mib": 1024})
        kube = {
            "backend": "k3s",
            "namespace": "joongi-test",
            "context": "test",
            "kubeconfig": str(self.root / "config"),
        }
        with patch("joongi_hub.workspace.kube_credentials", return_value=("digest", {})):
            self.ws.configure(b, {"presets": {"suite": suite(kube)}})
        first, other = self.submit(a), self.submit(b)
        self.run_ticks()
        self.assertEqual(self.ws.status(b, other["id"])["note"], "memory_mib_budget")
        self.ws.stop(a, first["id"])
        self.run_ticks(4)
        self.assertEqual(self.ws.status(b, other["id"])["state"], "running")

    def test_step_contract_and_rendered_models(self):
        spec = suite(self.compose())
        for diff in (
            {"steps": ["api", "test", "test"]},
            {"steps": []},
            {"network": "default"},
            {"kind": "service"},
            {"gpu": True},
            {"keep_running": True},
        ):
            with self.subTest(diff=diff), self.assertRaises(RpcError):
                get_preset({**spec, **diff}, self.root)
        for change in ({"ready": []}, {"ready": "bad"}, {"data": "/data"}, {"host_port": "auto"}):
            bad = copy.deepcopy(spec)
            bad["components"]["db"].update(change)
            with self.assertRaises(RpcError):
                get_preset(bad, self.root)
        project = self.project("one")
        job = self.submit(project)
        with self.ws.db(write=False) as db:
            work = entry(self.ws.find(db, project, job["id"]))
        model = compose_model(work)
        self.assertTrue(model["networks"]["default"]["internal"])
        self.assertEqual(model["services"]["db"]["healthcheck"]["test"], ["CMD", "ready-db"])
        self.assertFalse(model["volumes"])
        work["preset"].update(backend="k3s", namespace="joongi-run")
        objects = kubernetes_model(work)["items"]
        self.assertEqual([obj["kind"] for obj in objects], ["Job"])
        pod = objects[0]["spec"]["template"]["spec"]
        self.assertEqual([c["name"] for c in pod["initContainers"]], ["db", "api"])
        self.assertEqual(pod["containers"][0]["name"], "test")
        self.assertTrue(all("emptyDir" in v for v in pod["volumes"]))
        self.assertTrue(checked_steps(work, objects[0]))
        for group in ("containers", "initContainers"):
            unit0 = pod[group][0]
            for key in ("requests", "limits"):
                values = unit0["resources"][key]
                with patch.dict(values, {"cpu": "0.25", "memory": "262144Ki"}):
                    self.assertTrue(checked_steps(work, objects[0]))
                with patch.dict(values, {"cpu": "4"}):
                    self.assertFalse(checked_steps(work, objects[0]))
                with patch.dict(values, {"memory": "2Gi"}):
                    self.assertFalse(checked_steps(work, objects[0]))
            with patch.dict(unit0, {"imagePullPolicy": "Always"}):
                self.assertFalse(checked_steps(work, objects[0]))
        pod["initContainers"][0]["image"] = "other"
        self.assertFalse(checked_steps(work, objects[0]))
        guard = kube_guard.resources("joongi-run", "a" * 24, steps=True)
        self.assertIn("startupProbe", json.dumps(guard))
        self.assertEqual(
            kube_guard.approved(guard["items"][0]["metadata"], "joongi-run", "a" * 24),
            guard["items"],
        )

    def test_preview_shows_omitted_fields_without_values(self):
        project = self.project("one")
        file = Path(project["root"]) / "compose.yaml"
        excluded = ["depends_on", "healthcheck", "networks", "ports"]
        file.write_text(
            json.dumps(
                {
                    "services": {
                        "app": {"image": "demo:v1", **dict.fromkeys(excluded, "private-value")}
                    }
                }
            )
        )
        result = workspace_imports.preview(project, {"format": "compose", "path": "compose.yaml"})
        self.assertEqual(result["excluded_by_service"], {"review-1": {"app": excluded}})
        self.assertNotIn("private-value", str(result))
        self.assertFalse(result["saved"])

    def test_recovered_objects_are_pinned_before_cleanup_attempt(self):
        p = self.project("one")
        j = self.ws.submit(p, "api")
        self.run_ticks()
        self.ws.stop(p, j["id"])
        with self.ws.db() as db:
            self.ws.save(db, "kuids:" + j["id"], {"intent": "X"})
        touched = []

        def command(args, payload):
            if "ls" in args:
                return (
                    ("f" * 64 + "|default|" if "network" in args else seen * 64 + "|app|")
                    + j["id"]
                    + "|X"
                )
            touched.append(args)
            raise OSError("interrupted")

        seen = "a"
        tick(self.ws, Runtime(command), sample())
        with self.ws.db() as db:
            pinned = self.ws.setting(db, "kuids:" + j["id"])
            self.assertEqual(pinned["container/app"], "a" * 64)
            self.assertEqual(pinned["network/default"], "f" * 64)
        seen = "b"
        tick(self.ws, Runtime(command), sample())
        self.assertEqual(len(touched), 1)
        self.assertEqual(self.ws.status(p, j["id"])["note"], "resource_ownership_unconfirmed")
        with self.ws.db(write=False) as db:
            work = entry(self.ws.find(db, p, j["id"]))
        work["resource_ids"] = pinned
        with self.assertRaises(UnconfirmedOwnership):
            Runtime(command).state(work)

    def test_owner_patch_sets_hard_limits_and_duplicate_reservations_do_not_restart(self):
        p = self.project("one")
        revision = workspace_settings.owner(self.ws, None)["revision"]
        workspace_settings.owner(
            self.ws,
            None,
            {
                "revision": revision,
                "decision": "save",
                "change": {"policy": {"parallel": 1, "per_project": 1}},
            },
        )
        first = self.ws.submit(p, "api", request_id="A")
        self.run_ticks()
        reused = self.ws.submit(p, "api", "keep existing", request_id="B")
        self.assertEqual(first["id"], reused["id"])
        check = self.ws.submit(p, "check")
        self.run_ticks()
        self.assertEqual(self.ws.status(p, check["id"])["note"], "concurrency_limit")
        self.assertEqual(self.ws.stop(p, check["id"])["note"], "")
        self.ws.stop(p, first["id"])
        self.run_ticks()
        replay = self.ws.submit(p, "api", "keep existing", request_id="B")
        self.assertEqual((replay["id"], replay["state"]), (first["id"], "stopped"))
        with self.assertRaises(RpcError):
            self.ws.submit(p, "api", request_id="B")
        with self.assertRaises(RpcError):
            self.ws.submit(p, "db", "keep existing", request_id="B")

    def test_expired_reservations_do_not_claim_new_request_ids(self):
        for state in ("queued", "running"):
            with self.subTest(state=state):
                project = self.project(state)
                first = self.ws.submit(project, "api", request_id="A")
                if state == "running":
                    self.run_ticks()
                with patch("time.time", return_value=time.time() + 5 * 86400):
                    with self.assertRaisesRegex(RpcError, "시간이 끝났습니다"):
                        self.ws.submit(project, "api", request_id="B")
                    self.assertEqual(
                        self.ws.submit(project, "api", request_id="A")["id"], first["id"]
                    )
                    self.run_ticks()
                second = self.ws.submit(project, "api", request_id="B")
                self.assertNotEqual(second["id"], first["id"])
                self.run_ticks()
                self.assertEqual(self.ws.status(project, second["id"])["state"], "running")
                self.ws.stop(project, second["id"])
                self.run_ticks()

    def test_temporary_cluster_pressure_allows_other_work_while_waiting(self):
        p = self.project("one")
        kube = {
            "backend": "k3s",
            "namespace": "joongi-test",
            "context": "test",
            "kubeconfig": str(self.root / "config"),
        }
        with patch("joongi_hub.workspace.kube_credentials", return_value=("digest", {})):
            self.ws.configure(p, {"presets": {"suite": suite(kube)}})
        j = self.submit(p)
        with patch.object(
            self.backend, "start", side_effect=kube_resources.AdmissionError("namespace_quota")
        ) as start:
            self.run_ticks(2)
            self.assertEqual(start.call_count, 1)
        self.assertEqual(self.ws.status(p, j["id"])["state"], "queued")
        other = self.project("two")
        second = self.ws.submit(other, "api")
        self.run_ticks()
        self.assertEqual(self.ws.status(other, second["id"])["state"], "running")
        with self.ws.db() as db:
            self.ws.save(db, "retry:" + j["id"], 0)
        self.run_ticks()
        self.assertEqual(self.ws.status(p, j["id"])["state"], "running")

    def test_two_deferred_launches_do_not_starve_ready_projects(self):
        cluster = {
            "backend": "k3s",
            "namespace": "joongi-test",
            "context": "test",
            "kubeconfig": str(self.root / "config"),
        }
        for key in ("a", "b"):
            project = self.project(key)
            with patch("joongi_hub.workspace.kube_credentials", return_value=("digest", {})):
                self.ws.configure(project, {"presets": {"suite": suite(cluster)}})
            self.submit(project)
        local = self.project("c")
        job = self.ws.submit(local, "check")
        start = self.backend.start
        blocked = []

        def admit(work):
            if work["preset"]["backend"] == "k3s":
                blocked.append(work["profile"])
                raise kube_resources.AdmissionError("node_metrics_stale")
            return start(work)

        now = time.time()
        with patch.object(self.backend, "start", side_effect=admit):
            for moment in (0, 5.1, 10.2):
                with patch("time.time", return_value=now + moment):
                    self.run_ticks(1)
        self.assertEqual(set(blocked), {"a", "b"})
        self.assertEqual(self.ws.status(local, job["id"])["state"], "running")

    def test_new_policy_does_not_reject_unrelated_project_before_start(self):
        a, b = self.project("a"), self.project("b")
        self.ws.submit(a, "api")
        self.ws.submit(a, "db")
        self.run_ticks()

        def verify(work, **options):
            options["verify"]()

        self.ws.apply_policy({"parallel": 4, "per_project": 1})
        job = self.ws.submit(b, "check")
        with (
            patch.object(Runtime, "start", side_effect=verify),
            patch.object(Runtime, "state", return_value="running"),
        ):
            tick(self.ws, Runtime(), sample())
        self.assertEqual(self.ws.status(b, job["id"])["state"], "starting")
        self.ws.stop(b, job["id"])
        self.run_ticks()
        self.ws.apply_policy({"parallel": 4, "per_project": 2, "quick_slot": True})
        self.ws.submit(a, "check")
        self.run_ticks()
        self.ws.apply_policy({"parallel": 4, "per_project": 3, "quick_slot": False})
        job = self.ws.submit(b, "check")
        runtime = Runtime()
        with (
            patch.object(runtime, "start", side_effect=verify),
            patch.object(runtime, "state", return_value="running"),
        ):
            tick(self.ws, runtime, sample())
        self.assertEqual(self.ws.status(b, job["id"])["state"], "starting")

    def test_engine_completion_deadline_and_dependency_failure(self):
        project = self.project("deadlines")
        preset = {**suite(self.compose()), "seconds": 15}
        self.ws.configure(project, {"presets": {"suite": preset}})
        for case, seconds, terminal in [
            ("before", 14, "succeeded"),
            ("late", 16, "failed"),
            ("cross", 15.5, "failed"),
            ("unhealthy", None, "failed"),
            ("created", None, "failed"),
        ]:
            job = self.submit(project, request=case)
            self.run_ticks(1)
            began = self.ws.status(project, job["id"])["started"]
            ids = {name: name for name in preset["steps"]}
            end = datetime.fromtimestamp(began + (seconds or 0), timezone.utc)
            ready = "unhealthy" if case == "unhealthy" else "healthy"
            status = "exited" if seconds else "created"
            rows = (
                f"db|running|0|{ready}|x|\napi|running|0|healthy|x|\n"
                f"test|{status}|0||0001-01-01T00:00:00Z|{end.strftime('%Y-%m-%dT%H:%M:%S.%f000Z')}"
            )

            now = [began + {"unhealthy": 5, "cross": 14.5}.get(case, 17)]

            def command(runtime, entry, *args, rows=rows, now=now):
                self.assertEqual(args[:2], ("container", "inspect"))
                self.assertIn("FinishedAt", args[3])
                now[0] += 1.5
                return rows

            with (
                patch("time.time", side_effect=lambda now=now: now[0]),
                patch.object(compose_objects, "docker", side_effect=command),
                patch.object(compose_objects, "objects", return_value=ids),
                patch.object(
                    self.backend,
                    "state",
                    side_effect=lambda work: compose_objects.phase(self.backend, work),
                ),
            ):
                self.run_ticks()
            result = self.ws.status(project, job["id"])
            self.assertEqual(result["state"], terminal, case)
            if case == "unhealthy":
                self.assertEqual(result["failed_step"], "db")
                self.assertEqual(result["note"], "readiness_failed")
                self.assertIn("준비 검사", result["guidance"])

    def test_heartbeat_does_not_replace_job_deadline_with_session_close(self):
        p = self.project("heartbeat")
        self.ws.configure(p, {"presets": {"suite": {**suite(self.compose()), "seconds": 60}}})
        # The test advances its own worker. Heartbeats must not launch a second, real one.
        wake = patch.object(self.ws, "wake")
        notify = wake.start()
        self.addCleanup(wake.stop)
        self.ws.apply_policy({"agent_sessions": True})
        session = workspace_sessions.Session(self.ws)
        self.addCleanup(session.close)
        token = workspace_sessions.current.set(session)
        try:
            job = self.submit(p)
        finally:
            workspace_sessions.current.reset(token)
        self.run_ticks(1)
        start = self.ws.status(p, job["id"])["started"]
        notify.reset_mock()
        with patch("time.time", return_value=start + 30):
            session.refresh(False)
        notify.assert_called_once_with()

        def finished(work):
            work["finished_at"] = datetime.fromtimestamp(start + 59, timezone.utc).strftime(
                "%Y-%m-%dT%H:%M:%S.%fZ"
            )
            return "succeeded"

        with (
            patch("time.time", return_value=start + 61),
            patch.object(self.backend, "state", side_effect=finished),
        ):
            session.refresh(False)
            self.run_ticks()
        self.assertEqual(self.ws.status(p, job["id"])["state"], "succeeded")

    def test_recovery_preserves_failure_cause(self):
        p = self.project("retry")
        job = self.submit(p)
        self.run_ticks(1)

        def failure(work):
            work["failure"] = "readiness_failed:api"
            return "failed"

        self.backend.unavailable = True
        with patch.object(self.backend, "state", side_effect=failure):
            self.run_ticks()
        item = self.ws.status(p, job["id"])
        self.assertEqual(
            (item["note"], item["original_note"], item["failed_step"]),
            ("cleanup_retry", "readiness_failed", "api"),
        )
        self.backend.unavailable = False
        self.run_ticks()
        item = self.ws.status(p, job["id"])
        self.assertEqual(
            (item["state"], item["note"], item["failed_step"]),
            ("failed", "readiness_failed", "api"),
        )

    def test_empty_sandbox_git_mount_cannot_invalidate_or_mask_a_checkout(self):
        repo, _ = new_worktrees(self.root)
        parent = repo / "dir"
        root = parent / "src"
        root.mkdir(parents=True)
        first = worktrees.identity(root)
        marker = parent / ".git"
        marker.mkdir()
        self.assertEqual(worktrees.identity(root), first)
        self.assertEqual(worktrees.checkout(root)[0], repo)
        (marker / "HEAD").write_text("ref: refs/heads/main")
        self.assertNotEqual(worktrees.identity(root), first)

    def test_replaced_checkout_hides_addresses_and_invalidates_settings(self):
        root, _ = new_worktrees(self.root)
        p = self.project("app", root)
        self.ws.apply_policy({"routing": True})
        change = {
            "presets": {
                "api": {
                    **self.compose(),
                    "kind": "service",
                    "components": {"web": {**unit(), "port": 8000, "host_port": 19661}},
                }
            }
        }
        self.ws.configure(p, change)
        form = workspace_settings.owner(self.ws, p)
        job = self.ws.submit(p, "api")
        self.run_ticks()
        self.assertTrue(self.ws.status(p, job["id"])["endpoints"])
        root.rename(self.root / "former")
        root.mkdir()
        self.assertNotIn("endpoints", self.ws.status(p, job["id"]))
        self.assertEqual(self.ws.status(p)["presets"], [])
        changed = workspace_settings.request(self.ws, p, {})
        self.assertTrue(changed["checkout_changed"])
        self.assertIn("폴더", changed["guidance"])
        with self.assertRaises(RpcError):
            workspace_settings.owner(
                self.ws, p, {"decision": "save", "revision": form["revision"], "change": change}
            )
        self.run_ticks()
        self.assertFalse(self.backend.states)
        self.assertEqual(self.ws.status(p, job["id"])["note"], "checkout_changed")

    def test_cluster_failure_uses_verified_pod_evidence(self):
        p = self.project("cluster")
        job = self.submit(p)
        with self.ws.db(write=False) as db:
            work = entry(self.ws.find(db, p, job["id"]))
        work["preset"].update(backend="k3s", namespace="joongi-run")
        controller = kubernetes_model(work)["items"][0]
        controller["metadata"]["uid"] = "owned"
        controller["status"] = {
            "conditions": [{"status": "True", "type": "Failed", "reason": "BackoffLimitExceeded"}]
        }
        failed = {"containerStatuses": [{"name": "test", "state": {"terminated": {"exitCode": 1}}}]}
        engine = Runtime()
        for uid, status, wanted in [
            ("owned", {"reason": "Evicted"}, "pod_evicted"),
            ("foreign", failed, "job_failed"),
            ("owned", {}, "job_failed"),
            ("owned", failed, "step_failed:test"),
        ]:
            pod = {
                "metadata": {"ownerReferences": [{"uid": uid, "controller": True}]},
                "status": status,
            }
            with patch.object(
                engine,
                "kube",
                side_effect=[json.dumps({"items": [controller]}), json.dumps({"items": [pod]})],
            ):
                self.assertEqual(engine.cluster_state(work), "failed")
                self.assertEqual(work["failure"], wanted)
                if wanted != "step_failed:test":
                    self.assertEqual(engine.logs(work), "")

    def test_detaching_a_project_separates_old_request_ids(self):
        identities = []
        for _ in range(2):
            p = self.project("again")
            initial = self.ws.submit(p, "api", request_id="one")
            repeated = self.ws.submit(p, "api", request_id="two")
            self.assertEqual(initial["id"], repeated["id"])
            identities.append(initial["id"])
            self.ws.stop(p, initial["id"])
            self.run_ticks()
            self.hub.projects.delete("again")
        self.assertNotEqual(*identities)

    def test_temporary_claim_is_not_erasure_of_the_volume(self):
        project = self.project("volumes")
        job = self.ws.submit(project, "api")
        self.run_ticks()
        self.ws.stop(project, job["id"])
        self.run_ticks()
        with self.ws.db(write=False) as db:
            row = dict(self.ws.find(db, project, job["id"]))
            config = json.loads(row["config"])
            config["backend"] = "k3s"
            config["components"]["app"].update(data="/data", pvc_policy="temporary")
            row["config"] = json.dumps(config)
            status = Workspace.public(db, row)
        self.assertEqual(status["cleanup"], "released")
        self.assertTrue(status["retains_data"])
        self.assertTrue(status["retained_pv"])

    def test_quick_slot_needs_fresh_service_health_within_its_lease(self):
        p = self.project("demo")
        self.ws.apply_policy({"parallel": 1, "per_project": 1, "quick_slot": True})
        active = self.ws.submit(p, "api")
        self.run_ticks()
        pending = self.ws.submit(p, "check")
        for delay, note in (
            (46, "worker_sample_stale"),
            (3601, "lease_expired_or_runtime_missing"),
        ):
            with patch("time.time", return_value=time.time() + delay):
                self.assertEqual(self.ws.status(p, active["id"])["note"], note)
                reserved = reserve_launches(self.ws, sample(), {p["id"]: p["root"]}, 1)
                self.assertEqual(reserved, [])
                self.assertEqual(self.ws.status(p, pending["id"])["note"], "concurrency_limit")

    def test_deadline_between_cleanup_and_second_admission_prevents_launch(self):
        project = self.project("demo")
        self.ws.apply_policy({"parallel": 1, "per_project": 1, "queue_seconds": 60})
        active = self.ws.submit(project, "api")
        self.run_ticks()
        waiting = self.ws.submit(project, "check")
        self.run_ticks(1)
        self.ws.stop(project, active["id"])
        stop = self.backend.stop
        with patch("time.time", return_value=waiting["created"] + 59) as clock:

            def finish(job):
                stop(job)
                clock.return_value += 2

            self.backend.stop = finish
            self.run_ticks()
        status = self.ws.status(project, waiting["id"])
        self.assertEqual((status["state"], status["note"]), ("failed", "queue_expired"))
        self.assertNotIn(waiting["id"], self.backend.started)

    def test_expired_shared_queue_allows_return_but_not_another_holder(self):
        source, first, second = (self.project(name) for name in ("src", "one", "two"))
        self.ws.apply_policy({"infrastructure": True, "routing": True, "queue_seconds": 60})
        service = {
            **self.compose(),
            "kind": "service",
            "share_with": ["one", "two"],
            "components": {"api": {**unit(), "port": 8080, "host_port": 19080}},
        }
        self.ws.configure(source, {"presets": {"api": service}})
        self.assertEqual(self.ws.lease(first, "src/api", "acquire")["state"], "queued")
        with patch("time.time", return_value=time.time() + 61):
            with self.assertRaisesRegex(RpcError, "대기 시간이 끝났습니다"):
                self.ws.lease(second, "src/api", "acquire")
            self.assertEqual(self.ws.lease(first, "src/api", "release")["state"], "released")
            self.run_ticks()
            self.assertFalse(self.backend.states)
            self.assertEqual(self.ws.lease(second, "src/api", "acquire")["state"], "queued")
            self.run_ticks()
            self.assertTrue(self.ws.shared(second)[0]["endpoints"])

    def test_provider_checkout_cannot_be_replaced_during_a_lease(self):
        self.check_shared_replacement(provider=True)

    def test_shared_services_follow_the_original_checkout(self):
        self.check_shared_replacement(provider=False)

    def check_shared_replacement(self, *, provider):
        a, b = new_worktrees(self.root)
        source, consumer = self.project("src", a), self.project("dst", b)
        self.ws.apply_policy({"infrastructure": True, "routing": True})
        self.ws.configure(
            source,
            {
                "presets": {
                    "app": {
                        **self.compose(),
                        "kind": "service",
                        "share_with": ["dst"],
                        "components": {"web": {**unit(), "port": 8080, "host_port": 19080}},
                    }
                }
            },
        )
        self.ws.lease(consumer, "src/app", "acquire")
        self.run_ticks()
        self.assertTrue(self.ws.shared(consumer)[0]["endpoints"])
        path = a if provider else b
        path.rename(self.root / "former")
        path.mkdir()
        self.assertEqual(self.ws.shared(consumer), [])
        with self.assertRaises(RpcError):
            self.ws.lease(consumer, "src/app", "acquire")
        if not provider:
            self.assertEqual(self.ws.lease(consumer, "src/app", "release")["state"], "released")
        self.run_ticks()
        self.assertFalse(self.backend.states)
        self.assertEqual(self.ws.shared(consumer), [])

    def test_completed_check_is_evaluated_before_subsequent_shutdown(self):
        owned = {name: name for name in ("db", "api", "test")}
        for stop, wanted in [("08", "failed"), ("12", "succeeded")]:
            rows = (
                f"db|exited|0||x|2026-01-01T00:00:{stop}.1Z\n"
                "api|running|0|healthy|x|\ntest|exited|0||x|2026-01-01T00:00:10Z"
            )
            with (
                patch.object(compose_objects, "objects", return_value=owned),
                patch.object(compose_objects, "docker", return_value=rows),
            ):
                work = {"preset": suite(self.compose())}
                self.assertEqual(compose_objects.phase(None, work), wanted)

    def test_failed_step_start_is_not_replayed(self):
        p = self.project("ambiguous")
        job = self.submit(p)
        self.run_ticks(1)
        owned = {name: name for name in ("db", "api", "test")}
        runtime = Runtime(lambda *_: "")
        starts = []

        def docker(engine, work, *args):
            if args[0] == "start":
                starts.append(args[1])
                raise subprocess.CalledProcessError(1, args)
            return "db|running|0|healthy|x|\napi|created|0||0001-a|\ntest|created|0||0001-b|"

        with (
            patch.object(compose_objects, "objects", return_value=owned),
            patch.object(compose_objects, "docker", side_effect=docker),
            patch.object(runtime, "stop") as stop,
        ):
            for _ in range(4):
                tick(self.ws, runtime, sample())
        self.assertEqual(starts, ["api"])
        stop.assert_called_once()
        result = self.ws.status(p, job["id"])
        self.assertEqual((result["failed_step"], result["note"]), ("api", "step_start_failed"))

    def test_cluster_deadline_uses_pod_result_and_preserves_evidence(self):
        p = self.project("lag")
        engine = Runtime()
        for mode, expected in [
            ("late-condition", "succeeded"),
            ("crossing", "succeeded"),
            ("image", "starting"),
            ("expired-image", "failed"),
            ("deadline-image", "failed"),
            ("deadline-last-known", "failed"),
            ("deadline-last-api", "failed"),
            ("recovered-failure", "failed"),
            ("recovered-late", "failed"),
            ("recovered-complete", "succeeded"),
            ("replaced", "failed"),
            ("deadline", "failed"),
            ("backoff", "starting"),
            ("ready-api", "starting"),
            ("expired-api", "failed"),
            ("scheduled", "starting"),
        ]:
            job = self.submit(p, request=mode)
            self.run_ticks(1)
            with self.ws.db(write=False) as db:
                work = entry(self.ws.find(db, p, job["id"]))
            work["preset"].update(backend="k3s", namespace="joongi-run")
            controller = kubernetes_model(work)["items"][0]
            controller["metadata"]["uid"] = "uid"
            end = work["started"] + work["preset"]["seconds"]

            def stamp(delta, end=end):
                return datetime.fromtimestamp(end + delta, timezone.utc).strftime(
                    "%Y-%m-%dT%H:%M:%S.%fZ"
                )

            controller["status"] = {
                "conditions": [
                    {
                        "status": "True",
                        "type": "Complete" if mode == "late-condition" else "Failed",
                        "reason": "DeadlineExceeded" if mode.startswith("deadline") else "Complete",
                        "lastTransitionTime": stamp(3),
                    }
                ]
            }
            status = {}
            if mode == "backoff":
                controller["status"] = {"active": 1}
                status = {
                    "phase": "Pending",
                    "initContainerStatuses": [
                        {
                            "name": "db",
                            "restartCount": 3,
                            "state": {"waiting": {"reason": "CrashLoopBackOff"}},
                        }
                    ],
                }
            elif mode == "scheduled":
                controller["status"] = {"active": 1}
                status = {"conditions": [{"type": "PodScheduled", "status": "False"}]}
            elif mode in ("ready-api", "expired-api"):
                controller["status"] = {"active": 1}
                status = {
                    "initContainerStatuses": [
                        {"name": "db", "started": True},
                        {"name": "api", "started": False},
                    ]
                }
            elif mode.endswith("image"):
                if mode != "deadline-image":
                    controller["status"] = {"active": 1}
                status = {
                    "phase": "Pending",
                    "containerStatuses": [
                        {"name": "test", "state": {"waiting": {"reason": "ErrImageNeverPull"}}}
                    ],
                }
            elif mode in ("late-condition", "crossing") or mode.startswith("recovered-"):
                if mode.startswith("recovered-"):
                    failing = mode == "recovered-failure"
                    controller["status"]["conditions"][0].update(
                        type="FailureTarget" if failing else "Complete",
                        reason="DeadlineExceeded" if failing else "Complete",
                    )
                if mode == "crossing":
                    controller["status"] = {"active": 1}
                status = {
                    "containerStatuses": [
                        {
                            "name": "test",
                            "state": {
                                "terminated": {
                                    "exitCode": 0,
                                    "finishedAt": stamp(2 if mode == "recovered-late" else -2),
                                }
                            },
                        }
                    ]
                }
            pod = {
                "metadata": {"ownerReferences": [{"controller": True, "uid": "uid"}]},
                "status": status,
            }

            now = [end + (-1 if mode == "crossing" else -15 if expected == "starting" else 6)]

            def observe(receipt, work=work, now=now, mode=mode):
                now[0] += 3
                receipt["preset"] = work["preset"]
                if mode.startswith("recovered-"):
                    receipt["note"] = (
                        "step_retry:api"
                        if mode == "recovered-failure"
                        else "step_image_unavailable:api"
                    )
                    receipt["step_hint"] = receipt["note"]
                if mode == "deadline-last-known":
                    receipt["note"] = "step_image_unavailable:test"
                if mode == "deadline-last-api":
                    receipt["note"] = "waiting_for_readiness:api"
                if mode == "replaced":
                    receipt["resource_ids"] = {"intent": "earlier"}
                return engine.cluster_state(receipt)

            with (
                patch.object(
                    engine,
                    "kube",
                    side_effect=[json.dumps({"items": [controller]}), json.dumps({"items": [pod]})],
                ),
                patch.object(self.backend, "state", side_effect=observe),
                patch("time.time", side_effect=lambda now=now: now[0]),
            ):
                self.run_ticks(1 if expected == "starting" else 2)
                result = self.ws.status(p, job["id"])
            self.assertEqual(result["state"], expected)
            if mode in ("deadline", "recovered-failure", "recovered-late"):
                self.assertEqual(result["note"], "job_deadline_exceeded")
                self.assertFalse(result.get("failed_step"))
            elif mode == "replaced":
                self.assertEqual(result["note"], "kubernetes_resource_changed")
            elif mode in {"expired-image", "deadline-image", "deadline-last-known"}:
                self.assertEqual(result["note"], "step_image_unavailable")
                self.assertEqual(result["failed_step"], "test")
            elif mode in {"expired-api", "deadline-last-api"}:
                self.assertEqual(result["note"], "job_deadline_exceeded")
                self.assertEqual(result["failed_step"], "api")
            elif mode in {"scheduled", "ready-api"}:
                if mode == "scheduled":
                    self.assertEqual(result["note"], "waiting_for_scheduler")
                else:
                    self.assertEqual(result["waiting_step"], "api")
                    self.assertEqual(result["note"], "waiting_for_readiness")
                self.ws.stop(p, job["id"])
                self.run_ticks()
            elif expected == "starting":
                self.assertEqual(result["waiting_step"], "db" if mode == "backoff" else "test")
                if mode == "image":
                    self.assertEqual(result["note"], "step_image_unavailable")
                self.ws.stop(p, job["id"])
                self.run_ticks()

    def test_cluster_exit_survives_next_poll_only_for_the_same_job_and_pod(self):
        p = self.project("delayed")
        engine = Runtime()
        for mode, expected in (
            ("empty", "succeeded"),
            ("unavailable", "succeeded"),
            ("complete", "succeeded"),
            ("failed", "failed"),
            ("target", "failed"),
            ("newjob", "failed"),
            ("newpod", "failed"),
            ("evicted", "failed"),
            ("failed-pod", "failed"),
            ("late", "failed"),
            ("test-error", "failed"),
            ("invalid-pod-response", "failed"),
        ):
            with self.subTest(mode=mode):
                identity = self.submit(p, request=mode)["id"]
                self.run_ticks(1)
                with self.ws.db() as db:
                    work = entry(self.ws.find(db, p, identity))
                    work["preset"].update(backend="k3s", namespace="joongi-run")
                    db.execute(
                        "UPDATE jobs SET config=? WHERE id=?",
                        (json.dumps(work["preset"]), identity),
                    )
                controller = kubernetes_model(work)["items"][0]
                controller["metadata"]["uid"] = "job-1"
                controller["status"] = {"active": 1}
                end = work["started"] + work["preset"]["seconds"]

                def stamp(delta, end=end):
                    return datetime.fromtimestamp(end + delta, timezone.utc).strftime(
                        "%Y-%m-%dT%H:%M:%S.%fZ"
                    )

                pod = {
                    "metadata": {
                        "uid": "pod-1",
                        "ownerReferences": [{"controller": True, "uid": "job-1"}],
                    },
                    "status": {
                        "containerStatuses": [
                            {
                                "name": "test",
                                "state": {
                                    "terminated": {
                                        "exitCode": int(
                                            mode in {"test-error", "invalid-pod-response"}
                                        ),
                                        "finishedAt": stamp(2 if mode == "late" else -3),
                                    }
                                },
                            }
                        ]
                    },
                }

                def reply(*items):
                    return json.dumps({"items": items})

                with (
                    patch.object(self.backend, "state", side_effect=engine.cluster_state),
                    patch.object(engine, "kube", side_effect=[reply(controller), reply(pod)]),
                    patch("time.time", return_value=end - 1),
                ):
                    self.run_ticks(1)
                    self.assertEqual(self.ws.status(p, identity)["note"], "checking_completion")
                last = reply()
                if mode in ("failed", "target", "complete"):
                    condition = {
                        "failed": "Failed",
                        "target": "FailureTarget",
                        "complete": "Complete",
                    }[mode]
                    controller["status"] = {
                        "conditions": [
                            {"type": condition, "status": "True", "lastTransitionTime": stamp(1)}
                        ]
                    }
                elif mode in {"evicted", "failed-pod"}:
                    pod["status"] = {"phase": "Failed"}
                    if mode == "evicted":
                        pod["status"]["reason"] = "Evicted"
                    last = reply(pod)
                elif mode == "newjob":
                    controller["metadata"]["uid"] = "job-2"
                elif mode == "newpod":
                    pod["metadata"]["uid"] = "pod-2"
                    last = reply(pod)
                elif mode == "unavailable":
                    last = OSError("pod read")
                elif mode == "invalid-pod-response":
                    controller["status"] = {"conditions": [{"type": "Failed", "status": "True"}]}
                    last = '{"items":['
                with (
                    patch.object(self.backend, "state", side_effect=engine.cluster_state),
                    patch.object(engine, "kube", side_effect=[reply(controller), last]),
                    patch(
                        "time.time",
                        return_value=end - 0.5 if mode in {"evicted", "failed-pod"} else end + 3,
                    ),
                ):
                    self.run_ticks(2)
                    result = self.ws.status(p, identity)
                self.assertEqual(result["state"], expected)
                if mode in ("newjob", "newpod"):
                    self.assertEqual(result["note"], "kubernetes_resource_changed")
                if mode in {"evicted", "failed-pod"}:
                    self.assertEqual(
                        result["note"], "pod_evicted" if mode == "evicted" else "job_failed"
                    )
                if mode in {"test-error", "invalid-pod-response"}:
                    self.assertEqual(result["failed_step"], "test")

    def test_last_startup_stage_survives_empty_polls_and_terminal_pod(self):
        p = self.project("stages")
        engine = Runtime()
        for reason, expected in (
            ("waiting", "job_deadline_exceeded"),
            ("image", "step_image_unavailable"),
        ):
            identity = self.submit(p, request=reason)["id"]
            self.run_ticks(1)
            with self.ws.db() as db:
                work = entry(self.ws.find(db, p, identity))
                work["preset"].update(backend="k3s", namespace="joongi-run")
                db.execute(
                    "UPDATE jobs SET config=? WHERE id=?", (json.dumps(work["preset"]), identity)
                )
            job = kubernetes_model(work)["items"][0]
            job["metadata"]["uid"] = "owner"
            meta = {"uid": "pod", "ownerReferences": [{"uid": "owner", "controller": True}]}
            pending = {"name": "api", "started": False}
            if reason == "image":
                pending["state"] = {"waiting": {"reason": "ErrImagePull"}}
            pod = {
                "metadata": meta,
                "status": {"initContainerStatuses": [{"name": "db", "started": True}, pending]},
            }

            def reply(*items):
                return json.dumps({"items": items})

            seen = [reply(job), reply(pod), reply(job), reply(), reply(job), reply()]
            job["status"] = {
                "conditions": [{"type": "Failed", "status": "True", "reason": "DeadlineExceeded"}]
            }
            seen.extend([reply(job), reply({"metadata": meta, "status": {"phase": "Failed"}})])
            with (
                patch.object(self.backend, "state", side_effect=engine.cluster_state),
                patch.object(engine, "kube", side_effect=seen),
            ):
                self.run_ticks(5)
            result = self.ws.status(p, identity)
            self.assertEqual(
                (result["state"], result["note"], result.get("failed_step")),
                ("failed", expected, "api"),
            )

    def test_cleanup_does_not_publish_a_superseded_success(self):
        p = self.project("cleanup-proof")
        engine = Runtime()
        for action, note in (
            ("failed", "job_failed"),
            ("retry", "job_deadline_exceeded"),
            ("replaced", "kubernetes_resource_changed"),
            ("late-replaced", "kubernetes_resource_changed"),
            ("late-condition", "job_failed"),
            ("late-deadline", "job_deadline_exceeded"),
            ("refine", "job_deadline_exceeded"),
            ("specific", "step_failed"),
            ("complete", ""),
        ):
            identity = self.submit(p, request=action)["id"]
            self.run_ticks(1)
            with self.ws.db() as db:
                work = entry(self.ws.find(db, p, identity))
                work["preset"].update(backend="k3s", namespace="joongi-run")
                db.execute(
                    "UPDATE jobs SET config=?,state='cleaning',target='succeeded',note='' "
                    "WHERE id=?",
                    (json.dumps(work["preset"]), identity),
                )
                self.ws.save(db, "kuids:" + identity, {"job": "old"})
                if action in {"refine", "specific"}:
                    db.execute(
                        "UPDATE jobs SET target='failed',note=? WHERE id=?",
                        ("job_failed" if action == "refine" else "step_failed:test", identity),
                    )
                    self.ws.save(db, "stage:" + identity, "waiting_for_readiness:api")
            job = kubernetes_model(work)["items"][0]
            job["metadata"]["uid"] = "other" if action == "replaced" else "old"
            initial = json.dumps(job)
            kind = {"retry": "Failed", "failed": "FailureTarget"}.get(action, "Complete")
            job["status"] = {
                "conditions": [
                    {
                        "type": kind,
                        "status": "True",
                        "reason": "DeadlineExceeded" if action == "retry" else "Done",
                    }
                ]
            }
            reads = [json.dumps(job)]
            if action == "retry":
                reads.extend([OSError("not acknowledged"), ""])
            elif action.startswith("late-") or action in {"refine", "specific"}:
                job["status"]["conditions"][0].update(
                    type="FailureTarget" if action == "late-condition" else "Failed",
                    reason="Failed" if action == "late-condition" else "DeadlineExceeded",
                )
                if action == "late-replaced":
                    job["metadata"]["uid"] = "replacement"
                reads = [initial, "", json.dumps(job), ""]
            elif action != "replaced":
                reads.extend(["", ""])
            with patch.object(engine, "kube", side_effect=reads) as calls:
                for _ in range(
                    2
                    if action in {"retry", "late-condition", "late-deadline", "refine", "specific"}
                    else 1
                ):
                    tick(self.ws, engine, sample())
                if action == "replaced":
                    calls.assert_called_once()
            result = self.ws.status(p, identity)
            self.assertEqual(
                (result["state"], result["note"]), ("failed" if note else "succeeded", note)
            )
            self.assertEqual(
                result["cleanup"], "preserved" if action.endswith("replaced") else "released"
            )
            if action in {"refine", "specific"}:
                self.assertEqual(result["failed_step"], "api" if action == "refine" else "test")

    def test_provisional_exit_is_rechecked_before_delete_and_supersedes_old_image_error(self):
        p = self.project("late-pod")
        engine = Runtime()
        for mode, expected in (
            ("new-pod", "kubernetes_resource_changed"),
            ("failed-job", "job_deadline_exceeded"),
            ("failed-pod", "job_deadline_exceeded"),
            ("absent", ""),
        ):
            identity = self.submit(p, request=mode)["id"]
            self.run_ticks(1)
            with self.ws.db() as db:
                work = entry(self.ws.find(db, p, identity))
                work["preset"].update(backend="k3s", namespace="joongi-run")
                hint = (
                    "waiting_for_readiness:api"
                    if mode == "failed-pod"
                    else "step_image_unavailable:api"
                )
                db.execute(
                    "UPDATE jobs SET config=?,note=? WHERE id=?",
                    (json.dumps(work["preset"]), hint, identity),
                )
                self.ws.save(db, "kuids:" + identity, {"job": "job"})
                self.ws.save(db, "stage:" + identity, hint)
            end = work["started"] + work["preset"]["seconds"]
            stamp = datetime.fromtimestamp(end - 3, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
            job = kubernetes_model(work)["items"][0]
            job["metadata"]["uid"] = "job"
            job["status"] = {"active": 1}
            pod = {
                "metadata": {
                    "uid": "pod-1",
                    "ownerReferences": [{"uid": "job", "controller": True}],
                },
                "status": {
                    "containerStatuses": [
                        {
                            "name": "test",
                            "state": {"terminated": {"exitCode": 0, "finishedAt": stamp}},
                        }
                    ]
                },
            }
            responses = [
                json.dumps({"items": [job]}),
                json.dumps({"items": [pod]}),
                json.dumps(job),
            ]
            pod["metadata"]["uid"] = "pod-2"
            pod["status"] = {"phase": "Running"}
            responses.extend([json.dumps({"items": [pod] if mode == "new-pod" else []}), ""])
            if mode == "failed-job":
                job["status"] = {
                    "conditions": [
                        {"type": "Failed", "status": "True", "reason": "DeadlineExceeded"}
                    ]
                }
                responses.append(json.dumps(job))
            elif mode == "failed-pod":
                pod["metadata"]["uid"] = "pod-1"
                pod["status"] = {"phase": "Failed"}
                job["status"] = {
                    "conditions": [
                        {"type": "FailureTarget", "status": "True", "reason": "DeadlineExceeded"}
                    ]
                }
                responses[1:] = [json.dumps({"items": [pod]}), json.dumps(job), ""]
            responses.append("")
            with (
                patch.object(engine, "kube", side_effect=responses),
                patch.object(engine, "logs", return_value=""),
                patch("time.time", return_value=end + 1),
            ):
                for _ in range(3):
                    tick(self.ws, engine, sample())
            result = self.ws.status(p, identity)
            self.assertEqual(
                (result["state"], result["note"]), ("failed" if expected else "succeeded", expected)
            )
            if mode == "failed-pod":
                self.assertEqual(result["failed_step"], "api")
            self.assertEqual(result["cleanup"], "released")

    def test_empty_pod_list_contributes_to_kube_trace_latency(self):
        from tests.fixtures.workloads import KubeTrace

        trace = KubeTrace(lambda *_: '{"items": []}')
        with patch("time.monotonic", side_effect=[1, 12]):
            trace({"id": "case"}, "get", "pods")
        self.assertEqual(trace.by_job["case"], {"max_read_s": 11, "last_empty": "pods"})

    def test_cleanup_trace_keeps_both_job_reads_and_disappearance(self):
        from tests.fixtures.workloads import KubeTrace

        responses = iter(
            [
                json.dumps({"metadata": {}, "status": {"startTime": "before"}}),
                json.dumps(
                    {
                        "metadata": {},
                        "status": {
                            "conditions": [
                                {"type": "Failed", "status": "True", "lastTransitionTime": "after"}
                            ]
                        },
                    }
                ),
                json.dumps({"metadata": {}, "status": {"startTime": "retry"}}),
                json.dumps({"metadata": {}, "status": {"startTime": "retry2"}}),
                "",
            ]
        )
        trace = KubeTrace(lambda *_: next(responses))
        for _ in range(5):
            trace({"id": "case"}, "get", "jobs")
        self.assertEqual(trace.by_job["case"]["cleanup_count"], 5)
        first, second, last = trace.by_job["case"]["cleanup_reads"]
        self.assertEqual(first["started"], "before")
        self.assertEqual(second["Failed"], "after")
        self.assertIsNone(last)

    def test_missing_metric_and_cleanup_failures_still_publish_trace(self):
        from types import SimpleNamespace

        from tests.fixtures import workloads

        row = {
            "state": "succeeded",
            "note": "",
            "id": "job",
            "started": 2,
            "finished": 3,
            "created": 1,
            "log": "",
            "cleanup": "released",
        }
        case = SimpleNamespace(
            hub=self.hub,
            ws=SimpleNamespace(path=self.ws.path, status=lambda *_: row),
            runtime=Runtime(),
            assertEqual=self.assertEqual,
            assertLessEqual=self.assertLessEqual,
        )
        self.addCleanup(case.runtime.close)
        self.project("trace")

        def fake(hub, name, **args):
            if name == "hub_workspace_capacity":
                return {"presets": [{"name": "suite", "revision": "x"}]}
            return row

        for stage, remaining in (("metrics", 0), ("cleanup", 1), ("cleanup", 0)):
            if stage == "cleanup":
                row["log"] = "JH_METRIC 1 1 1"
                row["cleanup"] = "released" if remaining else "preserved"
            with (
                patch.object(workloads, "invoke", side_effect=fake),
                patch.object(workloads, "remaining", return_value=remaining),
                patch.object(workloads, "tick"),
                patch("builtins.print") as published,
                self.assertRaises(AssertionError),
            ):
                workloads.run_batch(case, ["trace"], 1, "k3s")
            tag, payload = published.call_args.args
            self.assertEqual(tag, "WORKLOAD_FAILURE")
            self.assertEqual(json.loads(payload)["stage"], stage)

    def test_preserved_replacement_does_not_erase_original_failure(self):
        p = self.project("preserve")
        job = self.submit(p)
        self.run_ticks(1)

        def failure(work):
            work["failure"] = "step_failed:test"
            return "failed"

        def retain(work):
            work["preserved"] = True

        with (
            patch.object(self.backend, "state", side_effect=failure),
            patch.object(self.backend, "stop", side_effect=retain),
        ):
            self.run_ticks()
        result = self.ws.status(p, job["id"])
        self.assertEqual(
            (result["cleanup"], result["note"], result["failed_step"]),
            ("preserved", "step_failed", "test"),
        )

    def test_pause_before_next_step_releases_job_even_without_step_name(self):
        project = self.project("pause")
        job = self.submit(project)
        self.run_ticks(1)
        self.ws.pause(True)
        runtime = Runtime(lambda *_: "")
        rows = "db|running|0|healthy|x|\napi|created|0||0001-a|\ntest|created|0||0001-b|"
        owned = {name: name for name in ("db", "api", "test")}
        with (
            patch.object(compose_objects, "objects", return_value=owned),
            patch.object(compose_objects, "docker", return_value=rows),
            patch.object(runtime, "docker", return_value=""),
            patch.object(runtime, "stop") as stop,
        ):
            for _ in range(2):
                tick(self.ws, runtime, sample())
        stop.assert_called_once()
        result = self.ws.status(project, job["id"])
        self.assertEqual(result["state"], "failed")
        self.assertEqual(result["note"], "step_start_blocked")
        self.assertEqual(result["cleanup"], "released")

    def test_fixed_port_waiter_keeps_position_during_auto_port_refresh(self):
        p = self.project("fixed")
        self.ws.apply_policy({"parallel": 8, "per_project": 8, "routing": True})

        def service(port):
            return {
                **self.compose(),
                "kind": "service",
                "components": {"app": {**unit(), "port": 80, "host_port": port}},
            }

        config = {
            "auto": service("auto"),
            "fixed": service(18888),
            "check": {**self.compose(), "kind": "job", "components": {"test": unit()}},
        }
        self.ws.configure(p, {"presets": config})
        self.ws.submit(p, "auto")
        with patch.object(self.backend, "ports", return_value={"app": 18889}, create=True):
            self.run_ticks()
            fixed = self.ws.submit(p, "fixed")
            for _ in range(2):
                self.ws.submit(p, "check")
            self.run_ticks(1)
        self.assertIn(fixed["id"], self.backend.started)

    def test_deferred_script_survives_admission_retry(self):
        from tests.test_workspace_live import PY

        project = self.project("api")
        spec = {
            "backend": "k3s",
            "namespace": "joongi-test",
            "context": "test",
            "kubeconfig": str(self.root / "config"),
            "script_language": "python",
            "kind": "job",
            "components": {"check": {"image": PY}},
        }
        with patch("joongi_hub.workspace.kube_credentials", return_value=("digest", {})):
            self.ws.configure(project, {"presets": {"script": spec}})
        revision = self.ws.status(project)["presets"][0]["revision"]
        if os.name != "posix":
            with self.assertRaisesRegex(RpcError, "Linux"):
                self.ws.submit(
                    project,
                    "script",
                    script="assert 5 > 4",
                    request_id="S",
                    revision=revision,
                    actor="cli",
                )
            self.assertFalse(self.ws.status(project)["jobs"])
            return
        job = self.ws.submit(
            project, "script", script="assert 5 > 4", request_id="S", revision=revision, actor="cli"
        )
        with patch.object(
            self.backend, "start", side_effect=kube_resources.AdmissionError("node_capacity")
        ):
            self.run_ticks(1)
        self.ws = Workspace(self.hub.state_dir)
        with self.ws.db() as db:
            self.ws.save(db, "retry:" + job["id"], 0)
        taken = []

        def launch(entry, secrets):
            taken.append(secrets())
            self.backend.states[entry["id"]] = "running"

        with patch.object(self.backend, "start", side_effect=launch):
            self.run_ticks(2)
        self.assertEqual(len(taken), 1)
        self.assertIn("assert 5 > 4", str(taken[0]))
        self.assertEqual(
            self.ws.submit(
                project,
                "script",
                script="assert 5 > 4",
                request_id="S",
                revision=revision,
                actor="cli",
            )["id"],
            job["id"],
        )

    def test_runtime_does_not_accept_null_receipts(self):
        p = self.project("one")
        self.ws.with_hub = False
        revision = next(x["revision"] for x in self.ws.status(p)["presets"] if x["name"] == "check")
        for rev, req in ((None, None), (None, "a"), (revision, None)):
            with self.assertRaises(RpcError):
                self.ws.invoke(
                    p,
                    "hub_workspace_submit",
                    {"preset": "check", "request_id": req, "revision": rev},
                )
        self.assertEqual(self.ws.status(p)["jobs"], [])

    def test_changed_docker_identity_never_removed(self):
        p = self.project("one")
        j = self.submit(p)
        with self.ws.db(write=False) as db:
            work = entry(self.ws.find(db, p, j["id"]))
        work["resource_ids"] = {"intent": "X", "container/db": "a" * 64}
        calls = []

        def command(args, payload):
            calls.append(args)
            return "b" * 64 + "|db|" + j["id"] + "|X"

        with self.assertRaises(UnconfirmedOwnership):
            compose_objects.stop(Runtime(command), work)
        self.assertEqual(len(calls), 1)
        self.assertIn("ls", calls[0])
