"""Project-owned workspace data paths and bounded, read-only usage estimates."""

import os
import re
import stat
import subprocess
import time
from pathlib import Path

VOLUMES = Path(".local/joongi-workspace/volumes")
NAME = re.compile(r"^[a-z0-9][a-z0-9-]{0,47}$")


def volume_path(root, profile, preset, component):
    for name in (profile, preset, component):
        if not isinstance(name, str) or not NAME.fullmatch(name):
            raise ValueError("볼륨 구성 이름을 확인하세요.")
    if component == "db-access":
        raise ValueError("db-access는 관리형 DB 전용 경로입니다.")
    return Path(root) / VOLUMES / profile / preset / component


def require_ignored(root, directory):
    if not any((parent / ".git").exists() for parent in (root, *root.parents)):
        return
    relative = directory.relative_to(root).as_posix()
    environment = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    git = ["git", "-c", "core.fsmonitor=false", "-C", str(root)]
    excluded = subprocess.run(
        [*git, "check-ignore", "--quiet", "--", relative],
        env=environment,
        capture_output=True,
        timeout=5,
    )
    tracked = subprocess.run(
        [*git, "ls-files", "-z", "--", relative],
        env=environment,
        capture_output=True,
        timeout=5,
    )
    if excluded.returncode or tracked.returncode or tracked.stdout:
        raise ValueError("프로젝트 볼륨 경로는 Git에서 제외하고 추적된 파일은 없어야 합니다.")


def checked_directory(root, directory, *, create=False):
    root = Path(root)
    if root.resolve(strict=True) != root or not root.is_dir():
        raise ValueError("등록한 프로젝트 경로가 달라졌습니다.")
    relative = directory.relative_to(root)
    # On the Linux/WSL worker, directory descriptors keep traversal confined
    # even if a symlink is inserted during creation.
    if create:
        require_ignored(root, directory)
        flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
        descriptor = os.open(root, flags)
        device = os.fstat(descriptor).st_dev
        try:
            for name in relative.parts:
                try:
                    os.mkdir(name, mode=0o700, dir_fd=descriptor)
                except FileExistsError:
                    pass
                child = os.open(name, flags, dir_fd=descriptor)
                os.close(descriptor)
                descriptor = child
                if os.fstat(descriptor).st_dev != device:
                    raise ValueError(
                        "프로젝트 볼륨 경로는 프로젝트와 같은 파일시스템에 있어야 합니다."
                    )
        finally:
            os.close(descriptor)
    if directory.resolve(strict=create) != directory:
        raise ValueError("프로젝트 볼륨 경로에 symlink를 사용할 수 없습니다.")
    if directory.exists() and not directory.is_dir():
        raise ValueError("프로젝트 볼륨 경로가 디렉터리가 아닙니다.")
    if directory.exists() and directory.stat().st_dev != root.stat().st_dev:
        raise ValueError("프로젝트 볼륨 경로는 프로젝트와 같은 파일시스템에 있어야 합니다.")
    return directory


class VolumeScanLimit(Exception):
    """The directory contains more entries than one inspection may enumerate."""


def existing_volumes(root, profile):
    base = checked_directory(root, Path(root) / VOLUMES / profile)
    if not base.is_dir():
        return
    limited = False
    with os.scandir(base) as presets:
        for index, preset in enumerate(presets):
            if index >= 128:
                raise VolumeScanLimit
            if not NAME.fullmatch(preset.name) or not preset.is_dir(follow_symlinks=False):
                continue
            with os.scandir(preset.path) as components:
                for position, component in enumerate(components):
                    if position >= 8:
                        limited = True
                        break
                    if (
                        component.name != "db-access"
                        and NAME.fullmatch(component.name)
                        and component.is_dir(follow_symlinks=False)
                    ):
                        yield preset.name, component.name
    if limited:
        raise VolumeScanLimit


def open_directory(start, parts):
    descriptor = os.dup(start)
    try:
        for name in parts:
            child = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=descriptor)
            os.close(descriptor)
            descriptor = child
        return descriptor
    except BaseException:
        os.close(descriptor)
        raise


def measure(root, directory, deadline):
    if not hasattr(os, "O_NOFOLLOW"):
        return {"status": "unavailable", "bytes": None}
    try:
        checked_directory(root, directory)
        start = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            volume = open_directory(start, directory.relative_to(root).parts)
        finally:
            os.close(start)
    except FileNotFoundError:
        if not root.is_dir():
            return {"status": "unavailable", "bytes": None}
        return {"status": "not_created", "bytes": 0}
    except (OSError, ValueError):
        return {"status": "unavailable", "bytes": None}
    device = os.fstat(volume).st_dev
    pending: list[tuple[str, ...]] = [()]
    seen: set[tuple[int, int]] = set()
    amount = 0
    scanned = 0
    try:
        while pending:
            parts = pending.pop()
            descriptor = open_directory(volume, parts)
            try:
                if os.fstat(descriptor).st_dev != device:
                    return {"status": "partial", "bytes": amount}
                with os.scandir(descriptor) as entries:
                    for entry in entries:
                        if time.monotonic() >= deadline or scanned >= 4096:
                            return {"status": "partial", "bytes": amount}
                        scanned += 1
                        item = entry.stat(follow_symlinks=False)
                        if item.st_dev != device:
                            return {"status": "partial", "bytes": amount}
                        if stat.S_ISDIR(item.st_mode):
                            pending.append((*parts, entry.name))
                        elif stat.S_ISREG(item.st_mode):
                            identity = (item.st_dev, item.st_ino)
                            if identity not in seen:
                                seen.add(identity)
                                blocks = getattr(item, "st_blocks", (item.st_size + 511) // 512)
                                amount += blocks * 512
            finally:
                os.close(descriptor)
    except (OSError, ValueError):
        return {"status": "partial", "bytes": amount}
    finally:
        os.close(volume)
    return {"status": "measured", "bytes": amount}
