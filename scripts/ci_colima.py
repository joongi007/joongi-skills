"""Run only on disposable GitHub VMs. Never include subprocess output in diagnostics."""

import hashlib
import json
import os
import platform
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import traceback
from datetime import datetime
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
CASES = ("compose", "k3s", "mixed", "control")
CASE_SECONDS = 480 if sys.platform == "darwin" else 360
STAGES = (
    "boot",
    "measurement",
    "image",
    "cluster",
    *CASES,
    "remaining",
    "idle",
    "resume",
    "contexts",
    "cleanup",
)
RUNTIME_FILES = (
    "joongi_hub/colima",
    "joongi_hub/workspace",
    "joongi_hub/kube",
    "joongi_hub/compose",
    "joongi_hub/worktrees",
    "joongi_hub/static/project-workspace",
    "scripts/ci_colima",
    "tests/fixtures/colima",
    "tests/fixtures/k3s",
    "tests/fixtures/workloads",
    "tests/test_colima",
    "tests/test_ci_colima",
    "tests/test_workspace_colima",
    "tests/test_workspace_live",
    ".github/workflows/colima.yml",
)


def relevant(paths):
    return any(path.startswith(RUNTIME_FILES) for path in paths)


def scope():
    base, head = os.environ["PR_BASE"], os.environ["PR_HEAD"]
    if not all(re.fullmatch("[0-9a-f]{40}", sha) for sha in (base, head)):
        raise ValueError("Invalid PR revision")
    changes = subprocess.check_output(
        [
            "git",
            "diff",
            "--no-ext-diff",
            "--no-renames",
            "--name-only",
            "-z",
            f"{base}...{head}",
            "--",
        ],
        stderr=subprocess.DEVNULL,
    )
    print("colima=" + str(relevant(os.fsdecode(changes).split("\0"))).lower())


def hosted():
    if not (
        os.getenv("RUNNER_ENVIRONMENT") == "github-hosted"
        and os.getenv("GITHUB_ACTIONS") == "true"
        and (sys.platform, os.getenv("RUNNER_OS")) in (("darwin", "macOS"), ("linux", "Linux"))
        and os.getenv("RUNNER_ARCH") == "X64"
        and platform.machine() == "x86_64"
    ):
        raise RuntimeError("Requires an ephemeral GitHub-hosted runner")
    root = Path(os.environ["RUNNER_TEMP"]).resolve(strict=True)
    if not root.is_dir() or root == root.parent:
        raise ValueError("Missing temporary directory")
    return root


def runner_evidence(job, current_sha, *, github_unassigned=False, attempt=1):
    """Only an external observer can confirm that a job was never assigned a runner."""
    result: dict[str, Any] = {"assignment": "unknown", "retry_eligible": False}
    if job.get("conclusion") == "cancelled":
        result["assignment"] = "cancelled"
    elif (
        job.get("runner_name") or job.get("runner_id") or job.get("steps") or job.get("started_at")
    ):
        result["assignment"] = "assigned"
        try:
            created, started = (
                datetime.fromisoformat(job[k].replace("Z", "+00:00"))
                for k in ("created_at", "started_at")
            )
            if started >= created:
                result["runner_wait_seconds"] = int((started - created).total_seconds())
        except (ValueError, KeyError, TypeError, AttributeError):
            pass
    elif (
        github_unassigned is True
        and {"runner_name", "runner_id", "started_at"} <= job.keys()
        and job.get("status") == "completed"
        and job.get("conclusion") in ("failure", "timed_out")
        and job.get("steps") == []
        and job.get("runner_id") in (None, 0)
        and job.get("started_at") is None
    ):
        result["assignment"] = "unassigned"
        if (
            isinstance(current_sha, str)
            and re.fullmatch("[a-f0-9]{40}", current_sha)
            and current_sha == job.get("head_sha")
            and type(attempt) is int
            and attempt in (1, 2)
        ):
            result.update(retry_eligible=True, retry_after_seconds=30 * attempt)
    return result


def allocation():
    try:
        repo, run, attempt, runner = (
            os.environ[k]
            for k in ("GITHUB_REPOSITORY", "GITHUB_RUN_ID", "GITHUB_RUN_ATTEMPT", "RUNNER_NAME")
        )
        raw = subprocess.check_output(
            ["gh", "api", f"repos/{repo}/actions/runs/{run}/attempts/{attempt}/jobs?per_page=100"],
            stderr=subprocess.DEVNULL,
            timeout=12,
        )
        (job,) = [
            item
            for item in json.loads(raw)["jobs"]
            if runner and item.get("runner_name") == runner and item["status"] == "in_progress"
        ]
        return runner_evidence(job, os.environ.get("GITHUB_SHA", ""), attempt=int(attempt))
    except (ValueError, KeyError, TypeError, AttributeError, OSError, subprocess.SubprocessError):
        return {"assignment": "unknown", "retry_eligible": False}


