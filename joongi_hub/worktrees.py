"""A checkout can narrow a registered scope, never select another profile."""

import hashlib
from pathlib import Path

from joongi_hub.errors import RpcError

MESSAGE = (
    "다른 Git worktree입니다. 이 폴더를 별도 프로젝트로 등록하고 "
    "그 프로필로 다시 연결하세요. 기존 키와 실행 구성은 복사하지 않습니다."
)


def checkout(path):
    for root in [path, *path.parents]:
        marker = root / ".git"
        if marker.is_file():
            return root, marker
        if marker.is_dir():
            # Some sandboxes mount an empty .git directory on each temporary parent.
            try:
                if next(marker.iterdir(), None) is None:
                    continue
            except OSError:
                pass
            return root, marker
    return None, None


def common(marker):
    if marker.is_dir():
        return marker.resolve()
    if marker.is_symlink() or marker.stat().st_size > 4096:
        return None
    line = marker.read_text(encoding="utf-8").strip()
    if not line.startswith("gitdir: "):
        return None
    gitdir = (marker.parent / line[8:]).resolve()
    if gitdir.parent.name == "worktrees":
        return gitdir.parent.parent
    return gitdir


def ensure_scope(project, *, cwd=None, requested=None):
    if not project:
        return
    root = Path(project["root"])
    if requested is not None and (
        not isinstance(requested, str)
        or "\0" in requested
        or not Path(requested).is_absolute()
        or Path(requested).resolve() != root
    ):
        raise RpcError(-32602, MESSAGE)
    if cwd is None:
        return
    here, marker = checkout(Path(cwd).resolve())
    selected, original = checkout(root)
    if not here or not selected or here == selected:
        return
    try:
        group = common(marker)
        if group and group == common(original):
            raise RpcError(-32602, MESSAGE)
    except (OSError, ValueError, RuntimeError) as exc:
        raise RpcError(-32602, MESSAGE) from exc


def identity(root):
    """Stop reusing a preset when a directory or its Git worktree is replaced."""
    root = Path(root)
    if root.resolve() != root or not root.is_dir():
        raise RpcError(-32602, MESSAGE)
    _, marker = checkout(root)
    data = []
    for path in (root, marker):
        if path:
            info = path.lstat()
            data.append((str(path), info.st_dev, info.st_ino))
    if marker and marker.is_file() and not marker.is_symlink() and marker.stat().st_size <= 4096:
        data.append(hashlib.sha256(marker.read_bytes()).hexdigest())
    return hashlib.sha256(repr(data).encode()).hexdigest()[:24]
