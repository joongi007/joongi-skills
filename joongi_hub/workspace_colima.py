"""Owner-bound Colima profiles. A project may use the binding but never replace it."""

import base64
import os
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from joongi_hub import colima_probe as probe
from joongi_hub import workspace_disks
from joongi_hub.credential_lock import CredentialLock
from joongi_hub.errors import RpcError

K3S = "v1.37.4+k3s1"
MIB = 1024**2
# Lima gives private overrides precedence over Colima's wildcard host forwards.
LOOPBACK = b'portForwards:\n- guestIP: "127.0.0.1"\n  hostIP: "127.0.0.1"\n  proto: any\n'
WAIT = {
    "colima_not_configured": "소유자가 workspace colima attach 또는 create로 연결하세요.",
    "colima_unavailable": "Colima와 Docker를 다시 연결하세요. 중복 제출은 피하세요.",
    "colima_cluster_unavailable": "선택한 Colima VM의 k3s와 전용 계정을 확인하세요.",
    "colima_identity_changed": "VM, 공유 폴더 또는 소켓이 변경됐습니다. 기존 연결부터 확인하세요.",
    "colima_capacity_unknown": "호스트와 VM의 최신 측정값을 모두 확인할 때까지 기다립니다.",
    "colima_memory_mib_budget": "실행 직전에 호스트 또는 VM의 메모리 여유가 줄었습니다.",
    "colima_cpu_millicores_budget": "실행 직전에 호스트 또는 VM의 CPU 여유가 줄었습니다.",
    "colima_host_reserve": "VM 시작에 필요한 호스트 메모리와 디스크 여유를 확보하세요.",
    "colima_share_changed": "프로젝트 폴더 하나만 같은 경로에 공유한 VM을 사용하세요.",
    "colima_port_pending": "Colima 포트 전달을 확인 중입니다. 충돌과 lsof를 확인하세요.",
    "colima_boot_timeout": "Colima 시작 시간이 초과됐습니다. 새 프로필을 만들지 마세요.",
    "colima_busy": "다른 작업이 있거나 VM을 외부에서 시작해 자동으로 중지하지 않았습니다.",
}


def require(condition, message):
    if not condition:
        raise RpcError(-32602, message)


def profile(name):
    require(
        isinstance(name, str)
        and re.fullmatch("[a-z][a-z0-9-]{0,30}", name)
        and name != "colima"
        and not name.startswith("colima-"),
        "Colima 프로필의 짧은 이름을 지정하세요.",
    )
    return "colima" if name == "default" else "colima-" + name


def record(name, share, *, kubernetes, managed=False, home=None):
    require(
        workspace_disks.platform_name() in ("linux", "macos"),
        "Colima는 Linux 또는 macOS에서 연결하세요.",
    )
    key = profile(name)
    home = Path(home or Path.home()).resolve(strict=True)
    share = Path(share).expanduser().resolve(strict=True)
    require(
        share.is_dir()
        and share.parent != share
        and not Path.home().is_relative_to(share)
        and not home.is_relative_to(share)
        and not re.search(r'[,:"]|[\x00-\x1f]', str(share.relative_to(share.anchor))),
        "프로젝트 전용 공유 폴더를 지정하세요. 홈 디렉터리 전체는 사용할 수 없습니다.",
    )
    base = home / ".colima"
    if not managed:
        if os.environ.get("COLIMA_HOME"):
            base = Path(os.environ["COLIMA_HOME"])
        elif not base.exists() and (sys.platform != "darwin" or os.getenv("XDG_CONFIG_HOME")):
            base = Path(os.getenv("XDG_CONFIG_HOME", home / ".config")) / "colima"
    lima = base / "_lima"
    if not managed and os.environ.get("LIMA_HOME"):
        lima = Path(os.environ["LIMA_HOME"])
    require(base.is_absolute() and lima.is_absolute(), "Colima 저장 위치에 절대 경로를 사용하세요.")
    return {
        "id": secrets.token_hex(16),
        "name": name,
        "share": str(share),
        "managed": managed,
        "kubernetes": kubernetes,
        "home": str(home),
        "base": str(base),
        "lima": str(lima),
        "instance": str(lima / key),
    }