def failure(exc):
    stack = traceback.extract_tb(exc.__traceback__)
    row = {"exit": getattr(exc, "returncode", 1)}
    if getattr(exc, "reason", None) in REASONS:
        row["reason"] = exc.reason
    if getattr(exc, "markers", None):
        row["markers"] = exc.markers
    if hasattr(exc, "vm_state"):
        row["vm_state"] = exc.vm_state
    if stack:
        row["lines"] = [s.lineno for s in stack if s.filename.startswith(str(ROOT))][-6:]
    if (
        isinstance(exc, (subprocess.TimeoutExpired, TimeoutError))
        or row.get("reason") == "colima_boot_timeout"
    ):
        row["timeout"] = True
    if isinstance(exc, subprocess.CalledProcessError) and isinstance(exc.cmd, list) and exc.cmd:
        for name in ("colima", "docker", "kubectl", "git"):
            if exc.cmd[0] == name:
                row[name] = True
    return row


CPU_FIELDS: tuple[str, ...] = (
    "cpu_samples",
    "cpu_host_min_m",
    "cpu_host_max_m",
    "cpu_vm_min_m",
    "cpu_vm_max_m",
    "cpu_joint_max_m",
)
CPU_FIELDS += tuple("recheck_" + key for key in CPU_FIELDS)


def cpu_ranges(samples):
    """Use paired observations. Independent host/VM maxima can overstate headroom."""
    pairs = [
        (h, v) for h, v in samples if all(type(n) is int and 0 <= n <= 4096000 for n in (h, v))
    ]
    if not pairs:
        return {"cpu_samples": 0}
    hosts, guests = zip(*pairs, strict=True)
    return {
        "cpu_samples": len(pairs),
        "cpu_host_min_m": min(hosts),
        "cpu_host_max_m": max(hosts),
        "cpu_vm_min_m": min(guests),
        "cpu_vm_max_m": max(guests),
        "cpu_joint_max_m": max(min(pair) for pair in pairs),
    }


COUNTS = frozenset(
    {
        "time",
        "ms",
        "remaining",
        "docker_remaining",
        "containers_seen",
        "kube_exited_seen",
        "running_seen",
        "volumes_seen",
        "networks_seen",
        "kube_seen",
        "measured_at",
        *CPU_FIELDS,
        "cpu_host_millicores",
        "cpu_vm_millicores",
        "memory_host_mib",
        "memory_vm_mib",
        "disk_host_mib",
        "disk_vm_mib",
        "failures",
        "errors",
        "skipped",
        "attempts",
    }
)
FLAGS = frozenset({"timeout", "colima", "docker", "kubectl", "git"})
STATES = ("not_run", "started", "passed", "failed", "cancelled")
REASONS = (
    "colima_boot_arguments",
    "colima_boot_virtualization",
    "colima_boot_download",
    "colima_boot_permission",
    "colima_boot_vm",
    "colima_boot_cluster",
    "colima_boot_engine",
    "colima_boot_timeout",
    "colima_boot_unknown",
    "colima_identity_changed",
    "colima_cluster_unavailable",
    "colima_unavailable",
    "colima_share_changed",
    "colima_host_reserve",
    "colima_busy",
    "colima_capacity_unknown",
    "cleanup_budget",
    "ownership_unconfirmed",
)


# These are hints from failed assertions, never a substitute for the observed result.
CASE_HINTS = (
    *REASONS,
    "colima_port_pending",
    "cpu_millicores_budget",
    "colima_cpu_millicores_budget",
    "disk_measurement_pending",
    "host_port_in_use",
    "launch_failed",
    "lease_expired_or_runtime_missing",
    "network_probe_failed",
    "node_unavailable",
    "readiness_failed",
    "runtime_unavailable",
    "CalledProcessError",
    "ConnectionRefusedError",
    "FileNotFoundError",
    "PermissionError",
    "TimeoutError",
    "TimeoutExpired",
    "Timed out",
)


# Fixed checks for a freshly created, disposable profile that failed before binding.
BOOT_CHECKS = {
    "guest_ready": "true",
    "docker_ready": "timeout 2 docker info >/dev/null 2>&1",
    "binary_copied": "test -e /tmp/k3s",
    "binary_installed": "test -x /usr/local/bin/k3s",
    "images_copied": (
        "test -e /tmp/k3s-airgap-images-amd64.tar.gz || test -e /tmp/k3s-airgap-images-amd64.tar"
    ),
    "images_installed": "test -e /var/lib/rancher/k3s/agent/images/k3s-airgap-images-amd64.tar",
    "image_loading": (
        r"pgrep -f '^([^ ]*/)?docker load -i /tmp/k3s-airgap-images-amd64\.tar$' >/dev/null 2>&1"
    ),
    "images_present": "timeout 2 docker image ls -q 2>/dev/null | grep -q .",
    "installer_copied": "test -e /tmp/k3s-install.sh",
    "installer_ready": "test -x /usr/local/bin/k3s-install.sh",
    "k3s_service": "test -f /etc/systemd/system/k3s.service",
    "k3s_started": "systemctl is-active --quiet k3s",
    "k3s_config": "test -e /etc/rancher/k3s/k3s.yaml",
    "api_ready": "kubectl --request-timeout=3s get --raw=/readyz >/dev/null 2>&1",
}


