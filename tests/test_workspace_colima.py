"""No VM, memory stress or large files. Exercise the same queue, admission and owner CLI as CI."""

import base64
import copy
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from joongi_hub import (
    colima_probe as probe,
)
from joongi_hub import (
    kube_resources,
    workspace_claims,
    workspace_disks,
    workspace_pressure,
    workspace_settings,
    workspace_storage,
    workspace_wakeup,
)
from joongi_hub import (
    workspace as ws,
)
from joongi_hub import (
    workspace_colima as colima,
)
from joongi_hub import (
    workspace_disk_budget as disk,
)
from joongi_hub.errors import RpcError
from joongi_hub.service import Hub
from joongi_hub.workspace import (
    DEFAULTS,
    Workspace,
    _dispatch,
    admission_sample,
    before_create,
    reserve_launches,
    tick,
    worker,
)
from joongi_hub.workspace_runtime import host_sample
from tests.test_workspace import Backend

BOOT = "870a134d-0ac0-4794-a753-de8a74c19853"
INSTANCE = "8fa7c556-fbb1-49c3-9cd6-a32a6524146a"
VM = {"id": "1" * 32, "kubernetes": True, "engine": probe.digest(INSTANCE)}
NOW = 1800000000.0
CONTAINER = "a" * 64
MIB = 1024**2


def snapshot(policy, *, now=None, physical=32000, guest=20000, mem=2048, cpus=1500):
    vm = policy["_colima"]
    devices = [
        {"id": "a", "roles": ["hub", "colima_host"], "free_mib": physical},
        {"id": "b", "roles": ["colima_root"], "free_mib": guest},
        {"id": "c", "roles": ["colima_docker", "colima_k3s"], "free_mib": guest},
    ]
    disks = {
        "sampled_at": time.time() if now is None else now,
        "platform": "macos",
        "colima": vm["id"],
        "devices": devices,
    }
    return probe.capacity(
        disks,
        {
            "memory_host_mib": 4096,
            "cpu_host_millicores": 4000,
            "memory_vm_mib": mem,
            "cpu_vm_millicores": cpus,
            "jobs": {},
        },
        disk.signature(policy),
    )


