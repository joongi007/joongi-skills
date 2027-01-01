"""Passive disk samples for admission. Never add free space across devices."""

import base64
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

MIB = 1024**2


class WindowsCapacityError(ValueError):
    """A required WSL host boundary could not be measured."""


def platform_name():
    if sys.platform == "linux":
        return "wsl" if "microsoft" in os.uname().release.lower() else "linux"
    return {"win32": "windows", "darwin": "macos"}.get(sys.platform, "other")


def _number(value):
    if type(value) is not int or not 0 <= value < 2**64:
        raise ValueError("저장 공간 측정값을 확인할 수 없습니다.")
    return value


def _put(devices, identity, role, free, used):
    # Persist no paths, drive letters, serial numbers or distribution names.
    key = hashlib.sha256(identity.encode()).hexdigest()[:24]
    if key not in devices:
        devices[key] = {"id": key, "roles": [], "free_mib": free, "used_mib": used}
    entry = devices[key]
    if role not in entry["roles"]:
        entry["roles"].append(role)
    entry["free_mib"] = min(entry["free_mib"], free)
    if used is not None:
        entry["used_mib"] = max(entry["used_mib"] or 0, used)


def _location(path):
    info = path.stat()
    return _number(info.st_dev), info.st_ino


def _local(devices, path, role):
    before = _location(path)
    space = shutil.disk_usage(path)
    if before != _location(path):
        raise ValueError("측정 중 저장 위치가 바뀌었습니다.")
    free = _number(space.free) // MIB
    used = getattr(space, "used", None)
    if used is not None:
        used = (_number(used) + MIB - 1) // MIB
    _put(devices, f"local:{before[0]}", role, free, used)


# PowerShell is invoked once for WSL host data. Read metadata only under the registered
# local distribution directory. Never follow a reparse point or enumerate VHD files.
_WINDOWS_DISKS = r"""
$ErrorActionPreference='Stop'
$disks=@(Get-CimInstance Win32_LogicalDisk -Filter 'DriveType=3' | ForEach-Object {
    @{id=$_.DeviceID; serial=$_.VolumeSerialNumber; free_bytes=$_.FreeSpace; total_bytes=$_.Size}
})
function Get-HubVhd {
    if (-not $distro) { return }
    $root='HKCU:\Software\Microsoft\Windows\CurrentVersion\Lxss'
    $keys=@(Get-ChildItem -LiteralPath $root | Where-Object {
        $_.GetValue('DistributionName') -eq $distro
    })
    if ($keys.Count -ne 1 -or $keys[0].GetValue('Version') -ne 2) { return }
    $base=[string]$keys[0].GetValue('BasePath')
    if ($base.StartsWith('\\?\')) { $base=$base.Substring(4) }
    if ($base -notmatch '^[a-z]:\\' -or $base.Length -gt 1024) { return }
    $drive=$base.Substring(0,2).ToUpperInvariant()
    if ($drive -notin $disks.id) { return @{drive=$drive; length=$null} }
    $leaf=[string]$keys[0].GetValue('VhdFileName','ext4.vhdx')
    if ($leaf -notmatch '\.vhdx$') { return }
    $path=$base.Substring(0,3)
    $parts=@($base.Substring(3).TrimEnd('\').Split('\')) + @($leaf)
    if ($parts.Count -gt 64) { return }
    foreach ($part in $parts) {
        if (-not $part -or $part -match '[\\/:*?"<>|\x00-\x1f]|[. ]$') { return }
        $path=[IO.Path]::Combine($path,$part)
        $item=Get-Item -LiteralPath $path -Force
        if ($item.Attributes -band [IO.FileAttributes]::ReparsePoint) { return }
    }
    if ($item -is [IO.FileInfo]) { return @{drive=$drive; length=$item.Length} }
}
$vhd=$null
try { $vhd=Get-HubVhd } catch { $vhd=$null }
$result=@{disks=$disks; vhd=$vhd}
"""

