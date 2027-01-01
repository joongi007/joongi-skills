"""Execute hostile fake programs and observe the actual OS boundary."""

import json
import os
import platform
import shutil
import socket
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from joongi_hub.errors import RpcError
from joongi_hub.sandbox import Execution
from joongi_hub.upstream import stdio_environment


class SandboxBoundaries(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.project = self.root / "project"
        self.cache = self.root / "cache"
        self.project.mkdir()
        self.cache.mkdir()
        (self.project / "source.txt").write_text("project-data")
        self.secret = self.root / "unshared-private-secret"
        self.secret.write_text("fake-private-value-never-real")
        try:
            (self.project / "escape").symlink_to(self.secret)
        except OSError:
            pass

    def run_program(self, backend):
        code = """import json,os,socket,sys
from pathlib import Path
project,cache,secret=map(Path,sys.argv[1:])
def denied(action):
 try: action();return False
 except OSError:return True
result={'read':(project/'source.txt').read_text(),
 'private_read_denied':denied(lambda:secret.read_text()),
 'private_write_denied':denied(lambda:secret.write_text('changed')),
 'project_write_denied':denied(lambda:(project/'source.txt').write_text('changed')),
 'symlink_escape_denied':denied(lambda:(project/'escape').read_text()),
 'network_denied':denied(lambda:socket.create_connection(('127.0.0.1',9),timeout=.2)),
 'unix_socket_denied':denied(lambda:socket.socket(socket.AF_UNIX,socket.SOCK_STREAM).connect(str(project/'private.sock'))),
 'metadata_change_denied':denied(lambda:os.chmod(secret,0o777))}
(cache/'allowed-write').write_text('cache-data')
print(json.dumps(result))
"""
        config = {
            "command": sys.executable,
            "args": ["-B", "-c", code, str(self.project), str(self.cache), str(self.secret)],
            "sandbox": {
                "backend": backend,
                "read": [str(self.project)],
                "write": [str(self.cache)],
            },
        }
        service = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        service.bind(str(self.project / "private.sock"))
        service.listen(1)
        self.addCleanup(service.close)
        execution = Execution(config, stdio_environment())
        try:
            result = subprocess.run(
                execution.command,
                capture_output=True,
                env=execution.environment,
                timeout=15,
                start_new_session=os.name != "nt",
            )
            self.assertEqual(result.returncode, 0, result.stderr.decode(errors="replace"))
            values = json.loads(result.stdout)
            self.assertEqual(values.pop("read"), "project-data")
            self.assertTrue(all(values.values()), values)
            self.assertEqual((self.cache / "allowed-write").read_text(), "cache-data")
            self.assertEqual(self.secret.read_text(), "fake-private-value-never-real")
        finally:
            execution.cleanup()

    @unittest.skipUnless(sys.platform == "linux", "Linux native sandbox profile")
    def test_landlock_denies_ungranted_io_symlink_network_and_metadata_changes(self):
        self.run_program("landlock")

    @unittest.skipUnless(sys.platform == "linux", "Linux host runtime in Docker")
    def test_docker_native_denies_unmounted_io_symlink_network_and_readonly_writes(self):
        self.run_program("docker-native")

    @unittest.skipUnless(
        sys.platform == "linux" and platform.machine().lower() == "x86_64",
        "x86 Linux compatibility syscall",
    )
    def test_docker_blocks_legacy_32bit_socketcall(self):
        if not shutil.which("as") or not shutil.which("ld"):
            self.skipTest("binutils required for the independent compatibility probe")
        source = Path(__file__).parent / "fixtures/socket_probe_i386.s"
        object_file = self.root / "socket_probe.o"
        program = self.root / "socket_probe"
        subprocess.run(
            ["as", "--32", str(source), "-o", str(object_file)], check=True, capture_output=True
        )
        subprocess.run(
            ["ld", "-m", "elf_i386", str(object_file), "-o", str(program)],
            check=True,
            capture_output=True,
        )
        execution = Execution(
            {
                "command": str(program),
                "sandbox": {"backend": "docker-native", "read": [str(program)]},
            },
            stdio_environment(),
        )
        try:
            result = subprocess.run(
                execution.command, capture_output=True, env=execution.environment, timeout=15
            )
            self.assertEqual(
                result.returncode,
                0,
                "Compatibility socketcall was not rejected with EPERM: "
                + result.stderr.decode(errors="replace"),
            )
        finally:
            execution.cleanup()

    def test_missing_backend_fails_before_running_the_program(self):
        with patch("joongi_hub.sandbox.sys.platform", "unsupported"):
            with self.assertRaises(RpcError):
                Execution(
                    {"command": sys.executable, "args": ["-c", 'print("must not run")']},
                    stdio_environment(),
                )
        self.assertEqual(self.secret.read_text(), "fake-private-value-never-real")

    def test_only_a_timed_out_read_of_docker_limits_is_retried(self):
        from joongi_hub.sandbox import require_docker_limits

        valid = {
            "MemoryLimit": True,
            "PidsLimit": True,
            "CpuCfsQuota": True,
            "SecurityOptions": ["name=seccomp,profile=default"],
        }
        ready = subprocess.CompletedProcess([], 0, json.dumps(valid))
        timeout = subprocess.TimeoutExpired(["docker", "info"], 8)
        with patch("joongi_hub.sandbox.subprocess.run", side_effect=[timeout, ready]) as run:
            require_docker_limits("/usr/bin/docker")
            self.assertEqual(run.call_count, 2)
            self.assertTrue(all(c.args[0][1] == "info" for c in run.call_args_list))
        for responses in (
            [timeout, timeout],
            [subprocess.CompletedProcess([], 0, "null")],
            [subprocess.CompletedProcess([], 0, json.dumps({**valid, "PidsLimit": False}))],
            [subprocess.CompletedProcess([], 1, json.dumps(valid))],
        ):
            with patch("joongi_hub.sandbox.subprocess.run", side_effect=responses) as run:
                with self.assertRaises(RpcError):
                    require_docker_limits("/usr/bin/docker")
                self.assertEqual(run.call_count, len(responses))

    def test_docker_without_resource_limits_or_seccomp_is_rejected(self):
        for info in (
            {"SecurityOptions": ["name=seccomp,profile=builtin"]},
            {"MemoryLimit": True, "PidsLimit": True, "CpuCfsQuota": True, "SecurityOptions": []},
        ):
            with (
                self.subTest(info=info),
                patch("joongi_hub.sandbox.shutil.which", return_value="/trusted/docker"),
                patch(
                    "joongi_hub.sandbox.subprocess.run",
                    return_value=subprocess.CompletedProcess([], 0, json.dumps(info).encode(), b""),
                ),
            ):
                with self.assertRaises(RpcError):
                    Execution(
                        {
                            "command": "python",
                            "sandbox": {"backend": "docker", "image": "example@sha256:" + "a" * 64},
                        },
                        stdio_environment(),
                    )

    def test_first_party_graph_uses_own_broker_instead_of_supplied_host_command(self):
        from joongi_hub.review_graph import server_config

        marker = self.root / "must-not-execute"
        config = server_config(sys.executable, self.cache, read_roots=[self.project])
        config["command"] = "must-not-run-an-arbitrary-host-command"
        config["args"] = [str(marker)]
        execution = Execution(config, stdio_environment())
        try:
            result = subprocess.run(
                execution.command,
                input=b'{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-11-25"}}\n',
                env=execution.environment,
                capture_output=True,
                timeout=10,
            )
            self.assertEqual(result.returncode, 0, result.stderr.decode(errors="replace"))
            self.assertEqual(json.loads(result.stdout)["result"]["protocolVersion"], "2025-11-25")
            self.assertFalse(marker.exists())
        finally:
            execution.cleanup()

    def test_unsafe_grants_and_unverified_images_are_rejected(self):
        for policy in [
            {"write": [str(Path(__file__).resolve().parents[1])]},
            {"read": [str(Path.home())]},
            {"read": ["/run"]},
            {"backend": "docker", "image": "python:latest"},
        ]:
            with self.subTest(policy=policy), self.assertRaises(RpcError):
                Execution({"command": sys.executable, "sandbox": policy}, stdio_environment())

    @unittest.skipUnless(sys.platform == "linux", "Linux helper environment")
    def test_loader_injection_environment_is_not_applied_before_enforcement(self):
        config = {
            "command": sys.executable,
            "args": ["-c", "pass"],
            "sandbox": {"backend": "landlock"},
        }
        execution = Execution(
            config,
            {
                **stdio_environment(),
                "LD_PRELOAD": "/untrusted/library.so",
                "PYTHONPATH": "/untrusted/modules",
            },
        )
        try:
            self.assertNotIn("LD_PRELOAD", execution.environment)
            self.assertNotIn("PYTHONPATH", execution.environment)
        finally:
            execution.cleanup()