class Measurements(unittest.TestCase):
    def test_mac_memory_and_cpu_units(self):
        stats = (
            "Mach Virtual Memory Statistics: (page size of 16384 bytes)\n"
            "Pages free:  128.\nPages inactive: 256.\nPages speculative: 16.\n"
        )
        self.assertEqual(probe.mac_memory(stats), 6)
        self.assertEqual(probe.mac_memory(stats.replace("16384", "4096")), 1)
        self.assertEqual(probe.cpu_available(4, [200, 100], [320, 130]), 1000)
        for missing in (
            stats.replace("inactive", "other"),
            stats.replace("128.", "-1."),
            stats.replace("bytes", "MB"),
            stats * 2,
        ):
            with self.assertRaises(probe.Unavailable):
                probe.mac_memory(missing)
        for end in ([0, 1], [200, 100], [210, 112]):
            with self.assertRaises(probe.Unavailable):
                probe.cpu_available(2, [200, 100], end)

    def test_only_mac_k3s_spreads_cpu_samples_over_a_full_second(self):
        for platform, k3s, interval in (
            ("darwin", True, "1"),
            ("darwin", False, "0.2"),
            ("linux", True, "0.2"),
            ("linux", False, "0.2"),
        ):
            vm = {**VM, "kubernetes": k3s, "base": "/b", "lima": "/l", "instance": "/i"}
            with (
                self.subTest(platform=platform, kubernetes=k3s),
                patch.object(sys, "platform", platform),
                patch.object(probe, "verify"),
                patch.object(workspace_disks, "_local"),
                patch.object(probe, "ssh", return_value="fixture") as ssh,
                patch.object(probe, "_parse", return_value={"jobs": {}}),
                patch.object(probe, "_cpu", side_effect=[(0, 0), (400, 80)]),
                patch.object(probe, "host_memory", return_value=8000),
            ):
                result = probe.sample(vm, {}, resources=True, bindings={"job": (1, [CONTAINER])})
                self.assertEqual(ssh.call_args.args[3:], ("resources", interval, CONTAINER))
                self.assertEqual(result["cpu_host_millicores"], (os.cpu_count() or 0) * 200)
                probe.sample(vm, {})
                self.assertEqual(ssh.call_args.args[3], "disk")

    def test_guest_ram_disk_and_cgroup_are_bounded_and_do_not_mix_filesystems(self):
        payload = (
            f"{BOOT}\nroot 1111 4096 256 4096 300\ndocker 2222 4096 5000 9000 5100\n"
            f"k3s 1111 4096 255 4096 256\ncpu 100 20\n2\n"
            f"mem {CONTAINER} 101 {80 * MIB} {200 * MIB}\navailable 262144\n"
            f"mem {CONTAINER} 101 {110 * MIB} {300 * MIB}\ncpu 140 32"
        )
        devices: dict = {}
        data = probe._parse(payload, VM, devices, {"work": (3, [CONTAINER])}, True)
        self.assertEqual(
            data, {"cpu_vm_millicores": 600, "memory_vm_mib": 256, "jobs": {"work": [3, 80]}}
        )
        self.assertEqual(len(devices), 2)
        root = next(d for d in devices.values() if "colima_root" in d["roles"])
        self.assertEqual(root["free_mib"], 0)
        self.assertIn("colima_k3s", root["roles"])
        gone = payload.replace("101", "102", 1)
        self.assertEqual(probe._parse(gone, VM, {}, {"work": (3, [CONTAINER])}, True)["jobs"], {})
        for broken in (
            payload.replace("256 4096", "-5 4096", 1),
            payload.replace("cpu 140 32", "cpu 100 99"),
            payload.replace("available", "other"),
        ):
            with self.assertRaises(ValueError):
                probe._parse(broken, VM, {}, {}, True)

    def test_absent_vm_or_host_suppresses_even_a_tiny_job(self):
        policy = {**DEFAULTS, "_colima": VM}
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.object(workspace_disks, "platform_name", return_value="macos"),
            patch.object(probe, "sample", side_effect=probe.Unavailable()),
        ):
            failed = host_sample(Path(tmp), policy)
            self.assertEqual(failed["error"], "colima_unavailable")
            with self.assertRaises(probe.Unavailable):
                workspace_disks.probe(Path(tmp), policy)
        for missing in (
            "memory_host_mib",
            "cpu_host_millicores",
            "memory_vm_mib",
            "cpu_vm_millicores",
            "_disks",
        ):
            case = snapshot(policy)
            case.pop(missing)
            self.assertFalse(probe.current(case, VM))
        for value in (-1, 1.5, "2048", 10**50, True):
            case = snapshot(policy)
            case["memory_vm_mib"] = value
            self.assertFalse(probe.current(case, VM))

    def test_memory_accounting_never_credits_guest_usage_on_host_or_after_resume(self):
        policy: dict = {**DEFAULTS, "_colima": VM, "observability": True}
        task = {"id": "a", "started": NOW - 1, "state": "running", "target": None, "note": ""}
        sample = snapshot(policy, now=NOW, mem=1000)
        sample["_memory_usage"] = {
            "jobs": {"a": [NOW - 1, 400]},
            "sampled_at": NOW,
            "scope": "colima",
            "linux_mib": 1000,
        }

        def available():
            return workspace_pressure.headroom(
                policy, sample, [{"memory_mib": 600}], "memory_mib", [task]
            )

        with patch("time.time", return_value=NOW + 1):
            self.assertEqual(available(), 800)
            sample["memory_host_mib"] = policy["memory_reserve"] + 700
            self.assertEqual(available(), 100)
            sample["memory_host_mib"] = 4096
            task["started"] = NOW
            self.assertEqual(available(), 400)
        with patch("time.time", return_value=NOW + 50):
            self.assertFalse(probe.current(sample, VM))
            self.assertIsNone(disk.room(policy, sample, 0))

    def test_disk_boundary_one_mib_and_ten_million_row_scenario(self):
        policy = {**DEFAULTS, "_colima": VM, "disk_reserve": 100}
        for physical, guest, limit in ((101, 99000, "colima_host"), (99000, 101, "colima_vm")):
            case = snapshot(policy, physical=physical, guest=guest)
            self.assertEqual(disk.physical(policy, case["_disks"]), (1, limit))
            self.assertEqual(disk.room(policy, case, 0), 1)
            self.assertEqual(disk.room(policy, case, 1), 0)
            case["_disks"]["devices"].pop()
            self.assertIsNone(disk.room(policy, case, 0))
        payload = {
            "scenario": "load",
            "count": 10**7,
            "sample_count": 10000,
            "peak_extra_mib": 15,
            "sample_mib": 8,
            "safety_mib": 1000,
        }
        plan = workspace_storage.estimate(payload)
        amount = plan["requested_mib"]
        self.assertGreaterEqual(amount, 9015)
        self.assertLessEqual(amount, disk.room(policy, snapshot(policy), 0))
        for invalid in (
            {"count": -1},
            {"count": True},
            {"count": 10**13},
            {"sample_mib": "1GB"},
            {"count": None},
            {"sample_mib": -1},
            {"peak_extra_mib": 1.25},
        ):
            with self.assertRaises(RpcError):
                workspace_storage.estimate({**payload, **invalid})
        for amount in (0, False, 2**31 + 1, 1.1, "2GiB"):
            with self.assertRaises(RpcError):
                workspace_storage.estimate({"requested_mib": amount})

    def test_offline_daemon_is_distinct_from_a_replaced_engine(self):
        vm = {"paths": {}, "engine": "expected"}
        with (
            patch.object(probe, "identity", return_value={}),
            patch.object(probe, "socket_path", return_value=Path(__file__)),
            patch.object(
                probe, "daemon", side_effect=[subprocess.CalledProcessError(1, []), "foreign"]
            ),
        ):
            with self.assertRaisesRegex(probe.Unavailable, "colima_unavailable"):
                probe.verify(vm)
            with self.assertRaisesRegex(probe.Unavailable, "colima_identity_changed"):
                probe.verify(vm)

    def test_cluster_fingerprint_is_not_just_a_loopback_address(self):
        ca = base64.b64encode(b"-----BEGIN CERTIFICATE-----\nexample").decode()
        api = "https://127.0.0.1:6443"
        vm = {"cluster": probe.cluster(api, ca)}
        cluster = {"server": api, "certificate-authority-data": ca}
        probe.verify_cluster(vm, {"clusters": [{"cluster": cluster}]})
        for change in (
            {"server": api + "0"},
            {"server": "https://example.invalid"},
            {"tls-server-name": "example.invalid"},
            {"certificate-authority-data": base64.b64encode(b"another").decode()},
        ):
            with self.assertRaises(probe.Unavailable):
                probe.verify_cluster(vm, {"clusters": [{"cluster": {**cluster, **change}}]})

    def test_host_forward_owner_is_required_even_if_docker_reports_a_valid_port(self):
        with tempfile.TemporaryDirectory() as folder:
            vm = {"instance": folder}
            pid = Path(folder) / "ha.pid"
            pid.write_text("123\n")
            good = "p123\nf8\nn127.0.0.1:3456"
            ps = f"limactl hostagent --pidfile {pid}"
            with patch.object(probe, "command", side_effect=[good, ps]):
                probe.forwarded(vm, {3456})
            for reply in [
                [good, "limactl hostagent --pidfile /other/ha.pid"],
                ["p456\nn127.0.0.1:3456"],
                [good + "\np456\nn*:3456"],
                [good.replace("127.0.0.1", "*")],
                [good.replace("3456", "5432")],
                [subprocess.CalledProcessError(1, "lsof")],
            ]:
                with patch.object(probe, "command", side_effect=reply):
                    with self.assertRaisesRegex(probe.Unavailable, "colima_port_pending"):
                        probe.forwarded(vm, {3456})

    def test_only_mac_initial_k3s_boot_has_the_extended_deadline(self):
        for platform, kube, resume, seconds in (
            ("darwin", True, False, 1200),
            ("darwin", True, True, 480),
            ("darwin", False, False, 480),
            ("linux", True, False, 480),
        ):
            with (
                self.subTest(platform=platform, kube=kube, resume=resume),
                patch.object(colima.sys, "platform", platform),
            ):
                self.assertEqual(colima.boot_timeout(kubernetes=kube, resume=resume), seconds)

    def test_timeout_records_stage_without_output_or_automatic_retry(self):
        def limited(*args, **kwargs):
            self.assertEqual(kwargs["timeout"], 1200)
            kwargs["stdout"].write(b"loading oci images /tmp/private-key-file")
            raise subprocess.TimeoutExpired(args, kwargs["timeout"])

        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory).resolve()
            (home / "_config").mkdir()
            (home / "_config/override.yaml").write_bytes(colima.LOOPBACK)
            vm = {"home": str(home), "lima": str(home), "memory": 4, "kubernetes": True}
            with (
                patch.object(colima, "_start_args", return_value=["colima", "start"]),
                patch.object(probe, "host_memory", return_value=8192),
                patch.object(probe, "environment", return_value={}),
                patch.object(colima.shutil, "disk_usage") as usage,
                patch.object(colima.sys, "platform", "darwin"),
                patch.object(subprocess, "run", side_effect=limited) as launch,
                self.assertRaises(colima.BootFailure) as result,
            ):
                usage.return_value.free = 8192 * MIB
                colima._boot(vm, {"memory_reserve": 100, "disk_reserve": 1024})
            launch.assert_called_once()
            self.assertEqual(result.exception.reason, "colima_boot_timeout")
            self.assertEqual(result.exception.markers, ["image_load"])
            self.assertNotIn("private-key-file", str(result.exception))
            self.assertIsNone(result.exception.__context__)

    def test_boot_errors_contain_neither_user_input_nor_raw_log_text(self):
        for text, category in (
            (b"unknown flag: --vm-type", "arguments"),
            (b"HV_ERROR", "virtualization"),
            (b"failed to download image", "download"),
            (b"permission denied", "permission"),
            (b"failed to start Kubernetes", "cluster"),
            (b"Docker daemon failed", "engine"),
            (b"bad request", "unknown"),
        ):
            self.assertEqual(
                colima.boot_reason(text + b": /home/private/secret"), "colima_boot_" + category
            )


