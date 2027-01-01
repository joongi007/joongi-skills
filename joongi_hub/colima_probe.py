"""Read-only, bounded measurements of a single local Colima profile and its host."""

import base64
import ctypes
import hashlib
import json
import os
import re
import stat
import subprocess
import sys
import time
from pathlib import Path

from joongi_hub import workspace_disks

MIB = 1024**2
MAX_AGE = 15
ERRORS = (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError)


class Unavailable(ValueError):
    """Stable reason codes only. Do not return SSH output, user paths or context names."""

    def __init__(self, reason="colima_unavailable"):
        self.reason = reason
        super().__init__(reason)


def check(condition, reason="colima_identity_changed"):
    if not condition:
        raise Unavailable(reason)


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


def location(path):
    path = Path(path)
    facts = path.lstat()
    check(stat.S_ISDIR(facts.st_mode) and path.resolve(strict=True) == path)
    return [facts.st_dev, facts.st_ino]


def environment(vm):
    home = Path(vm["home"])
    return {
        **{k: os.environ[k] for k in ("PATH", "USER", "LOGNAME", "TMPDIR") if k in os.environ},
        "LC_ALL": "C",
        "HOME": str(home),
        "DOCKER_CONFIG": str(home / ".docker"),
        "KUBECONFIG": str(home / ".kube" / "config"),
        "COLIMA_HOME": vm["base"],
        "LIMA_HOME": vm["lima"],
    }


def command(vm, *args, timeout=10):
    from joongi_hub.workspace_runtime import run

    return run(list(args), env=environment(vm), cwd="/", timeout=timeout, limit=32768)


def ssh(vm, script, *args, timeout=10):
    return command(
        vm,
        "colima",
        "ssh",
        "--profile",
        vm["name"],
        "--",
        "sh",
        "-ec",
        script,
        "probe",
        *args,
        timeout=timeout,
    )


def socket_path(vm):
    return Path(vm["base"]) / vm["name"] / "docker.sock"


def identity(vm):
    config = Path(vm["base"]) / vm["name"] / "colima.yaml"
    check(not config.is_symlink() and config.is_file() and config.stat().st_size <= 1024**2)
    return {
        "profile": location(config.parent),
        "instance": location(vm["instance"]),
        "share": location(vm["share"]),
        "settings": hashlib.sha256(config.read_bytes()).hexdigest(),
    }


def endpoint(vm):
    sock = socket_path(vm)
    check(sock.is_socket() and not sock.is_symlink() and sock.stat().st_uid == os.getuid())
    return "unix://" + str(sock)


def _forwarder(vm, pid):
    instance = Path(vm["instance"])
    ha = instance / "ha.pid"
    if ha.is_file() and not ha.is_symlink() and ha.stat().st_size < 32:
        if ha.read_text("ascii").strip() == pid:
            proc = command(vm, "ps", "-ww", "-p", pid, "-o", "command=", timeout=3)
            return "hostagent" in proc and str(ha) in proc
    # User profiles may use Lima's existing OpenSSH ControlMaster instead of gRPC.
    control = instance / "ssh.sock"
    if not control.is_socket() or control.is_symlink():
        return False
    reply = subprocess.run(
        ["ssh", "-F", "/dev/null", "-S", str(control), "-O", "check", "localhost"],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        timeout=3,
        cwd="/",
        env=environment(vm),
        check=True,
    )
    return reply.stderr.strip() == f"Master running (pid={pid})".encode("ascii")


def forwarded(vm, ports):
    """A guest port may belong to someone else on the host if Lima could not bind it."""
    try:
        expected = {f"127.0.0.1:{port}" for port in ports}
        check(expected and all(type(p) is int and 0 < p < 65536 for p in ports))
        selector = "-iTCP:" + ",".join(map(str, sorted(ports)))
        result = command(vm, "lsof", "-nP", "-a", selector, "-sTCP:LISTEN", "-Fpn", timeout=4)
        owners = [s[1:] for s in result.splitlines() if s.startswith("p")]
        addresses = [s[1:] for s in result.splitlines() if s.startswith("n")]
        check(len(owners) == 1 and re.fullmatch("[1-9][0-9]{0,9}", owners[0]))
        check(len(addresses) == len(expected) and set(addresses) == expected)
        check(_forwarder(vm, owners[0]))
    except ERRORS:
        raise Unavailable("colima_port_pending") from None


def daemon(vm):
    return digest(command(vm, "docker", "--host", endpoint(vm), "info", "--format", "{{.ID}}"))