_WINDOWS_RESOURCES = r"""
$os=Get-CimInstance Win32_OperatingSystem
$p=Get-CimInstance Win32_Processor
if ($null -eq $os.FreePhysicalMemory) { throw 'memory unavailable' }
$result.memory_mib=[long][Math]::Floor($os.FreePhysicalMemory/1024)
$result.cpu_millicores=[int](($p | ForEach-Object {
    $_.NumberOfLogicalProcessors*(100-$_.LoadPercentage)*10
} | Measure-Object -Sum).Sum)
"""


def _windows_query(resources):
    from joongi_hub.workspace_runtime import run

    # The runtime launches commands with a restricted environment. Pass the name as data.
    name = os.environ.get("WSL_DISTRO_NAME", "")
    encoded = base64.b64encode(name.encode()).decode("ascii") if len(name) <= 256 else ""
    script = (
        f"$distro=[Text.Encoding]::UTF8.GetString([Convert]::FromBase64String('{encoded}'))"
        + _WINDOWS_DISKS
        + (_WINDOWS_RESOURCES if resources else "")
        + "$result | ConvertTo-Json -Depth 4 -Compress"
    )
    return json.loads(
        run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script], timeout=8)
    )


def _windows(devices, drives, resources):
    data = _windows_query(resources)
    volumes = {}
    for row in data["disks"]:
        drive = row["id"]
        if not re.fullmatch("[A-Z]:", drive) or drive in volumes:
            raise ValueError
        volumes[drive] = row
    vhd = data.get("vhd")
    host = vhd["drive"] if vhd is not None else None
    targets = set(drives)
    if vhd is not None:
        if not isinstance(host, str) or not re.fullmatch("[A-Z]:", host):
            raise ValueError
        targets.add(host)
    if not targets:
        raise ValueError
    for drive in sorted(targets):
        row = volumes[drive]
        # Older samples contain only a drive ID and whole MiB.
        serial = row["serial"] if "free_bytes" in row else row.get("serial", drive)
        if not isinstance(serial, str) or not serial.strip():
            raise ValueError
        used = None
        if "free_bytes" in row:
            available = _number(row["free_bytes"])
            free = available // MIB
            if row.get("total_bytes") is not None:
                total = _number(row["total_bytes"])
                used = (_number(total - available) + MIB - 1) // MIB
        else:
            free = _number(row["free_mib"])
        identity = f"windows:{drive}:{serial}"
        if drive in drives:
            _put(devices, identity, "windows", free, used)
        if drive == host:
            _put(devices, identity, "wsl_host", free, used)
    metrics = {}
    if resources:
        metrics = {k: _number(data[k]) for k in ("memory_mib", "cpu_millicores")}
    length = vhd.get("length") if vhd is not None else None
    # File length is neither guest usage nor the physical allocation of a sparse VHDX.
    vhd_mib = (length + MIB - 1) // MIB if type(length) is int and 0 < length < 2**64 else None
    return vhd_mib, metrics


def sample(directory, policy, *, resources=False, bindings=None):
    """Return a private disk snapshot and optional co-sampled Windows CPU and memory."""
    started = time.time()
    platform = platform_name()
    devices: dict[str, dict] = {}
    _local(devices, Path(directory), "hub")
    for path in policy["storage_paths"]:
        _local(devices, Path(path), "storage")
    metrics = {}
    vhd_mib = None
    binding = {}
    if vm := policy.get("_colima"):
        from joongi_hub import colima_probe

        if platform not in {"macos", "linux"}:
            raise colima_probe.Unavailable()
        metrics = colima_probe.sample(vm, devices, resources=resources, bindings=bindings)
        binding = {"colima": vm["id"]}
    elif platform == "windows":
        for drive in sorted(set(policy["windows_drives"])):
            _local(devices, Path(drive + "\\"), "windows")
    elif platform == "wsl":
        _local(devices, Path("/"), "wsl_root")
        try:
            vhd_mib, metrics = _windows(devices, policy["windows_drives"], resources)
        except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
            raise WindowsCapacityError("Windows 저장 공간을 확인할 수 없습니다.") from None
    return {
        **binding,
        "sampled_at": started,
        "platform": platform,
        "devices": list(devices.values()),
        "wsl_vhd_mib": vhd_mib,
    }, metrics


def probe(directory, policy):
    """Refresh just the disk boundaries immediately before a write."""
    return sample(directory, policy)[0]