def _verify_share(vm):
    shares = probe.command(
        vm,
        "limactl",
        "list",
        "--format",
        r'{{range .Config.Mounts}}{{printf "%s\n" .Location}}{{end}}',
        Path(vm["instance"]).name,
    )
    probe.check(shares.splitlines() == [vm["share"]], "colima_share_changed")
    # Verify same-path sharing with a fresh, non-secret marker. Never read project content.
    with tempfile.NamedTemporaryFile(dir=vm["share"], prefix=".jh-mount-") as marker:
        marker.write(secrets.token_bytes(32))
        marker.flush()
        expected = os.pread(marker.fileno(), 32, 0).hex()
        value = base64.b64encode(os.fsencode(marker.name)).decode("ascii")
        found = probe.ssh(
            vm,
            r"""
path=$(printf %s "$1" | base64 -d)
test "$(readlink -f -- "$path")" = "$path" && test -w "$path" || exit 1
od -An -tx1 -N32 -- "$path" | tr -d ' \n'
""",
            value,
        )
        probe.check(expected == found)


def _idle(db):
    return (
        not db.execute("SELECT 1 FROM jobs WHERE finished IS NULL LIMIT 1").fetchone()
        and not db.execute(
            "SELECT 1 FROM setting WHERE key LIKE 'claim-maintenance:%' "
            "AND CAST(value AS REAL)>? LIMIT 1",
            (time.time(),),
        ).fetchone()
    )


def _protect(workspace, vm):
    shared = Path(vm["share"])
    for path in (
        workspace.directory.parent.resolve(),
        Path(vm["base"]).resolve(),
        Path(vm["lima"]).resolve(),
    ):
        require(
            not path.is_relative_to(shared) and not shared.is_relative_to(path),
            "Hub 상태와 Colima 구성을 프로젝트 공유 폴더 밖에 두세요.",
        )


def _eligible(workspace, db):
    require(
        _idle(db) and not workspace.setting(db, "cache_in_progress"),
        "실행·대기·정리를 모두 마친 뒤 VM 연결을 바꾸세요.",
    )
    policy = workspace.setting(db, "policy", {})
    require(
        not policy.get("maintenance") and not policy.get("gpu_slots"),
        "Colima를 연결하려면 전용 빌더 정리와 GPU 예약을 먼저 끄세요.",
    )
    require(not policy.get("_colima"), "기존 연결을 먼저 해제하세요.")


def readiness_window():
    return 180 if sys.platform == "darwin" else 60


def _initial_inspection(vm):
    # Colima can report cluster-info before the built-in Deployments have been applied.
    until = time.monotonic() + readiness_window()
    while True:
        try:
            return probe.inspect(vm)
        except probe.Unavailable as exc:
            if (
                not vm["managed"]
                or not vm["kubernetes"]
                or exc.reason != "colima_cluster_unavailable"
                or time.monotonic() >= until
            ):
                raise
            time.sleep(min(2, max(0, until - time.monotonic())))


def _connect(workspace, vm):
    facts, boot = _initial_inspection(vm)
    _verify_share(vm)
    vm = {**vm, **facts}
    from joongi_hub.workspace import DEFAULTS

    with workspace.db() as db:
        _eligible(workspace, db)
        policy = workspace.setting(db, "policy", DEFAULTS)
        workspace.save(db, "policy", {**policy, "_colima": vm})
        workspace.save(
            db, "colima_state", {"state": "ready", "boot": boot if vm["managed"] else None}
        )
        db.execute("DELETE FROM setting WHERE key='capacity'")
    return vm


def attach(workspace, name, share, *, kubernetes=False):
    vm = record(name, share, kubernetes=kubernetes)
    _protect(workspace, vm)
    with lock(workspace):
        with workspace.db() as db:
            _eligible(workspace, db)
        probe.identity(vm)
        return _connect(workspace, vm)


def lock(workspace):
    return CredentialLock(workspace.directory / "colima.lock", timeout=3)