def verify(vm):
    check(identity(vm) == vm["paths"])
    if not socket_path(vm).exists():
        raise Unavailable()
    try:
        engine = daemon(vm)
    except (OSError, subprocess.SubprocessError):
        raise Unavailable() from None
    check(engine == vm["engine"])


def cluster(server, ca):
    check(
        re.fullmatch(r"https://127\.0\.0\.1:[0-9]{1,5}", server)
        and 1 <= int(server.rsplit(":", 1)[1]) <= 65535
    )
    data = base64.b64decode(ca, validate=True)
    check(data.startswith(b"-----BEGIN CERTIFICATE-----"))
    return digest(server + "\n" + ca)


def verify_cluster(vm, compiled):
    target = compiled["clusters"][0]["cluster"]
    check(
        vm.get("cluster")
        and set(target) == {"server", "certificate-authority-data"}
        and vm["cluster"] == cluster(target["server"], target["certificate-authority-data"])
    )


def _cpu():
    if sys.platform.startswith("linux"):
        with Path("/proc/stat").open() as stream:
            ticks = list(map(int, stream.readline().split()[1:9]))
        return sum(ticks), ticks[3]
    # Mach HOST_CPU_LOAD_INFO. Release the send right on every sample.
    lib = ctypes.CDLL("/usr/lib/libSystem.B.dylib")
    host = lib.mach_host_self()
    try:
        stats = (ctypes.c_uint * 4)()
        size = ctypes.c_uint(len(stats))
        check(
            lib.host_statistics(host, 3, stats, ctypes.byref(size)) == 0 and size.value == 4,
            "colima_capacity_unknown",
        )
        return sum(stats), stats[2]
    finally:
        lib.mach_port_deallocate(ctypes.c_uint.in_dll(lib, "mach_task_self_"), host)


def cpu_available(count, start, end):
    total, idle = (b - a for a, b in zip(start, end, strict=True))
    check(0 < count <= 4096 and total > 0 and 0 <= idle <= total, "colima_capacity_unknown")
    return count * 1000 * idle // total


def mac_memory(output):
    pages = re.search(r"page size of ([0-9]+) bytes", output)
    if not pages or int(pages[1]) not in (4096, 16384):
        raise Unavailable("colima_capacity_unknown")
    values = re.findall(r"^Pages (free|inactive):\s+([0-9]+)\.?\s*$", output, re.M)
    check(len(values) == 2 and len(dict(values)) == 2, "colima_capacity_unknown")
    # Speculative pages are already part of the free count.
    return sum(int(v) for _, v in values) * int(pages[1]) // MIB


def host_memory():
    from joongi_hub.workspace_runtime import run

    if sys.platform == "darwin":
        return mac_memory(run(["/usr/bin/vm_stat"], env={"LC_ALL": "C"}, timeout=3))
    fields = Path("/proc/meminfo").read_text().splitlines()
    return int(dict(line.split(":", 1) for line in fields)["MemAvailable"].split()[0]) // 1024


# Only fixed guest commands. No paths, environment variables, or scripts from a tool call.
_INSPECT = r"""
set -eu
cat /proc/sys/kernel/random/boot_id
docker --host unix:///var/run/docker.sock info --format '{{.ID}} {{.DockerRootDir}}'
if [ "$1" = k3s ]; then
  awk '$1=="server:"{s=$2} $1=="certificate-authority-data:"{ca=$2}
       END {if (!s || !ca) exit 1; print s,ca}' /etc/rancher/k3s/k3s.yaml
fi
"""
_SAMPLE = r"""
cat /proc/sys/kernel/random/boot_id
disk() { stat -f -c "$1 %i %S %a %b %f" -- "$2"; }
disk root /
disk docker /var/lib/docker
if [ "$1" = k3s ]; then disk k3s /var/lib/rancher/k3s; fi
if [ "$2" = resources ]; then
  cpu() { awk 'NR==1 { print "cpu",$2+$3+$4+$5+$6+$7+$8+$9,$5; exit }' /proc/stat; }
  cpu
  getconf _NPROCESSORS_ONLN
  sleep "$3"
  shift 3
  usage() {
    for id in "$@"; do
      cg=/sys/fs/cgroup/system.slice/docker-$id.scope
      if [ ! -d "$cg" ]; then cg=/sys/fs/cgroup/docker/$id; fi
      if test -r "$cg/memory.stat" && grep -qx 'populated 1' "$cg/cgroup.events"; then
        inode=$(stat -c %i "$cg") || continue
        used=$(awk '$1=="anon"{print $2}' "$cg/memory.stat") || continue
        limit=$(cat "$cg/memory.current") || continue
        if [ "$inode" = "$(stat -c %i "$cg")" ]; then
          echo "mem $id $inode $used $limit"
        fi
      fi
    done
  }
  usage "$@"
  awk '/^MemAvailable:/{print "available",$2}' /proc/meminfo
  usage "$@"
  cpu
fi
"""