def boot_progress(vm):
    from joongi_hub import colima_probe

    script = "\n".join(f"if {test}; then echo {marker}; fi" for marker, test in BOOT_CHECKS.items())
    try:
        values = colima_probe.ssh(vm, script).splitlines()
    except colima_probe.ERRORS:
        return []
    return [key for key in BOOT_CHECKS if key in values]


# Host-agent logs include paths and command lines. Only fixed driver error codes can leave CI.
DRIVER_ERRORS = {
    "qemu": ("qemu[stderr]",),
    "drive": ("-drive ", "invalid drive", "could not open", "failed to open"),
    "locked": ("write lock", "failed to lock", "locked", "another process", "permission conflict"),
    "backing": ("backing file", "backing image"),
    "qcow": ("qcow",),
    "runtime_disk": ("datadisk", "attach disk"),
    "iso": ("cidata", "cdrom", "cd-rom"),
    "firmware": ("firmware", "ovmf", "pflash"),
    "image_format": ("image format", "format=", "raw format", "corrupt", "header"),
    "readonly": ("read-only", "readonly"),
    "absent": ("no such file", "not found", "does not exist", "missing"),
    "permissions": ("permission denied", "operation not permitted", "access denied"),
    "busy": ("busy", "resource temporarily unavailable", "already in use"),
    "memory": ("allocate memory", "cannot allocate", "out of memory", "ram size"),
    "space": ("no space left", "quota exceeded"),
    "io": ("input/output error", "i/o error"),
    "kvm": ("kvm", "accel"),
    "kvm_open": ("could not access kvm", "failed to initialize kvm", "/dev/kvm"),
    "kvm_run": ("kvm_run", "kvm run", "kvm: entry failed", "kvm internal error"),
    "kvm_irq": ("irq", "msi route", "apic"),
    "kvm_msr": ("msr", "kvm_set", "kvm_get"),
    "kvm_cpu": ("vcpu", "cpuid", "cpu model"),
    "kvm_ioctl": ("ioctl", "kvm_create", "kvm_enable"),
    "kvm_unavailable": ("kvm acceleration not available",),
    "protection": ("seccomp", "apparmor", "sandbox"),
    "pidfile": ("pidfile", "pid file"),
    "serial": ("serial", "chardev"),
    "path": ("filesystem", "directory", "cannot access"),
    "execution": ("failed to execute", "execve"),
    "qmp": ("qmp", "monitor socket"),
    "unresponsive": ("timed out", "timeout"),
    "fatal_driver": ("exit status", "fatal error", "internal error"),
    "port": ("port forwarding", "host forwarding", "hostfwd", "bind", "address already"),
    "network": ("netdev", "network", "net backend", "mac address"),
    "socket": ("socket", "broken pipe", "connection refused"),
    "display": ("display", "gtk initialization"),
    "share": ("fsdev", "virtfs", "virtio-9p", "virtiofs", "mount tag"),
    "invalid": ("invalid", "parameter", "unrecognized", "not supported"),
    "conflict": ("duplicate", "already exists", "conflict", "already defined"),
    "signal": ("signal ", "terminated", "killed"),
    "fatal": ("fatal", "abort", "panic:"),
}


def driver_errors(instance):
    path = instance / "ha.stderr.log"
    if not path.is_file() or path.is_symlink() or path.resolve() != path:
        return []
    try:
        with path.open("rb") as log:
            log.seek(max(0, os.fstat(log.fileno()).st_size - 131072))
            lines = log.read(131072).decode("utf-8", "replace").splitlines()
    except OSError:
        return []
    codes: set[str] = set()
    for line in lines:
        try:
            event = json.loads(line)
        except (ValueError, RecursionError):
            continue
        if not isinstance(event, dict):
            continue
        message = str(event.get("msg", "")).lower()
        if "qemu[stderr]" in message or event.get("level") in ("error", "fatal", "panic"):
            message += " " + str(event.get("error", "")).lower()
            codes.update(
                k for k, words in DRIVER_ERRORS.items() if any(w in message for w in words)
            )
    return sorted(codes)


def safe_row(data):
    """No free-form strings from an exception, subprocess, test case or stored report."""
    row: dict[str, Any] = {}
    if not isinstance(data, dict):
        return row
    if data.get("state") in STATES:
        row["state"] = data["state"]
    if data.get("reason") in REASONS:
        row["reason"] = data["reason"]
    if data.get("vm_state") in ("starting", "stopping", "stopped", "ready", "external"):
        row["vm_state"] = data["vm_state"]
    if isinstance(data.get("markers"), list):
        from joongi_hub.workspace_colima import BOOT_MARKERS

        row["markers"] = [marker for marker in BOOT_MARKERS if marker in data["markers"]]
    if isinstance(data.get("hints"), list):
        row["hints"] = [key for key in CASE_HINTS if key in data["hints"]]
    if isinstance(data.get("driver"), list):
        row["driver"] = [key for key in DRIVER_ERRORS if key in data["driver"]]
    if isinstance(data.get("progress"), list):
        row["progress"] = [key for key in BOOT_CHECKS if key in data["progress"]]
    for key in COUNTS & data.keys():
        if type(data[key]) is int and 0 <= data[key] < 2**53:
            row[key] = data[key]
    if type(data.get("exit")) is int and -255 <= data["exit"] <= 255:
        row["exit"] = data["exit"]
    for key in FLAGS & data.keys():
        if data[key] is True:
            row[key] = True
    if isinstance(data.get("lines"), list):
        row["lines"] = [n for n in data["lines"] if type(n) is int and 0 < n < 100000][:15]
    return row


