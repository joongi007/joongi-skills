"""Read-only native disk smoke test and synthetic filesystem and WSL counters."""

import json
import subprocess
import sys
import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from joongi_hub import workspace_disks as disks
from joongi_hub import workspace_modules
from joongi_hub import workspace_runtime as runtime
from joongi_hub.workspace import Workspace

MIB = 1024**2
HUB = Path("/private/state")
ROOT = Path("/")
ARCHIVE = Path("/private/archive")


def volume(drive, free, serial="synthetic-serial"):
    return {"id": drive, "serial": serial, "free_bytes": free, "total_bytes": 500 * MIB}


def by_role(sample, role):
    (device,) = [d for d in sample["devices"] if role in d["roles"]]
    return device


@unittest.skipIf(disks.platform_name() == "wsl", "WSL host counters are tested with fixtures")
class NativeDiskSample(unittest.TestCase):
    def test_capacity_uses_local_filesystem_without_starting_work(self):
        platform = {"linux": "linux", "darwin": "macos", "win32": "windows"}
        with (
            tempfile.TemporaryDirectory() as directory,
            patch.object(runtime, "run", side_effect=AssertionError),
            patch.object(disks, "_windows_query", side_effect=AssertionError),
        ):
            workspace = Workspace(directory)
            report = workspace_modules.invoke(
                workspace, None, workspace_modules.CAPACITY, {"storage": {}}
            )
            self.assertFalse(workspace.path.exists())
        self.assertEqual(report["platform"], platform.get(sys.platform, "other"))
        self.assertNotIn("wsl", report)
        self.assertEqual(report["execution"], "not_started")
        (device,) = report["devices"]
        self.assertEqual(device["roles"], ["hub"])
        self.assertNotIn("id", device)
        self.assertGreaterEqual(device["free_mib"], 0)
        headroom = max(0, device["free_mib"] - report["protected_free_mib"])
        self.assertEqual(report["available_mib"], min(headroom, report["shared_limit_mib"]))