def mode(vm):
    return "k3s" if vm["kubernetes"] else "compose"


_READY = (
    "k3s kubectl --kubeconfig=/etc/rancher/k3s/k3s.yaml --request-timeout=5s "
    "get --raw=/readyz >/dev/null\n"
)
_OWNERS = r"""
k3s kubectl --kubeconfig=/etc/rancher/k3s/k3s.yaml --request-timeout=5s \
  get deployments.apps,replicasets.apps,pods -A \
  -o go-template='""" + (
    "{{range .items}}{{.kind}} {{.metadata.namespace}} {{.metadata.name}} {{.metadata.uid}}"
    "{{range .metadata.ownerReferences}}{{if .controller}} {{.uid}}{{end}}{{end}}"
    '{{"\\n"}}{{end}}' + "'"
)


def system_pods(vm):
    """Trace every running or pending Pod to a Deployment installed with this private VM."""
    controllers = {}
    replicas: dict[str, str] = {}
    pods: dict[str, str] = {}
    # A fresh API server can be active before it can serve discovery and owner reads.
    initial = vm["managed"] and "engine" not in vm
    try:
        rows = ssh(vm, _READY + _OWNERS, timeout=25) if initial else ssh(vm, _OWNERS)
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as exc:
        if not initial or (isinstance(exc, subprocess.CalledProcessError) and exc.returncode != 1):
            raise
        raise Unavailable("colima_cluster_unavailable") from None
    for row in rows.splitlines():
        kind, namespace, name, uid, *owners = row.split()
        check(re.fullmatch("[0-9a-f-]{36}", uid), "colima_busy")
        if namespace != "kube-system":
            raise Unavailable("colima_busy")
        if kind == "Deployment" and name in {"coredns", "metrics-server"}:
            controllers[name] = uid
        elif kind in ("ReplicaSet", "Pod") and len(owners) == 1:
            (replicas if kind == "ReplicaSet" else pods)[uid] = owners[0]
        else:
            raise Unavailable("colima_busy")
    check(len(controllers) == 2, "colima_cluster_unavailable")
    check(set(replicas.values()) <= set(controllers.values()), "colima_busy")
    check(set(pods.values()) <= set(replicas), "colima_busy")
    return controllers, set(pods)


def inspect(vm):
    status = json.loads(command(vm, "colima", "status", "--profile", vm["name"], "--json"))
    check(status["runtime"] == "docker" and status["docker_socket"] == endpoint(vm))
    check(not vm["kubernetes"] or status.get("kubernetes") is True, "colima_cluster_unavailable")
    lines = ssh(vm, _INSPECT, mode(vm)).splitlines()
    boot, engine = lines[:2]
    instance, root = engine.split()
    check(re.fullmatch("[a-z0-9-]{20,64}", instance) and root == "/var/lib/docker")
    check(re.fullmatch(r"[0-9a-f-]{36}", boot) and digest(instance) == daemon(vm))
    public = None
    if vm["kubernetes"]:
        server, ca = lines[2].split()
        public = cluster(server, ca)
    facts = {"engine": digest(instance), "cluster": public, "paths": identity(vm)}
    if vm["kubernetes"] and vm["managed"] and "engine" not in vm:
        facts["controllers"] = system_pods(vm)[0]
    return facts, boot


def _usage(lines):
    measured = {}
    for line in lines:
        kind, container, inode, anon, current = line.split()
        check(kind == "mem" and container not in measured, "colima_capacity_unknown")
        measured[container] = (inode, min(int(anon), int(current)))
    return measured


