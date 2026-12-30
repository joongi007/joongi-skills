"""Local workload adapters and passive admission samples."""

import errno
import json
import os
import re
import selectors
import shutil
import socket
import subprocess
import tempfile
import time
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from joongi_hub import (
    compose_objects,
    kube_forward,
    kube_guard,
    kube_objects,
    kube_resources,
    kube_volumes,
    workspace_databases,
    workspace_inputs,
    workspace_metrics,
)
from joongi_hub._vendor import yaml
from joongi_hub.workspace_volumes import checked_directory, require_ignored, volume_path

MIB = 1024**2
LABEL = "io.joongi.workspace"


def client_environment(kube):
    result = {
        k: os.environ[k]
        for k in ("PATH", "HOME", "LANG", "USER", "DOCKER_CONFIG", "XDG_RUNTIME_DIR")
        if k in os.environ
    }
    if kube:
        result.update(KUBERC="off", KUBECTL_KUBERC="false")
    return result


def run(args, payload=None, timeout=20, limit=256 * 1024):
    with tempfile.TemporaryFile(dir="/dev/shm" if Path("/dev/shm").is_dir() else None) as source:
        if payload is not None:
            source.write(json.dumps(payload).encode())
            source.seek(0)
        environment = client_environment(args[0] == "kubectl")
        with (
            subprocess.Popen(
                args,
                stdin=source if payload is not None else subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                env=environment,
            ) as started,
            selectors.DefaultSelector() as waiting,
        ):
            deadline = time.monotonic() + timeout
            data = bytearray()
            try:
                if started.stdout is None:
                    raise ValueError("런타임 응답을 읽을 수 없습니다.")
                waiting.register(started.stdout, selectors.EVENT_READ)
                while True:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0 or not waiting.select(remaining):
                        raise subprocess.TimeoutExpired(args, timeout)
                    part = os.read(started.stdout.fileno(), min(16384, limit + 1 - len(data)))
                    if not part:
                        break
                    data.extend(part)
                    if len(data) > limit:
                        raise ValueError("런타임 응답 한도를 초과했습니다.")
                status = started.wait(max(0, deadline - time.monotonic()))
                if status:
                    raise subprocess.CalledProcessError(status, args)
            except BaseException:
                if started.poll() is None:
                    started.kill()
                raise
        encoding = "utf-16-le" if b"\0" in data[:24] else "utf-8-sig"
        return data.decode(encoding).lstrip("\ufeff").strip()


class HostPortInUse(ValueError):
    """A fixed loopback port is already occupied before Compose starts."""


def check_fixed_ports(preset):
    for unit in preset["components"].values():
        port = unit.get("host_port")
        if not isinstance(port, int):
            continue
        # Check only explicitly requested ports. Docker still decides the actual binding.
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
            # Winsock can reuse a port that a different listener still owns.
            if os.name != "nt":
                probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                probe.bind(("127.0.0.1", port))
            except OSError as exc:
                if exc.errno == errno.EADDRINUSE:
                    raise HostPortInUse from exc
                raise


class KubeConfigChanged(ValueError):
    """The approved cluster credentials no longer match the dedicated file."""


def kube_credentials(path, context, namespace, expected=None):
    """Compile one verified local context with self-contained credentials."""
    if path.is_symlink() or not path.is_file():
        raise ValueError("읽을 수 있는 전용 kubeconfig를 지정하세요.")
    with path.open("rb") as stream:
        data = stream.read(65537)
    if len(data) > 65536:
        raise ValueError("전용 kubeconfig는 64KiB까지 지원합니다.")
    digest = sha256(data).hexdigest()
    if expected is not None and digest != expected:
        raise KubeConfigChanged("등록된 kubeconfig가 변경되었습니다.")
    try:
        config = yaml.safe_load(data)
        selected = next(row["context"] for row in config["contexts"] if row["name"] == context)
        cluster = next(
            row["cluster"] for row in config["clusters"] if row["name"] == selected["cluster"]
        )
        user = next(row["user"] for row in config["users"] if row["name"] == selected["user"])
        server = urlsplit(cluster["server"])
    except (
        AttributeError,
        KeyError,
        TypeError,
        ValueError,
        StopIteration,
        RecursionError,
        yaml.YAMLError,
    ):
        raise ValueError("전용 kubeconfig의 context·cluster·user 설정을 확인하세요.") from None
    if (
        server.scheme != "https"
        or server.hostname not in {"localhost", "127.0.0.1", "::1"}
        or server.username is not None
        or server.path not in {"", "/"}
        or server.query
        or server.fragment
        or set(cluster) - {"server", "certificate-authority-data", "tls-server-name"}
    ):
        raise ValueError("k3s에는 TLS를 검증하는 loopback HTTPS 클러스터를 지정하세요.")
    if selected.get("namespace") != namespace:
        raise ValueError("kubeconfig context의 namespace를 전용 namespace와 일치시키세요.")
    fields = set(user)
    if fields not in ({"token"}, {"client-certificate-data", "client-key-data"}) or not all(
        isinstance(value, str) and value.strip() for value in user.values()
    ):
        raise ValueError(
            "kubeconfig에는 인라인 토큰 또는 인라인 클라이언트 인증서와 키를 사용하세요."
        )
    # Hand kubectl only the parsed context, not the original file, references or runtime hooks.
    minimal = {
        "apiVersion": "v1",
        "kind": "Config",
        "current-context": context,
        "contexts": [
            {
                "name": context,
                "context": {
                    "cluster": "workspace",
                    "user": "workspace",
                    "namespace": namespace,
                },
            }
        ],
        "clusters": [{"name": "workspace", "cluster": cluster}],
        "users": [{"name": "workspace", "user": user}],
    }
    return digest, minimal