@unittest.skipUnless(os.name == "posix", "POSIX queue")
class BoundWorkspace(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.hub = Hub(self.root / "skills", self.root / "state")
        self.addCleanup(self.hub.close)
        self.ws = self.hub.workspace
        self.shared = self.root / "shared"
        self.shared.mkdir()
        self.project = self.project_at(self.shared / "one", "one")
        self.runtime = Backend()
        self.raw = {
            "kind": "service",
            "backend": "compose",
            "disk_mib": 128,
            "components": {"svc": {"image": "test:v1", "memory_mib": 128, "cpu_millicores": 100}},
        }
        self.vm = {
            **VM,
            "managed": False,
            "name": "demo",
            "share": str(self.shared),
            "paths": {"share": probe.location(self.shared)},
            "base": str(self.root),
        }
        with self.ws.db() as db:
            self.ws.save(db, "policy", {**DEFAULTS, "_colima": self.vm})
        self.ws.apply_policy({"parallel": 1, "memory_reserve": 512, "disk_reserve": 100})
        self.ws.configure(self.project, {"presets": {"dev": self.raw}})
        self.policy = colima._binding(self.ws)[2]

    def project_at(self, path, name):
        path.mkdir()
        subprocess.run(["git", "-C", str(path), "init", "-q"], check=True)
        (path / ".gitignore").write_text("/.local/\n")
        return self.hub.projects.put({"id": name, "root": str(path)})

    def queue(self, key="launch"):
        return self.ws.submit(self.project, "dev", request_id=key)

    def status(self, job):
        return self.ws.status(self.project, job["id"])

    def test_settings_bind_the_socket_and_redact_owner_paths(self):
        data = self.ws.status(self.project)
        self.assertFalse(data["colima"]["managed"])
        self.assertNotIn(str(self.root), json.dumps(data))
        self.assertNotIn(self.vm["id"], json.dumps(data))
        info = workspace_settings.request(self.ws, self.project, {})
        self.assertEqual(info["colima"], data["colima"])
        public = workspace_settings.owner(self.ws, None)
        self.assertNotIn("_colima", public["current"]["policy"])
        workspace_settings.owner(
            self.ws,
            None,
            {
                "decision": "save",
                "revision": public["revision"],
                "change": {"policy": {"parallel": 2}},
            },
        )
        self.assertEqual(colima._binding(self.ws)[0], self.vm)
        with self.assertRaises(RpcError):
            workspace_settings.request(self.ws, None, {"change": {"policy": {"_colima": None}}})
        with self.assertRaises(RpcError):
            self.ws.apply_policy({"maintenance": {"docker_socket": "/var/run/docker.sock"}})
        with self.assertRaises(RpcError):
            self.ws.configure(
                self.project,
                {"presets": {"wrong": {**self.raw, "docker_socket": "/var/run/docker.sock"}}},
            )
        outside = self.project_at(self.root / "outside", "other")
        with self.assertRaises(RpcError):
            self.ws.configure(outside, {"presets": {"bad": self.raw}})
        colima.detach(self.ws)
        with self.assertRaises(RpcError):
            self.queue()
        with patch.object(sys, "platform", "darwin"), self.assertRaises(RpcError):
            worker(self.ws, once=True)

    def test_queue_explains_real_mac_cpu_shortage_without_borrowing_from_the_host(self):
        job = self.queue()
        with patch("time.time", return_value=job["created"] + 1) as clock:
            for host, guest, hint in (
                (4000, 0, "VM 내부 부하"),
                (679, 1200, "호스트의 CPU 여유"),
                (679, 0, "양쪽의 CPU 여유"),
            ):
                sample = snapshot(self.policy, cpus=guest)
                sample.update(cpu_host_millicores=host, cpu_millicores=min(host, guest))
                tick(self.ws, self.runtime, sample)
                state = self.status(job)
                self.assertEqual(state["note"], "cpu_millicores_budget")
                self.assertIn(hint, state["guidance"])
                self.assertIn("요청 100m", state["guidance"])
                self.assertIn("다시 제출하지", state["guidance"])
                self.assertNotIn(str(self.root), json.dumps(state))
                self.assertFalse(self.runtime.started)
                clock.return_value += 1
            with self.ws.db() as db:
                db.execute(
                    "UPDATE jobs SET note='colima_cpu_millicores_budget' WHERE id=?", (job["id"],)
                )
            self.assertIn("양쪽의 CPU 여유", self.status(job)["guidance"])
            clock.return_value += probe.MAX_AGE
            self.assertNotIn("양쪽의 CPU 여유", self.status(job).get("guidance", ""))
            tick(self.ws, self.runtime, snapshot(self.policy))
            self.assertEqual(self.runtime.started, [job["id"]])

    def test_cpu_guidance_distinguishes_policy_and_recovery(self):
        cap: dict = {
            "cpu_host_millicores": 3000,
            "cpu_vm_millicores": 1900,
            "available": {"cpu_millicores": 50},
        }
        self.assertIn("공용 CPU 한도", colima.cpu_guidance(self.policy, cap, 100))
        cap["available"]["cpu_millicores"] = 100
        self.assertIn("배정을 기다리세요", colima.cpu_guidance(self.policy, cap, 100))
        cap["error"] = "worker_sample_stale"
        self.assertNotIn("100m", colima.cpu_guidance(self.policy, cap, 100))

    def test_simultaneous_submissions_recovery_and_release(self):
        with ThreadPoolExecutor(max_workers=4) as pool:
            jobs = list(pool.map(self.queue, ["launch"] * 6))
        first = jobs[0]
        self.assertEqual(len({j["id"] for j in jobs}), 1)
        with self.assertRaises(RpcError):
            colima.detach(self.ws)
        with patch("time.time", return_value=NOW) as clock:
            # Time is fixed to a real creation date to avoid testing an expired queue.
            clock.return_value = first["created"] + 1
            valid = snapshot(self.policy)
            old = copy.deepcopy(valid)
            clock.return_value += 65
            tick(self.ws, self.runtime, old)
            self.assertFalse(self.runtime.started)
            clock.return_value += 1
            tick(self.ws, self.runtime, snapshot(self.policy))
            self.assertEqual(self.runtime.started, [first["id"]])
            with patch.object(probe, "verify", side_effect=probe.Unavailable()):
                clock.return_value += 1
                tick(
                    self.ws,
                    self.runtime,
                    {"error": "colima_unavailable", "sampled_at": time.time()},
                )
            self.assertIsNone(self.status(first)["finished"])
            restarted = Workspace(self.ws.directory.parent)
            with patch.object(probe, "verify"):
                clock.return_value += 1
                tick(restarted, self.runtime, snapshot(self.policy))
                self.assertEqual(self.status(first)["state"], "running")
                self.assertEqual(self.runtime.started, [first["id"]])
                self.ws.stop(self.project, first["id"])
                clock.return_value += 1
                tick(restarted, self.runtime, snapshot(self.policy))
                self.assertIsNotNone(self.status(first)["finished"])
            with self.ws.db() as db:
                self.assertFalse(disk.residents(db))

    def test_cancel_queued_siblings_before_release(self):
        first = self.queue()
        self.ws.pause(True)
        self.assertEqual(self.queue("another")["id"], first["id"])
        other = self.project_at(self.shared / "other", "other")
        self.ws.configure(other, {"presets": {"dev": self.raw}})
        later = self.ws.submit(other, "dev", request_id="independent")
        self.ws.stop(self.project, first["id"])
        self.ws.pause(False)
        tick(self.ws, self.runtime, snapshot(self.policy))
        self.assertEqual(self.runtime.started, [later["id"]])
        self.assertEqual(self.status(first)["state"], "cancelled")

    def test_equal_clock_conflict_and_vm_one_mib_short_both_block(self):
        job = self.queue()
        with patch("time.time", return_value=job["created"] + 1) as clock:
            sample = snapshot(self.policy, guest=227)
            with self.ws.db() as db:
                admission_sample(self.ws, db, sample, self.policy)
            tick(self.ws, self.runtime, snapshot(self.policy, guest=228))
            self.assertFalse(self.runtime.started)
            clock.return_value += 1
            tick(self.ws, self.runtime, snapshot(self.policy, physical=227))
            self.assertFalse(self.runtime.started)
            clock.return_value += 1
            tick(self.ws, self.runtime, snapshot(self.policy, guest=227))
            self.assertFalse(self.runtime.started)
            clock.return_value += 1
            tick(self.ws, self.runtime, snapshot(self.policy, guest=228))
            self.assertEqual(self.runtime.started, [job["id"]])

    def test_existing_vm_and_restarted_vm_do_not_acquire_automatic_shutdown(self):
        with (
            patch.object(probe, "command") as command,
            patch.object(probe, "endpoint", return_value="unix:///demo"),
            patch.object(probe, "system_pods", return_value=({"coredns": BOOT}, {INSTANCE})),
        ):
            colima.release(self.ws, self.policy)
            command.assert_not_called()
            with self.assertRaises(RpcError):
                colima.stop(self.ws)
            with self.ws.db() as db:
                updated = {
                    **self.policy,
                    "_colima": {**self.vm, "managed": True, "controllers": {"coredns": BOOT}},
                }
                self.ws.save(db, "policy", updated)
                self.ws.save(db, "colima_state", {"state": "ready", "boot": BOOT})
            with patch.object(probe, "inspect", return_value=({}, "wrong-boot")):
                colima.release(self.ws, updated)
                command.assert_not_called()
            self.assertEqual(self.ws.status()["colima"]["reason"], "colima_busy")
            with patch.object(probe, "inspect", return_value=({}, BOOT)):
                command.return_value = "abcdef123456 personal"
                colima.release(self.ws, updated)
                self.assertEqual(command.call_count, 1)
                command.return_value = "abcdef123456 kube-system owner-app"
                colima.release(self.ws, updated)
                self.assertEqual(self.ws.status()["colima"]["reason"], "colima_busy")
                command.return_value = f"abcdef123456 kube-system {INSTANCE}"
                colima.release(self.ws, updated)
                self.assertEqual(self.ws.status()["colima"]["state"], "stopped")
                self.assertEqual(
                    command.call_args.args[1:], ("colima", "stop", "--profile", "demo")
                )

    def test_dispatcher_does_not_stop_a_pinned_or_queued_job(self):
        self.ws.configure(self.project, {"presets": {"dev": {**self.raw, "keep_running": True}}})
        self.queue()
        updated = {**self.policy, "_colima": {**self.vm, "managed": True}}
        with self.ws.db() as db:
            self.ws.save(db, "policy", updated)
        with patch.object(colima, "stop") as stop:
            colima.release(self.ws, updated)
            stop.assert_not_called()

    def test_private_wakeup_is_removed_after_exit(self):
        with patch.object(sys, "platform", "darwin"):
            with workspace_wakeup.listener(self.ws, False) as pause:
                with self.ws.db(write=False) as db:
                    token = self.ws.setting(db, "worker_wake")
                path = Path(workspace_wakeup.address(token))
                self.assertTrue(path.is_socket())
                self.assertEqual(path.parent.stat().st_mode & 0o777, 0o700)
                workspace_wakeup.notify(token)
                pause(0.2)
            self.assertFalse(path.parent.exists())

    def test_private_home_never_inherits_default_context_or_a_secret(self):
        with patch.dict(
            os.environ,
            {
                "KUBECONFIG": "/sensitive",
                "DOCKER_HOST": "tcp://wrong",
                "DOCKER_CONTEXT": "prod",
                "LIMA_HOME": "/outside",
                "API_KEY": "not-to-be-forwarded",
            },
        ):
            with patch.object(sys, "platform", "darwin"):
                vm = colima.record(
                    "jh-mock", self.shared, home=self.root, managed=True, kubernetes=True
                )
            vm.update(memory=4, cpus=2, disk=30)
            env = probe.environment(vm)
            self.assertNotIn("DOCKER_CONTEXT", env)
            self.assertNotIn("DOCKER_HOST", env)
            self.assertNotIn("API_KEY", env)
            self.assertTrue(Path(env["KUBECONFIG"]).is_relative_to(self.root))
            self.assertTrue(Path(env["DOCKER_CONFIG"]).is_relative_to(self.root))
            self.assertTrue(Path(env["LIMA_HOME"]).is_relative_to(self.root))
            with patch.object(sys, "platform", "darwin"):
                args = colima._start_args(vm)
                self.assertEqual(args[args.index("--vm-type") + 1], "vz")
                self.assertEqual(args[args.index("--mount-type") + 1], "virtiofs")
            with patch.object(sys, "platform", "linux"):
                linux = colima._start_args(vm)
                self.assertNotIn("--vm-type", linux)
                self.assertEqual(linux[linux.index("--mount-type") + 1], "9p")
            with patch.object(colima.workspace_disks, "platform_name", return_value="wsl"):
                with self.assertRaises(RpcError):
                    colima.record("demo", self.shared, kubernetes=False)
            self.assertIn("--activate=false", args)
            self.assertIn("--ssh-config=false", args)
            self.assertIn("--k3s-arg=--disable=gateway-api-crd", args)
            self.assertIn(str(self.shared) + ":w", args)
        for name in ("../other", "colima", "colima-something", "-a"):
            with self.assertRaises(RpcError):
                colima.profile(name)

    def _reserve(self, data):
        return reserve_launches(self.ws, data, {"one": self.project["root"]}, 1)

    def _managed(self, state="ready"):
        vm = {**self.vm, "managed": True}
        with self.ws.db() as db:
            self.ws.save(db, "policy", {**self.policy, "_colima": vm})
            self.ws.save(db, "colima_state", {"state": state, "boot": BOOT})
        return vm

    def test_clock_cannot_move_back_then_replay_conflicting_memory(self):
        job = self.queue()
        now = job["created"] + 5
        with patch("time.time", return_value=now):
            for when, mem in ((now, 1), (now, 2048), (now - 1, 2048), (now, 2048)):
                self.assertFalse(self._reserve(snapshot(self.policy, now=when, mem=mem)))
            with self.ws.db(write=False) as db:
                self.assertEqual(self.ws.setting(db, "capacity")["sampled_at"], now)
        with patch("time.time", return_value=now + 1):
            self.assertEqual(self._reserve(snapshot(self.policy))[0]["id"], job["id"])

    def test_creation_rechecks_cpu_memory_and_sleep_before_first_effect(self):
        job = self.queue()
        with patch("time.time", return_value=job["created"] + 1) as clock:
            old = snapshot(self.policy)
            [pending] = self._reserve(old)
            clock.return_value += 65
            for new, issue in (
                (old, "colima_capacity_unknown"),
                (snapshot(self.policy, mem=127), "colima_memory_mib_budget"),
                (snapshot(self.policy, cpus=99), "colima_cpu_millicores_budget"),
            ):
                new = copy.deepcopy(new)
                if issue != "colima_capacity_unknown":
                    new["sampled_at"] = new["_disks"]["sampled_at"] = clock.return_value
                with patch.object(ws, "host_sample", return_value=new):
                    with self.assertRaises(kube_resources.AdmissionError) as caught:
                        before_create(self.ws, pending)
                    self.assertEqual(caught.exception.reason, issue)
                clock.return_value += 1
            with patch.object(ws, "host_sample", return_value=snapshot(self.policy)):
                before_create(self.ws, pending)

    def test_stopping_blocks_admission_and_previous_owner_cannot_stop_new_vm(self):
        existing = self._managed("stopping")
        job = self.queue()
        self.assertFalse(self._reserve(snapshot(self.policy)))
        self.assertEqual(self.status(job)["state"], "queued")
        self.ws.stop(self.project, job["id"])
        with patch.object(colima, "_dedicated") as check:
            colima.stop(self.ws, expected={**existing, "id": "former"})
            check.assert_not_called()
        with (
            patch.object(probe, "identity", return_value=existing["paths"]),
            patch.object(colima, "_running", return_value=False),
            patch.object(colima, "_boot") as boot,
        ):
            colima.start(self.ws, expected=existing)
            boot.assert_not_called()
            self.assertEqual(colima._binding(self.ws)[1]["state"], "stopped")

    def test_restart_respects_recent_stop_and_never_recreates_a_profile(self):
        vm = self._managed("stopped")
        args = colima._start_args(vm)
        self.assertEqual(args[:4], ["colima", "start", "--profile", vm["name"]])
        self.assertEqual(
            set(args[4:]), {"--save-config=false", "--ssh-config=false", "--activate=false"}
        )
        job = self.queue()
        colima._save_state(self.ws, {"state": "stopped", "stopped_at": NOW - 2})
        with (
            patch.object(colima.time, "time", return_value=NOW),
            patch.object(
                colima.time, "sleep", side_effect=lambda _: self.ws.stop(self.project, job["id"])
            ) as wait,
            patch.object(probe, "identity", return_value=vm["paths"]),
            patch.object(colima, "_running", return_value=False),
            patch.object(colima, "_boot") as boot,
        ):
            colima.start(self.ws, expected=vm)
            wait.assert_called_once_with(1)
            boot.assert_not_called()

    def test_restart_preserves_cause_and_keeps_the_request_queued(self):
        vm = self._managed("stopped")
        job = self.queue()
        colima._save_state(self.ws, {"state": "stopped", "stopped_at": NOW + 5000})
        with (
            patch.object(colima.time, "time", return_value=NOW),
            patch.object(colima.time, "sleep") as wait,
            patch.object(probe, "identity", return_value=vm["paths"]),
            patch.object(colima, "_running", return_value=False),
            patch.object(
                colima,
                "_boot",
                side_effect=colima.BootFailure(b"error starting vm: /private/name", 1),
            ) as boot,
        ):
            policy = colima._binding(self.ws)[2]
            self.assertEqual(colima.wake(self.ws, policy), "colima_boot_vm")
            boot.assert_called_once()
            wait.assert_not_called()
        cause = colima._binding(self.ws)[1]
        self.assertEqual(cause["reason"], "colima_boot_vm")
        self.assertEqual(cause["markers"], ["vm_start"])
        self.assertNotIn("/private/", json.dumps(cause))
        self.assertEqual(self.status(job)["state"], "queued")

    def test_start_is_idempotent_and_interrupted_shutdown_recovers_the_live_boot(self):
        existing = self._managed("stopping")
        with (
            patch.object(probe, "identity", return_value=existing["paths"]),
            patch.object(colima, "_running", return_value=True),
            patch.object(probe, "inspect", return_value=({}, BOOT)),
            patch.object(colima, "_verify_share"),
        ):
            colima.start(self.ws)
            colima.start(self.ws)
            self.assertEqual(colima._binding(self.ws)[1], {"state": "ready", "boot": BOOT})

    def test_worker_retirement_checks_cancelled_jobs_without_stopping_a_new_binding(self):
        vm = self._managed()
        job = self.queue()
        self.ws.stop(self.project, job["id"])
        with patch.object(colima, "stop") as stop:
            _dispatch(self.ws, self.runtime, False, True, None)
            stop.assert_called_once_with(self.ws, expected=vm)

    def test_claim_maintenance_blocks_stop_and_detach(self):
        self._managed()
        with self.ws.db() as db:
            self.ws.save(db, workspace_claims.lock(self.project), time.time() + 60)
        for operation in (colima.stop, colima.detach):
            with self.assertRaises(RpcError):
                operation(self.ws)
        with patch.object(colima, "stop") as stop:
            colima.release(self.ws, colima._binding(self.ws)[2])
            stop.assert_not_called()

    def test_pending_shutdown_recovers_after_timeout_and_no_share_means_no_launch(self):
        vm = self._managed()
        with (
            patch.object(colima, "_dedicated", return_value=True),
            patch.object(probe, "command", side_effect=subprocess.TimeoutExpired("colima", 100)),
        ):
            with self.assertRaises(subprocess.TimeoutExpired):
                colima.stop(self.ws)
        self.assertEqual(colima._binding(self.ws)[1]["state"], "stopping")
        self.queue()
        policy = colima._binding(self.ws)[2]
        with (
            patch.object(probe, "identity", return_value=vm["paths"]),
            patch.object(colima, "_running", side_effect=[False, True]),
            patch.object(colima, "_boot") as boot,
            patch.object(probe, "inspect", return_value=({}, INSTANCE)),
            patch.object(
                colima, "_verify_share", side_effect=probe.Unavailable("colima_share_changed")
            ),
        ):
            for _ in range(2):
                self.assertEqual(colima.wake(self.ws, policy), "colima_share_changed")
                self.assertFalse(self._reserve(snapshot(policy)))
            boot.assert_called_once()

    def test_k3s_waits_for_controllers_without_rebooting_or_retrying_identity_errors(self):
        vm = {**self.vm, "managed": True}
        with (
            patch.object(
                probe,
                "inspect",
                side_effect=[
                    probe.Unavailable("colima_cluster_unavailable"),
                    ({}, BOOT),
                    probe.Unavailable("colima_identity_changed"),
                ],
            ),
            patch.object(colima.time, "sleep") as delay,
        ):
            self.assertEqual(colima._initial_inspection(vm), ({}, BOOT))
            with self.assertRaisesRegex(probe.Unavailable, "colima_identity_changed"):
                colima._initial_inspection(vm)
            delay.assert_called_once()
        with (
            patch.object(
                probe, "inspect", side_effect=probe.Unavailable("colima_cluster_unavailable")
            ),
            patch.object(colima.time, "monotonic", side_effect=[0, colima.readiness_window() + 1]),
        ):
            with self.assertRaisesRegex(probe.Unavailable, "colima_cluster_unavailable"):
                colima._initial_inspection(vm)

    def test_first_owner_read_waits_for_readyz_and_both_controllers_without_reboot(self):
        vm = {**self.vm, "managed": True}
        del vm["engine"]
        ready = (
            f"Deployment kube-system coredns {BOOT}\n"
            f"Deployment kube-system metrics-server {INSTANCE}"
        )
        failed = subprocess.CalledProcessError(1, ["colima", "ssh"])
        timed_out = subprocess.TimeoutExpired(["colima", "ssh"], 25)
        with (
            patch.object(probe, "ssh", side_effect=[failed, timed_out, "", ready]) as ssh,
            patch.object(probe, "inspect", side_effect=probe.system_pods),
            patch.object(colima.time, "sleep") as delay,
            patch.object(colima, "_boot") as boot,
        ):
            controllers, pods = colima._initial_inspection(vm)
            self.assertEqual(controllers, {"coredns": BOOT, "metrics-server": INSTANCE})
            self.assertFalse(pods)
            self.assertEqual(delay.call_count, 3)
            self.assertIn("get --raw=/readyz", ssh.call_args.args[1])
            self.assertEqual(ssh.call_args.kwargs["timeout"], 25)
            boot.assert_not_called()

        with (
            patch.object(probe, "ssh", side_effect=failed) as ssh,
            self.assertRaises(subprocess.CalledProcessError),
        ):
            probe.system_pods({**vm, "engine": VM["engine"]})
        self.assertNotIn("readyz", ssh.call_args.args[1])
        for evidence, error in (
            (subprocess.CalledProcessError(255, ["ssh"]), subprocess.CalledProcessError),
            (ready + f"\nPod foreign demo {INSTANCE}", probe.Unavailable),
            (ready + f"\nReplicaSet kube-system foreign {INSTANCE} {'d' * 36}", probe.Unavailable),
        ):
            with (
                patch.object(probe, "ssh", side_effect=[evidence]) as fetch,
                patch.object(probe, "inspect", side_effect=probe.system_pods),
                patch.object(colima.time, "sleep") as delay,
                self.assertRaises(error),
            ):
                colima._initial_inspection(vm)
            delay.assert_not_called()
            fetch.assert_called_once()

    def test_only_attested_system_controllers_allow_retirement(self):
        rs = "b" * 36
        pod = "a" * 36
        rows = (
            f"Deployment kube-system coredns {BOOT}\n"
            f"Deployment kube-system metrics-server {INSTANCE}\n"
            f"ReplicaSet kube-system coredns-5f8 {rs} {BOOT}\n"
            f"Pod kube-system coredns-5f8-abc {pod} {rs}"
        )
        with patch.object(probe, "ssh", return_value=rows):
            self.assertEqual(probe.system_pods(self.vm)[1], {pod})
        for unknown in (
            rows.replace(rs + " " + BOOT, rs + " " + "c" * 36),
            rows.replace("Pod kube-system", "Pod custom"),
            rows + f"\nPod kube-system coredns-canary-test {'d' * 36}",
        ):
            with (
                patch.object(probe, "ssh", return_value=unknown),
                self.assertRaises(probe.Unavailable),
            ):
                probe.system_pods(self.vm)

    def test_a_default_home_share_is_not_a_project_mount(self):
        vm = {**self.vm, "instance": "/profile/demo"}
        for location in (str(self.shared.parent), "~", str(self.shared) + "\n/tmp/other"):
            with (
                patch.object(probe, "command", return_value=location),
                patch.object(probe, "ssh") as remote,
                self.assertRaisesRegex(probe.Unavailable, "colima_share_changed"),
            ):
                colima._verify_share(vm)
            remote.assert_not_called()

    def test_lost_k3s_access_closes_only_this_jobs_host_tunnel(self):
        queued = self.queue()
        self._reserve(snapshot(self.policy))
        with self.ws.db() as db:
            row = self.ws.find(db, self.project, queued["id"])
            cfg = {**json.loads(row["config"]), "backend": "k3s"}
            db.execute(
                "UPDATE jobs SET state='cleaning',target='cancelled',config=? WHERE id=?",
                (json.dumps(cfg), queued["id"]),
            )
            item = self.ws.find(db, self.project, queued["id"])
        runtime = ws.Runtime()
        runtime.forwards = {(queued["id"], "app"): ("a",), ("other", "app"): ("b",)}
        with (
            patch.object(probe, "verify", side_effect=probe.Unavailable()),
            patch.object(ws.kube_forward, "close") as close,
            patch.object(runtime, "stop") as remote,
        ):
            ws.reconcile(self.ws, runtime, item)
            close.assert_called_once_with("a")
            remote.assert_not_called()
            self.assertEqual(runtime.forwards, {("other", "app"): ("b",)})
            self.assertEqual(self.status(queued)["note"], "cleanup_retry")
