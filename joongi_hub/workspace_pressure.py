"""Host admission limits and optional pressure signals for Linux and WSL."""

import json
import math
import os
import subprocess
import time
from pathlib import Path

from joongi_hub import workspace_disk_budget, workspace_metrics, workspace_runtime

PROC = Path("/proc")
RESERVES = {
    "cpu_millicores": "cpu_reserve",
    "memory_mib": "memory_reserve",
    "disk_mib": "disk_reserve",
}
USAGE_SECONDS = 10
PRESSURE_SECONDS = 45
WINDOWS_INTERVAL = 10
# Per-signal hysteresis. Enter at the upper bound and release at the lower one.
THRESHOLDS = {
    "memory_some_avg10": ("memory_pressure", 20, 10),
    "memory_full_avg10": ("memory_pressure", 5, 2),
    "windows_commit_percent": ("memory_pressure", 95, 90),
    "swap_mib_s": ("swap_pressure", 16, 4),
    "windows_pageout_mib_s": ("swap_pressure", 16, 4),
    "io_some_avg10": ("io_pressure", 40, 20),
    "io_full_avg10": ("io_pressure", 10, 5),
    "windows_disk_queue": ("io_pressure", 8, 4),
}


def _reflected(sample, reservations, active):
    """Count only the still-running attempts observed with this exact availability."""
    proof = sample.get("_memory_usage")
    measured = sample.get("sampled_at")
    if (
        not isinstance(proof, dict)
        or not isinstance(proof.get("jobs"), dict)
        or sample.get("error")
        or not isinstance(measured, (int, float))
        or proof.get("sampled_at") != measured
        or not 0 <= time.time() - measured <= USAGE_SECONDS
        or len(active) != len(reservations)
    ):
        return 0
    linux = sample.get("memory_vm_mib", sample.get("memory_linux_mib", sample["memory_mib"]))
    windows = sample.get("memory_windows_mib")
    vm = "memory_vm_mib" in sample
    if (
        type(linux) is not int
        or linux != proof.get("linux_mib")
        or windows != proof.get("windows_mib")
        or proof.get("scope") != ("colima" if vm else "wsl" if windows is not None else "linux")
        or (vm and (not sample.get("_disks", {}).get("colima") or windows is not None))
        or ("memory_linux_mib" in sample) != (windows is not None)
        or (
            windows is not None
            and (type(windows) is not int or min(linux, windows) != sample["memory_mib"])
        )
    ):
        return 0
    reflected = 0
    jobs = proof.get("jobs", {})
    for row, allocation in zip(active, reservations, strict=True):
        observation = jobs.get(row["id"])
        if (
            isinstance(observation, list)
            and len(observation) == 2
            and row["state"] == "running"
            and not row["target"]
            and not row["note"]
            and row["started"] is not None
            and row["started"] == observation[0]
            and row["started"] <= measured
            and type(observation[1]) is int
            and observation[1] > 0
        ):
            reflected += min(allocation["memory_mib"], observation[1])
    return reflected


def headroom(policy, sample, reservations, key, active=()):
    """Enforce the full policy reservation separately from physical headroom."""
    available = sample.get(key)
    if available is None:
        return None
    reserved = sum(resource[key] for resource in reservations)
    if key == "disk_mib":
        return workspace_disk_budget.room(policy, sample, reserved)
    budget = policy[key] - reserved
    physical = available - policy[RESERVES[key]] - reserved
    if policy.get("_colima"):
        # Host reserves protect desktop apps. VM usage is independent of the host's free pages.
        host, guest = (
            ("memory_host_mib", "memory_vm_mib")
            if key == "memory_mib"
            else ("cpu_host_millicores", "cpu_vm_millicores")
        )
        if host not in sample or guest not in sample:
            return None
        reflected = (
            _reflected(sample, reservations, active)
            if key == "memory_mib" and policy.get("observability") and active
            else 0
        )
        return max(
            0,
            min(
                budget,
                sample[host] - policy[RESERVES[key]] - reserved,
                sample[guest] - reserved + reflected,
            ),
        )
    if key == "memory_mib" and policy.get("observability") and active:
        reflected = _reflected(sample, reservations, active)
        if reflected:
            if "memory_windows_mib" in sample:
                # A Linux cgroup proves nothing about host-side WSL memory accounting.
                physical = (
                    min(sample["memory_linux_mib"] + reflected, sample["memory_windows_mib"])
                    - policy["memory_reserve"]
                    - reserved
                )
            else:
                physical += reflected
    return max(0, min(budget, physical))