def _start_args(vm):
    if "paths" in vm:
        # Resume the verified profile. Repeating creation flags can override saved VM settings.
        return [
            "colima",
            "start",
            "--profile",
            vm["name"],
            "--activate=false",
            "--ssh-config=false",
            "--save-config=false",
        ]
    args = [
        "colima",
        "start",
        "--profile",
        vm["name"],
        "--runtime",
        "docker",
        "--activate=false",
        "--ssh-config=false",
        "--mount",
        vm["share"] + ":w",
        "--cpus",
        str(vm["cpus"]),
        "--memory",
        str(vm["memory"]),
        "--disk",
        str(vm["disk"]),
        "--port-forwarder=grpc",
        "--mount-type",
        "virtiofs" if sys.platform == "darwin" else "9p",
    ]
    if sys.platform == "darwin":
        args.extend(["--vm-type", "vz"])
    if vm["kubernetes"]:
        args.extend(
            [
                "--kubernetes",
                "--kubernetes-version",
                K3S,
                "--k3s-arg=--disable=traefik",
                "--k3s-arg=--disable=gateway-api-crd",
                "--k3s-arg=--disable=servicelb",
                "--k3s-arg=--disable=local-storage",
                "--k3s-arg=--node-name=jh-local",
            ]
        )
    return args


# Match a fixed vocabulary only. Even stderr can contain private paths, URLs and tokens.
BOOT_MARKERS = {
    "vm_start": (b"error starting vm", b"creating and starting"),
    "vm_booted": (b"ready. run", b"ready. you can now", b"instance is running"),
    "guest_agent": (b"guest agent", b"guestagent"),
    "cloud_init": (b"cloud-init", b"boot scripts", b"boot script"),
    "host_agent": (b"hostagent", b"host agent"),
    "mount": (b"mounting", b"mount failed", b"virtiofs", b"9p:"),
    "transfer": (b"limactl copy", b"scp:", b"rsync:"),
    "ssh": (b"ssh failed", b"ssh: ", b"ssh connection", b"ssh socket"),
    "failed_download": (b"failed to download", b"error downloading", b"curl:", b"sha sum"),
    "cache": (b"cache dir", b"missing file", b"no such file", b"not found"),
    "disk": (b"no space left", b"disk image", b"runtime disk", b"insufficient disk"),
    "socket": (b"already in use", b"cannot assign", b"socket path", b"path too long"),
    "transport": (b"connection refused", b"connection reset", b"unreachable", b"no such host"),
    "timeout": (b"timed out", b"timeout", b"deadline exceeded", b"not ready"),
    "docker_setup": (b"provisioning docker", b"starting docker", b"docker daemon"),
    "docker_context": (b"docker context", b"creating and configuring docker"),
    "cluster_setup": (b"provisioning kubernetes", b"downloading and installing", b"k3s-install"),
    "image_load": (b"loading oci images", b"docker load", b"airgap-images"),
    "cluster_start": (b"starting kubernetes", b"k3s.service", b"cluster-info"),
    "client_config": (b"kubeconfig", b"updating config", b"kubectl config"),
    "exec": (b"executable file", b"exec format", b"command not found"),
    "unsupported": (b"unsupported", b"not supported", b"invalid value"),
}


def boot_markers(tail):
    lines = tail.lower()
    return [k for k, words in BOOT_MARKERS.items() if any(w in lines for w in words)]


class BootFailure(probe.Unavailable):
    def __init__(self, tail, code):
        super().__init__("colima_boot_timeout" if code is None else boot_reason(tail))
        self.markers = boot_markers(tail)
        if code is not None:
            self.returncode = code


def boot_reason(tail):
    # Colima announces "runtime: docker+k3s" before even trying to boot Lima.
    lines = [line for line in tail.splitlines() if b"runtime: docker+k3s" not in line.lower()]
    tail = b"\n".join([line for line in lines if b"level=fatal" in line] or lines[-4:])
    for reason, pattern in (
        ("arguments", rb"unknown (flag|command)|invalid (flag|argument)|not supported.*flag"),
        ("permission", rb"permission denied|operation not permitted|unauthorized"),
        ("virtualization", rb"hv_error|hypervisor|/dev/kvm|not support.*virtualization|hv_vmx"),
        (
            "download",
            rb"failed to download|checksum|timeout.*https|temporary failure|tls handshake",
        ),
        ("vm", rb"error starting vm|creating and starting|limactl start"),
        ("cluster", rb"k3s|kubernetes|kubectl"),
        (
            "engine",
            rb"docker daemon|container runtime|docker\.sock|(?:starting|provisioning) docker",
        ),
    ):
        if re.search(pattern, tail, re.I):
            return "colima_boot_" + reason
    return "colima_boot_unknown"


