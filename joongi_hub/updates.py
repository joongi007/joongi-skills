"""Official release updates. MCP may request review but cannot set trust policy."""

import json
import os
import re
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

from joongi_hub.credential_lock import CredentialLock
from joongi_hub.errors import RpcError
from joongi_hub.storage import atomic_json
from scripts.install_manager import AGENTS, Installer, InstallError, RollbackError, download_bundle
from scripts.verify_release import _NoRedirect

BASE = "https://joongi007.github.io/joongi-skills"
TOOL = "hub_update"
MODES = ("notify", "manual", "auto", "pinned")
ACTIONS = ("status", "check", "request")
DAY = 86400
ROOT = Path(__file__).resolve().parents[1]


def descriptor():
    return {
        "name": TOOL,
        "description": "Update Joongi Hub and bundled skills. status is cached. "
        "Check only: call check once. Explicit update: call request ONCE directly. "
        "pending means owner review, not success. Only action is accepted.",
        "inputSchema": {
            "type": "object",
            "required": ["action"],
            "additionalProperties": False,
            "properties": {"action": {"type": "string", "enum": list(ACTIONS)}},
        },
    }


def latest():
    with urllib.request.build_opener(_NoRedirect).open(
        BASE + "/bundle-manifest.json", timeout=8
    ) as r:
        data = json.loads(r.read(65536))
    revision = data["revision"]
    if not re.fullmatch("[a-f0-9]{40}", revision):
        raise ValueError
    return revision


def same_permissions(runtime, source):
    # A change to the published permission declaration requires fresh owner consent.
    policy = "joongi_hub/update-policy.json"
    return (
        (source / policy).is_file()
        and (runtime / policy).is_file()
        and (source / policy).read_bytes() == (runtime / policy).read_bytes()
    )


def health(installer):
    # This runs before the installer discards its backups. No MCP or browser startup.
    root = installer.runtime
    subprocess.run(
        [
            sys.executable,
            "-I",
            "-B",
            "-c",
            "import sys;sys.path.insert(0,sys.argv[1]);import joongi_hub.service;"
            "from joongi_hub.__main__ import main;main(['stdio','--help'])",
            str(root),
        ],
        cwd=root,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        timeout=25,
        check=True,
    )


def installed(home, source):
    manager = Installer(home, source)
    if not manager.hub_installed() or manager.manifest.get("skills_only"):
        raise InstallError("Hub installation required")
    return manager


def apply_release(manager, revision, automatic=False):
    known = set(manager.manifest.get("configs", {}))
    detected = manager.detect()
    selected = [a for a in detected if not automatic or a in known]
    manager.keep_registration = True
    manager.health_check = health
    manager.manifest["release_revision"] = revision
    manager.manifest["download_base"] = BASE
    manager.updating = True
    manager.install(selected, partial=True)
    return {a: manager.skipped.get(a, "updated" if a in selected else "review") for a in detected}


def windows_peer(source, revision, automatic, *, dry=False):
    """Only the Windows account already delegating to this exact WSL installation."""
    distro = os.environ.get("WSL_DISTRO_NAME")
    if not distro or sys.platform != "linux":
        return {}
    system = Path("/mnt/c/Windows/System32")

    def output(*args):
        return (
            subprocess.check_output(args, timeout=10, stderr=subprocess.DEVNULL, cwd=system)
            .decode()
            .strip()
        )

    try:
        profile = (
            subprocess.check_output(
                [system / "cmd.exe", "/d", "/u", "/c", "echo", "%USERPROFILE%"],
                timeout=10,
                cwd=system,
                stderr=subprocess.DEVNULL,
            )
            .decode("utf-16-le")
            .strip()
        )
        if not re.fullmatch(r"C:\\Users\\[^\\./:]+", profile, re.I):
            return {"host": "unavailable"}
        home = Path("/mnt/c/Users") / profile.split("\\")[-1]
        marker = home / ".local/share/joongi-skills/installation.json"
        if not marker.is_file():
            return {}
        backend = {"distribution": distro, "launcher": str(Path.home() / ".local/bin/joongi-hub")}
        if json.loads(marker.read_bytes()).get("wsl_backend") != backend:
            return {"host": "unlinked"}
        candidates = home / "AppData/Local/Programs/Python"
        python = next(
            p
            for v in (314, 313, 312, 311, 310)
            if (p := candidates / f"Python{v}/python.exe").is_file() and p.resolve() == p
        )
        # No shell expansion. The Windows interpreter validates its own account and manifest.
        cmd = [
            python,
            "-I",
            "-B",
            "-c",
            "import sys;sys.path.insert(0,sys.argv[1]);"
            "from joongi_hub.updates import native_peer;native_peer()",
            output("/usr/bin/wslpath", "-w", str(ROOT)),
            profile,
            json.dumps(backend),
            output("/usr/bin/wslpath", "-w", str(source)),
            revision or "",
            str(int(automatic)),
            str(int(dry)),
        ]
        result = subprocess.run(cmd, cwd=system, timeout=120, check=True, capture_output=True)
        values = json.loads(result.stdout)
        for agent, value in list(values.items()):
            if agent in AGENTS and value == "updated":
                here = Path.home() / AGENTS[agent][1]
                if here.resolve() == (home / AGENTS[agent][1]).resolve():
                    values[agent] = "linked"
        return values
    except (OSError, ValueError, StopIteration, subprocess.SubprocessError):
        return {"host": "failed"}