def cluster_binding(config):
    # Hash the verified endpoint and trust material, never the replacement token.
    selection = {k: config[k] for k in ("clusters", "contexts", "current-context")}
    return sha256(json.dumps(selection, sort_keys=True).encode()).hexdigest()


def last_step(entry):
    """An absent Pod or failed read does not supersede observed startup progress."""
    if entry.get("exit_record"):
        return "checking_completion"
    for field in ("waiting", "note", "step_hint"):
        value = entry.get(field)
        if value and value not in {"waiting_for_pod", "runtime_unavailable", "cleanup_retry"}:
            return value
    return ""


def failed_start(entry):
    """Keep the last actionable step when a Job deadline races the final Pod status."""
    current = last_step(entry)
    reason, _, name = current.partition(":")
    if name in entry["preset"].get("steps", ()):
        if reason == "step_image_unavailable":
            return current
        if reason == "step_retry":
            return "step_start_failed:" + name
    return None


def job_timeout(entry):
    """Report the last observed step, not a diagnosis inferred from a delayed Job condition."""
    pending = last_step(entry)
    kind, _, name = pending.partition(":")
    if kind == "waiting_for_readiness" and name in entry["preset"].get("steps", ()):
        return "job_deadline_exceeded:" + name
    return "job_deadline_exceeded"


def finished_in_time(entry, deadline):
    """Compare the engine's UTC completion timestamp with the original reservation."""
    value = entry.get("finished_at")
    if not isinstance(value, str) or not value.endswith("Z"):
        return False
    # Python 3.10 accepts only 3 or 6 fractional digits, Docker emits up to 9.
    seconds, _, fraction = value[:-1].partition(".")
    if fraction and not re.fullmatch("[0-9]{1,9}", fraction):
        return False
    try:
        stamp = datetime.fromisoformat(seconds + "." + fraction.ljust(6, "0")[:6] + "+00:00")
        return entry["started"] <= stamp.timestamp() <= deadline
    except (OverflowError, ValueError, OSError):
        return False


def cleanup_config(runtime, entry):
    preset = entry["preset"]
    saved = entry.get("resource_ids", {}).get("cleanup")
    if not saved:
        raise KubeConfigChanged("기존 작업의 클러스터 식별 정보를 확인할 수 없습니다.")
    digest, config = kube_credentials(
        Path(preset["kubeconfig"]), preset["context"], preset["namespace"]
    )
    if cluster_binding(config) != saved["cluster"]:
        raise KubeConfigChanged("작업을 시작한 클러스터와 다릅니다.")
    candidate = {**preset, "kubeconfig_hash": digest}
    probe = {**entry, "preset": candidate}
    account = kube_guard.subject_review(runtime, probe, "authentication", "SelfSubjectReview", {})[
        "userInfo"
    ]
    namespace = preset["namespace"]
    if (
        not saved.get("account")
        or account.get("uid") != saved["account"]
        or (account.get("username") != "system:serviceaccount:" + namespace + ":" + kube_guard.ROLE)
    ):
        raise KubeConfigChanged("작업을 시작한 서비스 계정과 다릅니다.")
    meta = json.loads(runtime.kube(probe, "get", "ns", namespace, "-o", "json"))["metadata"]
    if (
        not saved.get("namespace")
        or meta.get("uid") != saved["namespace"]
        or meta.get("name") != namespace
        or meta.get("deletionTimestamp")
        or not preset.get("namespace_owner")
        or meta.get("labels", {}).get(kube_guard.OWNER) != preset["namespace_owner"]
    ):
        raise KubeConfigChanged("작업을 시작한 네임스페이스와 다릅니다.")
    return candidate