def boot_timeout(*, kubernetes, resume):
    # A cold Docker + k3s boot on Intel Macs can exceed eight minutes loading OCI images.
    return 1200 if sys.platform == "darwin" and kubernetes and not resume else 480


def _boot(vm, policy):
    override = Path(vm["lima"]) / "_config" / "override.yaml"
    probe.check(override.resolve(strict=True) == override and override.read_bytes() == LOOPBACK)
    if (
        probe.host_memory() < vm["memory"] * 1024 + policy["memory_reserve"]
        or shutil.disk_usage(vm["home"]).free // MIB < policy["disk_reserve"] + 2048
    ):
        raise probe.Unavailable("colima_host_reserve")
    with tempfile.TemporaryFile() as diagnostics:
        try:
            code = subprocess.run(
                _start_args(vm),
                cwd="/",
                env=probe.environment(vm),
                stdin=subprocess.DEVNULL,
                stdout=diagnostics,
                stderr=subprocess.STDOUT,
                timeout=boot_timeout(kubernetes=vm["kubernetes"], resume="paths" in vm),
                check=False,
            ).returncode
        except subprocess.TimeoutExpired:
            code = None
        if code != 0:
            diagnostics.seek(max(0, diagnostics.tell() - 32768))
            raise BootFailure(diagnostics.read(32768), code)


def create(workspace, share, *, kubernetes=False, cpus=2, memory=4, disk=30):
    from joongi_hub.workspace import DEFAULTS, integer

    integer(cpus, 1, 64)
    integer(memory, 2, 256)
    integer(disk, 10, 4096)
    name = "jh-" + secrets.token_hex(4)
    home = Path.home().resolve() / ("." + name)
    vm = record(name, share, home=home.parent, managed=True, kubernetes=kubernetes)
    _protect(workspace, vm)
    with lock(workspace):
        with workspace.db() as db:
            _eligible(workspace, db)
            policy = workspace.setting(db, "policy", DEFAULTS)
        home.mkdir(mode=0o700)
        vm = record(name, share, home=home, managed=True, kubernetes=kubernetes)
        Path(vm["base"]).mkdir(mode=0o700)
        overrides = Path(vm["lima"]) / "_config"
        overrides.mkdir(mode=0o700, parents=True)
        (overrides / "override.yaml").write_bytes(LOOPBACK)
        vm.update(cpus=cpus, memory=memory, disk=disk)
        with workspace.db() as db:
            workspace.save(
                db,
                "colima_setup",
                {
                    "home": str(home),
                    "name": name,
                    "paths": {k: probe.location(vm[k]) for k in ("home", "base", "lima", "share")},
                },
            )
        _boot(vm, policy)
        bound = _connect(workspace, vm)
        with workspace.db() as db:
            db.execute("DELETE FROM setting WHERE key='colima_setup'")
        return bound


def setup_preset(vm, spec, raw, root):
    if not vm:
        require(sys.platform != "darwin", WAIT["colima_not_configured"])
        return
    if spec["backend"] == "compose" and "docker_socket" not in raw:
        spec["docker_socket"] = str(probe.socket_path(vm))
    spec["_colima_id"] = vm["id"]
    validate_preset(vm, spec, root)


