"""Inspect an existing local BuildKit worker and retire at most one verified record."""

import hashlib
import json
import math
import re
import stat
import time
from collections import Counter
from datetime import datetime
from pathlib import Path, PurePosixPath

MIB = 1024**2
RECORD = re.compile(r"[a-z0-9]{25}")
DAEMON = re.compile(r"[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}|(?:[A-Z0-9]{4}:){11}[A-Z0-9]{4}")
CONTAINER = (
    "{{.Id}}|{{.Name}}|{{.State.Status}}|{{.State.Running}}|{{.State.StartedAt}}|{{.Image}}|"
    "{{.Config.Image}}|{{.Path}}|"
    '{{range .Mounts}}{{if eq .Destination "/var/lib/buildkit"}}'
    "{{.Type}}:{{.Driver}}:{{.Name}}:{{.RW}}|{{.Source}}"
    '{{else if not (and (eq .Type "bind") (eq .Source "/usr/lib/wsl") '
    '(eq .Destination "/usr/lib/wsl") (eq .RW false))}}|unexpected|{{end}}{{end}}'
)
VOLUME = (
    "{{.Name}}|{{.Driver}}|{{.Scope}}|{{if .Options}}custom{{end}}|{{.CreatedAt}}|{{.Mountpoint}}"
)
WORKERS = (
    '{{range .}}{{println .ID (index .Labels "org.mobyproject.buildkit.worker.executor") '
    '(index .Labels "org.mobyproject.buildkit.worker.snapshotter") '
    ".BuildkitVersion.Package .BuildkitVersion.Version}}{{end}}"
)
FORMAT = "{{json .}}"


def _require(condition):
    if not condition:
        raise ValueError("전용 BuildKit 빌더와 캐시 상태를 확인할 수 없습니다.")


def _digest(*values):
    return hashlib.sha256(json.dumps(values, sort_keys=True, allow_nan=False).encode()).hexdigest()


def _socket(path):
    info = Path(path).lstat()
    _require(stat.S_ISSOCK(info.st_mode))
    return info.st_dev, info.st_ino, info.st_uid, info.st_ctime_ns


def _target(config):
    path, builder = config.get("docker_socket"), config.get("builder")
    days, mib = config.get("cache_days", 7), config.get("cache_mib", 8192)
    _require(
        isinstance(path, str)
        and re.fullmatch(r"/[^?#%\x00-\x1f]+", path)
        and str(PurePosixPath(path)) == path
        and not path.startswith("//")
        and ".." not in PurePosixPath(path).parts
        and isinstance(builder, str)
        and re.fullmatch("joongi-[a-z0-9][a-z0-9-]{0,39}", builder)
        and type(days) is int
        and 1 <= days <= 365
        and type(mib) is int
        and 512 <= mib <= 2**20
    )
    return ["docker", "--host", "unix://" + path], builder, days, mib * MIB


class _Replaced(ValueError):
    """A previously inspected target changed before or during a command."""


def container_binding(identity):
    """The host-side fingerprint can be checked before the first exec."""
    return identity.partition(":")[0]