def host_sample(directory, policy, *, memory_bindings=None):
    disks = [directory, *map(Path, policy["storage_paths"])]
    linux_disk = min(shutil.disk_usage(path).free // MIB for path in disks)
    wsl = "microsoft" in os.uname().release.lower() if hasattr(os, "uname") else False
    extra: dict[str, Any] = {}
    gpu: str | int = "unknown"
    cpu = max(
        0,
        round(
            ((os.cpu_count() or 1) - (os.getloadavg()[0] if hasattr(os, "getloadavg") else 0))
            * 1000
        ),
    )
    if wsl:
        try:
            if not policy["windows_drives"]:
                raise ValueError("확인할 Windows 드라이브가 비어 있습니다.")
            windows = json.loads(
                run(
                    [
                        "powershell.exe",
                        "-NoProfile",
                        "-NonInteractive",
                        "-Command",
                        "$os=Get-CimInstance Win32_OperatingSystem;"
                        "$p=Get-CimInstance Win32_Processor;"
                        "@{memory_mib=[long][Math]::Floor($os.FreePhysicalMemory/1024);"
                        "cpu_millicores=[int](($p|ForEach-Object{"
                        "$_.NumberOfLogicalProcessors*(100-$_.LoadPercentage)*10"
                        "}|Measure-Object -Sum).Sum);"
                        "disks=@(Get-CimInstance Win32_LogicalDisk -Filter 'DriveType=3' |"
                        "ForEach-Object{@{id=$_.DeviceID;free_mib=[long]($_.FreeSpace/1MB)}})"
                        "}|ConvertTo-Json -Depth 4 -Compress",
                    ],
                    timeout=8,
                )
            )
            volumes = {d["id"]: d["free_mib"] for d in windows["disks"]}
            linux_disk = min(linux_disk, *(volumes[d] for d in policy["windows_drives"]))
            if type(windows["memory_mib"]) is not int or windows["memory_mib"] < 0:
                raise ValueError("Windows 메모리 상태를 확인할 수 없습니다.")
            extra["memory_windows_mib"] = windows["memory_mib"]
            cpu = min(cpu, windows["cpu_millicores"])
        except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
            return {
                "sampled_at": time.time(),
                "error": "windows_capacity_unknown",
                "gpu": "unknown",
            }
        if policy["gpu_slots"]:
            try:
                busy = run(
                    [
                        "powershell.exe",
                        "-NoProfile",
                        "-NonInteractive",
                        "-Command",
                        "$e=@(Get-CimInstance "
                        "Win32_PerfFormattedData_GPUPerformanceCounters_GPUEngine"
                        " -ErrorAction Stop); if(-not $e){exit 1};"
                        "$e|Group-Object { $_.Name -replace '^pid_[0-9]+_', '' } |"
                        "ForEach-Object{($_.Group|Measure-Object UtilizationPercentage -Sum).Sum}|"
                        "Measure-Object -Maximum|Select-Object -ExpandProperty Maximum",
                    ],
                    timeout=8,
                )
                gpu = max(0, min(100, int(float(busy))))
            except (OSError, ValueError, subprocess.SubprocessError):
                pass
    measured, memory, usage = workspace_metrics.host_memory(
        memory_bindings if policy.get("observability") else None
    )
    if wsl:
        extra["memory_linux_mib"] = memory
        if memory is not None:
            memory = min(memory, extra["memory_windows_mib"])
    elif memory is None and hasattr(os, "sysconf"):
        try:
            memory = os.sysconf("SC_AVPHYS_PAGES") * os.sysconf("SC_PAGE_SIZE") // MIB
        except (OSError, ValueError):
            pass
    if usage:
        extra["_memory_usage"] = {
            "sampled_at": measured,
            "scope": "wsl" if wsl else "linux",
            "linux_mib": extra.get("memory_linux_mib", memory),
            "windows_mib": extra.get("memory_windows_mib"),
            "jobs": usage,
        }
    return {
        **extra,
        "sampled_at": measured,
        "cpu_millicores": cpu,
        "memory_mib": memory,
        "disk_mib": linux_disk,
        "gpu": gpu,
    }


def compose_model(entry, check_source=True):
    services = {}
    volumes = {}
    preset = entry["preset"]
    for name, unit in preset["components"].items():
        service = {
            "image": unit["image"],
            "pull_policy": "never",
            "read_only": True,
            "cap_drop": ["ALL"],
            "security_opt": ["no-new-privileges:true"],
            "cpus": unit["cpu_millicores"] / 1000,
            "mem_limit": f"{unit['memory_mib']}m",
            "memswap_limit": f"{unit['memory_mib']}m",
            "pids_limit": 256,
            "volumes": [],
            "tmpfs": ["/tmp:size=64m"],
            "logging": {"driver": "json-file", "options": {"max-size": "2m", "max-file": "2"}},
            "labels": compose_objects.labels(entry),
        }
        if preset.get("script_language"):
            service.update(
                user="65534:65534",
                entrypoint=workspace_inputs.command(preset),
                command=[],
                logging={"driver": "none"},
                pids_limit=64,
                network_mode="none",
            )
        elif unit.get("command"):
            service["entrypoint"] = [value.replace("$", "$$") for value in unit["command"]]
            service["command"] = []
        if preset.get("steps"):
            service["user"] = "1000:1000"
            if "ready" in unit:
                service["healthcheck"] = {
                    "test": ["CMD", *[arg.replace("$", "$$") for arg in unit["ready"]]],
                    "interval": "1s",
                    "timeout": "2s",
                    "retries": 30,
                }
        if unit.get("environment"):
            service["environment"] = {
                key: value.replace("$", "$$") for key, value in unit["environment"].items()
            }
        if preset.get("gpu"):
            service["gpus"] = "all"
        if preset.get("network", "none" if preset["kind"] == "job" else "default") == "none":
            service["network_mode"] = "none"
        if unit.get("host_port"):
            external = "" if unit["host_port"] == "auto" else unit["host_port"]
            service["ports"] = [f"127.0.0.1:{external}:{unit['port']}"]
        if unit.get("source"):
            source = Path(entry["root"]) / unit["source"]
            if check_source and (source.resolve() != source or not source.is_dir()):
                raise ValueError("등록한 소스 경로가 변경되었습니다.")
            service["volumes"].append(
                {
                    "type": "bind",
                    "source": str(source).replace("$", "$$"),
                    "target": "/workspace",
                    "read_only": True,
                    "bind": {"create_host_path": False},
                }
            )
            service["working_dir"] = "/workspace"
        if unit.get("data"):
            if unit.get("data_scope") == "project":
                local = volume_path(entry["root"], entry["profile"], entry["name"], name)
                if hasattr(os, "getuid") and os.getuid() != 0:
                    service["user"] = f"{os.getuid()}:{os.getgid()}"
                service["volumes"].append(
                    {
                        "type": "bind",
                        "source": str(local).replace("$", "$$"),
                        "target": unit["data"],
                        "bind": {"create_host_path": False},
                    }
                )
            else:
                key = entry["volume_prefix"] + "-" + name
                volumes[name] = {"name": key}
                service["volumes"].append(
                    {"type": "volume", "source": name, "target": unit["data"]}
                )
        if preset.get("database"):
            workspace_databases.configure(service, entry)
        services[name] = service
    model = {"services": services, "volumes": volumes}
    if preset.get("database"):
        model["networks"] = {
            "default": {"driver_opts": {"com.docker.network.bridge.enable_ip_masquerade": "false"}},
            "clients": {"internal": True},
        }
    if preset.get("database_client"):
        service = next(iter(services.values()))
        service.pop("network_mode", None)
        model["networks"] = {
            "default": {"external": True, "name": "jh-" + preset["_provider"] + "_clients"}
        }
    if preset.get("steps"):
        model["networks"] = {"default": {"internal": True}}
    if entry.get("resource_ids", {}).get("intent"):
        if any("network_mode" not in service for service in services.values()):
            model.setdefault("networks", {"default": {}})
        for network in model.get("networks", {}).values():
            if not network.get("external"):
                network["labels"] = compose_objects.labels(entry)
    return model


def kubernetes_model(entry, secrets=None):
    preset = entry["preset"]
    objects = []
    for name, unit in preset["components"].items():
        identity = f"jh-{entry['id']}-{name}"
        labels = {LABEL: entry["id"], "app.kubernetes.io/name": identity}
        if preset.get("database") or preset.get("database_client"):
            labels[kube_guard.TARGET] = preset.get("database_client", entry["name"]).split("/")[-1]
        metadata = {"name": identity, "namespace": preset["namespace"], "labels": labels}
        container = {
            "name": name,
            "image": unit["image"],
            "imagePullPolicy": "Never",
            "resources": kube_resources.requirements(unit, preset),
            "securityContext": {
                "allowPrivilegeEscalation": False,
                "readOnlyRootFilesystem": True,
                "capabilities": {"drop": ["ALL"]},
                "runAsNonRoot": True,
                "runAsUser": 1000,
            },
            "volumeMounts": [{"name": "scratch", "mountPath": "/tmp"}],
        }
        pod: dict[str, Any] = {
            "serviceAccountName": "jh-workload",
            "terminationGracePeriodSeconds": 5,
            "automountServiceAccountToken": False,
            "enableServiceLinks": False,
            "securityContext": {"seccompProfile": {"type": "RuntimeDefault"}},
            "containers": [container],
            "volumes": [{"name": "scratch", "emptyDir": {"sizeLimit": "64Mi"}}],
        }
        if preset.get("script_language"):
            container["command"] = workspace_inputs.command(preset)
        elif unit.get("command"):
            container["command"] = unit["command"]
        if unit.get("environment"):
            container["env"] = [
                {"name": key, "value": value} for key, value in unit["environment"].items()
            ]
        if secrets:
            if len(preset["components"]) != 1 or any(
                not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,79}", key) for key in secrets
            ):
                raise ValueError("전용 컨테이너와 유효한 키 이름을 사용하세요.")
            # No env, generated manifests on disk, token mounts or extra containers.
            secret_name = identity + "-input"
            objects.append(
                {
                    "apiVersion": "v1",
                    "kind": "Secret",
                    "immutable": True,
                    "type": "Opaque",
                    "metadata": {**metadata, "name": secret_name},
                    "stringData": secrets,
                }
            )
            pod["securityContext"]["fsGroup"] = 1000
            pod["volumes"].append(
                {"name": "jh-input", "secret": {"secretName": secret_name, "defaultMode": 0o440}}
            )
            container["volumeMounts"].append(
                {"name": "jh-input", "mountPath": "/run/secrets", "readOnly": True}
            )
            if preset.get("database"):
                workspace_databases.kubernetes(pod, container, entry)
        if unit.get("data"):
            # Match the owner of the previously verified local PV. Never run as host root.
            uid = getattr(os, "getuid", lambda: 1000)() or 1000
            container["securityContext"].update(runAsUser=uid, runAsGroup=uid)
            pod["securityContext"]["fsGroup"] = uid
            container["volumeMounts"].append({"name": "data", "mountPath": unit["data"]})
            pod["volumes"].append(
                {"name": "data", "persistentVolumeClaim": {"claimName": unit["claim"]}}
            )
        if unit.get("port"):
            port = unit["port"]
            container["ports"] = [{"containerPort": port}]
            if preset["kind"] == "service":
                container.setdefault(
                    "readinessProbe", {"tcpSocket": {"port": port}, "periodSeconds": 2}
                )
                objects.append(
                    {
                        "apiVersion": "v1",
                        "kind": "Service",
                        "metadata": metadata,
                        "spec": {"selector": labels, "ports": [{"port": port, "targetPort": port}]},
                    }
                )
        template = {"metadata": {"labels": labels}, "spec": pod}
        if preset["kind"] == "job":
            pod["restartPolicy"] = "Never"
            objects.append(
                {
                    "apiVersion": "batch/v1",
                    "kind": "Job",
                    "metadata": metadata,
                    "spec": {
                        "template": template,
                        "backoffLimit": 0,
                        "activeDeadlineSeconds": preset["seconds"],
                    },
                }
            )
        else:
            objects.append(
                {
                    "apiVersion": "apps/v1",
                    "kind": "Deployment",
                    "metadata": metadata,
                    "spec": {
                        "selector": {"matchLabels": labels},
                        "template": template,
                        "replicas": unit.get("replicas", 1),
                        "strategy": {"type": "Recreate"},
                    },
                }
            )
    if steps := preset.get("steps"):
        # Native sidecars share only localhost. Each gets a separate scratch volume.
        jobs = {obj["spec"]["template"]["spec"]["containers"][0]["name"]: obj for obj in objects}
        main_job = jobs[steps[-1]]
        pod = main_job["spec"]["template"]["spec"]
        pod["initContainers"] = []
        for name in steps[:-1]:
            container = jobs[name]["spec"]["template"]["spec"]["containers"][0]
            scratch = "tmp-" + name
            pod["volumes"].append({"name": scratch, "emptyDir": {"sizeLimit": "64Mi"}})
            container["volumeMounts"][0]["name"] = scratch
            container["restartPolicy"] = "Always"
            container["startupProbe"] = {
                "exec": {"command": preset["components"][name]["ready"]},
                "periodSeconds": 1,
                "timeoutSeconds": 2,
                "failureThreshold": 30,
            }
            pod["initContainers"].append(container)
        objects = [main_job]
    return {"apiVersion": "v1", "kind": "List", "items": objects}