def _resident(bindings, before, after):
    jobs = {}
    for job, (when, ids) in bindings.items():
        if not ids or any(
            i not in before or i not in after or before[i][0] != after[i][0] for i in ids
        ):
            continue
        jobs[job] = [when, sum(min(before[i][1], after[i][1]) for i in ids) // MIB]
    return jobs


def _parse(data, vm, devices, bindings, resources):
    lines = iter(data.splitlines())
    check(re.fullmatch("[0-9a-f-]{36}", next(lines)))
    for role in ["root", "docker", "k3s"] if vm["kubernetes"] else ["root", "docker"]:
        actual, volume, *values = next(lines).split()
        size, free, total, unused = map(int, values)
        check(
            actual == role
            and re.fullmatch(r"[0-9a-f]{1,32}", volume)
            and 0 < size <= MIB
            and 0 <= free <= unused <= total < 2**54,
            "colima_capacity_unknown",
        )
        workspace_disks._put(
            devices,
            "vm:" + vm["engine"] + ":" + volume,
            "colima_" + role,
            free * size // MIB,
            ((total - unused) * size + MIB - 1) // MIB,
        )
    if not resources:
        check(not list(lines), "colima_capacity_unknown")
        return {}
    first, count, *usage, last = lines
    check(first.startswith("cpu ") and last.startswith("cpu "), "colima_capacity_unknown")
    positions = [n for n, line in enumerate(usage) if line.startswith("available ")]
    (index,) = positions
    free = int(usage[index].split()[1]) // 1024
    check(0 <= free < 2**40, "colima_capacity_unknown")
    return {
        "memory_vm_mib": free,
        "cpu_vm_millicores": cpu_available(
            int(count), map(int, first.split()[1:]), map(int, last.split()[1:])
        ),
        "jobs": _resident(bindings, _usage(usage[:index]), _usage(usage[index + 1 :])),
    }


def sample(vm, devices, *, resources=False, bindings=None):
    try:
        verify(vm)
        for path in (vm["base"], vm["instance"], vm["lima"]):
            workspace_disks._local(devices, Path(path), "colima_host")
        bindings = bindings or {}
        ids = [i for _, names in bindings.values() for i in names]
        check(
            len(ids) <= 136
            and len(ids) == len(set(ids))
            and all(re.fullmatch("[a-f0-9]{64}", i) for i in ids),
            "colima_capacity_unknown",
        )
        start = time.monotonic()
        before = _cpu() if resources else ()
        # A 200 ms slice on VZ can land entirely within a k3s housekeeping burst.
        interval = "1" if sys.platform == "darwin" and vm["kubernetes"] else "0.2"
        data = ssh(vm, _SAMPLE, mode(vm), "resources" if resources else "disk", interval, *ids)
        values = _parse(data, vm, devices, bindings, resources)
        if resources:
            values["cpu_host_millicores"] = cpu_available(os.cpu_count() or 0, before, _cpu())
            values["memory_host_mib"] = host_memory()
            if time.monotonic() - start > 2:
                values["jobs"] = {}
        return values
    except Unavailable:
        raise
    except (IndexError, StopIteration, *ERRORS):
        raise Unavailable("colima_capacity_unknown") from None


def capacity(disks, data, signature):
    measured = disks["sampled_at"]
    result = {
        "_disks": disks,
        "_disk_policy": signature,
        "sampled_at": measured,
        **{k: v for k, v in data.items() if k != "jobs"},
        "memory_mib": min(data["memory_host_mib"], data["memory_vm_mib"]),
        "cpu_millicores": min(data["cpu_host_millicores"], data["cpu_vm_millicores"]),
        "disk_mib": min(d["free_mib"] for d in disks["devices"]),
        "gpu": "unknown",
    }
    if data.get("jobs"):
        result["_memory_usage"] = {
            "scope": "colima",
            "sampled_at": measured,
            "linux_mib": data["memory_vm_mib"],
            "jobs": data["jobs"],
        }
    return result


def current(sample, vm, prior=None):
    """Reject missing, conflicting or expired host and guest observations."""
    disks = sample.get("_disks", {})
    when = sample.get("sampled_at")
    if (
        disks.get("colima") != vm["id"]
        or type(when) not in (int, float)
        or when != disks.get("sampled_at")
        or not 0 <= time.time() - when <= MAX_AGE
    ):
        return False
    for resource, host, guest in (
        ("memory_mib", "memory_host_mib", "memory_vm_mib"),
        ("cpu_millicores", "cpu_host_millicores", "cpu_vm_millicores"),
    ):
        if any(
            type(sample.get(k)) is not int or not 0 <= sample[k] < 2**40
            for k in (resource, host, guest)
        ) or sample[resource] != min(sample[host], sample[guest]):
            return False
    if not prior or when > prior.get("sampled_at", 0):
        return True
    keys = (
        "_disks",
        "_memory_usage",
        "memory_host_mib",
        "memory_vm_mib",
        "cpu_host_millicores",
        "cpu_vm_millicores",
        "pressure_reason",
    )
    return (
        when == prior.get("sampled_at")
        and not prior.get("error")
        and all(prior.get(k) == sample.get(k) for k in keys)
    )