def validate_preset(vm, spec, root):
    if not vm and "_colima_id" not in spec:
        return
    require(
        vm and spec.get("_colima_id") == vm["id"],
        "Colima 연결이 바뀌었습니다. 소유자가 실행 구성을 다시 저장하세요.",
    )
    root = Path(root)
    try:
        probe.check(
            probe.location(vm["share"]) == vm["paths"]["share"]
            and root.is_relative_to(vm["share"])
            and root.resolve(strict=True) == root
        )
    except probe.ERRORS:
        raise RpcError(-32602, "Colima에 공유한 프로젝트 폴더 안의 경로를 지정하세요.") from None
    require(not spec.get("gpu"), "Colima 작업은 GPU 예약을 지원하지 않습니다.")
    if spec["backend"] == "compose":
        require(
            spec["docker_socket"] == str(probe.socket_path(vm)),
            "선택한 Colima 프로필의 Docker 소켓만 사용할 수 있습니다.",
        )
        require(
            not (
                spec.get("database")
                or spec.get("database_client")
                or spec.get("_env_ref")
                or spec.get("script_language")
            ),
            "Colima의 Compose에는 비밀 파일을 전달할 수 없습니다. k3s 구성을 확인하세요.",
        )
    else:
        from joongi_hub.workspace_runtime import kube_credentials

        try:
            probe.check(
                not Path(spec["kubeconfig"]).resolve(strict=True).is_relative_to(vm["share"])
            )
            _, selected = kube_credentials(
                Path(spec["kubeconfig"]),
                spec["context"],
                spec["namespace"],
                spec["kubeconfig_hash"],
            )
            probe.verify_cluster(vm, selected)
        except probe.ERRORS:
            raise RpcError(
                -32602, "Colima k3s 주소와 CA에 맞는 전용 계정 파일을 공유 폴더 밖에 두세요."
            ) from None


def _binding(workspace):
    with workspace.db(write=False) as db:
        policy = workspace.setting(db, "policy", {})
        return policy.get("_colima"), workspace.setting(db, "colima_state", {}), policy


def _save_state(workspace, state):
    with workspace.db() as db:
        workspace.save(db, "colima_state", state)
        db.execute("DELETE FROM setting WHERE key='capacity'")


def blocked(workspace, db):
    return workspace.setting(db, "colima_state", {}).get("state") in (
        "starting",
        "stopping",
        "stopped",
    )


def _running(vm):
    result = probe.command(
        vm, "limactl", "list", "--format", "{{.Status}}", Path(vm["instance"]).name
    )
    probe.check(result in ("Running", "Stopped"), "colima_unavailable")
    return result == "Running"


def start(workspace, *, expected=None):
    with lock(workspace):
        vm, state, policy = _binding(workspace)
        if expected is not None and expected != vm:
            raise probe.Unavailable("colima_identity_changed")
        require(vm and vm["managed"], "기존 Colima VM은 소유자가 직접 시작하세요.")
        if expected is not None and state.get("state") not in ("starting", "stopping", "stopped"):
            return
        # Match Colima's restart guard, but only for the remainder of a recent shutdown.
        # The guard alone never establishes readiness or ownership.
        if state.get("state") == "stopped" and "stopped_at" in state:
            delay = state["stopped_at"] + 3 - time.time()
            if 0 < delay <= 3:
                time.sleep(delay)
        probe.check(probe.identity(vm) == vm["paths"])
        if _running(vm):
            facts, boot = probe.inspect(vm)
            probe.check(all(vm[k] == v for k, v in facts.items()))
            _verify_share(vm)
            _save_state(
                workspace,
                {"state": "ready", "boot": boot}
                if state.get("boot") == boot
                else {"state": "external"},
            )
            return
        with workspace.db() as db:
            policy = workspace.setting(db, "policy", {})
            probe.check(policy.get("_colima") == vm)
            if expected is not None and (
                policy.get("pause_new")
                or not db.execute(
                    "SELECT 1 FROM jobs WHERE target IS NULL AND finished IS NULL LIMIT 1"
                ).fetchone()
            ):
                workspace.save(db, "colima_state", {"state": "stopped"})
                return
            workspace.save(db, "colima_state", {"state": "starting"})
        try:
            _boot(vm, policy)
        except probe.ERRORS as exc:
            _save_state(
                workspace,
                {
                    "state": "stopped",
                    "reason": getattr(exc, "reason", "colima_unavailable"),
                    "markers": getattr(exc, "markers", []),
                },
            )
            raise
        facts, boot = _initial_inspection(vm)
        probe.check(all(vm[k] == v for k, v in facts.items()))
        _verify_share(vm)
        _save_state(workspace, {"state": "ready", "boot": boot})