def checked_steps(entry, actual):
    expected = kubernetes_model(entry)["items"][0]["spec"]["template"]["spec"]
    pod = actual["spec"]["template"]["spec"]
    if (
        pod.get("serviceAccountName") != expected["serviceAccountName"]
        or pod.get("automountServiceAccountToken") is not False
        or pod.get("restartPolicy") != "Never"
        or pod.get("volumes") != expected["volumes"]
    ):
        return False
    for role in ("initContainers", "containers"):
        if len(pod.get(role, ())) != len(expected[role]):
            return False
        for got, want in zip(pod[role], expected[role], strict=True):
            if (
                any(
                    got.get(k) != want.get(k)
                    for k in (
                        "name",
                        "image",
                        "imagePullPolicy",
                        "command",
                        "env",
                        "restartPolicy",
                        "volumeMounts",
                        "securityContext",
                    )
                )
                or got.get("args")
                or got.get("envFrom")
            ):
                return False
            if not kube_resources.same_limits(got.get("resources"), want["resources"]):
                return False
            if (
                role == "initContainers"
                and got.get("startupProbe", {}).get("exec") != want["startupProbe"]["exec"]
            ):
                return False
    return True


def matching_controller(entry, obj):
    cfg = entry["preset"]
    name = obj["metadata"]["name"]
    spec = obj.get("spec", {}).get("template", {}).get("spec", {})
    containers = spec.get("containers", [])
    if len(containers) != 1 or spec.get("initContainers"):
        return False
    container = containers[0]
    component = container.get("name", "")
    unit = cfg["components"].get(component)
    if (
        not unit
        or name != f"jh-{entry['id']}-{component}"
        or spec.get("automountServiceAccountToken") is not False
        or spec.get("serviceAccountName") != kube_guard.RUNNER
        or container.get("image") != unit["image"]
        or container.get("imagePullPolicy") != "Never"
        or container.get("args")
        or container.get("envFrom")
    ):
        return False
    if (
        cfg.get("database")
        or cfg.get("database_client")
        or cfg.get("_env_ref")
        or cfg.get("_script_digest")
    ):
        template = next(
            item
            for item in kubernetes_model(entry, {"CHECK": "placeholder"})["items"]
            if item["kind"] in ("Deployment", "Job") and item["metadata"]["name"] == name
        )
        required = template["spec"]["template"]["spec"]
        target = required["containers"][0]
        if (
            spec.get("volumes") != required.get("volumes")
            or container.get("volumeMounts") != target.get("volumeMounts")
            or container.get("env", []) != target.get("env", [])
        ):
            return False
    expected = unit.get("command", [])
    if cfg.get("script_language"):
        expected = workspace_inputs.command(cfg)
    if cfg.get("database") == "valkey8":
        expected = workspace_databases.VALKEY
    return container.get("command", []) == expected


