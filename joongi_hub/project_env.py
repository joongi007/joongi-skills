"""Small, non-evaluating dotenv reader and project-scoped execution helpers."""

import hashlib
import json
import os
import re
import shutil
import signal
import stat
import subprocess
import tempfile
from pathlib import Path

from joongi_hub.errors import RpcError
from joongi_hub.secret_use import require

NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,79}")
REF = re.compile(r"hub://(project|global)/([a-z][a-z0-9_-]{0,39})/([a-z_]+)(\?fallback=dotenv)?")
FILES = (
    ".env.example",
    ".env",
    "application.yml",
    "application.yaml",
    "src/main/resources/application.yml",
    "src/main/resources/application.yaml",
    "compose.yaml",
    "compose.yml",
    "docker-compose.yml",
    "docker-compose.yaml",
)
MANIFESTS = (
    "package.json",
    "package-lock.json",
    "pnpm-lock.yaml",
    "pyproject.toml",
    "uv.lock",
    "build.gradle",
    "build.gradle.kts",
    "gradlew",
    "pom.xml",
    "Dockerfile",
    "go.mod",
    "Cargo.toml",
)
BASE = (
    "HOME",
    "PATH",
    "LANG",
    "USER",
    "TMPDIR",
    "SYSTEMROOT",
    "USERPROFILE",
    "LOCALAPPDATA",
    "APPDATA",
    "TEMP",
    "TMP",
    "PATHEXT",
    "JAVA_HOME",
    "VIRTUAL_ENV",
    "TERM",
)
BLOCK = re.compile(
    r"^(?:PATH|HOME|SHELL|IFS|BASH_ENV|ENV|COMSPEC|NODE_OPTIONS|JAVA_TOOL_OPTIONS|"
    r"JAVA_HOME|_JAVA_OPTIONS|JDK_JAVA_OPTIONS|SYSTEMROOT|HUB_ENV_FILE|"
    r"(?:LD_|DYLD_|GIT_|PYTHON|DOCKER_|COMPOSE_|JOONGI_|npm_config_).*)$",
    re.I,
)


def fail(message):
    raise RpcError(-32602, message)


def read(root, name, limit=262144):
    path = root / name
    if path.resolve() != path:
        fail("symlink 경로는 사용할 수 없습니다.")
    if not path.exists():
        return None
    if not path.is_file():
        fail("일반 설정 파일만 지원합니다.")
    with path.open("rb") as f:
        if not stat.S_ISREG(os.fstat(f.fileno()).st_mode):
            fail("설정 파일 형식을 확인하세요.")
        data = f.read(limit + 1)
    if len(data) > limit:
        fail("설정 파일 크기 한도를 넘었습니다.")
    return data


def dotenv(text):
    result = {}
    for i, line in enumerate(text.splitlines(), 1):
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        key, sep, value = line.removeprefix("export ").partition("=")
        key = key.strip()
        value = value.strip()
        if not NAME.fullmatch(key) or key in result or "\0" in value:
            fail(f".env {i}행의 변수 이름이나 중복 여부를 확인하세요.")
        if value.startswith(("'", '"')):
            match = re.fullmatch(r"""('.*'|"(?:[^"\\]|\\.)*")\s*(?:#.*)?""", value)
            if not match:
                fail(f".env {i}행의 따옴표를 확인하세요.")
            value = match[1]
            if value.startswith('"'):
                try:
                    value = json.loads(value)
                except ValueError:
                    fail(f".env {i}행의 이스케이프를 확인하세요.")
            else:
                value = value[1:-1]
        else:
            value = re.split(r"\s+#", value, maxsplit=1)[0].strip()
        if "\0" in value or len(value) > 32768:
            fail("환경변수 값의 길이와 형식을 확인하세요.")
        result[key] = value if sep else ""
    return result


def scan(root):
    if root.resolve() != root or not root.is_dir():
        fail("프로젝트 경로를 확인하세요.")
    names = set()
    raw = {}
    inputs = {}
    for name in FILES:
        data = read(root, name)
        if data is None:
            continue
        if name != ".env":
            inputs[name] = hashlib.sha256(data).hexdigest()
        text = data.decode("utf-8-sig")
        if name == ".env":
            raw = dotenv(text)
            names.update(raw)
        elif name == ".env.example":
            names.update(dotenv(text))
        else:
            names.update(re.findall(r"\$\{([A-Za-z_][A-Za-z0-9_]{0,79})(?=[:}?+-])", text))
    if len(names) > 128:
        fail("프로젝트 환경변수는 128개까지 확인합니다.")
    return sorted(names), raw, inputs