def _dedicated(vm, boot):
    facts, actual = probe.inspect(vm)
    probe.check(all(vm[k] == v for k, v in facts.items()))
    if actual != boot:
        return False
    expected = set()
    if vm["kubernetes"]:
        controllers, expected = probe.system_pods(vm)
        if controllers != vm.get("controllers"):
            return False
    result = probe.command(
        vm,
        "docker",
        "--host",
        probe.endpoint(vm),
        "ps",
        "--format",
        '{{.ID}} {{.Label "io.kubernetes.pod.namespace"}} {{.Label "io.kubernetes.pod.uid"}}',
    )
    return all(
        re.fullmatch(r"[0-9a-f]+ kube-system [0-9a-f-]{36}", line) and line.split()[2] in expected
        for line in result.splitlines()
    )


def stop(workspace, *, expected=None):
    with lock(workspace):
        vm, state, _ = _binding(workspace)
        automatic = expected is not None
        if automatic and expected != vm:
            return
        require(vm and vm["managed"], "기존 Colima VM은 소유자가 직접 중지하세요.")
        with workspace.db() as db:
            if not _idle(db) and automatic:
                return
            require(_idle(db), "작업이나 예약이 남아 있습니다.")
        if state.get("state") == "stopped":
            return
        if not state.get("boot") or not _dedicated(vm, state["boot"]):
            _save_state(workspace, {**state, "reason": "colima_busy"})
            if not automatic:
                raise probe.Unavailable("colima_busy")
            return
        # A concurrent submission can queue, but cannot launch in this transition.
        with workspace.db() as db:
            if not _idle(db):
                return
            workspace.save(db, "colima_state", {**state, "state": "stopping"})
            # Only clear the previous use. A submission during shutdown marks the new one.
            db.execute("DELETE FROM setting WHERE key='colima_used'")
        try:
            probe.command(vm, "colima", "stop", "--profile", vm["name"], timeout=100)
        except probe.ERRORS:
            _save_state(workspace, {**state, "state": "stopping", "reason": "colima_unavailable"})
            raise
        _save_state(workspace, {"state": "stopped", "stopped_at": time.time()})


def detach(workspace):
    with lock(workspace), workspace.db() as db:
        require(_idle(db), "작업을 모두 정리한 뒤 VM 연결을 해제하세요.")
        policy = workspace.setting(db, "policy", {})
        require(policy.get("_colima"), "연결한 Colima VM이 없습니다.")
        workspace.save(db, "policy", {**policy, "_colima": None})
        db.execute("DELETE FROM setting WHERE key IN ('colima_state','capacity','colima_used')")


def wake(workspace, policy):
    vm = policy.get("_colima")
    if not vm or not vm["managed"] or policy["pause_new"]:
        return None
    with workspace.db(write=False) as db:
        state = workspace.setting(db, "colima_state", {}).get("state")
    if state in ("starting", "stopping", "stopped"):
        try:
            start(workspace, expected=vm)
        except (RpcError, *probe.ERRORS) as exc:
            return getattr(exc, "reason", "colima_unavailable")
    return None


def release(workspace, policy):
    """Only a worker that serviced this binding can retire it."""
    vm = policy.get("_colima")
    if vm and vm["managed"]:
        with workspace.db(write=False) as db:
            if not _idle(db) or workspace.setting(db, "policy", {}).get("_colima") != vm:
                return
        try:
            stop(workspace, expected=vm)
        except (RpcError, *probe.ERRORS) as exc:
            with workspace.db() as db:
                if workspace.setting(db, "policy", {}).get("_colima") == vm:
                    state = workspace.setting(db, "colima_state", {})
                    workspace.save(
                        db,
                        "colima_state",
                        {**state, "reason": getattr(exc, "reason", "colima_unavailable")},
                    )


def public(policy, state):
    vm = policy.get("_colima")
    if not vm and workspace_disks.platform_name() != "macos":
        return {}
    result = {"connected": bool(vm), "state": state.get("state", "not_configured")}
    if vm:
        result.update(
            managed=vm["managed"],
            kubernetes=vm["kubernetes"],
            lifecycle=(
                "마지막 작업 정리 후 Hub가 켠 전용 VM만 중지합니다. 보존 볼륨은 남습니다."
                if vm["managed"]
                else "기존 VM과 보존 볼륨은 그대로 둡니다."
            ),
            approval="실행 구성은 소유자가 검토합니다. 요청한 작업만 권한 범위에서 중지하세요.",
        )
    reason = state.get("reason") if vm else "colima_not_configured"
    if reason in WAIT:
        result.update(reason=reason, guidance=WAIT[reason])
    return {"colima": result}