class DiskSamples(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.policy = {"storage_paths": [], "windows_drives": [], "gpu_slots": 0}
        self.kernel = SimpleNamespace(release="microsoft-standard-WSL2")
        self.system = SimpleNamespace(platform="linux")
        stack.enter_context(patch.object(disks, "sys", self.system))
        self.distribution = "Test 'Distro' π"
        os = SimpleNamespace(
            environ={"WSL_DISTRO_NAME": self.distribution}, uname=Mock(return_value=self.kernel)
        )
        stack.enter_context(patch.object(disks, "os", os))
        stack.enter_context(patch.object(disks, "time", SimpleNamespace(time=lambda: 100)))
        stack.enter_context(
            patch.object(
                runtime, "os", SimpleNamespace(cpu_count=lambda: 8, getloadavg=lambda: [0])
            )
        )
        self.memory = stack.enter_context(
            patch.object(runtime.workspace_metrics, "host_memory", return_value=(102, 8192, {}))
        )
        self.paths = {ROOT: (1, 1), HUB: (1, 2), ARCHIVE: (2, 3), Path("D:\\"): (3, 4)}
        self.location = stack.enter_context(
            patch.object(disks, "_location", side_effect=self.paths.__getitem__)
        )
        self.usage = stack.enter_context(patch.object(disks.shutil, "disk_usage"))
        self.usage.return_value = SimpleNamespace(free=100 * MIB, used=30 * MIB + 1)
        self.runner = stack.enter_context(patch.object(runtime, "run"))
        self.runner.side_effect = AssertionError("Unexpected command")

    def windows(self, *volumes, vhd=None, **overrides):
        result = {
            "disks": list(volumes),
            "vhd": vhd,
            "memory_mib": 6000,
            "cpu_millicores": 3100,
            **overrides,
        }
        self.runner.side_effect = None
        self.runner.return_value = json.dumps(result)

    def test_native_platforms_only_measure_selected_local_filesystems(self):
        self.policy.update(storage_paths=[str(ARCHIVE)], windows_drives=["D:"])
        for name, expected in (
            ("linux", "linux"),
            ("win32", "windows"),
            ("darwin", "macos"),
            ("freebsd", "other"),
        ):
            with self.subTest(platform=name):
                self.system.platform = name
                self.kernel.release = "linux" if name == "linux" else "microsoft"
                self.usage.reset_mock()
                snapshot = disks.probe(HUB, self.policy)
                self.assertEqual(snapshot["platform"], expected)
                self.assertIsNone(snapshot["wsl_vhd_mib"])
                self.assertEqual(len(snapshot["devices"]), 3 if name == "win32" else 2)
                self.assertEqual(by_role(snapshot, "storage")["used_mib"], 31)
                paths = [HUB, ARCHIVE] + ([Path("D:\\")] if name == "win32" else [])
                self.assertEqual([call.args[0] for call in self.usage.call_args_list], paths)
        self.runner.assert_not_called()
        self.memory.assert_not_called()

    def test_same_device_never_adds_aliases_or_rounds_up_free_bytes(self):
        self.kernel.release = "linux"
        self.paths[ARCHIVE] = (1, 3)
        self.policy["storage_paths"] = [str(ARCHIVE)]
        self.usage.side_effect = [
            SimpleNamespace(free=100 * MIB, used=10 * MIB),
            SimpleNamespace(free=91 * MIB - 1, used=19 * MIB + 1),
        ]
        result = runtime.host_sample(HUB, self.policy)
        self.assertEqual(result["disk_mib"], 90)
        (device,) = result["_disks"]["devices"]
        self.assertEqual(device["roles"], ["hub", "storage"])
        self.assertEqual(device["used_mib"], 20)
        self.assertNotIn("private", json.dumps(result))

    def test_local_measurement_failure_or_path_replacement_blocks_probe(self):
        self.kernel.release = "linux"
        self.usage.side_effect = OSError("unavailable")
        with self.assertRaises(OSError):
            disks.probe(HUB, self.policy)
        self.usage.side_effect = None
        for after in ((2, 2), (1, 3)):
            self.location.side_effect = [(1, 2), after]
            with self.assertRaises(ValueError):
                disks.probe(HUB, self.policy)

    def test_sample_binds_disk_policy_without_publishing_raw_settings(self):
        self.kernel.release = "linux"
        first = runtime.host_sample(HUB, self.policy)
        self.policy["storage_paths"] = [str(ARCHIVE)]
        second = runtime.host_sample(HUB, self.policy)
        self.assertNotEqual(first["_disk_policy"], second["_disk_policy"])
        self.assertNotIn("archive", json.dumps(second))
        self.policy["disk_reserve"] = 4096
        third = runtime.host_sample(HUB, self.policy)
        self.assertNotEqual(second["_disk_policy"], third["_disk_policy"])

    def test_wsl_existing_and_registered_drives_measured_once_with_cpu_and_memory(self):
        self.policy.update(windows_drives=["D:", "D:"], storage_paths=[str(ARCHIVE)])
        self.windows(
            volume("C:", 13 * MIB - 1),
            volume("D:", 50 * MIB),
            vhd={"drive": "C:", "length": 32 * MIB + 1},
        )
        result = runtime.host_sample(HUB, self.policy)
        self.assertEqual(result["disk_mib"], 12)
        self.assertEqual(result["memory_mib"], 6000)
        self.assertEqual(result["cpu_millicores"], 3100)
        self.assertEqual(result["gpu"], "unknown")
        self.assertEqual(result["sampled_at"], 102)
        snapshot = result["_disks"]
        self.assertEqual(snapshot["sampled_at"], 100)
        self.assertEqual(snapshot["platform"], "wsl")
        self.assertEqual(snapshot["wsl_vhd_mib"], 33)
        self.assertEqual(len(snapshot["devices"]), 4)
        self.assertEqual(by_role(snapshot, "wsl_root")["used_mib"], 31)
        self.assertEqual(by_role(snapshot, "wsl_host")["used_mib"], 488)
        self.assertEqual(by_role(snapshot, "windows")["free_mib"], 50)
        for private in ("C:", "D:", self.distribution, "synthetic-serial", "private"):
            self.assertNotIn(private, json.dumps(result, ensure_ascii=False))
        self.runner.assert_called_once()
        command = self.runner.call_args.args[0][-1]
        self.assertIn("Win32_OperatingSystem", command)
        self.assertIn("Win32_Processor", command)
        self.assertIn("Win32_LogicalDisk", command)
        self.assertIn("DistributionName", command)
        self.assertIn("Get-Item -LiteralPath", command)
        self.assertIn("ReparsePoint", command)
        self.assertNotIn(self.distribution, command)
        for forbidden in ("nvidia-smi", "nvml", "gpuengine", "wsl.exe", "get-content"):
            self.assertNotIn(forbidden, command.lower())

    def test_wsl_disk_recheck_works_without_cpu_or_memory_and_tracks_identity(self):
        self.policy["windows_drives"] = ["C:"]
        vhd = {"drive": "C:", "length": 32 * MIB}
        self.windows(volume("C:", 3 * MIB), vhd=vhd, memory_mib=None, cpu_millicores=None)
        snapshot = disks.probe(HUB, self.policy)
        self.assertEqual(len(snapshot["devices"]), 2)
        host = by_role(snapshot, "wsl_host")
        self.assertEqual(host["roles"], ["windows", "wsl_host"])
        self.assertEqual(snapshot["wsl_vhd_mib"], 32)
        command = self.runner.call_args.args[0][-1]
        for excluded in ("Win32_OperatingSystem", "Win32_Processor", "GPUEngine"):
            self.assertNotIn(excluded, command)
        self.memory.assert_not_called()
        self.windows(volume("C:", 2 * MIB), vhd=vhd)
        same = by_role(disks.probe(HUB, self.policy), "wsl_host")
        self.assertEqual(same["id"], host["id"])
        self.windows(volume("C:", 2 * MIB, serial="replacement"), vhd=vhd)
        changed = by_role(disks.probe(HUB, self.policy), "wsl_host")
        self.assertNotEqual(changed["id"], host["id"])

    def test_auto_detection_and_explicit_fallback_are_independent(self):
        self.windows(volume("D:", MIB), vhd={"drive": "D:", "length": MIB})
        self.assertEqual(runtime.host_sample(HUB, self.policy)["disk_mib"], 1)
        self.windows(volume("D:", MIB))
        self.assertEqual(runtime.host_sample(HUB, self.policy)["error"], "windows_capacity_unknown")
        self.policy["windows_drives"] = ["D:"]
        explicit = disks.probe(HUB, self.policy)
        self.assertIsNone(explicit["wsl_vhd_mib"])
        self.assertEqual(by_role(explicit, "windows")["roles"], ["windows"])
        self.windows({"id": "D:", "free_mib": 7})
        self.assertEqual(runtime.host_sample(HUB, self.policy)["disk_mib"], 7)
        self.windows(volume("D:", MIB), vhd={"drive": "C:", "length": MIB})
        with self.assertRaises(disks.WindowsCapacityError):
            disks.probe(HUB, self.policy)
        self.windows(volume("C:", MIB), vhd={"drive": "C:", "length": MIB})
        with self.assertRaises(disks.WindowsCapacityError):
            disks.probe(HUB, self.policy)

    def test_unknown_vhd_length_is_not_a_zero_size(self):
        for invalid in (None, -1, "12", False, 0, 1.5):
            self.windows(volume("D:", 0), vhd={"drive": "D:", "length": invalid})
            snapshot = disks.probe(HUB, self.policy)
            self.assertIsNone(snapshot["wsl_vhd_mib"])
            self.assertEqual(by_role(snapshot, "wsl_host")["free_mib"], 0)

    def test_invalid_or_missing_windows_measurements_never_grant_capacity(self):
        self.policy["windows_drives"] = ["D:"]
        good = volume("D:", MIB)
        cases = [
            [good, good],
            [{**good, "id": None}],
            [{**good, "serial": None}],
            [{k: v for k, v in good.items() if k != "serial"}],
            [{**good, "total_bytes": 1}],
            *[[volume("D:", value)] for value in (None, True, -1, "1", 1.5, 2**64)],
        ]
        for rows in cases:
            with self.subTest(rows=rows):
                self.windows(*rows)
                result = runtime.host_sample(HUB, self.policy)
                self.assertEqual(result["error"], "windows_capacity_unknown")
                self.assertNotIn("disk_mib", result)
                self.assertNotIn("_disks", result)
        self.runner.side_effect = subprocess.TimeoutExpired("fixture", 8)
        with self.assertRaises(disks.WindowsCapacityError):
            disks.probe(HUB, self.policy)