def _worker(runtime, docker, builder, *, expected=None, check_target=None):
    """Pin the socket, engine, container, state volume and sole OCI worker."""
    socket = docker[2].removeprefix("unix://")
    local = _socket(socket)
    daemon = runtime.command([*docker, "info", "--format", "{{.ID}}"])
    _require(DAEMON.fullmatch(daemon))
    node = builder + "0"
    name = "buildx_buildkit_" + node
    volume = name + "_state"
    info = runtime.command([*docker, "container", "inspect", "--format", CONTAINER, name])
    parts = info.split("|")
    _require(
        len(parts) == 10
        and re.fullmatch("[0-9a-f]{64}", parts[0])
        and parts[1:4] == ["/" + name, "running", "true"]
        and _timestamp(parts[4]) is not None
        and re.fullmatch("sha256:[0-9a-f]{64}", parts[5])
        and re.fullmatch(
            r"(?:docker\.io/)?moby/buildkit(?::(?:buildx-stable-1|v[0-9]+\.[0-9]+\.[0-9]+))?"
            r"(?:@sha256:[0-9a-f]{64})?",
            parts[6],
        )
        and parts[7] in ("buildkitd", "/usr/bin/buildkitd", "/usr/bin/buildkitd-entrypoint")
        and parts[8] == f"volume:local:{volume}:true"
        and parts[9].startswith("/")
    )
    volume_info = runtime.command([*docker, "volume", "inspect", "--format", VOLUME, volume])
    attrs = volume_info.split("|")
    _require(
        len(attrs) == 6
        and attrs[:4] == [volume, "local", "local", ""]
        and _timestamp(attrs[4]) is not None
        and attrs[5] == parts[9]
    )
    holders = runtime.command(
        [
            *docker,
            "container",
            "ls",
            "--all",
            "--no-trunc",
            "--filter",
            "volume=" + volume,
            "--format",
            "{{.ID}}",
        ]
    )
    _require(holders == parts[0] and _socket(socket) == local)
    target = _digest(docker[2], local, daemon, info, volume_info, builder)
    if (expected is not None and target != container_binding(expected)) or (
        check_target is not None and check_target(target) is not True
    ):
        raise _Replaced
    # Never ask Buildx to resolve a context, start a node or fan out to other nodes.
    ctl = [
        *docker,
        "exec",
        parts[0],
        "/usr/bin/buildctl",
        "--addr",
        "unix:///run/buildkit/buildkitd.sock",
    ]
    worker = runtime.command([*ctl, "debug", "workers", "--format", WORKERS])
    _require(
        re.fullmatch(
            r"[a-z0-9]{25} oci (?:overlayfs|native|fuse-overlayfs) "
            r"github\.com/moby/buildkit v\d+\.\d+\.\d+",
            worker,
        )
    )
    _require(_socket(socket) == local)
    identity = target + ":" + _digest(worker)
    if expected is not None and expected != identity:
        raise _Replaced
    return identity, ctl


def _timestamp(value):
    """Reject relative/local times and accept RFC 3339, including Go's nanoseconds."""
    if not isinstance(value, str):
        return None
    match = re.fullmatch(r"(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)(\.\d{1,9})?(Z|[+-]\d\d:\d\d)", value)
    if not match:
        return None
    if match[3] != "Z" and (int(match[3][1:3]) >= 24 or int(match[3][4:]) >= 60):
        return None
    try:
        stamp = datetime.fromisoformat(match[1] + match[3].replace("Z", "+00:00")).timestamp()
    except (ValueError, OverflowError, OSError):
        return None
    return stamp + float(match[2] or 0) if stamp > 0 else None


def _unique_fields(pairs):
    fields = dict(pairs)
    _require(len(fields) == len(pairs))
    return fields


def _records(runtime, ctl, *filters):
    # buildctl du applies the template to a slice of client.UsageInfo (nil is null).
    raw = runtime.command([*ctl, "du", "--format", FORMAT, *filters], limit=2**21)
    rows = json.loads(raw, object_pairs_hook=_unique_fields)
    if rows is None:
        return {}
    _require(isinstance(rows, list) and len(rows) <= 4096)
    result: dict[str, dict] = {}
    for row in rows:
        _require(isinstance(row, dict))
        key = row.get("id")
        _require(isinstance(key, str) and RECORD.fullmatch(key) and key not in result)
        result[key] = row
    return result


def _reason(row, linked, size, last, cutoff):
    if row.get("inUse") is not False:
        return "in_use" if row.get("inUse") is True else "unknown"
    if row.get("shared") is not False:
        return "shared" if row.get("shared") is True else "unknown"
    if row.get("mutable") is not False or row.get("recordType") != "regular":
        return "mutable_or_other"
    if linked:
        return "linked"
    created = _timestamp(row.get("createdAt"))
    uses = row.get("usageCount")
    if not size or not last or not created or created > last or type(uses) is not int or uses < 1:
        return "unknown"
    return "recent" if last >= cutoff else None