# Drift warning for owner-reviewed host programs. This cannot seal a live source tree.
def source_stamp(root):
    digest = hashlib.sha256()
    remaining = 30000
    budget = 64 * 1024 * 1024
    ignored = {
        ".git",
        ".local",
        "__pycache__",
        ".venv",
        "node_modules",
        "target",
        ".pytest_cache",
        ".ruff_cache",
        ".mypy_cache",
        ".gradle",
        ".idea",
    }

    def failed(_):
        fail("프로젝트 소스를 확인할 수 없습니다. 권한을 확인하세요.")

    for directory, dirs, files in os.walk(root, onerror=failed):
        dirs[:] = sorted(set(dirs) - ignored)
        for filename in sorted(files + [d for d in dirs if (Path(directory) / d).is_symlink()]):
            path = Path(directory) / filename
            if filename == ".env":
                continue
            remaining -= 1
            if remaining < 0:
                fail("검사할 파일이 너무 많습니다. 실행 폴더를 좁히거나 고정 이미지를 사용하세요.")
            info = path.lstat()
            digest.update(
                json.dumps(
                    [
                        str(path.relative_to(root)),
                        info.st_mode,
                        info.st_ino,
                        info.st_size,
                        info.st_mtime_ns,
                        info.st_ctime_ns,
                    ]
                ).encode()
            )
            if (
                stat.S_ISREG(info.st_mode)
                and info.st_size <= min(2**20, budget)
                and (
                    path.suffix
                    in {
                        ".py",
                        ".js",
                        ".mjs",
                        ".cjs",
                        ".ts",
                        ".tsx",
                        ".sh",
                        ".bash",
                        ".go",
                        ".rs",
                        ".java",
                        ".kt",
                        ".lua",
                        ".rb",
                        ".php",
                        ".ps1",
                        ".toml",
                        ".yaml",
                        ".yml",
                        ".json",
                    }
                    or not path.suffix
                )
            ):
                budget -= info.st_size
                data = read(root, path.relative_to(root), 2**20)
                if data is None:
                    fail("실행 파일이 변경됐습니다. 다시 확인하세요.")
                digest.update(hashlib.sha256(data).digest())
    return digest.hexdigest()


def binding(root, command):
    require(
        isinstance(command, list)
        and 1 <= len(command) <= 64
        and all(isinstance(s, str) and 0 < len(s) <= 512 and s.isprintable() for s in command)
    )
    executable = command[0]
    if "/" in executable or "\\" in executable:
        path = (root / executable).absolute()
    else:
        found = shutil.which(executable)
        if not found:
            fail("실행 파일을 찾을 수 없습니다.")
        path = Path(found).absolute()
    if path.suffix.lower() in (".bat", ".cmd"):
        fail(
            "셸 해석이 필요한 .bat·.cmd는 실행할 수 없습니다. "
            "node.exe나 python.exe와 스크립트 경로를 별도 인수로 입력하세요."
        )
    if not path.is_file():
        fail("실행 파일의 경로를 확인하세요.")
    info = path.stat()
    files = {}
    for name in (*MANIFESTS, *FILES):
        if name == ".env":
            continue
        data = read(root, name, 8 * 1024 * 1024)
        if data is not None:
            files[name] = hashlib.sha256(data).hexdigest()
    folder = root.stat()
    return {
        "folder": [folder.st_dev, folder.st_ino],
        "project_stamp": source_stamp(root),
        "path": str(path),
        "target": str(path.resolve(strict=True)),
        "size": info.st_size,
        "mtime": info.st_mtime_ns,
        "files": files,
    }


def write_env(path, values):
    if any(any(c in v for c in "\r\n\0$") for v in values.values()):
        fail("파일 전달에는 줄바꿈과 달러 기호가 없는 값만 지원합니다.")
    payload = "".join(k + "=" + json.dumps(v, ensure_ascii=False) + "\n" for k, v in values.items())
    fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as file:
            if os.name == "posix" and os.fstat(file.fileno()).st_mode & 0o077:
                fail("파일 권한을 제한할 수 없습니다. 프로세스 전달을 사용하세요.")
            file.write(payload)
    except BaseException:
        path.unlink(missing_ok=True)
        raise


def entry_script(command):
    # Only the entry argument is a script, not an npm run label or an output path.
    args = iter(command[1:])
    for arg in args:
        if arg in ("-c", "-m", "-e", "--eval", "--print", "--run"):
            return None
        if arg in ("-W", "-X", "-r", "--require", "--import", "--loader"):
            next(args, None)
            continue
        if arg.startswith("-"):
            continue
        return arg if Path(arg).suffix.lower() in {".py", ".js", ".mjs", ".cjs"} else None
    return None


def setup_binding(root, command):
    check = binding(root, command)
    argument = entry_script(command)
    if argument:
        path = root / argument
        if not path.is_relative_to(root) or ".." in path.parts:
            fail("프로젝트 폴더 안의 스크립트를 지정하세요.")
        name = path.relative_to(root).as_posix()
        data = read(root, name, 8 * 1024 * 1024)
        if data is None:
            fail("실행할 스크립트를 찾을 수 없습니다.")
        check["files"][name] = hashlib.sha256(data).hexdigest()
    return check


def spawn(root, plan, values):
    command = plan["command"]
    current = setup_binding(root, command)
    if current != plan["binding"]:
        fail("실행 파일이나 프로젝트 설정이 변경됐습니다. 다시 승인하세요.")
    env = {k: os.environ[k] for k in BASE if k in os.environ}
    tmp = None
    try:
        if plan["mode"] == "file":
            tmp = tempfile.TemporaryDirectory(
                prefix="hub-env-", dir="/dev/shm" if Path("/dev/shm").is_dir() else None
            )
            path = Path(tmp.name) / ".env"
            write_env(path, values)
            env["HUB_ENV_FILE"] = str(path)
            args = [str(path) if s == "{env_file}" else s for s in command]
        else:
            env.update(values)
            args = command
        child = subprocess.Popen(
            [current["path"], *args[1:]],
            cwd=root,
            env=env,
            start_new_session=os.name == "posix",
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        return child, tmp
    except BaseException:
        if tmp:
            tmp.cleanup()
        raise


def stop(child):
    if os.name == "posix":
        try:
            os.killpg(child.pid, signal.SIGTERM)
            child.wait(timeout=3)
        except (ProcessLookupError, subprocess.TimeoutExpired):
            pass
        try:
            os.killpg(child.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
    elif child.poll() is None:
        child.kill()
    child.wait()