def cpu_guidance(policy, capacity, requested):
    """Describe the last valid reading. Reservations are already in available."""
    if not capacity or capacity.get("error") or not capacity.get("available"):
        return WAIT["colima_capacity_unknown"]
    left = capacity["available"]["cpu_millicores"]
    if left >= requested:
        return "최근 측정에서 CPU 여유가 생겼습니다. 다시 제출하지 말고 배정을 기다리세요."
    host = max(0, capacity["cpu_host_millicores"] - policy["cpu_reserve"])
    guest = capacity["cpu_vm_millicores"]
    if guest < requested and host < requested:
        action = "호스트와 VM 양쪽의 CPU 여유가 부족합니다."
    elif guest < requested:
        action = "VM의 CPU 여유가 부족합니다. VM 내부 부하를 확인하세요."
    elif host < requested:
        action = "호스트의 CPU 여유가 부족합니다. 다른 앱의 부하를 확인하세요."
    else:
        action = "공용 CPU 한도와 이미 배정한 작업의 예약량을 확인하세요."
    return (
        f"{action} CPU 요청 {requested}m, 배정 가능 {left}m입니다. "
        f"예약 차감 전 호스트 {capacity['cpu_host_millicores']}m"
        f"(보호분 {policy['cpu_reserve']}m), VM {guest}m. "
        "같은 작업을 다시 제출하지 마세요."
    )


def owner_status(workspace):
    if not workspace.path.exists():
        return {"connected": False}
    vm, state, policy = _binding(workspace)
    status = public(policy, state).get("colima", {"connected": False})
    if vm:
        status.update(
            profile=vm["name"],
            docker_socket=str(probe.socket_path(vm)),
            share=vm["share"],
            colima_home=vm["base"],
        )
        if vm["managed"] and vm["kubernetes"]:
            status["admin_config"] = probe.environment(vm)["KUBECONFIG"]
            status["context"] = profile(vm["name"])
        try:
            probe.verify(vm)
            status.update(reachable=True)
        except probe.ERRORS as exc:
            code = getattr(exc, "reason", "colima_unavailable")
            status.update(reachable=False)
            if status["state"] != "stopped":
                status.update(reason=code, guidance=WAIT[code])
    with workspace.db(write=False) as db:
        if setup := workspace.setting(db, "colima_setup"):
            status["incomplete_setup"] = setup
    return status


def register(operations):
    parser = operations.add_parser("colima", help="Connect or manage a reviewed Colima VM")
    actions = parser.add_subparsers(dest="action", required=True)
    create = actions.add_parser("create", help="Boot a new, private profile")
    create.add_argument("--cpus", type=int, default=2)
    create.add_argument("--memory", type=int, default=4, help="GiB")
    create.add_argument("--disk", type=int, default=30, help="GiB")
    attach = actions.add_parser("attach", help="Use an existing running Docker profile")
    attach.add_argument("profile")
    for action in (create, attach):
        action.add_argument("--share", required=True, type=Path)
        action.add_argument("--kubernetes", action="store_true")
    for action_name in ("status", "start", "stop", "detach"):
        actions.add_parser(action_name)


def cli(workspace, args):
    try:
        if args.action == "create":
            create(
                workspace,
                args.share,
                cpus=args.cpus,
                memory=args.memory,
                disk=args.disk,
                kubernetes=args.kubernetes,
            )
        elif args.action == "attach":
            attach(workspace, args.profile, args.share, kubernetes=args.kubernetes)
        elif args.action == "start":
            start(workspace)
            workspace.wake()
        elif args.action == "stop":
            stop(workspace)
        elif args.action == "detach":
            detach(workspace)
        return owner_status(workspace)
    except probe.ERRORS as exc:
        code = getattr(exc, "reason", "colima_unavailable")
        raise RpcError(
            -32602,
            WAIT.get(code, f"Colima 시작 실패 ({code}).")
            + " workspace colima status로 확인하세요.",
        ) from None
