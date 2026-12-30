"""Deterministic admission, queue protection and scheduler visibility."""

import json
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from joongi_hub import workspace as hub
from joongi_hub import workspace_settings
from joongi_hub.errors import RpcError
from tests.test_workspace import sample


class SchedulingTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.ws = hub.Workspace(self.root / "state")
        self.profiles = {n: str(self.root / n) for n in ("fast", "large", "other")}
        for root in self.profiles.values():
            Path(root).mkdir()
        self.policy = hub.get_policy({"scheduling": "protected", "aging_seconds": 60})
        self.now = 1000.0
        clock = patch.object(time, "time", new=lambda: self.now)
        clock.start()
        self.addCleanup(clock.stop)
        self.n = 0

    def submit(
        self,
        db,
        name,
        memory,
        *,
        service=False,
        port=None,
        cpu=500,
        backend="compose",
        disk=512,
        volume=False,
        gpu=False,
    ):
        self.n += 1
        identity = f"{self.n:020d}"
        profile = self.profiles[name]
        unit = {"image": "fixture:v1", "memory_mib": memory, "cpu_millicores": cpu}
        if port:
            unit.update(port=80, host_port=port)
        if volume:
            unit["data"] = "/data"
        preset = hub.get_preset(
            {
                "kind": "service" if service else "job",
                "backend": "compose",
                "docker_socket": str(self.root / "fixture.sock"),
                "disk_mib": disk,
                "gpu": gpu,
                "level": "full" if name == "large" else "quick",
                "components": {"api": unit},
            },
            Path(profile),
        )
        preset["backend"] = backend
        cfg = json.dumps(preset)
        db.execute("INSERT INTO presets VALUES(?,?,?,?)", (name, profile, identity, cfg))
        db.execute(
            "INSERT INTO jobs(id,profile,root,name,config,state,note,created) "
            "VALUES(?,?,?,?,?,'queued','awaiting_worker',?)",
            (identity, name, profile, identity, cfg, self.now),
        )
        return identity

    def launch(self, db, **values):
        result = hub.candidate(db, self.policy, sample(**values), self.profiles)
        if result:
            db.execute("UPDATE jobs SET state='running',note='' WHERE id=?", (result["id"],))
            return result["id"]

    @staticmethod
    def finish(db, identity):
        db.execute(
            "UPDATE jobs SET state='succeeded',finished=? WHERE id=?", (time.time(), identity)
        )

    def test_continuous_arrivals_cannot_starve_a_large_job(self):
        with self.ws.db() as db:
            self.ws.save(db, "policy", self.policy)
            active: dict[str, int] = {}
            for offset in range(0, 601, 5):
                self.now = 1000 + offset
                for task, ends in list(active.items()):
                    if offset >= ends:
                        self.finish(db, task)
                        del active[task]
                if offset == 5:
                    build = self.submit(db, "large", 4096)
                if offset % 60 == 0:
                    self.submit(db, "fast", 512)
                for _ in range(2):
                    job = self.launch(db)
                    if not job:
                        break
                    if offset >= 5 and job == build:
                        self.assertFalse(active)
                        self.assertLessEqual(offset, 300)
                        return
                    active[job] = offset + 120
            self.fail("A steady stream exhausted every scheduling opportunity")

    def blocked_build(self, db, memory=3072, **opts):
        self.ws.save(db, "policy", self.policy)
        first = self.submit(db, "fast", 2048)
        self.assertEqual(self.launch(db), first)
        self.now += 1
        build = self.submit(db, "large", memory, **opts)
        for _ in range(3):
            self.now += 1
            short = self.submit(db, "other", 256)
            self.assertEqual(self.launch(db), short)
            self.finish(db, short)
        self.now += 62
        return first, build

    def test_backfill_keeps_the_future_slot_and_counts_multiple_new_reservations(self):
        with self.ws.db() as db:
            first, build = self.blocked_build(db)
            small = self.submit(db, "other", 512)
            second = self.submit(db, "fast", 768)
            self.assertEqual(self.launch(db), small)
            self.assertIsNone(self.launch(db))
            held = self.ws.public(db, self.ws.find(db, None, build))["schedule"]
            self.assertTrue(held["protected"])
            self.assertEqual(held["overtakes"], 4)
            self.assertEqual(self.ws.find(db, None, second)["note"], "waiting_for_protected_job")
            self.finish(db, first)
            self.assertEqual(self.launch(db), build)

    def test_draining_does_not_need_proof_of_the_departing_tasks_memory(self):
        with self.ws.db() as db:
            self.ws.save(db, "policy", self.policy)
            first = self.submit(db, "fast", 1024)
            self.assertEqual(self.launch(db), first)
            self.now += 1
            build = self.submit(db, "large", 4096)
            self.now += 80
            self.ws.save(db, "queue:" + build, {"overtakes": 3})
            small = self.submit(db, "other", 1024)
            # The OS reflects 768 MiB while this job is alive. Its cgroup is unverified.
            self.assertIsNone(self.launch(db, memory_mib=5376))
            self.assertEqual(self.ws.find(db, None, small)["note"], "waiting_for_protected_job")
            self.finish(db, first)
            # Never admit a protected job against projected capacity.
            self.assertIsNone(self.launch(db, memory_mib=2400))
            self.assertEqual(self.launch(db, memory_mib=6144), build)
            self.assertEqual(self.ws.find(db, None, small)["state"], "queued")

    def test_release_needs_a_fresh_sample_before_abandoning_protection(self):
        with self.ws.db() as db:
            active, build = self.blocked_build(db, 4096)
            small = self.submit(db, "other", 1024)
            measured = sample(memory_mib=5376)
            self.assertIsNone(self.launch(db, **measured))
            self.now += 0.1
            self.finish(db, active)
            self.assertIsNone(self.launch(db, **measured))
            self.assertEqual(hub.workspace_scheduling.held(db)["id"], build)
            self.assertEqual(self.launch(db, memory_mib=6144), build)
            self.assertEqual(self.ws.find(db, None, small)["state"], "queued")

    def test_fresh_sample_below_requirement_does_not_block_forever(self):
        with self.ws.db() as db:
            active, _ = self.blocked_build(db, 4096)
            small = self.submit(db, "other", 1024)
            self.assertIsNone(self.launch(db, memory_mib=5376))
            self.now += 1
            self.finish(db, active)
            self.now += 1
            self.assertEqual(self.launch(db, memory_mib=5376), small)
            self.assertFalse(hub.workspace_scheduling.held(db))

    def test_auto_port_backfill_cannot_take_a_protected_fixed_port(self):
        self.policy["routing"] = True
        with self.ws.db() as db:
            first, build = self.blocked_build(db, service=True, port=44551)
            automatic = self.submit(db, "other", 512, service=True, port="auto")
            safe = self.submit(db, "other", 256, service=True, port=44552)
            self.assertEqual(self.launch(db), safe)
            self.assertEqual(self.ws.find(db, None, automatic)["note"], "waiting_for_protected_job")
            self.finish(db, first)
            self.assertEqual(self.launch(db), build)

    def test_stale_service_health_never_promises_a_quick_slot(self):
        policy = dict(self.policy, observability=True, shadow=True, parallel=1)
        with self.ws.db() as db:
            self.ws.save(db, "policy", policy)
            service = self.submit(db, "fast", 512, service=True)
            self.assertEqual(self.launch(db), service)
            self.now += 46
            self.ws.save(db, "worker_seen", self.now)
            self.ws.save(db, "check:" + service, self.now - 46)
            self.submit(db, "fast", 512)
            self.ws.save(db, "capacity", sample())
            with patch.object(hub.workspace_forecast, "observe", return_value={}) as observe:
                hub.schedule_context(db, policy)
                observe.assert_not_called()
                self.ws.save(db, "check:" + service, self.now)
                hub.schedule_context(db, policy)
                observe.assert_called_once()

    def test_fixed_and_unknown_ports_must_not_launch_concurrently_in_either_order(self):
        self.policy["routing"] = True
        for ports in ((44000, "auto"), ("auto", 44000)):
            with self.subTest(first=ports[0]), self.ws.db() as db:
                self.ws.save(db, "policy", self.policy)
                first = self.submit(db, "fast", 512, service=True, port=ports[0])
                self.now += 1
                next_job = self.submit(db, "other", 512, service=True, port=ports[1])
                assigned = hub.candidate(db, self.policy, sample(), self.profiles)
                self.assertEqual(assigned["id"], first)
                self.assertIsNone(hub.candidate(db, self.policy, sample(), self.profiles))
                self.assertEqual(self.ws.find(db, None, next_job)["note"], "host_port_reserved")
                self.finish(db, first)
                self.assertEqual(self.launch(db), next_job)
                self.finish(db, next_job)

    def test_expired_memory_proof_cannot_let_a_later_service_take_the_last_slot(self):
        self.policy.update(per_project=1, quick_slot=False, observability=True)
        with self.ws.db() as db:
            self.ws.save(db, "policy", self.policy)
            first = self.submit(db, "fast", 2048)
            self.assertEqual(self.launch(db), first)
            started = self.now
            self.now += 1
            build = self.submit(db, "large", 1536)
            self.now += 80
            self.ws.save(db, "queue:" + build, {"overtakes": 3})
            service = self.submit(db, "large", 512, service=True)
            proof = {
                "scope": "linux",
                "linux_mib": 4608,
                "sampled_at": self.now - 9,
                "jobs": {first: [started, 1536]},
            }
            measured = sample(memory_mib=4608, sampled_at=self.now - 9, _memory_usage=proof)
            self.assertEqual(
                hub.headroom(
                    self.policy,
                    measured,
                    [{"memory_mib": 2048}],
                    "memory_mib",
                    [self.ws.find(db, None, first)],
                ),
                2048,
            )
            original = hub.workspace_slots.choose

            def slow_slot(*args, **kwargs):
                self.now += 2
                return original(*args, **kwargs)

            with patch.object(hub.workspace_slots, "choose", side_effect=slow_slot):
                self.assertIsNone(self.launch(db, **measured))
            self.assertEqual(hub.workspace_scheduling.held(db)["id"], build)
            self.assertEqual(self.ws.find(db, None, service)["note"], "waiting_for_protected_job")
            self.finish(db, first)
            self.assertEqual(self.launch(db, memory_mib=6144), build)

    def test_port_only_block_never_reserves_future_cpu_or_memory(self):
        self.policy["routing"] = True
        with self.ws.db() as db:
            self.ws.save(db, "policy", self.policy)
            first = self.submit(db, "fast", 512, service=True, port=18080)
            self.assertEqual(self.launch(db), first)
            self.now += 1
            build = self.submit(db, "large", 3072, service=True, port=18080)
            for _ in range(4):
                self.now += 25
                task = self.submit(db, "other", 2048)
                self.assertEqual(self.launch(db), task)
                self.finish(db, task)
            item = self.ws.public(db, self.ws.find(db, None, build))
            self.assertFalse(item["schedule"]["protected"])
            self.assertEqual(item["note"], "host_port_reserved")

    def test_resident_service_does_not_cause_idle_reservations(self):
        with self.ws.db() as db:
            first, _ = self.blocked_build(db, 4096)
            cfg = json.loads(self.ws.find(db, None, first)["config"])
            cfg.update(kind="service", keep_running=True)
            db.execute("UPDATE jobs SET config=? WHERE id=?", (json.dumps(cfg), first))
            other = self.submit(db, "other", 2048)
            self.assertEqual(self.launch(db), other)

    def test_protection_respects_the_project_volume_device_and_visible_remaining_space(self):
        with self.ws.db() as db, patch.object(hub.shutil, "disk_usage") as disk:
            disk.return_value.free = (self.policy["disk_reserve"] + 4096) * 1024**2
            self.ws.save(db, "policy", self.policy)
            self.ws.save(db, "capacity", sample())
            active = self.submit(db, "fast", 512, disk=2048)
            self.assertEqual(self.launch(db), active)
            self.now += 1
            large = self.submit(db, "large", 512, service=True, disk=3072, volume=True)
            self.ws.save(db, "queue:" + large, {"overtakes": 3})
            self.now += 80
            later = self.submit(db, "other", 512, service=True, disk=1536, volume=True)
            self.assertIsNone(self.launch(db))
            self.ws.save(db, "capacity", sample())
            held = self.ws.public(db, self.ws.find(db, None, large))["schedule"]
            self.assertTrue(held["protected"])
            self.assertEqual(held["available"]["disk_mib"], 2048)
            self.assertEqual(self.ws.find(db, None, later)["note"], "waiting_for_protected_job")
            smaller = self.submit(db, "other", 128, disk=512)
            self.assertEqual(self.launch(db), smaller)
            disk.side_effect = OSError("no measurement")
            held = self.ws.public(db, self.ws.find(db, None, large))["schedule"]
            self.assertIsNone(held["available"]["disk_mib"])
            self.assertIsNone(self.launch(db))
            disk.side_effect = None
            self.finish(db, active)
            self.assertEqual(self.launch(db), large)

    def test_missing_gpu_reading_is_distinct_from_a_busy_slot(self):
        policy = dict(self.policy, gpu_slots=1)
        with self.ws.db() as db:
            self.ws.save(db, "policy", policy)
            task = self.submit(db, "fast", 512, gpu=True)
            for reading, expected in (("unknown", None), (99, 0), (1, 1)):
                self.ws.save(db, "capacity", sample(gpu=reading))
                visible = self.ws.public(db, self.ws.find(db, None, task))
                self.assertEqual(visible["schedule"]["available"]["gpu_slots"], expected)
                if expected is None:
                    self.assertIsNone(self.launch(db, gpu=reading))
                    self.assertEqual(self.ws.find(db, None, task)["note"], "gpu_capacity_unknown")

    def test_admission_does_not_overwrite_newer_measurement_with_an_earlier_snapshot(self):
        old = sample()
        self.now += 3
        with self.ws.db() as db:
            task = self.submit(db, "fast", 512)
            self.ws.save(db, "capacity", sample(memory_mib=2100))
        self.assertEqual(hub.reserve_launches(self.ws, old, self.profiles, 1), [])
        status = self.ws.status(None, task)
        self.assertEqual(status["note"], "memory_mib_budget")
        self.assertEqual(status["schedule"]["available"]["memory_mib"], 52)
        self.now += 46
        self.assertEqual(self.ws.status(None, task)["note"], "worker_sample_stale")
        self.assertEqual(len(hub.reserve_launches(self.ws, sample(), self.profiles, 1)), 1)
        self.assertEqual(self.ws.status()["capacity"]["sampled_at"], self.now)

    def test_rollback_hides_old_holds_even_before_worker_checks_again(self):
        with self.ws.db() as db:
            task = self.submit(db, "fast", 512)
            self.ws.save(db, "policy", hub.get_policy({}))
            self.ws.save(db, "capacity", sample(pressure_reason="swap_pressure"))
            for reason in ("paused_by_owner", "waiting_for_protected_job", "swap_pressure"):
                db.execute("UPDATE jobs SET note=? WHERE id=?", (reason, task))
                current = self.ws.public(db, self.ws.find(db, None, task))
                self.assertFalse(current["schedule"]["protected"])
                self.assertEqual(current["note"], "awaiting_worker")
                self.assertNotIn("보호", current["guidance"])
            for reason in ("gpu_budget", "gpu_capacity_unknown"):
                db.execute("UPDATE jobs SET note=? WHERE id=?", (reason, task))
                current = self.ws.public(db, self.ws.find(db, None, task))
                self.assertIn("GPU", current["guidance"])
                self.assertIn("GPU", current["schedule"]["next_check"])

    def test_fresh_pause_and_missing_capacity_supersede_an_old_budget_reason(self):
        with self.ws.db() as db:
            task = self.submit(db, "fast", 512)
            self.ws.save(db, "capacity", sample(memory_mib=2100))
            self.assertIsNone(self.launch(db, memory_mib=2100))
            row = self.ws.find(db, None, task)
            self.assertEqual(self.ws.public(db, row)["note"], "memory_mib_budget")
            self.now += 46
            stale = self.ws.public(db, row)
            self.assertEqual(stale["note"], "worker_sample_stale")
            self.assertIsNone(stale["schedule"]["available"])
            self.assertIn("새로 측정", stale["schedule"]["next_check"])
            self.ws.save(db, "policy", dict(self.policy, pause_new=True))
            paused = self.ws.public(db, row)
            self.assertEqual(paused["note"], "paused_by_owner")
            self.assertIn("재개", paused["schedule"]["next_check"])

    def test_pressure_policy_can_pause_without_stopping_running_jobs(self):
        with self.ws.db() as db:
            task = self.submit(db, "fast", 512)
            self.policy["pressure_guard"] = True
            self.assertIsNone(self.launch(db, pressure_reason="io_pressure"))
            self.assertEqual(self.ws.find(db, None, task)["note"], "io_pressure")
            self.assertEqual(self.launch(db), task)
            other = self.submit(db, "other", 512)
            self.assertIsNone(self.launch(db, pressure_reason="swap_pressure"))
            self.assertEqual(self.ws.find(db, None, task)["state"], "running")
            self.policy["pressure_guard"] = False
            self.assertEqual(self.launch(db, pressure_reason="swap_pressure"), other)

    def test_policy_bounds_and_approval(self):
        for invalid in (
            {"scheduling": "force"},
            {"aging_seconds": True},
            {"aging_seconds": -1},
            {"shadow": True},
            {"pressure_guard": 1},
        ):
            with self.assertRaises(RpcError):
                hub.get_policy(invalid)
        change = {
            "policy": {"scheduling": "protected", "aging_seconds": 120, "pressure_guard": True}
        }
        req = workspace_settings.request(self.ws, None, {"change": change})
        view = workspace_settings.owner(self.ws, None)
        self.assertEqual(view["current"]["policy"]["scheduling"], "fair")
        workspace_settings.owner(
            self.ws,
            None,
            {"decision": "accept", "id": req["proposal_id"], "revision": view["revision"]},
        )
        self.assertEqual(self.ws.status()["policy"]["scheduling"], "protected")
        previous = view["current"]["policy"]
        self.ws.apply_policy(previous)
        self.assertEqual(self.ws.status()["policy"]["scheduling"], "fair")

    def test_documented_proposals_apply_and_restore_only_scheduler_options(self):
        guide = Path(__file__).resolve().parents[1] / "docs/operations/18-local-workspaces.md"
        changes = [
            json.loads(line)["change"]["policy"]
            for line in guide.read_text(encoding="utf-8").splitlines()
            if line.startswith('{"change":{"policy":{"scheduling":')
        ]
        enable, reset = changes
        initial = hub.get_policy({"memory_mib": 8192, "pause_new": True, "observability": True})
        configured = hub.get_policy({**initial, **enable})
        self.assertEqual(configured["scheduling"], "protected")
        self.assertTrue(configured["pressure_guard"])
        self.assertEqual(reset, hub.workspace_scheduling.OPTIONS)
        self.assertEqual(hub.get_policy({**configured, "shadow": True, **reset}), initial)

    def test_simultaneous_submissions_never_exceed_the_budget(self):
        from concurrent.futures import ThreadPoolExecutor

        with self.ws.db() as db:
            self.ws.save(db, "policy", self.policy)
            for name in self.profiles:
                self.submit(db, name, 3072)
        with ThreadPoolExecutor(max_workers=3) as pool:
            futures = [
                pool.submit(hub.reserve_launches, self.ws, sample(), self.profiles, 2)
                for _ in range(3)
            ]
        self.assertEqual(sum(len(f.result()) for f in futures), 1)
        with self.ws.db(write=False) as db:
            self.assertEqual(
                db.execute("SELECT count(*) FROM jobs WHERE state='starting'").fetchone()[0], 1
            )