def _snapshot(runtime, config, now, *, expected=None, check_target=None):
    docker, builder, days, floor = _target(config)
    _require(type(now) in (int, float) and math.isfinite(now) and now > 0)
    identity, ctl = _worker(runtime, docker, builder, expected=expected, check_target=check_target)
    rows = _records(runtime, ctl)
    linked = set()
    for key, row in rows.items():
        # A nil Go slice is JSON null. A missing/malformed field leaves the graph unknown.
        _require("parents" in row)
        parents = row["parents"]
        if parents is not None:
            _require(
                isinstance(parents, list) and all(isinstance(p, str) and p in rows for p in parents)
            )
            if parents:
                linked.add(key)
                linked.update(parents)
    used = 0
    entries = []
    excluded: Counter[str] = Counter()
    for key, row in rows.items():
        value = row.get("size")
        size = value if type(value) is int and 0 < value < 2**63 else 0
        # BuildKit applies its reserved-space threshold to private cache only.
        if row.get("shared") is False:
            used += size
            _require(used < 2**63)
        last = _timestamp(row.get("lastUsedAt"))
        if reason := _reason(row, key in linked, size, last, now - days * 86400):
            excluded[reason] += 1
            continue
        entries.append(
            {
                "id": key,
                "size_bytes": size,
                "last_used": last,
                "uses": row["usageCount"],
                "token": _digest(identity, days, floor, row),
            }
        )
    return (
        {
            "identity": identity,
            "used_bytes": used,
            "entries": entries,
            "excluded": dict(excluded),
        },
        rows,
        ctl,
    )


def scan(runtime, config, now=None, *, expected=None, check_target=None):
    """Read candidates only. The owner must independently attest to exclusive builder use."""
    return _snapshot(
        runtime,
        config,
        time.time() if now is None else now,
        expected=expected,
        check_target=check_target,
    )[0]


def remove(runtime, config, identity, entry, *, authorize):
    """Require a fresh match and owner authorization. Never retry an uncertain deletion."""
    config = dict(config)
    docker, builder, days, floor = _target(config)
    if not isinstance(identity, str) or not re.fullmatch("[0-9a-f]{64}:[0-9a-f]{64}", identity):
        return False
    try:
        current, rows, ctl = _snapshot(runtime, config, time.time(), expected=identity)
    except _Replaced:
        return False
    selected = next((item for item in current["entries"] if item == entry), None)
    if selected is None:
        return False
    key, size = selected["id"], selected["size_bytes"]
    if current["used_bytes"] - size < floor:
        return False
    # containerd ParseAll ORs separate filters. Use only a full ID equality selector.
    # BuildKit separately checks live refs, shared data and keep-duration under its lock.
    filters = ["--filter", f"id=={key}"]
    _require(not _records(runtime, ctl, "--filter", "id==none"))
    if _records(runtime, ctl, *filters) != {key: rows[key]}:
        return False
    local = _socket(config["docker_socket"])
    try:
        _worker(runtime, docker, builder, expected=identity)
    except _Replaced:
        return False
    if authorize(current, selected) is not True or _socket(config["docker_socket"]) != local:
        return False
    # buildctl converts decimal MB to int64 bytes by truncation. Round up if needed.
    reserve = (floor + size) / 1e6
    if int(reserve * 1e6) < floor + size:
        reserve = math.nextafter(reserve, math.inf)
    reply = runtime.command(
        [
            *ctl,
            "prune",
            "--format",
            FORMAT,
            *filters,
            "--keep-duration",
            f"{days * 24}h",
            "--keep-storage-min",
            str(reserve),
        ],
        timeout=45,
    )
    # prune returns one JSON object per record. It can omit the regular type value.
    retired = json.loads(reply, object_pairs_hook=_unique_fields)
    _require(
        isinstance(retired, dict)
        and type(retired.get("size")) is int
        and type(retired.get("usageCount")) is int
        and retired.get("inUse") is False
        and retired.get("mutable") is False
        and retired.get("shared") is False
        and retired.get("recordType") in ("", "regular")
        and "parents" in retired
        and retired["parents"] in (None, [])
        and all(
            retired.get(field) == rows[key][field]
            for field in ("id", "size", "usageCount", "createdAt", "lastUsedAt")
        )
    )
    after, remaining, _ = _snapshot(runtime, config, time.time(), expected=identity)
    _require(
        after["identity"] == identity
        and remaining == {k: row for k, row in rows.items() if k != key}
        and after["used_bytes"] >= floor
    )
    return True