def _psi(resource):
    try:
        lines = (PROC / "pressure" / resource).read_text().splitlines()
    except (OSError, UnicodeError):
        return {}
    result = {}
    for line in lines:
        try:
            kind, *fields = line.split()
            value = float(dict(item.split("=", 1) for item in fields)["avg10"])
            if kind in {"some", "full"} and 0 <= value <= 100:
                result[f"{resource}_{kind}_avg10"] = value
        except (KeyError, ValueError):
            continue
    return result


def _swap_rate(sample, previous):
    try:
        counters = dict(line.split() for line in (PROC / "vmstat").read_text().splitlines())
        pages = int(counters["pswpin"]) + int(counters["pswpout"])
        size = os.sysconf("SC_PAGE_SIZE")
    except (AttributeError, OSError, KeyError, ValueError):
        return None
    if pages < 0 or size <= 0:
        return None
    now = sample["sampled_at"]
    sample["_swap"] = [now, pages]
    old = previous.get("_swap")
    if isinstance(old, list) and len(old) == 2 and all(isinstance(n, (int, float)) for n in old):
        elapsed = now - old[0]
        if pages >= old[1] and 0 <= elapsed < 1:
            # Frequent queue wakeups must not keep resetting the measurement interval.
            sample["_swap"] = old
        elif pages >= old[1] and 1 <= elapsed <= PRESSURE_SECONDS:
            return (pages - old[1]) * size / workspace_metrics.MIB / elapsed
    return None


def _windows_pressure(sample, previous):
    # Keep optional and sometimes slow performance providers out of the required query.
    if "memory_windows_mib" not in sample:
        return {}
    now = sample["sampled_at"]
    last = previous.get("_windows_probe")
    if isinstance(last, (int, float)) and 0 <= now - last < WINDOWS_INTERVAL:
        sample["_windows_probe"] = last
        return {}
    sample["_windows_probe"] = now
    try:
        values = json.loads(
            workspace_runtime.run(
                [
                    "powershell.exe",
                    "-NoProfile",
                    "-NonInteractive",
                    "-Command",
                    "$m=Get-CimInstance Win32_PerfFormattedData_PerfOS_Memory "
                    "-ErrorAction SilentlyContinue;"
                    "$d=Get-CimInstance Win32_PerfFormattedData_PerfDisk_PhysicalDisk "
                    "-ErrorAction SilentlyContinue | Where-Object {$_.Name -ne '_Total'} |"
                    "Measure-Object AvgDiskQueueLength -Maximum;"
                    "$guard=@{windows_commit_percent=$m.PercentCommittedBytesInUse;"
                    "windows_disk_queue=$d.Maximum};"
                    "if($null -ne $m.PagesOutputPersec){$guard.windows_pageout_mib_s="
                    "$m.PagesOutputPersec*[Environment]::SystemPageSize/1MB};"
                    "$guard|ConvertTo-Json -Compress",
                ],
                timeout=2,
            )
        )
        if isinstance(values, dict):
            return {k: v for k, v in values.items() if k.startswith("windows_")}
    except (ValueError, OSError, subprocess.SubprocessError):
        pass
    return {}


def _guard(sample, previous):
    readings = {
        **_psi("memory"),
        **_psi("io"),
        "swap_mib_s": _swap_rate(sample, previous),
        **_windows_pressure(sample, previous),
    }
    now = sample["sampled_at"]
    previous_high = previous.get("_pressure_high")
    if not isinstance(previous_high, dict):
        previous_high = {}
    high = {}
    values = {}
    for key, (reason, stop, resume) in THRESHOLDS.items():
        last = previous_high.get(key)
        held = isinstance(last, (int, float)) and 0 <= now - last <= PRESSURE_SECONDS
        value = readings.get(key)
        if (
            isinstance(value, (int, float))
            and not isinstance(value, bool)
            and 0 <= value < math.inf
        ):
            values[key] = round(value, 3)
            if value >= stop or (held and value > resume):
                high[key] = now
        elif held:
            high[key] = last
        if key in high:
            sample.setdefault("pressure_reason", reason)
    sample["pressure"] = values
    if high:
        sample["_pressure_high"] = high


def observe(workspace, policy, sampler):
    """Take a fresh sample without holding a DB transaction during host I/O."""
    guard = policy.get("pressure_guard")
    metrics = policy.get("observability")
    if not guard and not metrics:
        return sampler(workspace.directory, policy)
    with workspace.db(write=False) as db:
        previous = workspace.setting(db, "capacity", {}) if guard else {}
        bindings = workspace_metrics.memory_bindings(db) if metrics else {}
    options = {"memory_bindings": bindings} if bindings else {}
    sample = sampler(workspace.directory, policy, **options)
    if guard:
        _guard(sample, previous)
    return sample