class Runtime:
    def __init__(self, command=run):
        self.command = command
        self.forwards = {}

    def close(self):
        kube_forward.stop(self)

    def docker(self, entry, *args, secrets=None):
        model = compose_model(entry, check_source=args[0] in ("up", "create"))
        if secrets:
            # Read-only services need file-backed secrets. Keep sources in tmpfs until up returns.
            if not Path("/dev/shm").is_dir():
                raise ValueError("Compose secrets require /dev/shm")
            with tempfile.TemporaryDirectory(prefix="jh-compose-", dir="/dev/shm") as folder:
                service = next(iter(model["services"].values()))
                service["logging"] = {"driver": "none"}
                model["secrets"] = {}
                for key, value in secrets.items():
                    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,79}", key):
                        raise ValueError("Invalid secret name")
                    path = Path(folder) / key
                    with os.fdopen(
                        os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb"
                    ) as f:
                        f.write(value.encode())
                    # Private 0700 parent on host. The container may run as a different UID.
                    path.chmod(0o444)
                    model["secrets"][key] = {"file": str(path)}
                service["secrets"] = [
                    {"source": k, "target": workspace_databases.SQL_FILE}
                    if k == "JH_BOOTSTRAP" and entry["preset"].get("database")
                    else k
                    for k in secrets
                ]
                return self.compose(entry, model, args)
        return self.compose(entry, model, args)

    def compose(self, entry, model, args):
        preset = entry["preset"]
        return self.command(
            [
                "docker",
                "--host",
                "unix://" + preset["docker_socket"],
                "compose",
                "--project-name",
                "jh-" + entry["id"],
                "--env-file",
                os.devnull,
                "--project-directory",
                entry["root"] if Path(entry["root"]).is_dir() else str(Path(os.devnull).parent),
                "--file",
                "-",
                *args,
            ],
            model,
        )

    def kube(self, entry, *args, payload=None, forward=None):
        preset = entry["preset"]
        _, config = kube_credentials(
            Path(preset["kubeconfig"]),
            preset["context"],
            preset["namespace"],
            preset["kubeconfig_hash"],
        )
        with tempfile.TemporaryDirectory(
            prefix="joongi-kube-", dir="/dev/shm" if Path("/dev/shm").is_dir() else None
        ) as directory:
            compiled = Path(directory) / "config.json"
            descriptor = os.open(compiled, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
                json.dump(config, stream)
            base = [
                "kubectl",
                "--kubeconfig",
                str(compiled),
                "--context",
                preset["context"],
                "--namespace",
                preset["namespace"],
            ]
            if forward is not None:
                return kube_forward.start([*base, *args], client_environment(True), forward)
            return self.command([*base, "--request-timeout=12s", *args], payload)

    def start(self, entry, *, secrets=None, verify=None):
        preset = entry["preset"]
        check_fixed_ports(preset)
        if preset["backend"] == "k3s":
            claims = [
                u["pvc_mib"]
                for u in preset["components"].values()
                if u.get("pvc_policy") in ("temporary", "retain")
                and not kube_volumes.find(self, entry, u["claim"])
            ]
            kube_guard.preflight(self, entry, claims, bool(secrets or preset.get("database")))
            if entry.get("cleanup_identity"):
                _, selected = kube_credentials(
                    Path(preset["kubeconfig"]),
                    preset["context"],
                    preset["namespace"],
                    preset["kubeconfig_hash"],
                )
                saved = {**entry["cleanup_identity"], "cluster": cluster_binding(selected)}
                entry["resource_ids"] = {"cleanup": saved}
                if remember := entry.get("record_objects"):
                    remember(entry["resource_ids"])
            if verify:
                verify()
        for name, unit in preset["components"].items():
            if preset["backend"] == "k3s" and unit.get("data"):
                kube_volumes.ensure(self, entry, name, unit)
            elif unit.get("data_scope") == "project":
                root = Path(entry["root"])
                target = volume_path(root, entry["profile"], entry["name"], name)
                require_ignored(root, target)
                checked_directory(root, target, create=True)
        if verify:
            verify()
        if callable(secrets):
            secrets = secrets()
        if preset.get("database"):
            secrets = workspace_databases.prepare(entry)
        if verify and secrets:
            verify()
        if preset["backend"] == "compose":
            compose_objects.create(self, entry, secrets, verify)
        else:
            payload = kubernetes_model(entry, secrets)
            kube_objects.create(self, entry, payload["items"], verify)
            if preset.get("database"):
                workspace_databases.check_target(self, entry)

    def check_project_pvc(self, entry, claim, target, storage_mib=None):
        if not target.is_dir():
            raise ValueError("로컬 PV 경로를 프로젝트에 먼저 준비하세요.")
        pvc = json.loads(self.kube(entry, "get", "pvc", claim, "-o", "json"))
        metadata, spec = pvc["metadata"], pvc["spec"]
        volume_name = spec.get("volumeName", "")
        if (
            pvc["status"]["phase"] != "Bound"
            or not isinstance(volume_name, str)
            or not re.fullmatch(r"[a-z0-9][a-z0-9.-]{0,252}", volume_name)
            or metadata.get("deletionTimestamp")
            or spec.get("volumeMode", "Filesystem") != "Filesystem"
        ):
            raise ValueError("프로젝트의 Filesystem PVC가 Bound 상태여야 합니다.")
        pv = json.loads(self.kube(entry, "get", "pv", volume_name, "-o", "json"))
        volume = pv["spec"]
        reference = volume.get("claimRef", {})
        if (
            reference.get("namespace") != entry["preset"]["namespace"]
            or reference.get("name") != claim
            or reference.get("uid") != metadata["uid"]
            or volume.get("local", {}).get("path") != str(target)
            or volume.get("persistentVolumeReclaimPolicy") != "Retain"
            or pv["metadata"].get("deletionTimestamp")
            or (
                storage_mib is not None
                and kube_resources.quantity(volume["capacity"]["storage"], "storage", upper=False)
                != storage_mib
            )
        ):
            raise ValueError("PVC는 이 프로젝트 경로의 Retain 로컬 PV에 연결해야 합니다.")

    def ports(self, entry):
        if entry["preset"]["backend"] == "k3s":
            return kube_forward.service(self, entry)
        ports = {}
        owned = None
        for name, unit in entry["preset"]["components"].items():
            if unit.get("host_port") == "auto":
                if owned is None:
                    owned = compose_objects.objects(self, entry)
                match = re.fullmatch(
                    r"127\.0\.0\.1:([0-9]{1,5})",
                    compose_objects.docker(self, entry, "port", owned[name], str(unit["port"])),
                )
                if not match or not 1 <= int(match[1]) <= 65535:
                    raise ValueError("invalid port mapping")
                ports[name] = int(match[1])
        return ports

    def state(self, entry):
        preset = entry["preset"]
        if preset["backend"] == "compose":
            return compose_objects.phase(self, entry)
        try:
            state = self.cluster_state(entry)
        except (KeyError, ValueError, TypeError, OSError, subprocess.SubprocessError):
            kube_forward.stop(self, entry["id"])
            raise
        if state != "running":
            kube_forward.stop(self, entry["id"])
        return state

    def job_pods(self, entry, job):
        uid = job["metadata"]["uid"]
        if not uid:
            return []
        pods = json.loads(
            self.kube(entry, "get", "pods", "-l", f"{LABEL}={entry['id']}", "-o", "json")
        )["items"]
        return [
            pod
            for pod in pods
            if any(
                ref.get("uid") == uid and ref.get("controller") is True
                for ref in pod["metadata"].get("ownerReferences", [])
            )
        ]

    @staticmethod
    def observe_oom(entry, pods):
        for pod in pods:
            status = pod.get("status") or {}
            for key in ("initContainerStatuses", "containerStatuses"):
                for unit in status.get(key) or ():
                    if unit.get("name") not in entry["preset"]["components"]:
                        continue
                    for state in ("state", "lastState"):
                        end = (unit.get(state) or {}).get("terminated") or {}
                        if end.get("reason") == "OOMKilled":
                            entry["observed_oom"] = True
                            return

    @staticmethod
    def step_status(entry, pods):
        if len(pods) != 1:
            entry["waiting"] = "waiting_for_pod"
            return None
        Runtime.observe_oom(entry, pods)
        status = pods[0].get("status", {})
        if status.get("reason") == "Evicted":
            entry["failure"] = "pod_evicted"
            return "failed"
        steps = entry["preset"]["steps"]
        for container in status.get("containerStatuses", ()):
            end = container.get("state", {}).get("terminated", {})
            if container.get("name") == steps[-1] and type(end.get("exitCode")) is int:
                entry["waiting"] = "checking_completion"
                if end.get("finishedAt"):
                    entry["finished_at"] = end["finishedAt"]
                if end["exitCode"] == 0:
                    if status.get("phase") == "Failed":
                        entry["failure"] = "job_failed"
                        return "failed"
                    return "succeeded"
                entry["failure"] = "step_failed:" + steps[-1]
                return "failed"
        for state in [
            *status.get("initContainerStatuses", ()),
            *status.get("containerStatuses", ()),
        ]:
            waiting = state.get("state", {}).get("waiting", {})
            if state.get("name") not in steps:
                continue
            if waiting.get("reason") in {
                "ImagePullBackOff",
                "ErrImageNeverPull",
                "ErrImagePull",
                "InvalidImageName",
            }:
                entry["waiting"] = "step_image_unavailable:" + state["name"]
                break
            if waiting.get("reason") in {
                "CrashLoopBackOff",
                "CreateContainerConfigError",
                "CreateContainerError",
                "RunContainerError",
            }:
                entry["waiting"] = "step_retry:" + state["name"]
                break
        if status.get("phase") == "Failed":
            entry["failure"] = failed_start(entry) or "job_failed"
            return "failed"
        if "waiting" not in entry:
            if any(
                c.get("type") == "PodScheduled" and c.get("status") == "False"
                for c in status.get("conditions", ())
            ):
                entry["waiting"] = "waiting_for_scheduler"
            elif (
                status.get("phase") == "Running"
                and not pods[0]["metadata"].get("deletionTimestamp")
                and any(
                    item.get("name") == steps[-1] and "running" in item.get("state", {})
                    for item in status.get("containerStatuses", ())
                )
            ):
                entry["waiting"] = "running"
            elif not status.get("initContainerStatuses"):
                entry["waiting"] = "waiting_for_pod"
            else:
                started = {
                    item.get("name")
                    for item in status.get("initContainerStatuses", ())
                    if item.get("started") is True
                }
                name = next((name for name in steps[:-1] if name not in started), steps[-1])
                entry["waiting"] = "waiting_for_readiness:" + name
        return None

    def check_steps(self, entry, job):
        """Keep a verified container exit while the same Job waits for its final condition."""
        previous = entry.get("exit_record") or {}
        uid = job["metadata"]["uid"]
        if previous and previous.get("job") != uid:
            entry["failure"] = "kubernetes_resource_changed"
            return "failed"
        try:
            pods = self.job_pods(entry, job)
        except (OSError, subprocess.SubprocessError, json.JSONDecodeError):
            if not previous:
                raise
            pods = []
        if (
            previous
            and pods
            and (len(pods) != 1 or pods[0]["metadata"].get("uid") != previous.get("pod"))
        ):
            entry["failure"] = "kubernetes_resource_changed"
            return "failed"
        status = self.step_status(entry, pods)
        if previous and not status:
            entry["waiting"] = "checking_completion"
            entry["finished_at"] = previous["at"]
            if previous["status"] == "failed":
                entry["failure"] = "step_failed:" + entry["preset"]["steps"][-1]
            return previous["status"]
        if (
            status
            and pods
            and uid
            and (status == "succeeded" or entry.get("failure", "").startswith("step_failed:"))
            and entry.get("finished_at")
            and (pod := pods[0]["metadata"].get("uid"))
        ):
            entry["exit_record"] = {
                "job": uid,
                "pod": pod,
                "status": status,
                "at": entry["finished_at"],
            }
        return status

    def job_outcome(self, entry, job, condition):
        success = condition["type"] == "Complete"
        entry["finished_at"] = job["status"].get("completionTime") or condition.get(
            "lastTransitionTime"
        )
        if not entry["preset"].get("steps"):
            if not success and entry.get("measure_outcome"):
                try:
                    self.observe_oom(entry, self.job_pods(entry, job))
                except (
                    OSError,
                    KeyError,
                    ValueError,
                    TypeError,
                    AttributeError,
                    subprocess.SubprocessError,
                ):
                    pass
            return "succeeded" if success else "failed"
        # The Job controller can record completion after the check container exited.
        try:
            self.check_steps(entry, job)
        except KubeConfigChanged:
            raise
        except (KeyError, ValueError, TypeError, OSError, subprocess.SubprocessError):
            pass
        if success and "failure" not in entry:
            entry["waiting"] = "checking_completion"
            return "succeeded"
        if entry.get("failure") in (None, "job_failed"):
            entry["failure"] = failed_start(entry) or (
                job_timeout(entry)
                if condition.get("reason") == "DeadlineExceeded"
                else "job_failed"
            )
        return "failed"

    def cluster_state(self, entry):
        for field in ("failure", "waiting", "finished_at", "observed_terminal"):
            entry.pop(field, None)
        preset = entry["preset"]
        kind = "job" if preset["kind"] == "job" else "deployment"
        found = json.loads(
            self.kube(entry, "get", kind, "-l", f"{LABEL}={entry['id']}", "-o", "json")
        )["items"]
        if not isinstance(found, list) or any(
            not isinstance(i, dict) or not isinstance(i.get("status", {}), dict) for i in found
        ):
            raise ValueError("Invalid Kubernetes state")
        if not found:
            return "missing"
        expected = {
            "jh-" + entry["id"] + "-" + key: unit.get("replicas", 1)
            for key, unit in preset["components"].items()
            if not preset.get("steps") or key == preset["steps"][-1]
        }
        if (
            len(found) != len(expected)
            or {obj["metadata"]["name"] for obj in found} != set(expected)
            or any(obj["metadata"].get("deletionTimestamp") for obj in found)
        ):
            return "starting"
        if entry.get("resource_ids") and any(
            not kube_objects.matches(
                entry["resource_ids"], "Job" if kind == "job" else "Deployment", item
            )
            for item in found
        ):
            entry["failure"] = "kubernetes_resource_changed"
            return "failed"
        try:
            if preset.get("database"):
                workspace_databases.check_target(self, entry)
            elif kind == "deployment":
                kube_objects.check_services(self, entry)
        except (KubeConfigChanged, json.JSONDecodeError):
            raise
        except (ValueError, TypeError, KeyError):
            return "failed"
        if kind == "job":
            if preset.get("steps") and not checked_steps(entry, found[0]):
                entry["failure"] = "workload_spec_changed"
                return "failed"
            if condition := kube_objects.job_condition(found[0]):
                return self.job_outcome(entry, found[0], condition)
            if not found[0].get("status", {}).get("active") and not preset.get("steps"):
                return "starting"
            if preset.get("steps"):
                status = self.check_steps(entry, found[0])
                if status:
                    entry["observed_terminal"] = status
                    if entry.get("observe_only") or entry.get("failure") in {
                        "kubernetes_resource_changed",
                        "pod_evicted",
                        "job_failed",
                    }:
                        return status
                return "running" if entry.get("waiting") == "running" else "starting"
            running = any(
                pod.get("status", {}).get("phase") == "Running"
                and not pod["metadata"].get("deletionTimestamp")
                for pod in self.job_pods(entry, found[0])
            )
            return "running" if running else "starting"
        if any(not matching_controller(entry, obj) for obj in found):
            return "failed"
        ready = all(
            obj["spec"].get("replicas", 1) == expected[obj["metadata"]["name"]]
            and obj.get("status", {}).get("observedGeneration") == obj["metadata"]["generation"]
            and all(
                obj["status"].get(field, 0) == expected[obj["metadata"]["name"]]
                for field in ("updatedReplicas", "readyReplicas", "availableReplicas")
            )
            for obj in found
        )
        return "running" if ready else "starting"

    def stop(self, entry):
        if entry["preset"]["backend"] == "compose":
            compose_objects.stop(self, entry)
            return
        kube_forward.stop(self, entry["id"])
        try:
            self.stop_kubernetes(entry)
        except KubeConfigChanged:
            original = entry["preset"]
            # The replacement digest is never persisted or used for launch, polling or logs.
            entry["preset"] = cleanup_config(self, entry)
            try:
                self.stop_kubernetes(entry)
            finally:
                entry["preset"] = original

    def stop_kubernetes(self, entry):
        kube_objects.stop(self, entry)
        cfg = entry["preset"]
        for name, unit in cfg["components"].items():
            if name in entry.get("preserved_controllers", ()):
                continue
            if unit.get("pvc_policy") == "temporary":
                uid = entry.get("claim_ids", {}).get(unit["claim"])
                if uid:
                    kube_volumes.remove(self, entry, unit, expected_uid=uid)

    def logs(self, entry):
        if entry["preset"]["backend"] == "compose":
            runner = entry["preset"].get("steps", [])[-1:]
            failed = entry.get("failure", "").partition(":")[2]
            if runner and failed in entry["preset"]["steps"]:
                runner = [failed]
            return self.docker(entry, "logs", "--no-color", "--tail", "80", *runner)
        if (
            entry["preset"].get("steps")
            and entry.get("failure")
            and not entry["failure"].startswith("step_failed:")
        ):
            return ""
        return self.kube(
            entry,
            "logs",
            "-l",
            f"{LABEL}={entry['id']}",
            "--tail=40",
            "--limit-bytes=4096",
            *(["-c", entry["preset"]["steps"][-1]] if entry["preset"].get("steps") else []),
        )

    def clean(self, config, protected):
        docker = ["docker", "--host", "unix://" + config["docker_socket"]]
        if builder := config.get("builder"):
            info = self.command([*docker, "buildx", "inspect", builder])
            if not any(
                line.split() == ["Driver:", "docker-container"] for line in info.splitlines()
            ):
                raise ValueError("전용 docker-container BuildKit 빌더를 확인하세요.")
            self.command(
                [
                    *docker,
                    "buildx",
                    "--builder",
                    builder,
                    "prune",
                    "--force",
                    "--max-used-space",
                    f"{config.get('cache_mib', 8192)}MiB",
                ],
                timeout=45,
            )
        if not config.get("images_after_days"):
            return 0
        images = self.command(
            [
                *docker,
                "image",
                "ls",
                "--quiet",
                "--no-trunc",
                "--filter",
                "dangling=true",
                "--filter",
                f"label={LABEL}.prunable=true",
            ]
        ).splitlines()
        removed = 0
        cutoff = time.time() - config["images_after_days"] * 86400
        for identity in sorted(set(images))[:32]:
            detail = json.loads(self.command([*docker, "image", "inspect", identity]))[0]
            labels = detail.get("Config", {}).get("Labels") or {}
            if (
                labels.get(LABEL + ".prunable") != "true"
                or detail.get("RepoTags")
                or detail.get("RepoDigests")
            ):
                continue
            if identity in protected or identity.removeprefix("sha256:") in protected:
                continue
            created = datetime.fromisoformat(detail["Created"][:19]).replace(tzinfo=timezone.utc)
            if created.timestamp() < cutoff:
                try:
                    self.command([*docker, "image", "rm", identity])
                except subprocess.CalledProcessError:
                    # The daemon rejects deletion if another workload began using the image.
                    continue
                removed += 1
        return removed
