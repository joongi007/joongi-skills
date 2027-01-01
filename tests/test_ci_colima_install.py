"""Exercise CI provisioning without contacting a registry, a hypervisor or a container runtime."""

import hashlib
import io
import json
import os
import subprocess
import sys
import tarfile
import tempfile
import unittest
from contextlib import ExitStack, redirect_stdout
from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock, call, mock_open, patch

from scripts import ci_colima_install as ci


def archive(*paths: str, symlink: str = "") -> bytes:
    data = io.BytesIO()
    with tarfile.open(fileobj=data, mode="w:gz") as output:
        for path in paths:
            entry = tarfile.TarInfo(path)
            if path == symlink:
                entry.type = tarfile.SYMTYPE
                entry.linkname = "../outside"
            else:
                entry.size = 4
            output.addfile(entry, io.BytesIO(b"test"))
    return data.getvalue()


class ColimaInstaller(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.root = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        self.prefix = self.root / "joongi-tools"
        env = {
            "GITHUB_ACTIONS": "true",
            "RUNNER_ENVIRONMENT": "github-hosted",
            "RUNNER_ARCH": "X64",
            "RUNNER_OS": "Linux",
            "RUNNER_TEMP": str(self.root),
            "ImageOS": "ubuntu24",
            "ImageVersion": "20261129.29.1",
            "DOCKER_HOST": "private-credential",
            "KUBECONFIG": "private-credential",
        }
        stack.enter_context(patch.dict(os.environ, env, clear=True))
        stack.enter_context(patch.object(ci.platform, "machine", return_value="x86_64"))
        self.system = stack.enter_context(patch.object(ci.platform, "system", return_value="Linux"))
        self.kvm = Mock()
        self.kvm.ioctl.return_value = 12
        stack.enter_context(patch.dict(sys.modules, {"fcntl": self.kvm}))
        self.device = stack.enter_context(patch.object(ci, "open", mock_open(), create=True))
        self.which = stack.enter_context(patch.object(ci.shutil, "which", return_value="present"))
        self.run_command = stack.enter_context(patch.object(ci.subprocess, "run"))
        self.sleep = stack.enter_context(patch.object(ci.time, "sleep"))
        self.run_command.side_effect = self.command
        self.data = {
            "colima": b"colima",
            "lima": archive(
                "./bin/lima",
                "./bin/limactl",
                "./share/lima/lima-guestagent.Linux-x86_64.gz",
                "./share/lima/templates/default.yaml",
            ),
            "docker": archive("bin/docker", "doc/LICENSE"),
            "compose": b"compose",
            "kubectl": b"kubectl",
        }
        self.versions = {
            "colima": b"colima version v0.10.3",
            "limactl": b"v2.3.2",
            "docker": b"Docker version 29.10.2, build abcdef1",
            "compose": b"5.8.1",
            "kubectl": b'{"clientVersion":{"gitVersion":"v1.37.4"}}',
        }
        fixtures = []
        for release in ci.RELEASES:
            digest = hashlib.sha256(self.data[release.name]).hexdigest()
            fixtures.append(replace(release, linux=digest, darwin=digest))
        stack.enter_context(patch.object(ci, "RELEASES", fixtures))

    def mac(self):
        self.system.return_value = "Darwin"
        os.environ.update(RUNNER_OS="macOS", ImageOS="macos26", ImageVersion="20261215.0952.1")

    def command(self, argv, **kwargs):
        self.assertGreater(kwargs["timeout"], 0)
        self.assertTrue(kwargs["capture_output"])
        if argv[0] == "/usr/bin/curl":
            self.assertEqual(argv[argv.index("--proto-redir") + 1], "=https")
            target = Path(argv[argv.index("--output") + 1])
            target.write_bytes(self.data[target.name])
            output = b"200"
        elif argv[0] == "/usr/bin/swift":
            self.assertIn("VZVirtualMachine.isSupported", argv[-1])
            output = b"true"
        else:
            tool = Path(argv[0]).name
            env = kwargs["env"]
            self.assertEqual(env["DOCKER_HOST"], f"unix://{env['HOME']}/unavailable.sock")
            self.assertNotIn("KUBECONFIG", env)
            self.assertTrue(Path(env["HOME"]).is_relative_to(self.root))
            if argv[1] == "compose":
                self.assertEqual(argv[1:], ["compose", "version", "--short"])
                plugin = Path(env["DOCKER_CONFIG"]) / "cli-plugins/docker-compose"
                self.assertEqual(plugin.read_bytes(), b"compose")
                tool = "compose"
            if tool == "kubectl":
                self.assertIn("--client", argv)
            output = self.versions[tool]
            if tool == "limactl":
                self.assertEqual(argv[1:], ["info"])
                guest = Path(argv[0]).parents[1] / "share/lima/lima-guestagent.Linux-x86_64.gz"
                output = json.dumps(
                    {
                        "version": output.decode(),
                        "hostOS": self.system.return_value.lower(),
                        "hostArch": "x86_64",
                        "defaultTemplate": {"vmType": "default"},
                        "vmTypes": ["vz"] if self.system.return_value == "Darwin" else ["qemu"],
                        "guestAgents": {"x86_64": {"location": str(guest)}},
                    }
                ).encode()
        return subprocess.CompletedProcess(argv, 0, output, b"private-credential")

    def invoke(self, expected: int, *args: str):
        output = io.StringIO()
        with redirect_stdout(output):
            code = ci.main(["--prefix", str(self.prefix), *args])
        log = output.getvalue()
        self.assertNotIn("private-credential", log)
        self.assertNotIn(str(self.root), log)
        self.assertEqual(code, expected, log)
        events = [json.loads(line) for line in log.splitlines()]
        self.assertEqual(events[-1]["exit_code"], code)
        return events

    def test_linux_install_verifies_all_five_clients_before_publishing(self):
        events = self.invoke(0)
        self.assertEqual(self.kvm.ioctl.call_args.args[1], 0xAE00)
        self.assertEqual(events[0]["image"], "ubuntu24")
        self.assertGreater(events[0]["available_bytes"], 0)
        self.assertEqual(events[1]["hypervisor"], "kvm")
        self.assertEqual({e["tool"] for e in events if e["event"] == "verified"}, set(self.data))
        self.assertEqual(list(self.root.iterdir()), [self.prefix])
        for name in (
            "bin/colima",
            "bin/lima",
            "bin/limactl",
            "bin/docker",
            "bin/kubectl",
            "docker/cli-plugins/docker-compose",
            "share/lima/lima-guestagent.Linux-x86_64.gz",
            "share/lima/templates/default.yaml",
        ):
            self.assertTrue((self.prefix / name).is_file(), name)
        self.assertFalse((self.prefix / "doc/LICENSE").exists())

    def test_mac_vz_uses_native_intel_releases_without_qemu(self):
        self.mac()
        events = self.invoke(0)
        self.assertEqual(events[1]["hypervisor"], "vz")
        self.device.assert_not_called()
        self.which.assert_not_called()
        urls = [c.args[0][-1] for c in self.run_command.call_args_list if "--output" in c.args[0]]
        self.assertEqual(len(urls), 5)
        for fragment, url in zip(
            ["Darwin-x86_64", "Darwin-x86_64", "/mac/static/", "darwin-x86_64", "darwin/amd64"],
            urls,
            strict=True,
        ):
            self.assertIn(fragment, url)

    def test_unsupported_hardware_or_permissions_never_start_downloads(self):
        self.kvm.ioctl.return_value = 11
        self.assertEqual(self.invoke(78)[-1]["reason"], "kvm-api")
        self.device.side_effect = PermissionError("private-credential")
        self.assertEqual(self.invoke(78)[-1]["reason"], "kvm-permission")
        self.device.side_effect = FileNotFoundError()
        self.assertEqual(self.invoke(78)[-1]["reason"], "kvm-unavailable")
        self.run_command.assert_not_called()
        self.mac()
        self.run_command.side_effect = [subprocess.CompletedProcess([], 0, b"false")]
        self.assertEqual(self.invoke(78)[-1]["reason"], "vz-unavailable")
        self.assertEqual(self.run_command.call_count, 1)
        self.assertFalse(self.prefix.exists())

    def test_preflight_can_precede_qemu_install(self):
        self.which.return_value = None
        self.assertEqual(self.invoke(0, "--preflight")[-1]["event"], "preflight-passed")
        self.assertEqual(self.invoke(78)[-1]["reason"], "qemu-required")
        self.run_command.assert_not_called()
        self.assertFalse(self.prefix.exists())

    def test_rejects_wrong_runner_image_and_unsafe_destinations_before_probe(self):
        for field, value in (
            ("GITHUB_ACTIONS", "false"),
            ("RUNNER_ENVIRONMENT", "self-hosted"),
            ("RUNNER_ARCH", "ARM64"),
            ("RUNNER_OS", "macOS"),
            ("ImageOS", "macos26"),
            ("ImageVersion", "private-credential"),
            ("RUNNER_TEMP", str(self.root / "different")),
        ):
            with self.subTest(field=field), patch.dict(os.environ, {field: value}):
                self.assertEqual(self.invoke(78)[-1]["event"], "unverified")
        self.prefix.mkdir()
        marker = self.prefix / "keep"
        marker.write_bytes(b"owned")
        self.assertEqual(self.invoke(78)[-1]["reason"], "fresh-prefix-required")
        self.assertEqual(marker.read_bytes(), b"owned")
        self.device.assert_not_called()
        self.run_command.assert_not_called()

    def test_transient_failures_retry_only_the_current_transfer(self):
        attempts = iter([28, 22, 0])

        def fail_twice(argv, **kwargs):
            if argv[-1].endswith("/kubectl") and (code := next(attempts)):
                return subprocess.CompletedProcess(argv, code, b"503", b"private-credential")
            return self.command(argv, **kwargs)

        self.run_command.side_effect = fail_twice
        events = self.invoke(0)
        self.assertEqual(self.sleep.call_args_list, [call(2), call(4)])
        self.assertEqual(
            [e["tool"] for e in events if e["event"] == "transfer-failed"], ["kubectl"] * 2
        )
        self.assertEqual(sum("--output" in c.args[0] for c in self.run_command.call_args_list), 7)

    def test_retry_limits_http_tls_errors_and_deadline(self):
        for code, status, expected in ((7, b"000", 3), (22, b"404", 1), (60, b"", 1)):
            with self.subTest(code=code):
                self.run_command.reset_mock()
                self.run_command.side_effect = None
                self.run_command.return_value = subprocess.CompletedProcess([], code, status)
                self.assertEqual(self.invoke(1)[-1]["reason"], "colima-download")
                self.assertEqual(self.run_command.call_count, expected)
                self.assertEqual(list(self.root.iterdir()), [])
        self.run_command.side_effect = subprocess.TimeoutExpired(["private-credential"], 90)
        with patch.object(ci.time, "monotonic", side_effect=[0, 1, 299]):
            self.assertEqual(self.invoke(1)[-1]["reason"], "colima-deadline")

    def test_bad_digest_stops_before_extraction_or_retry(self):
        self.data["lima"] = b"untrusted tar"
        self.assertEqual(self.invoke(1)[-1]["reason"], "lima-sha256")
        self.assertEqual(self.run_command.call_count, 2)
        self.sleep.assert_not_called()
        self.assertEqual(list(self.root.iterdir()), [])

    def test_partial_transfer_is_discarded_and_retry_is_still_verified(self):
        def interrupted(argv, **kwargs):
            target = Path(argv[argv.index("--output") + 1])
            if self.run_command.call_count == 1:
                target.write_bytes(b"partial")
                return subprocess.CompletedProcess(argv, 18, b"200")
            self.assertFalse(target.exists())
            self.data["colima"] = b"corrupt replacement"
            return self.command(argv, **kwargs)

        self.run_command.side_effect = interrupted
        self.assertEqual(self.invoke(1)[-1]["reason"], "colima-sha256")
        self.assertEqual(self.run_command.call_count, 2)
        self.sleep.assert_called_once_with(2)
        self.assertEqual(list(self.root.iterdir()), [])

    def test_bad_client_version_rolls_back_without_logging_command_output(self):
        self.versions["compose"] = b"5.8.10 private-credential"
        self.assertEqual(self.invoke(1)[-1]["reason"], "compose-version")
        self.assertEqual(list(self.root.iterdir()), [])

    def test_lima_missing_native_driver_stops_before_publication(self):
        self.mac()

        def missing_vz(argv, **kwargs):
            result = self.command(argv, **kwargs)
            if argv[-1] == "info":
                result.stdout = result.stdout.replace(b'"vz"', b'"qemu"')
            return result

        self.run_command.side_effect = missing_vz
        self.assertEqual(self.invoke(1)[-1]["reason"], "lima-runtime")
        self.assertEqual(list(self.root.iterdir()), [])

    def test_lima_archive_requires_guest_agent_and_rejects_unsafe_members(self):
        for data in (
            archive("bin/lima", "bin/limactl"),
            archive("bin/limactl", symlink="bin/limactl"),
            archive("share/lima/../../../outside"),
        ):
            with tempfile.TemporaryDirectory(dir=self.root) as folder:
                source = Path(folder) / "lima.tar.gz"
                source.write_bytes(data)
                with self.assertRaisesRegex(ci.InstallFailure, "lima-archive"):
                    ci.unpack("lima", source, Path(folder) / "stage")
                self.assertFalse((Path(folder) / "outside").exists())


class ReleasePins(unittest.TestCase):
    def test_release_urls_and_independent_sha256_per_platform(self):
        digests = set()
        for release in ci.RELEASES:
            for system in ("Linux", "Darwin"):
                url, digest = release.source(system)
                self.assertTrue(url.startswith("https://"))
                self.assertIn(release.version, url)
                self.assertNotIn("latest", url)
                self.assertRegex(digest, r"^[0-9a-f]{64}$")
                digests.add(digest)
        self.assertEqual(len(digests), 10)