class Log:
    def __init__(self, path):
        self.path = path
        self.data: dict[str, Any] = {stage: {"state": "not_run"} for stage in STAGES}

    def read(self):
        if self.path.is_symlink() or not self.path.is_file() or self.path.stat().st_size > 65536:
            return
        try:
            source = json.loads(self.path.read_bytes())
        except (ValueError, RecursionError):
            return
        if not isinstance(source, dict):
            return
        for key in STAGES:
            row = safe_row(source.get(key))
            if "state" in row:
                self.data[key] = row
        if source.get("assignment") in ("assigned", "unknown"):
            self.data["assignment"] = source["assignment"]
            self.data["retry_eligible"] = False
        if type(source.get("began")) is int and 0 < source["began"] <= time.time():
            self.data["began"] = source["began"]
        wait = source.get("runner_wait_seconds")
        if type(wait) is int and 0 <= wait < 2**31:
            self.data["runner_wait_seconds"] = wait

    def save(self):
        with tempfile.NamedTemporaryFile(dir=self.path.parent, delete=False, mode="w") as target:
            json.dump(self.data, target, indent=2)
            target.write("\n")
        os.replace(target.name, self.path)

    def stage(self, key, task):
        if key not in STAGES:
            raise ValueError("Unknown integration stage")
        start = time.monotonic()
        row: dict[str, Any] = {"state": "started", "time": int(time.time())}
        self.data[key] = row
        self.save()
        print(f"::group::{key}", flush=True)
        try:
            outcome = safe_row(task())
            row.update(state="passed", exit=0)
            row.update(outcome)
            if row["state"] != "passed" or row["exit"] or row.get("remaining"):
                row.update(state="failed", exit=row["exit"] or 1)
        except KeyboardInterrupt:
            row.update(state="cancelled", exit=130)
            raise
        except Exception as exc:
            row.update(state="failed", **safe_row(failure(exc)))
            row.setdefault("exit", 1)
        finally:
            row["ms"] = round((time.monotonic() - start) * 1000)
            self.save()
            print(json.dumps(row), flush=True)
            print("::endgroup::", flush=True)
        return row["state"] == "passed"

    def passed(self):
        for key in STAGES:
            row = self.data[key]
            if row["state"] != "passed" or row.get("exit") != 0:
                return False
            if key in ("remaining", "cleanup") and row.get("remaining") != 0:
                return False
            if key in CASES and any(row.get(k) != 0 for k in ("failures", "errors", "skipped")):
                return False
        return True


def wait_for(check, seconds):
    until = time.monotonic() + seconds
    while True:
        try:
            if check():
                return
        except (OSError, ValueError, subprocess.SubprocessError):
            pass
        if time.monotonic() >= until:
            raise TimeoutError("readiness")
        time.sleep(min(2, max(0, until - time.monotonic())))


def context_hashes():
    home = Path.home()
    paths = (home / ".docker/config.json", home / ".kube/config", home / ".ssh/config")
    return [hashlib.sha256(p.read_bytes()).digest() if p.is_file() else None for p in paths]


def matches(expected, actual):
    if expected != actual:
        raise ValueError("Evidence mismatch")


def present(path):
    """Do not count an inaccessible path as successfully removed."""
    try:
        path.lstat()
        return True
    except FileNotFoundError:
        return False


def case_hints(line):
    return {key for key in CASE_HINTS if re.search(r"(?<!\w)" + re.escape(key) + r"(?!\w)", line)}


def case_cpu(case):
    rechecks = cpu_ranges(getattr(case, "rechecks", ()))
    return {
        **cpu_ranges(getattr(case, "cpu_samples", ())),
        **{"recheck_" + key: value for key, value in rechecks.items()},
    }


def _run_case(name):
    # TestResult stores tracebacks in memory. Only code locations, counts and exit status leave it.
    import unittest

    from tests.test_colima_live import ColimaLive

    if name not in CASES:
        return 2
    result = unittest.TestResult()
    case = ColimaLive("test_" + name)
    case.run(result)
    lines: list[int] = []
    hints: set[str] = set()
    for _, text in result.errors + result.failures:
        hints.update(case_hints(text.splitlines()[-1]))
        lines.extend(int(v) for v in re.findall(r'File "[^"]+\.py", line (\d+)', text)[-5:])
    print(
        "JH_CASE "
        + json.dumps(
            {
                "lines": lines[:15],
                "hints": sorted(hints),
                "failures": len(result.failures),
                "errors": len(result.errors),
                "skipped": len(result.skipped),
                **case_cpu(case),
            }
        )
    )
    return int(not result.wasSuccessful() or bool(result.skipped) or result.testsRun != 1)