def native_peer():
    _, _, profile, backend, source, revision, auto, dry = sys.argv
    if os.name != "nt" or Path.home() != Path(profile):
        raise InstallError("Windows account mismatch")
    manager = installed(Path.home(), Path(source))
    if manager.manifest.get("wsl_backend") != json.loads(backend):
        raise InstallError("WSL backend mismatch")
    manager.dry_run = dry == "1"
    try:
        result = _update_peer(manager, source, revision, automatic=auto == "1")
    except RollbackError:
        # Keep account paths and file names in the native process.
        result = {"host": "recovery_required"}
    print(json.dumps(result))


def _update_peer(manager, source, revision, *, automatic):
    if revision:
        if automatic and not same_permissions(manager.runtime, Path(source)):
            return {"host": "review"}
        return apply_release(manager, revision, automatic=automatic)
    manager.keep_registration = True
    manager.health_check = health
    manager.updating = True
    manager.install(partial=True)
    return {a: manager.skipped.get(a, "updated") for a in manager.detect()}


class Updates:
    def __init__(self, hub, home=None):
        self.hub = hub
        self.home = (home or Path.home()).resolve()
        self.directory = self.home / ".local/share/joongi-skills"
        self.active = ROOT == self.directory / "runtime" or home is not None
        self.path = self.directory / "updates.json"
        self.opened = None
        self.lock = CredentialLock(self.directory / "updates.lock")

    def read(self):
        if not self.active:
            return {"status": "unmanaged"}
        if self.path.is_symlink():
            raise RpcError(-32602, "업데이트 설정 경로를 확인하세요.")
        if not self.path.exists():
            return {"mode": "notify"}
        state = json.loads(self.path.read_bytes())
        manager = Installer(self.home, ROOT)
        if state.pop("_installation", None) != manager.manifest.get("install_id"):
            return {"mode": "notify"}
        if state.pop("_checked_revision", None) != manager.manifest.get("release_revision"):
            return {"mode": state.get("mode", "notify")}
        return state

    def write(self, state):
        manager = Installer(self.home, ROOT)
        atomic_json(
            self.path,
            {
                **state,
                "_installation": manager.manifest.get("install_id"),
                "_checked_revision": manager.manifest.get("release_revision"),
            },
        )

    def status(self):
        state = self.read()
        if not self.active:
            return state
        manager = installed(self.home, ROOT)
        current = manager.manifest.get("release_revision")
        known = manager.manifest.get("configs", {})
        agents = {}
        for agent in manager.detect():
            try:
                manager._check_path(manager.home / AGENTS[agent][0])
                agents[agent] = manager.manifest.get("skipped_agents", {}).get(
                    agent, "managed" if agent in known else "new"
                )
                if agent in known and not manager.registration_matches(agent):
                    agents[agent] = "local_conflict"
            except InstallError:
                agents[agent] = "external_path"
            except (OSError, ValueError):
                agents[agent] = "local_conflict"
        return {
            **state,
            "current": current,
            "agents": agents,
            "status": "partial"
            if "local_conflict" in agents.values()
            and state.get("status", "unchecked") in {"current", "updated", "unchecked", "review"}
            else state.get("status", "unchecked"),
        }

    def mode(self, value):
        if not self.active or value not in MODES:
            raise RpcError(-32602, "설치 상태와 업데이트 방식을 확인하세요.")
        with self.lock:
            state = self.read()
            state.update(
                mode=value, status="pinned" if value == "pinned" else "unchecked", checked=0
            )
            self.write(state)
        return self.status()

    def check(self, *, daily=False, request=False, approval=None):
        if not self.active:
            return self.status()
        with self.lock:
            state = self.read()
            mode = state["mode"]
            now = int(time.time())
            if mode == "pinned":
                return {**self.status(), "status": "pinned"}
            if daily and (mode == "manual" or now - state.get("checked", 0) < DAY):
                return self.status()
            if approval is not None and (
                not approval
                or approval != state.get("latest")
                or state.get("status") not in {"available", "pending", "partial", "review"}
            ):
                raise RpcError(-32602, "배포본을 다시 확인하세요.")
            phase = "check"
            try:
                manager = installed(self.home, ROOT)
                current = manager.manifest.get("release_revision")
                revision = latest()
                if revision != state.get("latest"):
                    state.pop("result", None)
                state.update(checked=now, latest=revision)
                automatic = mode == "auto" and (request or daily)
                retry = bool(state.get("retry")) or bool(
                    set(self.status()["agents"].values()) & {"local_conflict", "new"}
                )
                if (
                    not approval
                    and current == revision
                    and retry
                    and (daily or automatic or not request)
                ):
                    state.update(status="review")
                    self.write(state)
                    return self.status()
                if current == revision and not retry:
                    state["status"] = "current"
                elif approval is not None and revision != approval:
                    state["status"] = "available"
                elif automatic or approval:
                    phase = "verify"
                    with tempfile.TemporaryDirectory(
                        prefix="hub-release-", dir=self.directory
                    ) as tmp:
                        source = download_bundle(BASE, Path(tmp), expected=revision)
                        if automatic and not same_permissions(manager.runtime, source):
                            state.update(status="review")
                            self.write(state)
                            return self.status()
                        phase = "install"
                        manager.source = source
                        hosts = {"local": apply_release(manager, revision, automatic)}
                        peer = windows_peer(source, revision, automatic)
                        if peer:
                            hosts["windows"] = peer
                            for agent, value in peer.items():
                                if (
                                    value == "linked"
                                    and hosts["local"].get(agent) == "external_path"
                                ):
                                    hosts["local"][agent] = "shared"
                                if value == "linked":
                                    peer[agent] = "updated"

                        issues = {v for host in hosts.values() for v in host.values()} - {
                            "updated",
                            "shared",
                        }
                        state.update(
                            retry=bool(issues),
                            result=hosts,
                            status="review"
                            if issues == {"review"}
                            else "partial"
                            if issues
                            else "updated",
                        )
                        if "recovery_required" in issues:
                            state.update(status="recovery_required", mode="manual")
                else:
                    state["status"] = "pending" if request else "available"
            except RollbackError:
                state.update(
                    status="recovery_required",
                    mode="manual",
                    checked=now,
                    retry=True,
                    result={"local": {"host": "recovery_required"}},
                )
            except Exception:
                state.update(status=phase + "_failed", checked=now)
            self.write(state)
            return self.status()

    def call(self, args, local=False):
        if not isinstance(args, dict) or set(args) != {"action"} or args["action"] not in ACTIONS:
            raise RpcError(-32602, "status, check, request 중 하나만 지정하세요.")
        action = args["action"]
        if action == "status":
            return self.status()
        data = self.check(request=action == "request")
        if data["status"] in ("pending", "review") and action == "request":
            data["next"] = "공용 연결 설정에서 업데이트를 승인하세요. 요청을 반복하지 마세요."
            if local and (
                not self.opened
                or self.opened[0] != data["latest"]
                or time.monotonic() - self.opened[1] > 30
            ):
                data["browser_opened"] = self.hub.agent_panels.open("global", view="settings")[
                    "browser_opened"
                ]
                if data["browser_opened"]:
                    self.opened = (data["latest"], time.monotonic())
        return data

    def startup(self):
        if not self.active:
            return
        try:
            state = self.read()
            if state["mode"] in ("manual", "pinned") or time.time() - state.get("checked", 0) < DAY:
                return
            # A client can close stdio mid-install. Finish the transaction independently.
            subprocess.Popen(
                [
                    sys.executable,
                    "-I",
                    "-B",
                    "-c",
                    "import sys;sys.path.insert(0,sys.argv[1]);"
                    "from joongi_hub.updates import Updates;Updates(None).check(daily=True)",
                    str(ROOT),
                ],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
                cwd=self.home,
            )
        except (OSError, ValueError, RpcError, InstallError):
            return
