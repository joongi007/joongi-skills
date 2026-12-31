"""Admission samples from a temporary SQLite queue and fake Linux kernel files."""

import json
import subprocess
import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from joongi_hub import workspace_disks, workspace_metrics, workspace_pressure, workspace_runtime
from joongi_hub.workspace import DEFAULTS, Workspace, candidate, schedule_context
from joongi_hub.workspace_metrics import MIB
from joongi_hub.workspace_pressure import headroom, observe


class AdmissionSamples(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.root = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        self.workspace = Workspace(self.root)
        self.policy = {**DEFAULTS, "observability": True, "windows_drives": ["D:"]}
        self.group = self.root / "groups"
        self.group.mkdir()
        (self.group / "cgroup.controllers").write_text("cpu memory io")
        (self.root / "pressure").mkdir()
        meminfo = self.root / "meminfo"
        meminfo.write_text(f"MemAvailable: {4608 * 1024} kB\n")
        stack.enter_context(patch.object(workspace_metrics, "CGROUP", self.group))
        stack.enter_context(patch.object(workspace_metrics, "MEMINFO", meminfo))
        stack.enter_context(patch.object(workspace_pressure, "PROC", self.root))
        self.disk_space = SimpleNamespace(free=32768 * MIB, used=8192 * MIB)
        stack.enter_context(
            patch("joongi_hub.workspace_disks.shutil.disk_usage", return_value=self.disk_space)
        )
        self.clock = stack.enter_context(patch("time.time", return_value=100))
        self.kernel = SimpleNamespace(release="linux")
        stack.enter_context(patch.object(workspace_disks, "sys", SimpleNamespace(platform="linux")))
        stack.enter_context(patch("os.uname", create=True, return_value=self.kernel))
        self.probe = stack.enter_context(patch.object(workspace_runtime, "run"))
        self.probe.side_effect = AssertionError("unexpected external probe")
        self.reserved = [{"memory_mib": 2048, "cpu_millicores": 1000, "disk_mib": 1000}]
        self.job = self.register("a")

    def register(self, name, *, identity="1" * 64, backend="compose", created=True):
        config = {
            "backend": backend,
            "kind": "service",
            "disk_mib": 128,
            "seconds": 600,
            "components": {"web": {"memory_mib": 2048, "cpu_millicores": 500}},
        }
        with self.workspace.db() as db:
            db.execute(
                "INSERT OR REPLACE INTO jobs "
                "(id,profile,root,name,config,state,note,created,started) "
                "VALUES (?,'project','/project','service',?,'running','',1,2)",
                (name, json.dumps(config)),
            )
            self.workspace.save(
                db, "kuids:" + name, {"created": created, "container/web": identity}
            )
            return dict(db.execute("SELECT * FROM jobs WHERE id=?", (name,)).fetchone())

    def cgroup(self, identity="1" * 64, *, systemd=False, used=1536):
        directory = (
            self.group / "system.slice" / f"docker-{identity}.scope"
            if systemd
            else self.group / "docker" / identity
        )
        directory.mkdir(parents=True)
        (directory / "cgroup.events").write_text("populated 1\nfrozen 0\n")
        (directory / "memory.stat").write_text(f"file {512 * MIB}\nanon {used * MIB}\n")
        (directory / "memory.current").write_text(str((used + 512) * MIB))
        return directory

    def sample(self, at=100):
        self.clock.return_value = at
        current = observe(self.workspace, self.policy, workspace_runtime.host_sample)
        with self.workspace.db() as db:
            self.workspace.save(db, "capacity", current)
        return current

    def available(self, sample, **changes):
        return headroom(self.policy, sample, self.reserved, "memory_mib", [{**self.job, **changes}])

    def windows(self, memory, **pressure):
        self.kernel.release = "microsoft-standard-WSL2"

        def query(args, *, timeout):
            if "PerfFormattedData" in args[-1]:
                self.assertEqual(timeout, 2)
                if pressure.get("timeout"):
                    raise subprocess.TimeoutExpired(args, timeout)
                return json.dumps(pressure)
            return json.dumps(
                {
                    "memory_mib": memory,
                    "cpu_millicores": 3000,
                    "disks": [{"id": "D:", "free_mib": 90000}],
                }
            )

        self.probe.side_effect = query

    def test_policy_budget_and_machine_capacity_are_independent(self):
        self.assertEqual(self.available(self.sample()), 512)
        self.cgroup(systemd=True)
        sample = self.sample()
        self.assertEqual(self.available(sample), 2048)
        self.assertNotIn("1" * 64, json.dumps(sample))
        self.assertEqual(headroom(self.policy, sample, self.reserved, "memory_mib"), 512)
        self.policy["memory_mib"] = 2560
        self.assertEqual(self.available(sample), 512)
        self.policy["memory_mib"] = 2048
        self.assertEqual(self.available(sample), 0)

    def pending_build(self):
        config = json.loads(self.job["config"])
        config.update(kind="job", level="full")
        config["components"]["web"]["memory_mib"] = 1536
        with self.workspace.db() as db:
            db.execute(
                "INSERT INTO presets VALUES ('project','/project','build',?)", (json.dumps(config),)
            )
            db.execute(
                "INSERT INTO jobs (id,profile,root,name,config,state,note,created) "
                "VALUES ('b','project','/project','build',?,'queued','',3)",
                (json.dumps(config),),
            )

    def test_memory_proof_and_capacity_must_still_be_fresh_at_dispatch(self):
        self.pending_build()
        self.cgroup()
        for age, expected in ((9, "memory_mib_budget"), (44, "worker_sample_stale")):
            sample = self.sample()
            sample.update(cpu_millicores=8000, disk_mib=32768)
            if age == 44:
                sample.update(memory_mib=10000)
                sample.pop("_memory_usage", None)
            self.clock.return_value = sample["sampled_at"] + age

            def slow_slot(*args, **kwargs):
                self.clock.return_value += 2
                return "regular"

            with (
                self.workspace.db() as db,
                patch("joongi_hub.workspace_slots.choose", side_effect=slow_slot),
            ):
                self.assertIsNone(candidate(db, self.policy, sample, {"project": "/project"}))
                note = db.execute("SELECT note FROM jobs WHERE id='b'").fetchone()[0]
                self.assertEqual(note, expected)

    def test_status_and_real_candidate_share_usage_but_never_publish_job_evidence(self):
        self.pending_build()
        for verified, expected in ((False, 512), (True, 2048)):
            if verified:
                self.cgroup()
            sample = self.sample()
            sample.update(cpu_millicores=8000, disk_mib=32768)
            with self.workspace.db() as db:
                self.workspace.save(db, "capacity", sample)
                status = schedule_context(db, self.policy, predict=False)["capacity"]
                self.assertFalse(any(k.startswith("_") for k in status))
                self.assertEqual(status["available"]["memory_mib"], expected)
                job = candidate(db, self.policy, sample, {"project": "/project"})
                if not verified:
                    self.assertIsNone(job)
                    self.assertEqual(
                        db.execute("SELECT note FROM jobs WHERE id='b'").fetchone()[0],
                        "memory_mib_budget",
                    )
                else:
                    self.assertEqual(job["id"], "b")
                    status = schedule_context(db, self.policy, predict=False)["capacity"]
                    self.assertEqual(status["available"]["memory_mib"], 512)

    def test_concurrent_new_reservations_and_non_memory_costs_stay_fully_charged(self):
        self.cgroup()
        self.disk_space.free = 11500 * MIB
        sample = self.sample()
        active = [self.job, {"id": "new", "state": "starting"}]
        self.assertEqual(
            headroom(
                self.policy, sample, self.reserved + [{"memory_mib": 1536}], "memory_mib", active
            ),
            512,
        )
        self.assertEqual(sample["disk_mib"], 11500)
        sample["cpu_millicores"] = 2500
        for key, expected in (("cpu_millicores", 500), ("disk_mib", 260)):
            self.assertEqual(
                headroom(self.policy, sample, self.reserved, key, [self.job]), expected
            )

    def test_lower_disk_reading_wins_when_aggregate_and_device_differ(self):
        self.disk_space.free = 11488 * MIB
        sample = self.sample()
        for aggregate, expected in ((11500, 248), (11400, 160)):
            with self.subTest(aggregate=aggregate):
                sample["disk_mib"] = aggregate
                self.assertEqual(headroom(self.policy, sample, self.reserved, "disk_mib"), expected)

    def test_late_growth_is_covered_and_file_cache_never_receives_credit(self):
        group = self.cgroup(used=128)
        self.assertEqual(self.available(self.sample()), 640)
        (group / "memory.stat").write_text(f"anon {3000 * MIB}")
        self.policy["memory_mib"] = 8192
        self.assertEqual(self.available(self.sample()), 1152)  # capped by memory.current
        (group / "memory.current").write_text(str(3000 * MIB))
        self.assertEqual(self.available(self.sample()), 2560)  # capped by reservation

    def test_restarted_or_terminating_attempts_and_old_or_changed_samples_lose_credit(self):
        self.cgroup()
        sample = self.sample()
        for change in (
            {"started": 3},
            {"target": "stopped"},
            {"state": "cleaning"},
            {"state": "starting"},
            {"note": "runtime_unavailable"},
        ):
            self.assertEqual(self.available(sample, **change), 512)
        for change in ({"sampled_at": 99}, {"error": "capacity_unknown"}):
            self.assertEqual(self.available({**sample, **change}), 512)
        self.assertEqual(self.available({**sample, "memory_mib": 4609}), 513)
        self.clock.return_value = 111
        self.assertEqual(self.available(sample), 512)
        self.clock.return_value = 99
        self.assertEqual(self.available(sample), 512)
        self.clock.return_value = 100
        self.policy["observability"] = False
        self.assertEqual(self.available(sample), 512)
        with patch.object(workspace_metrics, "memory_bindings", side_effect=AssertionError):
            self.assertNotIn("_memory_usage", self.sample())

    def test_malformed_or_partial_proof_never_increases_availability(self):
        self.cgroup()
        sample = self.sample()
        actual = sample["_memory_usage"]
        malformed: tuple[object, ...] = (
            None,
            [],
            "unknown",
            {**actual, "jobs": None},
            {**actual, "scope": "wsl"},
            *({**actual, "jobs": {"a": value}} for value in ([2], -10, [2, None], [2, 1.5])),
        )
        for proof in malformed:
            self.assertEqual(self.available({**sample, "_memory_usage": proof}), 512)

    def test_missing_ownership_duplicate_id_and_remote_workloads_keep_the_reservation(self):
        self.cgroup()
        for changes in (
            {"backend": "k3s"},
            {"created": False},
            {"identity": "1" * 12},
            {"identity": "2" * 64},
            {"identity": "../unknown"},
        ):
            self.register("a", **changes)
            self.assertEqual(self.available(self.sample()), 512)
        self.register("a")
        self.register("b")
        self.assertEqual(self.available(self.sample()), 512)

    def test_local_cgroup_must_be_live_unique_and_have_complete_readings(self):
        group = self.cgroup()
        (group / "cgroup.events").write_text("populated 0")
        self.assertEqual(self.available(self.sample()), 512)
        (group / "cgroup.events").write_text("populated 1")
        (group / "memory.stat").write_text("anon invalid")
        self.assertEqual(self.available(self.sample()), 512)
        (group / "memory.stat").write_text(f"anon {MIB}")
        self.assertEqual(self.available(self.sample()), 513)
        self.cgroup(systemd=True)
        self.assertEqual(self.available(self.sample()), 512)

    def test_multi_component_job_needs_all_pinned_containers_on_this_host(self):
        self.cgroup(used=600)
        config = json.loads(self.job["config"])
        config["components"]["web"]["memory_mib"] = 1024
        config["components"]["api"] = {"memory_mib": 1024, "cpu_millicores": 500}
        with self.workspace.db() as db:
            db.execute("UPDATE jobs SET config=? WHERE id='a'", (json.dumps(config),))
            self.workspace.save(
                db,
                "kuids:a",
                {"created": True, "container/web": "1" * 64, "container/api": "2" * 64},
            )
        self.assertEqual(self.available(self.sample()), 512)
        self.cgroup("2" * 64, used=936)
        self.assertEqual(self.available(self.sample()), 2048)
        with patch.object(
            workspace_metrics,
            "_resident",
            side_effect=[(1, 600 * MIB), (2, 936 * MIB), (1, 936 * MIB), (2, 600 * MIB)],
        ):
            self.assertEqual(self.available(self.sample()), 1712)

    def test_memory_is_bracketed_per_component_with_a_short_time_limit(self):
        self.cgroup()
        with patch.object(
            workspace_metrics, "_resident", side_effect=[(1, 1536 * MIB), (1, 256 * MIB)]
        ):
            self.assertEqual(self.available(self.sample()), 768)
        with patch.object(
            workspace_metrics, "_resident", side_effect=[(1, 1536 * MIB), (2, 1536 * MIB)]
        ):
            self.assertEqual(self.available(self.sample()), 512)
        with patch("time.time", side_effect=[100, 102, 102]):
            _, memory, proof = workspace_metrics.host_memory({"a": (2, ["1" * 64])})
        self.assertEqual((memory, proof), (4608, {}))

    def test_wsl_never_applies_guest_measurements_to_windows(self):
        self.windows(8192)
        self.assertEqual(self.available(self.sample()), 512)
        self.cgroup()
        self.assertEqual(self.available(self.sample()), 2048)
        self.windows(5000)
        sample = self.sample()
        self.assertEqual(sample["memory_mib"], 4608)
        self.assertEqual(self.available(sample), 904)
        self.assertEqual(self.available({**sample, "memory_windows_mib": 9000}), 512)
        self.windows(4096)
        self.assertEqual(self.available(self.sample()), 0)
        self.assertNotIn("PerfFormattedData", str(self.probe.call_args_list))
        (self.root / "meminfo").write_text("MemFree: 100 kB")
        self.assertIsNone(self.available(self.sample()))

    def test_psi_recovery_survives_a_worker_restart_and_signal_changes(self):
        memory = self.root / "pressure" / "memory"
        io = self.root / "pressure" / "io"
        memory.write_text("some avg10=20.0 avg60=1\nfull avg10=0\n")
        self.assertNotIn("pressure", self.sample())
        self.policy.update(pressure_guard=True, observability=False)
        self.assertEqual(self.sample()["pressure_reason"], "memory_pressure")
        self.workspace = Workspace(self.root)
        memory.write_text("some avg10=19.99\n")
        io.write_text("full avg10=10.0\n")
        self.assertEqual(self.sample(105)["pressure_reason"], "memory_pressure")
        memory.write_text("some avg10=10.0\n")
        io.write_text("full avg10=8.0\n")
        self.assertEqual(self.sample(110)["pressure_reason"], "io_pressure")
        io.write_text("full avg10=5.0\n")
        self.assertNotIn("pressure_reason", self.sample(115))
        memory.write_text("some avg10=19.99\n")
        self.assertNotIn("pressure_reason", self.sample(120))

    def test_missing_or_malformed_pressure_does_not_block_indefinitely(self):
        self.policy["pressure_guard"] = True
        memory = self.root / "pressure" / "memory"
        memory.write_text("full avg10=5.0")
        self.assertEqual(self.sample()["pressure_reason"], "memory_pressure")
        memory.write_text("full avg10=nan\nsome invalid\n")
        self.assertEqual(self.sample(125)["pressure_reason"], "memory_pressure")
        self.assertNotIn("pressure_reason", self.sample(146))

    @patch("os.sysconf", return_value=4096, create=True)
    def test_swap_uses_rates_and_ignores_short_wakeups_suspend_and_counter_resets(self, _):
        self.policy["pressure_guard"] = True
        vmstat = self.root / "vmstat"
        vmstat.write_text("pswpin 1000000\npswpout 1000000")
        self.assertNotIn("pressure_reason", self.sample())
        vmstat.write_text("pswpin 1004096\npswpout 1000000")
        self.assertNotIn("pressure_reason", self.sample(100.25))
        self.assertEqual(self.sample(101)["pressure_reason"], "swap_pressure")
        vmstat.write_text("pswpin 1004096\npswpout 1002048")
        self.assertEqual(self.sample(102)["pressure_reason"], "swap_pressure")
        self.assertNotIn("pressure_reason", self.sample(103))
        vmstat.write_text("pswpin 10\npswpout 20")
        self.assertNotIn("pressure_reason", self.sample(104))
        vmstat.write_text("pswpin 2000000\npswpout 2000000")
        self.assertNotIn("pressure_reason", self.sample(1000))

    def test_windows_pressure_has_independent_limits_and_no_gpu_probe(self):
        self.policy["pressure_guard"] = True
        self.windows(8192, windows_commit_percent=95, unrelated="ignored")
        sample = self.sample()
        self.assertEqual(self.probe.call_count, 2)
        command = self.probe.call_args.args[0][-1].lower()
        self.assertIn("win32_perfformatteddata_perfos_memory", command)
        self.assertIn("avgdiskqueuelength", command)
        self.assertNotIn("nvidia-smi", command)
        self.assertNotIn("gpuengine", command)
        self.assertNotIn("unrelated", sample["pressure"])
        self.assertEqual(sample["pressure_reason"], "memory_pressure")
        self.windows(8192, windows_commit_percent=90, windows_pageout_mib_s=16)
        self.assertEqual(self.sample(105)["pressure_reason"], "memory_pressure")
        self.assertEqual(self.probe.call_count, 3)
        self.assertEqual(self.sample(110)["pressure_reason"], "swap_pressure")
        self.windows(8192, windows_pageout_mib_s=4, windows_disk_queue=8)
        self.assertEqual(self.sample(120)["pressure_reason"], "io_pressure")
        self.windows(8192, windows_disk_queue=4)
        self.assertNotIn("pressure_reason", self.sample(130))

    def test_slow_optional_windows_provider_cannot_invalidate_mandatory_capacity(self):
        self.policy["pressure_guard"] = True
        self.windows(8192, timeout=True)
        sample = self.sample()
        self.assertEqual(self.probe.call_count, 2)
        self.assertNotIn("error", sample)
        self.assertNotIn("pressure_reason", sample)
        self.assertEqual(self.available(sample), 512)
        self.sample(103)
        self.assertEqual(self.probe.call_count, 3)