class LifecycleError(ValueError):
    def __init__(self, state, job):
        self.vm_state = state["state"]
        self.reason = state.get("reason") or job.get("note")
        self.markers = state.get("markers", [])
        super().__init__("Unexpected lifecycle transition")


class Sandbox:
    def __init__(self, root):
        from joongi_hub import colima_probe
        from joongi_hub.workspace import Workspace

        self.before = context_hashes()
        self.root = root
        self.share = Path(tempfile.mkdtemp(dir=root, prefix="jh-share-"))
        self.private = Path(tempfile.mkdtemp(dir=root, prefix="jh-k3s-"))
        self.private_id = colima_probe.location(self.private)
        self.share_id = colima_probe.location(self.share)
        self.workspace = Workspace(self.private / "state")
        self.workspace.apply_policy({"memory_reserve": 128, "cpu_reserve": 0, "disk_reserve": 512})
        self.vm: dict = {}
        self.owned: dict = {}
        self.disk_id: list[int] | None = None
        self.env = {
            **{
                k: os.environ[k]
                for k in (
                    "USER",
                    "LOGNAME",
                    "HOME",
                    "LANG",
                    "PATH",
                    "GITHUB_ACTIONS",
                    "RUNNER_TEMP",
                    "RUNNER_ENVIRONMENT",
                    "RUNNER_ARCH",
                    "RUNNER_OS",
                    "TMPDIR",
                )
                if k in os.environ
            },
            "DOCKER_CONFIG": str(root / "joongi-tools/docker"),
            "KUBECONFIG": str(self.private / "admin.yaml"),
            "JOONGI_TEST_COLIMA": "1",
            "JOONGI_COLIMA_SHARE": str(self.share),
        }

    def boot(self):
        from joongi_hub import colima_probe
        from joongi_hub import workspace_colima as colima

        self.vm = colima.create(
            self.workspace,
            self.share,
            # The Intel VM runs k3s and Docker together on a four-core CI host.
            cpus=3 if sys.platform == "darwin" else 2,
            memory=4,
            disk=20,
            kubernetes=True,
        )
        self.owned = self.locations(self.vm)
        disk = Path(self.vm["lima"]) / "_disks" / Path(self.vm["instance"]).name
        if present(disk):
            self.disk_id = colima_probe.location(disk)
        self.env.update(COLIMA_HOME=self.vm["base"], JOONGI_COLIMA_PROFILE=self.vm["name"])

    @staticmethod
    def locations(vm):
        from joongi_hub import colima_probe

        return {k: colima_probe.location(vm[k]) for k in ("home", "base", "lima", "share")}

    def cmd(self, *args, timeout=20):
        return subprocess.run(
            list(args),
            check=True,
            timeout=timeout,
            env=self.env,
            cwd=ROOT,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
        ).stdout.strip()

    def docker(self, *args, timeout=20):
        from joongi_hub import colima_probe

        colima_probe.verify(self.vm)
        return self.cmd("docker", "--host", colima_probe.endpoint(self.vm), *args, timeout=timeout)

    def image(self):
        from tests.test_workspace_live import PY

        if not re.fullmatch(r"python:3\.13-alpine@sha256:[0-9a-f]{64}", PY):
            raise ValueError("Unpinned test image")
        for attempt in range(3):
            try:
                self.docker("pull", PY, timeout=150)
                break
            except subprocess.CalledProcessError as exc:
                if attempt == 2 or not re.search(
                    r"TLS handshake timeout|connection reset|temporary failure|unexpected EOF|"
                    r"502 Bad Gateway|503 Service Unavailable|504 Gateway Timeout",
                    exc.stderr or "",
                    re.I,
                ):
                    raise
                time.sleep(2**attempt)
        self.docker("image", "inspect", PY, "--format", "{{.Id}}")
        return {"attempts": attempt + 1}

    def cluster(self):
        from joongi_hub import colima_probe, workspace_colima

        path = Path(self.env["KUBECONFIG"])
        source = Path(colima_probe.environment(self.vm)["KUBECONFIG"])
        if source.is_symlink() or source.resolve(strict=True) != source:
            raise ValueError("Unexpected admin configuration")
        with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as out:
            out.write(source.read_bytes())
        self.cmd("kubectl", "config", "use-context", workspace_colima.profile(self.vm["name"]))
        # Verify the selected loopback port and CA before making any admin API request.
        clusters = self.cmd(
            "kubectl", "config", "view", "--minify", "--raw", "-o", "jsonpath={.clusters}"
        )
        colima_probe.verify_cluster(self.vm, {"clusters": json.loads(clusters)})
        wait_for(
            lambda: self.cmd("kubectl", "--request-timeout=5s", "get", "--raw", "/readyz") == "ok",
            90,
        )
        self.cmd("kubectl", "wait", "node/jh-local", "--for=create", "--timeout=60s", timeout=70)
        self.cmd(
            "kubectl",
            "wait",
            "node/jh-local",
            "--for=condition=Ready",
            "--timeout=90s",
            timeout=100,
        )
        wait_for(
            lambda: self.cmd("kubectl", "--request-timeout=8s", "top", "node", "jh-local"), 120
        )

    def measure(self):
        from joongi_hub import colima_probe, workspace_colima
        from joongi_hub.workspace_runtime import host_sample

        policy = workspace_colima._binding(self.workspace)[2]
        sample = host_sample(self.workspace.directory, policy)
        matches(colima_probe.current(sample, self.vm), True)
        host = min(
            d["free_mib"] for d in sample["_disks"]["devices"] if "colima_host" in d["roles"]
        )
        guest = min(
            d["free_mib"] for d in sample["_disks"]["devices"] if "colima_docker" in d["roles"]
        )
        matches(sample["memory_mib"], min(sample["memory_host_mib"], sample["memory_vm_mib"]))
        matches(
            sample["cpu_millicores"],
            min(sample["cpu_host_millicores"], sample["cpu_vm_millicores"]),
        )
        # Independent byte-level readings, within a small allowance for background activity.
        raw = colima_probe.ssh(self.vm, "df -Pk /var/lib/docker | awk 'END{print $4}'")
        if (
            abs(host - shutil.disk_usage(self.vm["instance"]).free // 1024**2) > 512
            or abs(guest - int(raw) // 1024) > 512
        ):
            raise ValueError("Disk discrepancy")
        return {
            **{
                key: sample[key]
                for key in (
                    "cpu_host_millicores",
                    "cpu_vm_millicores",
                    "memory_host_mib",
                    "memory_vm_mib",
                )
            },
            "disk_host_mib": host,
            "disk_vm_mib": guest,
            "measured_at": int(sample["sampled_at"]),
        }

    def test(self, name):
        if name not in CASES:
            raise ValueError("Unknown integration test")
        done = subprocess.run(
            [sys.executable, "-B", str(Path(__file__).resolve()), "test", name],
            cwd=ROOT,
            env=self.env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=CASE_SECONDS,
        )
        items = [s[8:] for s in done.stdout.splitlines() if s.startswith("JH_CASE ")]
        result = safe_row(json.loads(items[0])) if len(items) == 1 else {}
        keys = ("skipped", "errors", "failures")
        fields = {
            key: result[key] for key in (*keys, "lines", "hints", *CPU_FIELDS) if key in result
        }
        passed = done.returncode == 0 and all(fields.get(k) == 0 for k in keys)
        return {
            **fields,
            "state": "passed" if passed else "failed",
            "exit": done.returncode or int(not passed),
        }

    def remaining(self, *, cluster=True):
        from tests.fixtures.k3s import CLUSTER_RESOURCES, FIXTURE

        # Deletion can still be propagating. Observe only. Never issue a second delete.
        started = time.monotonic()
        watch: dict[str, int] = {}
        for attempt in range(1, 13):
            selector = ("--filter", "label=io.joongi.workspace")
            rows = self.docker(
                "ps",
                "-a",
                *selector,
                "--format",
                '{{.State}}|{{.Label "io.kubernetes.pod.uid"}}|'
                '{{.Label "io.kubernetes.pod.namespace"}}|{{.Label "com.docker.compose.project"}}',
            ).splitlines()
            counts = {
                "containers_seen": len(rows),
                "networks_seen": len(self.docker("network", "ls", "-q", *selector).splitlines()),
                "volumes_seen": len(self.docker("volume", "ls", "-q", *selector).splitlines()),
            }
            if not cluster:
                return {"docker_remaining": sum(counts.values()), "state": "failed"}
            result = self.cmd(
                "kubectl", "get", ",".join(CLUSTER_RESOURCES.values()), "-l", FIXTURE, "-o", "name"
            )
            counts["kube_seen"] = len(result.splitlines())
            for key, value in counts.items():
                watch[key] = max(watch.get(key, 0), value)
            count = sum(counts.values())
            # kubelet reaps unused containers once a minute. Only extend the observation
            # window for stopped fixture Pods. Labels never authorize deletion or a pass.
            exited = sum(
                re.fullmatch(r"exited\|[a-f0-9-]{36}\|joongi-(?:one|two)-[a-f0-9]{16}\|", row)
                is not None
                for row in rows
            )
            watch["kube_exited_seen"] = max(watch.get("kube_exited_seen", 0), exited)
            watch["running_seen"] = max(
                watch.get("running_seen", 0), sum(row.startswith("running|") for row in rows)
            )
            left = started + (85 if count == exited else 20) - time.monotonic()
            if not count or left <= 0 or attempt == 12:
                return {
                    **watch,
                    "remaining": count,
                    "attempts": attempt,
                    "state": "failed" if count else "passed",
                }
            time.sleep(min(2 ** (attempt - 1), 12, left))

    def idle(self):
        from joongi_hub.profiles import Projects
        from tests.test_colima_live import UNIT

        root = self.share / "managed"
        root.mkdir()
        self.cmd("git", "init", "-q", str(root))
        (root / ".gitignore").write_text("/.local/\n")
        project = Projects(self.workspace.directory.parent).put(
            {"id": "managed", "root": str(root)}
        )
        preset = {
            "kind": "job",
            "backend": "compose",
            "disk_mib": 128,
            "components": {"check": {**UNIT, "command": ["python3", "-I", "-B", "-c", "pass"]}},
        }
        self.workspace.configure(project, {"presets": {"check": preset}})
        self.managed_job("before", 235)

    def managed_job(self, request, seconds):
        """The real worker must release the VM after the last job, including after a restart."""
        from joongi_hub import workspace_colima as colima
        from joongi_hub.profiles import Projects
        from joongi_hub.workspace_runtime import host_sample

        directory = self.workspace.directory.parent
        project = Projects(directory).get("managed")
        job = self.workspace.submit(project, "check", request_id=request)
        deadline = time.monotonic() + seconds
        started = False
        while True:
            left = deadline - time.monotonic()
            if left <= 0:
                raise TimeoutError("Worker deadline")
            self.cmd(
                sys.executable,
                "-B",
                "-m",
                "joongi_hub",
                "workspace",
                "--state-dir",
                str(directory),
                "worker",
                "--once",
                timeout=left,
            )
            vm, state, policy = colima._binding(self.workspace)
            matches(vm, self.vm)
            status = self.workspace.status(project, job["id"])
            if status["finished"]:
                if (status["state"], status["cleanup"], state["state"]) != (
                    "succeeded",
                    "released",
                    "stopped",
                ):
                    raise LifecycleError(state, status)
                matches(started, True)
                break
            # A stopped VM after a dispatch attempt indicates a failed wake. Do not retry boot.
            if state["state"] != "ready":
                raise LifecycleError(state, status)
            if not started:
                self.measure()
                started = True
            time.sleep(0.4)
        matches(colima.owner_status(self.workspace).get("reachable"), False)
        sample = host_sample(self.workspace.directory, policy)
        if not sample.get("error"):
            raise ValueError("Stopped VM accepted")

    def resume(self):
        from joongi_hub import workspace_colima as colima
        from joongi_hub.workspace import Workspace

        self.workspace = Workspace(self.workspace.directory.parent)
        matches(colima._binding(self.workspace)[1]["state"], "stopped")
        self.managed_job("after", 740)

    def cleanup(self):
        from joongi_hub import colima_probe
        from joongi_hub import workspace_colima as colima

        vm = self.vm
        proof = self.owned
        refused = {"state": "failed", "reason": "ownership_unconfirmed"}
        if not (
            hosted() == self.root
            and self.share.parent == self.root
            and self.share.name.startswith("jh-share-")
            and self.private.parent == self.root
            and self.private.name.startswith("jh-k3s-")
            and colima_probe.location(self.private) == self.private_id
            and colima_probe.location(self.share) == self.share_id
        ):
            return refused
        if not vm:
            # The setup record is written immediately before boot. Read it without
            # probing any endpoint supplied by an unconfirmed binding.
            with self.workspace.db(write=False) as db:
                setup = self.workspace.setting(db, "colima_setup")
            if not (
                setup
                and setup.get("paths")
                and re.fullmatch("jh-[a-f0-9]{8}", setup["name"])
                and Path(setup["home"]) == Path.home().resolve() / ("." + setup["name"])
            ):
                return refused
            proof = setup["paths"]
            vm = colima.record(
                setup["name"], self.share, home=Path(setup["home"]), managed=True, kubernetes=True
            )
        # An ephemeral CI profile is the only one this program may remove.
        if not (
            vm["managed"] is True
            and re.fullmatch("jh-[a-f0-9]{8}", vm["name"])
            and vm["share"] == str(self.share)
            and Path(vm["home"]) == Path.home().resolve() / ("." + vm["name"])
            and Path(vm["base"]) == Path(vm["home"]) / ".colima"
            and Path(vm["lima"]) == Path(vm["base"]) / "_lima"
            and Path(vm["instance"]) == Path(vm["lima"]) / ("colima-" + vm["name"])
            and self.locations(vm) == proof
        ):
            return refused
        profile = Path(vm["base"]) / vm["name"]
        instance = Path(vm["instance"])
        disks = Path(vm["lima"]) / "_disks"
        disk = disks / instance.name
        for path in (profile, profile / "colima.yaml", instance, disks, disk, disk / "datadisk"):
            if path.resolve() != path:
                return refused
        in_use = disk / "in_use_by"
        if present(in_use) and (not in_use.is_symlink() or in_use.resolve() != instance):
            return refused
        if self.vm:
            actual = colima_probe.location(disk) if present(disk) else None
            if actual != self.disk_id or colima_probe.identity(vm) != vm["paths"]:
                return refused
        targets = (instance, colima_probe.socket_path(vm), profile / "colima.yaml")
        outcome: dict[str, Any] = {}
        driver = driver_errors(instance)
        if driver and sys.platform == "linux" and not os.access("/dev/kvm", os.R_OK | os.W_OK):
            driver.append("kvm_unavailable")
        if driver:
            outcome["driver"] = driver
        if not self.vm and present(instance / "ha.pid"):
            outcome["progress"] = boot_progress(vm)
        if any(present(p) for p in (*targets, disk)):
            try:
                colima_probe.command(
                    vm,
                    "colima",
                    "delete",
                    "--profile",
                    vm["name"],
                    "--force",
                    "--data",
                    timeout=160,
                )
            except (OSError, ValueError, subprocess.SubprocessError) as exc:
                outcome.update(state="failed", **failure(exc))
        # A separate runtime disk can be left behind even when delete returns zero.
        # Report all leftovers in this dedicated Lima home. Never sweep another disk.
        left = sum(present(p) for p in targets)
        if disks.is_symlink():
            left += 1
        elif present(disks):
            left += sum(1 for _ in disks.iterdir())
        if left or outcome.get("state"):
            return {**outcome, "state": "failed", "remaining": left}

        # Only this disposable runner owns these three directories. Check each root
        # again after the VM has stopped, before removing admin credentials and caches.
        roots = (
            (self.private, self.private_id),
            (self.share, self.share_id),
            (Path(vm["home"]), proof["home"]),
        )
        if any(colima_probe.location(path) != expected for path, expected in roots):
            return refused
        for path, expected in roots:
            if colima_probe.location(path) != expected:
                return refused
            try:
                shutil.rmtree(path)
            except OSError as exc:
                outcome.update(state="failed", **failure(exc))
        return {**outcome, "remaining": sum(present(path) for path, _ in roots)}


def sequence(log, box):
    from joongi_hub.workspace_colima import boot_timeout, readiness_window

    # Include installation time. Leave six minutes for checkout overhead, the bounded
    # delete and publication. A killed runner cannot promise to run a finalizer.
    now = time.time()
    deadline = time.monotonic() + 54 * 60 - max(0, now - log.data.get("began", now))

    def stage(key, task, seconds):
        if time.monotonic() + seconds > deadline:
            log.data[key]["reason"] = "cleanup_budget"
            log.save()
            return False
        return log.stage(key, task)

    try:
        startup = boot_timeout(kubernetes=True, resume=False) + readiness_window() + 90
        if stage("boot", box.boot, startup):
            stage("measurement", box.measure, 60)
            image = stage("image", box.image, 520)
            cluster = stage("cluster", box.cluster, 460)
            for name in CASES:
                if image and (cluster or name in ("compose", "control")):
                    stage(name, lambda name=name: box.test(name), CASE_SECONDS)
            stage("remaining", lambda: box.remaining(cluster=cluster), 120)
            if image and stage("idle", box.idle, 260):
                stage("resume", box.resume, 765)
    finally:
        try:
            if log.data["boot"]["state"] != "not_run":
                log.stage("cleanup", box.cleanup)
        finally:
            log.stage("contexts", lambda: matches(box.before, context_hashes()))
    return 0 if log.passed() else 1


def report(log):
    from scripts.ci_colima_install import RELEASES

    image, version = os.getenv("ImageOS", ""), os.getenv("ImageVersion", "")
    if re.fullmatch(r"ubuntu24|macos26(?:-intel)?", image) and re.fullmatch(
        r"[0-9]{8}(?:\.[0-9]{1,8}){1,3}", version
    ):
        log.data.update(runner_image=image, image_version=version, arch="x86_64")
    for field in ("virtualization", "clients"):
        result = os.getenv("JOONGI_" + field.upper())
        if result in ("success", "failure", "cancelled", "skipped"):
            log.data[field] = result
    if log.data.get("clients") == "success":
        log.data["versions"] = {r.name: r.version for r in RELEASES}
    status = os.getenv("JOONGI_JOB_STATUS")
    cancelled = status == "cancelled"
    for name in STAGES:
        row = log.data[name]
        if row["state"] == "started":
            row["state"] = "cancelled" if cancelled else "failed"
    log.save()
    with Path(os.environ["GITHUB_STEP_SUMMARY"]).open("a", encoding="utf-8") as summary:
        print("### Colima", file=summary)
        print("Stage | Result | ms | Exit | Remaining | Reason", file=summary)
        print("---|---|---:|---:|---:|---", file=summary)
        for name in STAGES:
            row = log.data[name]
            print(
                name,
                row["state"],
                row.get("ms", "—"),
                row.get("exit", "—"),
                row.get("remaining", "—"),
                row.get("reason", "—"),
                sep=" | ",
                file=summary,
            )
    ready = all(log.data.get(key) == "success" for key in ("virtualization", "clients"))
    return 0 if ready and status == "success" and log.passed() else 1


def main():
    action = sys.argv[1]
    if action == "scope":
        scope()
        return 0
    root = hosted()
    log = Log(root / "joongi-colima-report.json")
    if action == "begin":
        log.data.update(began=int(time.time()), **allocation())
        log.save()
        return 0
    if action == "test":
        return _run_case(sys.argv[2])
    log.read()
    if action == "report":
        return report(log)
    if action != "run":
        raise ValueError("Unexpected mode")
    log.data.update({name: {"state": "not_run"} for name in STAGES})
    return sequence(log, Sandbox(root))


def cancel(signum, frame):
    raise KeyboardInterrupt


if __name__ == "__main__":
    sys.path.insert(0, str(ROOT))
    signal.signal(signal.SIGTERM, cancel)
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.exit(130)
    except Exception as exc:
        print(json.dumps(safe_row(failure(exc))), file=sys.stderr)
        sys.exit(1)
