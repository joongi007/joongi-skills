#!/usr/bin/env python3
"""Dependency-free, ownership-aware installation for Joongi Skills and Hub."""

from __future__ import annotations

import argparse
import contextlib
import copy
import errno
import gzip
import hashlib
import io
import json
import os
import re
import secrets
import shlex
import shutil
import subprocess
import sys
import tarfile
import tempfile
import urllib.request
from pathlib import Path

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

AGENTS = {
    "claude": (".claude", ".claude/skills"),
    "codex": (".codex", ".agents/skills"),
    "cursor": (".cursor", ".cursor/skills"),
    "copilot": (".copilot", ".copilot/skills"),
    "gemini": (".gemini", ".gemini/skills"),
    "opencode": (".config/opencode", ".config/opencode/skills"),
}
MCP_NAME = "joongi-hub"
UNVERIFIED_SOURCE = "@unverified-legacy-source"
# The last pre-component release (ca40930), with LF and Windows CRLF checkout bytes.
# Hash sorted JSON of {path relative to skills/: SHA-256}. Never refresh for new releases.
LEGACY_SKILL_TREES = frozenset(
    {
        "15c1e59f041d96803bd10e358b1f54f95d33d84ce3a48941e6260d7be5ba292b",
        "c4db559b010c5a85b548c6bf46392386551ef9cde1c241be87c906ca993a217b",
    }
)
COMPONENTS = ("skills", "hub", "runtime")
TOML_START = "# BEGIN joongi-skills managed MCP\n"
TOML_END = "# END joongi-skills managed MCP\n"


def occupied_codex_key(text):
    """Handle dotted TOML keys and inline tables on Python 3.10 without a TOML dependency."""
    servers = False
    for raw in text.splitlines():
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        key = re.sub(r"""[\s"']""", "", line.partition("=")[0])
        if key.startswith("["):
            path = key.strip("[]")
            servers = path == "mcp_servers"
            if path == "mcp_servers.joongi-hub" or path.startswith("mcp_servers.joongi-hub."):
                return True
        elif (
            key == "mcp_servers"
            or key == "mcp_servers.joongi-hub"
            or key.startswith("mcp_servers.joongi-hub.")
            or (servers and key.partition(".")[0] == "joongi-hub")
        ):
            return True
    return False


class InstallError(Exception):
    """A conflict that must be resolved without replacing user-owned content."""


class RollbackError(InstallError):
    """Report local recovery locations only to a user running the installer directly."""

    notice = (
        "자동 복구를 완료하지 못했습니다. 다시 설치하기 전에 대상 폴더의 "
        ".joongi-backup-*/original과 현재 파일을 확인하세요."
    )


def jsonc_clean(text: str, trailing_commas: bool = True) -> str:
    """Blank comments without moving offsets or changing quoted strings."""
    result = list(text)
    position = 0
    quoted = False
    escaped = False
    while position < len(text):
        char = text[position]
        if quoted:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                quoted = False
            position += 1
        elif char == '"':
            quoted = True
            position += 1
        elif text.startswith("//", position):
            end = text.find("\n", position)
            end = len(text) if end == -1 else end
            result[position:end] = " " * (end - position)
            position = end
        elif text.startswith("/*", position):
            end = text.find("*/", position + 2)
            if end == -1:
                raise InstallError("Unclosed JSONC comment")
            end += 2
            result[position:end] = ["\n" if value == "\n" else " " for value in text[position:end]]
            position = end
        else:
            position += 1
    cleaned = "".join(result)
    if trailing_commas:
        # String tokens are skipped, including strings containing ', }'.
        for match in re.finditer(r'"(?:\\.|[^"\\])*"|,(?=\s*[}\]])', cleaned):
            if match.group() == ",":
                result[match.start()] = " "
    return "".join(result)


def jsonc_data(text: str) -> dict:
    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise InstallError(f"Duplicate configuration key: {key}")
            result[key] = value
        return result

    data = json.loads(jsonc_clean(text), object_pairs_hook=unique)
    if not isinstance(data, dict):
        raise InstallError("Configuration root must be an object")
    return data


def jsonc_members(text: str, start: int):
    cleaned = jsonc_clean(text)
    decoder = json.JSONDecoder()
    position = start + 1
    members = []
    while True:
        while position < len(cleaned) and cleaned[position].isspace():
            position += 1
        if cleaned[position] == "}":
            return members, position
        key_start = position
        key, position = decoder.raw_decode(cleaned, position)
        while cleaned[position].isspace():
            position += 1
        if cleaned[position] != ":":
            raise InstallError("Invalid configuration member")
        position += 1
        while cleaned[position].isspace():
            position += 1
        value_start = position
        _, position = decoder.raw_decode(cleaned, position)
        members.append((key, key_start, value_start, position))
        while cleaned[position].isspace():
            position += 1
        if cleaned[position] == ",":
            position += 1
        elif cleaned[position] != "}":
            raise InstallError("Invalid configuration separator")


def jsonc_update(text: str, container: str, name: str, value) -> str:
    """Edit one nested property while keeping unrelated JSONC bytes and comments."""
    text = text or "{}\n"
    data = jsonc_data(text)
    if not isinstance(data.get(container, {}), dict):
        raise InstallError(f"Configuration {container} must be an object")
    cleaned = jsonc_clean(text)
    root = cleaned.index("{")
    root_members, root_end = jsonc_members(text, root)
    parent = next((member for member in root_members if member[0] == container), None)
    if parent is None:
        if value is None:
            return text
        members, end, key, replacement = root_members, root_end, container, {name: value}
    else:
        members, end = jsonc_members(text, parent[2])
        key, replacement = name, value
    member = next((item for item in members if item[0] == key), None)
    if member and replacement is not None:
        return text[: member[2]] + json.dumps(replacement, ensure_ascii=False) + text[member[3] :]
    if member:
        without_comments = jsonc_clean(text, trailing_commas=False)
        after = without_comments[member[3] : end]
        comma = after.find(",")
        if comma >= 0:
            stop = member[3] + comma + 1
            return text[: member[1]] + text[stop:]
        previous = next((item for item in reversed(members) if item[3] < member[1]), None)
        if previous:
            comma = without_comments.index(",", previous[3], member[1])
            return text[:comma] + text[comma + 1 : member[1]] + text[member[3] :]
        return text[: member[1]] + text[member[3] :]
    if replacement is None:
        return text
    extra = json.dumps(key) + ": " + json.dumps(replacement, ensure_ascii=False)
    if members:
        last_end = members[-1][3]
        has_comma = "," in jsonc_clean(text, trailing_commas=False)[last_end:end]
        if not has_comma:
            return text[:last_end] + "," + text[last_end:end] + "\n  " + extra + "\n" + text[end:]
    return text[:end] + "\n  " + extra + "\n" + text[end:]


def selection(names):
    if (
        not isinstance(names, (list, tuple))
        or not names
        or any(name not in COMPONENTS for name in names)
        or len(set(names)) != len(names)
    ):
        raise InstallError("Choose skills, hub and/or runtime, each once")
    return [name for name in COMPONENTS if name in names]


def installed_components(manifest):
    previous = ["skills"] if manifest.get("skills_only") else list(COMPONENTS)
    return selection(manifest.get("components", previous))


def legacy_checkout(folder: Path) -> bool:
    """A pre-component checkout would reinstall a manager that loses individual choices."""
    return (
        (folder / "scripts/install_manager.py").is_file()
        and (folder / "joongi_hub/__main__.py").is_file()
        and not (folder / "joongi_hub/components.py").is_file()
        and not (folder / "joongi_hub/installed-components.json").is_file()
    )


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def tree_files(root: Path) -> dict[str, str]:
    if root.is_symlink():
        raise InstallError(f"Symlink is not managed: {root}")
    if not root.is_dir():
        raise InstallError(f"Expected a directory: {root}")
    result = {}
    for path in sorted(root.rglob("*")):
        if path.is_symlink():
            raise InstallError(f"Symlink is not managed: {path}")
        if path.is_file():
            result[path.relative_to(root).as_posix()] = digest(path.read_bytes())
    return result


# Older updaters copy only this module and verify_release.py into runtime/scripts.
EXCLUDED = {
    "__pycache__",
    "node_modules",
    "venv",
    "thumbs.db",
    "build",
    "dist",
    "_site",
    "_release",
}
PRIVATE_SUFFIXES = {
    ".pyc",
    ".pyo",
    ".pem",
    ".key",
    ".p12",
    ".pfx",
    ".jks",
    ".keystore",
    *(
        ext + sidecar
        for ext in (".db", ".db3", ".sqlite", ".sqlite3")
        for sidecar in ("", "-wal", "-shm", "-journal")
    ),
    ".log",
    ".bak",
    ".tmp",
    ".orig",
    ".swp",
}


def public_file(path: Path, *, directory=False, repository=False) -> bool:
    """Use paths relative to the public root. Its own parent may be ~/.local."""
    if path.is_absolute():
        return False
    if repository and path.as_posix() in {".gitattributes", "prompts/.gitkeep"}:
        return True
    for i, part in enumerate(path.parts):
        if part in {"", ".", ".."} or any(c in part for c in "\r\n\\"):
            return False
        if part.startswith("."):
            if (
                repository
                and i == 0
                and part in {".github", ".gitignore", ".code-review-graphignore"}
            ):
                continue
            if part != ".env.example" or directory or i != len(path.parts) - 1:
                return False
        if part.casefold() in EXCLUDED or PRIVATE_SUFFIXES.intersection(
            Path(part.casefold()).suffixes
        ):
            return False
    return True


def public_files(root: Path, *, reject_links=False):
    """Enumerate regular files without traversing local caches or linked directories."""
    if root.is_symlink() or not root.is_dir():
        raise ValueError(f"Expected a source directory: {root}")

    def failed(error):
        raise error

    for parent, dirs, names in os.walk(root, onerror=failed):
        directory = Path(parent)
        for name in dirs.copy() + names:
            path = directory / name
            is_dir = name in dirs
            relative = path.relative_to(root)
            if not public_file(relative, directory=is_dir):
                if is_dir:
                    dirs.remove(name)
                continue
            if path.is_symlink():
                if reject_links:
                    raise ValueError(f"Source contains a symlink: {path}")
                if is_dir:
                    dirs.remove(name)
            elif not is_dir and path.is_file():
                yield relative


def copy_tree(source: Path, target: Path) -> None:
    """Exclude runtime junk while refusing symlinks from an install source."""
    target.mkdir(parents=True)
    try:
        for relative in public_files(source, reject_links=True):
            destination = target / relative
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source / relative, destination)
    except ValueError as exc:
        raise InstallError(str(exc)) from exc


def download_bundle(base: str, target: Path, *, expected=None) -> Path:
    """Fetch a Pages bundle with bounded extraction and same-origin integrity data."""
    if not base.startswith("https://"):
        raise InstallError("Download base must use HTTPS")
    base = base.rstrip("/") + "/"
    with urllib.request.urlopen(base + "bundle-manifest.json", timeout=30) as response:
        manifest = json.loads(response.read(64 * 1024))
    expected_digest = manifest.get("sha256", "")
    if not re.fullmatch(r"[0-9a-f]{64}", expected_digest):
        raise InstallError("Invalid bundle SHA256 metadata")
    # A fixed basename prevents a manifest redirecting downloads to another host.
    with urllib.request.urlopen(base + "joongi-skills.tar.gz", timeout=60) as response:
        data = response.read(32 * 1024 * 1024 + 1)
    if len(data) > 32 * 1024 * 1024 or digest(data) != expected_digest:
        raise InstallError("Bundle size or SHA256 check failed")
    from scripts.verify_release import VerificationError, verify_download

    try:
        with urllib.request.urlopen(base + "joongi-skills.sigstore.jsonl", timeout=30) as response:
            attestation = response.read(2 * 1024**2 + 1)
        verified = verify_download(data, attestation)
    except (VerificationError, OSError) as exc:
        raise InstallError("Signed release verification failed; installation was stopped") from exc
    if expected and verified["revision"] != expected:
        raise InstallError("Release changed during review")
    if manifest.get("revision") != verified["revision"]:
        raise InstallError("Bundle metadata does not match verified source revision")
    with gzip.GzipFile(fileobj=io.BytesIO(data)) as compressed:
        unpacked = compressed.read(144 * 1024**2 + 1)
    if len(unpacked) > 144 * 1024**2:
        raise InstallError("Bundle decompression limit exceeded")
    with tarfile.open(fileobj=io.BytesIO(unpacked), mode="r:") as archive:
        members = []
        total_size = 0
        for member in archive:
            members.append(member)
            total_size += member.size
            if len(members) > 10000 or total_size > 128 * 1024**2:
                raise InstallError("Bundle extraction limits exceeded")
        for member in members:
            output = target / member.name
            if (
                member.issym()
                or member.islnk()
                or not (member.isfile() or member.isdir())
                or not output.resolve().is_relative_to(target.resolve())
            ):
                raise InstallError("Unsafe archive member")
        for member in members:
            output = target / member.name
            if member.isdir():
                output.mkdir(parents=True, exist_ok=True)
            else:
                output.parent.mkdir(parents=True, exist_ok=True)
                with archive.extractfile(member) as source:
                    output.write_bytes(source.read())
    source = target / "joongi-skills"
    if not (source / "skills").is_dir():
        raise InstallError("Bundle has no skills directory")
    if verified["revision"]:
        (target / ".verified-revision").write_text(verified["revision"], encoding="ascii")
    return source


def validate_wsl_backend(value):
    if (
        not isinstance(value, dict)
        or set(value) != {"distribution", "launcher"}
        or not isinstance(value["distribution"], str)
        or not re.fullmatch(r"[A-Za-z0-9_.-]{1,80}", value["distribution"])
        or not isinstance(value["launcher"], str)
        or not value["launcher"].startswith("/home/")
        or any(c in value["launcher"] for c in "\x00\r\n")
    ):
        raise InstallError("Invalid saved WSL backend")
    return value


def discover_wsl_backend(distribution):
    if os.name != "nt" or not re.fullmatch(r"[A-Za-z0-9_.-]{1,80}", distribution):
        raise InstallError("--wsl-distribution requires Windows and an installed WSL distribution")
    script = (
        "from pathlib import Path;import json;p=Path.home()/'.local/bin/joongi-hub';"
        "print(json.dumps({'launcher':str(p),'exists':p.is_file()}))"
    )
    try:
        result = subprocess.run(
            ["wsl.exe", "-d", distribution, "--exec", "python3", "-I", "-c", script],
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=30,
            check=True,
        )
        value = json.loads(result.stdout)
        if value.get("exists") is not True:
            raise ValueError
        return validate_wsl_backend({"distribution": distribution, "launcher": value["launcher"]})
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        raise InstallError("Install Joongi Hub inside the selected WSL distribution first") from exc


def run_wsl_hub(backend, arguments):
    backend = validate_wsl_backend(backend)
    try:
        result = subprocess.run(
            ["wsl.exe", "-d", backend["distribution"], "--exec", backend["launcher"], *arguments],
            capture_output=True,
            timeout=40,
        )
        if result.returncode:
            raise InstallError(
                "Check joongi-hub components inside WSL and use the same selection"
                if arguments[:1] == ["components"]
                else "The selected WSL Hub command failed; check joongi-hub status inside WSL"
            )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise InstallError("Could not reach the selected WSL Hub") from exc


class Installer:
    def __init__(
        self, home: Path, source: Path, dry_run: bool = False, *, state_dir: Path | None = None
    ):
        self.home = home.expanduser().resolve()
        self.source = source.resolve()
        self.external_state = state_dir is not None
        self.state = (
            Path(state_dir).expanduser().absolute()
            if state_dir is not None
            else self.home / ".local/share/joongi-skills"
        )
        if self.external_state and (
            self.state.resolve().is_relative_to(self.home)
            or self.home.is_relative_to(self.state.resolve())
        ):
            raise InstallError("Project ownership state must be outside the project checkout")
        self.manifest_path = self.state / "installation.json"
        self.runtime = self.state / "runtime"
        self.bin_dir = self.home / ".local/bin"
        self.dry_run = dry_run
        self.skipped = {}
        self.health_check = None
        self.keep_registration = False
        self.messages: list[str] = []
        self.operations: list[tuple[Path, bytes | Path | None, dict | None]] = []
        self.config_baselines: dict[Path, bytes | None] = {}
        self.path_baselines: dict[Path, dict | None] = {}
        self.updating = False
        self._check_state_path(self.manifest_path)
        self.original_manifest = (
            self.manifest_path.read_bytes() if self.manifest_path.exists() else None
        )
        self.manifest = self._read_manifest()
        if not self.external_state and self.original_manifest:
            self._recover_native_targets()

    def _check_state_path(self, path: Path) -> None:
        # State is a separate trusted boundary; destination writes stay confined
        # to self.home through _check_path. No CLI option accepts this override.
        if not self.external_state:
            self._check_path(path)
            return
        if not path.is_relative_to(self.state) or not path.resolve().is_relative_to(
            self.state.resolve()
        ):
            raise InstallError("Installation state path escapes its trusted directory")
        if any(current.is_symlink() for current in (path, *path.parents)):
            raise InstallError("Installation state traverses a symlink")

    def _read_manifest(self) -> dict:
        if not self.manifest_path.exists():
            return {"schema": 1, "entries": {}, "agents": []}
        self._check_state_path(self.manifest_path)
        data = json.loads(self.manifest_path.read_text(encoding="utf-8"))
        if data.get("schema") != 1 or not isinstance(data.get("entries"), dict):
            raise InstallError("Unsupported installation manifest")
        return data

    def _check_path(self, path: Path) -> None:
        if not path.is_relative_to(self.home) or not path.resolve().is_relative_to(self.home):
            raise InstallError(f"Target escapes installation home: {path}")
        current = path
        while current != self.home:
            if current.is_symlink():
                raise InstallError(f"Target traverses a symlink: {current}")
            current = current.parent

    def _key(self, path: Path) -> str:
        self._check_path(path)
        return path.relative_to(self.home).as_posix()

    def _managed_matches(self, path: Path, entry: dict, *, runtime=False) -> bool:
        self._check_path(path)
        if entry["kind"] == "tree":
            if not path.is_dir():
                return False
            actual = tree_files(path)
            if runtime or path == self.runtime:
                # Older UI-generated commands wrote bytecode for managed Python files.
                for name in list(actual):
                    match = re.fullmatch(
                        r"(.*/)?__pycache__/([^/]+)\.(?:cpython|pypy)-[0-9]+(?:\.opt-[12])?\.pyc",
                        name,
                    )
                    if match and (match[1] or "") + match[2] + ".py" in entry["files"]:
                        actual.pop(name)
            return actual == entry["files"]
        return path.is_file() and digest(path.read_bytes()) == entry["sha256"]

    def stage_removal(self, path: Path, *, keep_origin=False) -> None:
        key = self._key(path)
        previous = self.manifest["entries"].get(key)
        if path.exists() and (not previous or not self._managed_matches(path, previous)):
            raise InstallError(f"Preserved unowned or locally changed path: {path}")
        self.path_baselines[path] = previous if path.exists() else None
        self.operations.append((path, None, None))
        self.manifest["entries"].pop(key, None)
        self.manifest.get("skill_pins", {}).pop(key, None)
        self.manifest.get("skill_versions", {}).pop(key, None)
        if not keep_origin:
            self.manifest.get("custom_skills", {}).pop(key, None)

    def _stage(self, path: Path, value: bytes | Path, kind: str) -> dict:
        key = self._key(path)
        previous = self.manifest["entries"].get(key)
        if path.exists() and (previous is None or not self._managed_matches(path, previous)):
            raise InstallError(f"Preserved unowned or locally changed path: {path}")
        if (
            previous
            and kind == "tree"
            and self.manifest.get("skill_pins", {}).get(key)
            and previous.get("files") != tree_files(value)
        ):
            raise InstallError(
                f"Pinned skill is protected; unpin explicitly before updating: {path}"
            )
        entry = (
            {"kind": kind, "files": tree_files(value)}
            if kind == "tree"
            else {"kind": kind, "sha256": digest(value)}
        )
        self.path_baselines[path] = previous if path.exists() else None
        self.operations.append((path, value, entry))
        self.messages.append(f"{'Would install' if self.dry_run else 'Install'} {path}")
        return entry

    def detect(self) -> list[str]:
        return [
            name
            for name, (directory, target) in AGENTS.items()
            if (self.home / directory).is_dir()
            or (
                name in self.manifest.get("agents", ())
                and (self.home / target).is_dir()
                and any(path.startswith(target + "/") for path in self.manifest["entries"])
            )
        ]

    def hub_installed(self) -> bool:
        filename = "joongi-hub.cmd" if os.name == "nt" else "joongi-hub"
        return self._key(self.bin_dir / filename) in self.manifest["entries"]

    def registration_matches(self, agent):
        old = self.manifest.get("configs", {}).get(agent)
        if not old:
            return False
        path = self.home / old["path"]
        self._check_path(path)
        if not path.is_file():
            return False
        content = path.read_bytes()
        self.config_baselines[path] = content
        try:
            original = content.decode("utf-8")
            if "block" in old:
                return original.count(old["block"]) == 1 and not occupied_codex_key(
                    original.replace(old["block"], "", 1)
                )
            data = jsonc_data(original) if old.get("jsonc") else json.loads(original)
            return data.get(old.get("container", "mcpServers"), {}).get(MCP_NAME) == old["value"]
        except (AttributeError, ValueError):
            return False

    def _config(self, agent: str, launcher: Path) -> None:
        from joongi_hub.connections import agent_value

        connection = getattr(self, "connection", None) or {
            "command": str(launcher),
            "args": ["stdio"],
        }
        value = agent_value(agent, connection)
        project = getattr(self, "project_scope", False)
        if agent == "codex":
            path = self.home / ".codex/config.toml"
            self._key(path)
            self.config_baselines[path] = path.read_bytes() if path.exists() else None
            original = (self.config_baselines[path] or b"").decode("utf-8")
            old = self.manifest.get("configs", {}).get(agent)
            if old and old["block"] in original:
                original = original.replace(old["block"], "", 1)
            elif old and (
                self.updating or TOML_START.strip() in original or TOML_END.strip() in original
            ):
                raise InstallError(f"Preserved modified MCP registration: {path}")
            if occupied_codex_key(original):
                raise InstallError(f"MCP name already exists: {path}")
            block = (
                TOML_START
                + '[mcp_servers."joongi-hub"]\n'
                + (
                    "url = " + json.dumps(value["url"]) + "\n"
                    if "url" in value
                    else "command = "
                    + json.dumps(value["command"])
                    + "\nargs = "
                    + json.dumps(value["args"])
                    + "\n"
                )
                + (
                    "http_headers = { "
                    + ", ".join(
                        json.dumps(k) + " = " + json.dumps(v)
                        for k, v in value["http_headers"].items()
                    )
                    + " }\n"
                    if value.get("http_headers")
                    else ""
                )
                + TOML_END
            )
            updated = original + ("\n" if original and not original.endswith("\n") else "") + block
            try:
                import tomllib
            except ImportError:
                pass  # Python 3.10: preserve original TOML and append an isolated table.
            else:
                tomllib.loads(updated)
            entry = {"path": path.relative_to(self.home).as_posix(), "block": block}
        elif agent in {"claude", "cursor", "gemini", "copilot", "opencode"}:
            location = {
                "claude": ".claude.json",
                "cursor": ".cursor/mcp.json",
                "gemini": ".gemini/settings.json",
                "copilot": ".copilot/mcp-config.json",
                "opencode": ".config/opencode/opencode.json",
            }[agent]
            if project:
                location = {
                    "claude": ".mcp.json",
                    "copilot": ".github/mcp.json",
                    "opencode": "opencode.json",
                }.get(agent, location)
            old = self.manifest.get("configs", {}).get(agent)
            container = "mcp" if agent == "opencode" else "mcpServers"
            if agent == "opencode":
                candidates = [
                    location,
                    "opencode.jsonc" if project else ".config/opencode/opencode.jsonc",
                ]
                if old:
                    location = old["path"]
                elif (self.home / candidates[1]).exists():
                    location = candidates[1]
                for other in candidates:
                    candidate = self.home / other
                    self._key(candidate)
                    if other != location and candidate.exists():
                        self.config_baselines[candidate] = candidate.read_bytes()
                        other_data = jsonc_data(self.config_baselines[candidate].decode("utf-8"))
                        if MCP_NAME in other_data.get(container, {}):
                            raise InstallError(f"MCP name already exists: {candidate}")
            path = self.home / location
            self._key(path)
            self.config_baselines[path] = path.read_bytes() if path.exists() else None
            original = (self.config_baselines[path] or b"{}\n").decode("utf-8")
            data = jsonc_data(original) if agent == "opencode" else json.loads(original)
            if not isinstance(data, dict) or not isinstance(data.get(container, {}), dict):
                raise InstallError(f"Invalid MCP configuration shape: {path}")
            servers = data.setdefault(container, {})
            if MCP_NAME in servers and (old is None or servers[MCP_NAME] != old["value"]):
                raise InstallError(f"Preserved existing or modified MCP registration: {path}")
            servers[MCP_NAME] = value
            updated = (
                jsonc_update(original, container, MCP_NAME, value)
                if agent == "opencode"
                else json.dumps(data, ensure_ascii=False, indent=2) + "\n"
            )
            entry = {
                "path": location,
                "value": value,
                "container": container,
                "jsonc": agent == "opencode",
            }
        else:
            self.messages.append(
                f"{agent}: skills installed; add MCP manually using {launcher} stdio"
            )
            return
        self.operations.append((path, updated.encode(), None))
        self.manifest.setdefault("configs", {})[agent] = entry
        if agent in self.manifest.get("native_only_agents", ()):
            self.manifest["native_only_agents"].remove(agent)
        self.messages.append(f"Register MCP for {agent}: {path}")

    def _recover_native_targets(self):
        """Recover the scope of each pre-component installation from owned copies."""
        state = self.manifest
        version = state.get("skill_selection_version")
        if version == 2:
            return
        owned = state["entries"]
        previous = owned.get(self._key(self.runtime), {}).get("files", {})
        # Old updates also mirrored private forks, including their installers and VERSION.
        # Only a verified release or a known public tree can establish bundled origin.
        if previous and not state.get("release_revision"):
            tree = {
                p.removeprefix("skills/"): value
                for p, value in previous.items()
                if p.startswith("skills/")
            }
            if digest(json.dumps(tree, sort_keys=True).encode()) not in LEGACY_SKILL_TREES:
                previous = {}
        bundled = {p.split("/")[1] for p in previous if re.fullmatch(r"skills/[^/]+/SKILL\.md", p)}
        standalone = (
            not previous
            and not self.hub_installed()
            and bool(
                state.get("configs")
                or state.get("skill_overrides")
                or state.get("native_only_agents")
                or state.get("skills_only")
                and owned
            )
        )
        if standalone:
            # A checkout can register MCP clients and manage copies without a launcher.
            state.setdefault("skills_only", not state.get("configs"))
            state["native_skills_disabled"] = True
        overrides = state.get("skill_overrides", {})
        legacy = "agent_selection" not in state
        for agent, (_, directory) in AGENTS.items():
            prefix = directory + "/"
            copies = {key[len(prefix) :]: key for key in owned if key.startswith(prefix)}
            connected = agent in state.get("configs", {})
            if not copies and not connected:
                continue
            for name, key in copies.items():
                if legacy:
                    self._recover_skill_origin(key, name, previous)
            if not connected and (self.hub_installed() or standalone):
                self.record_native_agent(agent)
            elif not standalone and (
                version != 1 or state.get("native_skills_disabled") and not copies
            ):
                continue
            elif copies and set(copies) == bundled:
                if state.get("skill_names") and set(state["skill_names"]) != bundled:
                    state.setdefault("agent_selection", {}).setdefault(agent, {"mode": "all"})
                continue
            elif copies and not overrides and set(copies) == set(state.get("skill_names", ())):
                continue
            state.setdefault("agent_selection", {}).setdefault(
                agent, {"mode": "named" if copies else "connection"}
            )
            for key in copies.values():
                state.setdefault("skill_overrides", {}).setdefault(key, True)
        if version == 1 or standalone:
            state["skill_selection_version"] = 2

    def _recover_skill_origin(self, key, name, previous):
        """An older Hub tracked the file hashes but not the directory used by a web install."""
        state = self.manifest
        prefix = "skills/" + name + "/"
        expected = {
            k[len(prefix) :]: value for k, value in previous.items() if k.startswith(prefix)
        }
        if expected and expected == state["entries"][key].get("files"):
            return
        state.setdefault("custom_skills", {}).setdefault(key, UNVERIFIED_SOURCE)

    def _migrate_skill_choices(self):
        """Recover per-agent choices from the previous release's ownership record."""
        if self.manifest.get("skill_selection_version"):
            return
        self.manifest["skill_selection_version"] = 2
        if self.external_state:
            return
        from joongi_hub.skill_categories import builtin_categories

        owned = self.manifest["entries"]
        previous = owned.get(self._key(self.runtime), {}).get("files", {})
        names = {p.split("/")[1] for p in previous if re.fullmatch(r"skills/[^/]+/SKILL\.md", p)}
        agents = set(self.manifest.get("agents", ())) & AGENTS.keys()
        if not names or not agents:
            return
        chosen = self.manifest.get("skill_names", ())
        excluded = set(self.manifest.get("excluded_categories", ()))
        defaults = {
            name
            for name in names
            if (not chosen or name in chosen)
            and not excluded.intersection(builtin_categories(name))
        }
        keys = {
            AGENTS[agent][1] + "/" + name: name in defaults for agent in agents for name in names
        }
        if defaults and not owned.keys() & keys.keys() and self.hub_installed():
            self.manifest["native_skills_disabled"] = True
            self.messages.append("Preserved an installation without native skill copies.")
            return
        overrides = self.manifest.setdefault("skill_overrides", {})
        for key, default in keys.items():
            if (key in owned) != default:
                overrides.setdefault(key, key in owned)

    def _has_native_copies(self, agent):
        prefix = AGENTS[agent][1] + "/"
        return any(key.startswith(prefix) for key in self.manifest["entries"])

    def _pause_native(self):
        """Retain selection across removal without enabling it on routine updates."""
        state = self.manifest
        rules = state.setdefault("agent_selection", {})
        for agent in state.get("agents", ()):
            if agent not in AGENTS or not (self._has_native_copies(agent) or rules.get(agent)):
                continue
            rule = rules.setdefault(agent, {})
            rule.setdefault("mode", "named" if state.get("native_skills_disabled") else "selected")
            rule["paused"] = True
            rule.pop("resumed", None)
        if self.hub_installed() and not state.get("native_skills_disabled"):
            state["paused_native_default"] = True
        state["native_skills_disabled"] = True
        state.pop("separate_native", None)

    def _clear_agent_overrides(self, agent):
        prefix = AGENTS[agent][1] + "/"
        overrides = self.manifest.setdefault("skill_overrides", {})
        for key in list(overrides):
            if key.startswith(prefix):
                del overrides[key]

    def record_native_agent(self, agent, *, names=None):
        """MCP registration and native skill selection are independent choices."""
        manifest = self.manifest
        rules = manifest.setdefault("agent_selection", {})
        rule = rules.get(agent, {})
        if names and rule.get("paused"):
            # Manual adds after uninstall restore only those names until a full restore.
            rule["resumed"] = sorted({*rule.get("resumed", ()), *names})
        elif names and not self._has_native_copies(agent):
            rules[agent] = {"mode": "named"}
        if agent not in manifest.get("configs", {}):
            manifest["native_only_agents"] = sorted(
                {*manifest.get("native_only_agents", ()), agent}
            )
        manifest["agents"] = sorted({*manifest.get("agents", ()), agent})

    def _native_selection(self, agent, *, scoped, reset, names, categories):
        """Keep the default for future releases separate from per-name exceptions."""
        rules = self.manifest.setdefault("agent_selection", {})
        rule = rules.get(agent, {})
        if "included_categories" in rule and categories:
            rule["included_categories"] = sorted(set(rule["included_categories"]) - set(categories))
        if scoped:
            if reset:
                rule = {
                    "mode": "named" if names else "all",
                    "included_categories": sorted(
                        set(self.manifest.get("excluded_categories", ())) - set(categories)
                    ),
                }
                self._clear_agent_overrides(agent)
            elif (
                names
                and not rule.get("paused")
                and rule.get("mode") != "named"
                and not self.manifest.get("skill_names")
            ):
                rule.update(mode="named", keep_others=True)
            elif not names and (
                rule.get("mode") == "connection"
                or not rule
                and self.manifest.get("native_skills_disabled")
            ):
                rule = {"mode": "selected"}
            if categories:
                rule["excluded"] = sorted({*rule.get("excluded", ()), *categories})
            rules[agent] = rule
        return rule

    def _check_runtime_idle(self):
        # An active reservation must keep its worker and cleanup path.
        if not self.hub_installed() or self.manifest.get("wsl_backend"):
            return
        locations = {self.home / ".local/share/joongi-hub"}
        for entry in self.manifest.get("configs", {}).values():
            if "block" in entry:
                line = re.search(r"^args = (.+)$", entry["block"], re.MULTILINE)
                args = json.loads(line[1]) if line else []
            else:
                config = entry.get("value", {})
                args = config.get("args", config.get("command", []))
            if not isinstance(args, list):
                continue
            for i, arg in enumerate(args):
                if arg == "--state-dir" and i + 1 < len(args):
                    locations.add(Path(args[i + 1]))
                elif isinstance(arg, str) and arg.startswith("--state-dir="):
                    locations.add(Path(arg.split("=", 1)[1]))
        for root in locations:
            path = root / "workspace/jobs.sqlite3"
            if not root.is_absolute() or path.resolve() != path or path.is_symlink():
                raise InstallError("Check the registered workspace path before removing runtime")
            if path.exists():
                self._check_queue(path)

    @staticmethod
    def _check_queue(path):
        import sqlite3

        try:
            with contextlib.closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
                busy = db.execute(
                    "SELECT 1 FROM jobs WHERE state IN ('queued','starting','running','cleaning') "
                    "LIMIT 1"
                ).fetchone()
        except sqlite3.Error as exc:
            raise InstallError("Check workspace state before removing runtime") from exc
        if busy:
            raise InstallError(
                "Stop active workspace runs and wait for cleanup before removing runtime"
            )

    def _components(self, requested, skills_only):
        previous = installed_components(self.manifest)
        if requested is not None:
            chosen = selection(requested)
        elif skills_only:
            chosen = previous if self.hub_installed() else ["skills"]
        else:
            chosen = previous
        if "runtime" in previous and "runtime" not in chosen:
            self._check_runtime_idle()
        return chosen

    def _bundle(self, runtime, components, names):
        source = self.source / "skills"
        target = runtime / "skills"
        if "skills" not in components:
            target.mkdir()
            return
        if "hub" not in components or not names:
            copy_tree(source, target)
            return
        # A bundle is a search source. Native agent overrides are managed separately.
        target.mkdir()
        if source.is_symlink():
            raise InstallError("Bundled skills cannot be symlinks")
        for name in sorted(names):
            if not isinstance(name, str) or Path(name).name != name or name in (".", "..", ""):
                raise InstallError("Invalid saved skill name")
            if (source / name / "SKILL.md").is_file():
                copy_tree(source / name, target / name)

    def install(
        self,
        agents: list[str] | None = None,
        all_agents: bool = False,
        *,
        exclude_categories: list[str] | None = None,
        reset_skill_selection: bool = False,
        skills_only: bool = False,
        skill_names: list[str] | None = None,
        partial: bool = False,
        components: list[str] | None = None,
    ) -> None:
        from joongi_hub.skill_categories import CATEGORIES, builtin_categories

        self._migrate_skill_choices()
        explicit = components is not None
        keep_hub = skills_only and self.hub_installed() and not explicit
        if keep_hub and legacy_checkout(self.runtime):
            raise InstallError(
                "A skills-only overlay would keep the old Hub installer. First run the latest "
                "installer with update --dry-run, then update without --skills-only."
            )
        scoped = keep_hub and agents is not None
        previous = installed_components(self.manifest)
        active = self._components(components, skills_only)
        skills_only = active == ["skills"] or keep_hub
        replaces_native = explicit and bool(self.manifest.get("separate_native"))
        if explicit:
            self.manifest.pop("separate_native", None)
        elif keep_hub and "skills" not in active:
            self.manifest["separate_native"] = True
        native = "skills" in active or self.manifest.get("separate_native")
        if not native and (skill_names or exclude_categories or reset_skill_selection):
            raise InstallError("Add skills to --components before selecting native skills")
        if self.source == self.runtime and (
            set(active) - set(previous)
            or self.manifest.get("separate_native")
            or (
                "hub" in previous
                and self.manifest.get("bundled_names")
                and (
                    reset_skill_selection
                    or set(self.manifest.get("skill_names", ()))
                    - set(self.manifest["bundled_names"])
                    or any(
                        enabled and key.rsplit("/", 1)[-1] not in self.manifest["bundled_names"]
                        for key, enabled in self.manifest.get("skill_overrides", {}).items()
                    )
                )
            )
        ):
            raise InstallError(
                "Use a full checkout or verified download to expand the installation"
            )
        self.manifest["components"] = active
        saved = [] if reset_skill_selection else self.manifest.get("excluded_categories", [])
        incoming = [] if exclude_categories is None else exclude_categories
        if (
            type(reset_skill_selection) is not bool
            or not isinstance(saved, list)
            or not isinstance(incoming, list)
            or any(not isinstance(item, str) or item not in CATEGORIES for item in saved + incoming)
        ):
            raise InstallError("Excluded skill categories must use the supported category names")
        excluded = set(saved) | set(incoming)
        if not scoped:
            self.manifest["excluded_categories"] = sorted(excluded)
        selected = list(AGENTS) if all_agents else agents if agents is not None else self.detect()
        if replaces_native or (explicit and set(previous) != set(active)):
            # A single launcher serves every registered agent.
            selected = list(
                dict.fromkeys(
                    [
                        *selected,
                        *(name for name in self.manifest.get("agents", ()) if name in AGENTS),
                    ]
                )
            )
            partial = False
        if legacy_checkout(self.source):
            raise InstallError(
                "This checkout predates component selection. Update the checkout or use "
                "--source with a current full checkout."
            )
        if not (self.source / "skills").is_dir():
            raise InstallError(f"Source has no skills directory: {self.source}")
        if not skills_only:
            package = self.source / "joongi_hub"
            if not (package / "__main__.py").is_file():
                raise InstallError("Use --source with a full checkout to install Hub")
            if active != list(COMPONENTS) and not all(
                path.is_file() and not path.is_symlink()
                for path in (
                    package / "components.py",
                    package / "service.py",
                    package / "connections.py",
                    self.source / "scripts/install_manager.py",
                )
            ):
                raise InstallError(
                    "This source cannot select components. Use the latest verified installer "
                    "or --source with a current full checkout."
                )
        available = {
            skill.name
            for skill in (self.source / "skills").iterdir()
            if (skill / "SKILL.md").is_file()
        }
        if skill_names and set(skill_names) - available:
            raise InstallError(
                "Unknown bundled skill: " + ", ".join(sorted(set(skill_names) - available))
            )
        if skill_names and not scoped:
            chosen = set(() if reset_skill_selection else self.manifest.get("skill_names", ()))
            chosen.update(skill_names)
            self.manifest["skill_names"] = sorted(chosen)
        elif reset_skill_selection and not scoped:
            self.manifest.pop("skill_names", None)
        chosen = set(self.manifest.get("skill_names", ()))
        if not skills_only and not self.hub_installed():
            self.manifest["install_id"] = secrets.token_hex(16)
        if reset_skill_selection and not scoped:
            self.manifest.pop("skill_overrides", None)
            self.manifest.pop("agent_selection", None)
        if not keep_hub and (
            not self.manifest["entries"]
            or reset_skill_selection
            or skill_names
            and (explicit or "bundled_names" in self.manifest)
            or explicit
            and "bundled_names" not in self.manifest
        ):
            self.manifest["bundled_names"] = sorted(chosen)
        paused = {
            name
            for name, rule in self.manifest.get("agent_selection", {}).items()
            if rule.get("paused") and name in AGENTS
        }
        reinstall_defaults = (
            not self.updating
            and "skills" in active
            and not any(self._has_native_copies(name) for name in AGENTS)
        )
        resume = native and (keep_hub or explicit or reinstall_defaults or reset_skill_selection)
        if resume and not scoped and agents is None:
            selected = list(dict.fromkeys([*selected, *sorted(paused)]))
        restore_native = (
            keep_hub
            and self.manifest.get("native_skills_disabled")
            and (
                self.manifest.get("paused_native_default")
                or "skills" in active
                and not paused
                and not self.manifest.get("skill_overrides")
            )
        )
        if not native:
            if explicit:
                self._pause_native()
            self.manifest["native_skills_disabled"] = True
        elif not scoped and (
            reinstall_defaults
            or (keep_hub and not self.updating)
            or restore_native
            or skill_names
            or reset_skill_selection
            or explicit
        ):
            self.manifest.pop("native_skills_disabled", None)
            self.manifest.pop("paused_native_default", None)
        self.manifest["skills_only"] = skills_only and not keep_hub
        # Keep staged files alive through apply; nothing is written to home during preflight.
        with tempfile.TemporaryDirectory(
            prefix="joongi-install-", dir=Path.home() if os.name == "nt" else None
        ) as temporary:
            staging = Path(temporary)
            runtime = staging / "runtime"
            runtime.mkdir()
            names = self.manifest.get("bundled_names", ())
            self._bundle(runtime, active, names)
            native_source = runtime / "skills"
            if native and (names and "hub" in active or "skills" not in active):
                native_source = staging / "native"
                copy_tree(self.source / "skills", native_source)
            if not skills_only and (self.source / "joongi_hub").is_dir():
                copy_tree(self.source / "joongi_hub", runtime / "joongi_hub")
                (runtime / "joongi_hub/installed-components.json").write_text(
                    json.dumps(active) + "\n", encoding="utf-8"
                )
            if skills_only and not keep_hub:
                (runtime / "joongi_hub").mkdir()
                for filename in ("__init__.py", "errors.py", "skill_categories.py"):
                    dependency = self.source / "joongi_hub" / filename
                    if not dependency.is_file():
                        dependency = Path(__file__).resolve().parents[1] / "joongi_hub" / filename
                    shutil.copy2(dependency, runtime / "joongi_hub" / filename)
            (runtime / "scripts").mkdir()
            if (self.source / "scripts").is_symlink():
                raise InstallError("Installer helpers cannot be symlinks")
            manager_source = self.source / "scripts/install_manager.py"
            verifier = self.source / "scripts/verify_release.py"
            if manager_source.is_symlink() or verifier.is_symlink():
                raise InstallError("Installer helpers cannot be symlinks")
            shutil.copy2(
                manager_source
                if manager_source.is_file() and (self.source / "joongi_hub/components.py").is_file()
                else Path(__file__),
                runtime / "scripts/install_manager.py",
            )
            if not verifier.is_file():
                verifier = Path(__file__).with_name("verify_release.py")
            shutil.copy2(verifier, runtime / "scripts/verify_release.py")
            (runtime / "scripts/__init__.py").write_text(
                '"""Trusted installation helpers."""\n', encoding="utf-8"
            )
            backend = self.manifest.get("wsl_backend")
            if backend:
                validate_wsl_backend(backend)
                delegation = [
                    "wsl.exe",
                    "-d",
                    backend["distribution"],
                    "--exec",
                    backend["launcher"],
                ]
                launcher_code = (
                    "import subprocess,sys\n"
                    + f"raise SystemExit(subprocess.call({delegation!r} + sys.argv[1:]))\n"
                )
            else:
                launcher_code = (
                    "import os\nimport runpy\nimport sys\nfrom pathlib import Path\n"
                    "sys.path.insert(0, str(Path(__file__).resolve().parents[1]))\n"
                    "os.environ['JOONGI_HUB_INSTALL_STATE_DIR'] = "
                    f"{str(self.home / '.local/share/joongi-hub')!r}\n"
                    'runpy.run_module("joongi_hub", run_name="__main__")\n'
                )
            if not skills_only:
                (runtime / "scripts/hub_launcher.py").write_text(launcher_code, encoding="utf-8")
            for filename in ("VERSION", "LICENSE", "install.sh", "install.ps1"):
                if (self.source / filename).is_file():
                    shutil.copy2(self.source / filename, runtime / filename)
            if not keep_hub:
                self._stage(self.runtime, runtime, "tree")
            python = str(Path(sys.executable).resolve())
            # python -B keeps the read-only source snapshot free of bytecode changes.
            if os.name == "nt":
                hub = self.bin_dir / "joongi-hub.cmd"
                manager = self.bin_dir / "joongi-skills.cmd"
                prefix = "@echo off\n"

                def command_path(path):
                    try:
                        return "%~dp0" + os.path.relpath(path, self.bin_dir)
                    except ValueError:
                        return str(path)

                # cmd expands %~dp0 as Unicode even under a legacy console code page.
                interpreter = command_path(python)
                hub_target = command_path(self.runtime / "scripts/hub_launcher.py")
                manager_target = command_path(self.runtime / "scripts/install_manager.py")
                # End batch context first: Python may replace/delete this launcher.
                # Arguments expand before goto; the native command preserves its exit status.
                handoff = prefix + f'(goto) 2>nul & "{interpreter}" -I -B '
                hub_script = handoff + f'"{hub_target}" %*\n'
                manager_script = handoff + f'"{manager_target}" %*\n'
            else:
                hub = self.bin_dir / "joongi-hub"
                manager = self.bin_dir / "joongi-skills"
                prefix = "#!/bin/sh\n"
                hub_script = (
                    prefix
                    + f"exec {shlex.quote(python)} -I -B "
                    + shlex.quote(str(self.runtime / "scripts/hub_launcher.py"))
                    + ' "$@"\n'
                )
                manager_script = (
                    prefix
                    + f"exec {shlex.quote(python)} -I -B "
                    + shlex.quote(str(self.runtime / "scripts/install_manager.py"))
                    + ' "$@"\n'
                )
            if not skills_only:
                self._stage(hub, hub_script.encode(), "file")
            elif not keep_hub and self.hub_installed():
                self._unregister()
                if self.manifest.get("configs"):
                    raise InstallError(
                        "Preserved changed registration. Review it before removing MCP."
                    )
                self.stage_removal(hub)
                self.manifest.pop("wsl_backend", None)
                self.manifest.pop("install_id", None)
            if not keep_hub:
                self._stage(manager, manager_script.encode(), "file")
            version = (
                (runtime / "VERSION").read_text(encoding="utf-8").strip()
                if (runtime / "VERSION").is_file()
                else "local"
            )
            accepted = []
            for agent in selected:
                before = copy.deepcopy(self.manifest)
                baselines = dict(self.config_baselines)
                count, messages = len(self.operations), len(self.messages)
                try:
                    self._check_path(self.home / AGENTS[agent][0])
                    known = agent in self.manifest.get("configs", {})
                    native_only = set(self.manifest.get("native_only_agents", ()))
                    if keep_hub:
                        self.record_native_agent(agent, names=skill_names if scoped else None)
                        if not known:
                            native_only.add(agent)
                    elif (
                        not skills_only
                        and not self.updating
                        and (all_agents or agent in (agents or ()))
                    ):
                        native_only.discard(agent)
                    self.manifest["native_only_agents"] = sorted(native_only)
                    if (
                        (self.updating or explicit or self.keep_registration)
                        and not skills_only
                        and known
                        and not self.registration_matches(agent)
                    ):
                        raise InstallError(f"Preserved removed or modified registration: {agent}")
                    target = self.home / AGENTS[agent][1]
                    current_skills = set()
                    overrides = self.manifest.setdefault("skill_overrides", {})
                    rule = self._native_selection(
                        agent,
                        scoped=scoped,
                        reset=reset_skill_selection,
                        names=skill_names,
                        categories=incoming,
                    )
                    if resume and not (scoped and skill_names):
                        rule.pop("paused", None)
                        rule.pop("resumed", None)
                    omit = excluded.difference(rule.get("included_categories", ())).union(
                        rule.get("excluded", ())
                    )
                    if resume:
                        for custom in self.manifest.get("custom_skills", {}):
                            if (
                                custom.startswith(AGENTS[agent][1] + "/")
                                and custom not in self.manifest["entries"]
                            ):
                                self.messages.append(
                                    f"Restore {agent}/{custom.rsplit('/', 1)[-1]} from its custom "
                                    "source in Hub skill management. Bundled copies are skipped."
                                )
                    for skill in sorted(native_source.iterdir()):
                        if skill.is_dir() and (skill / "SKILL.md").is_file():
                            key = AGENTS[agent][1] + "/" + skill.name
                            if key in self.manifest.get("custom_skills", {}):
                                self.messages.append(
                                    f"Preserve custom source for {agent}: {skill.name}"
                                )
                                continue
                            categories = builtin_categories(skill.name)
                            if scoped:
                                if set(incoming).intersection(categories):
                                    overrides[key] = False
                                elif skill_names and skill.name in skill_names:
                                    overrides[key] = True
                            elif set(incoming).intersection(categories) or (
                                not rule
                                and skill_names
                                and skill.name in skill_names
                                and not overrides.get(key)
                            ):
                                overrides.pop(key, None)
                            default = (
                                rule.get("mode") == "selected"
                                or not self.manifest.get("native_skills_disabled")
                            ) and (not chosen or skill.name in chosen)
                            if rule.get("mode") in {"named", "all", "connection"}:
                                default = rule["mode"] == "all"
                            if rule.get("paused") and skill.name not in rule.get("resumed", ()):
                                continue
                            if not overrides.get(key, default):
                                continue
                            if not overrides.get(key) and omit.intersection(categories):
                                self.messages.append(
                                    f"Skip excluded skill for {agent}: {skill.name}"
                                )
                                continue
                            entry = self._stage(target / skill.name, skill, "tree")
                            if not self.manifest.get("skill_pins", {}).get(key):
                                self.manifest.setdefault("skill_versions", {})[key] = {
                                    "version": version,
                                    "digest": digest(
                                        json.dumps(entry["files"], sort_keys=True).encode()
                                    ),
                                }
                            current_skills.add(skill.name)
                    prefix = AGENTS[agent][1] + "/"
                    for key, entry in list(self.manifest["entries"].items()):
                        if key.startswith(prefix) and key[len(prefix) :] not in current_skills:
                            if key in self.manifest.get("custom_skills", {}):
                                continue
                            if (
                                native
                                and not reset_skill_selection
                                and (chosen or rule.get("keep_others"))
                                and key[len(prefix) :] in available
                                and overrides.get(key, True)
                                and not omit.intersection(builtin_categories(key[len(prefix) :]))
                            ):
                                continue
                            stale = self.home / key
                            self._check_path(stale)
                            if self.manifest.get("skill_pins", {}).get(key):
                                continue
                            reason = (
                                "excluded"
                                if omit.intersection(builtin_categories(key[len(prefix) :]))
                                else "retired"
                            )
                            if not stale.exists() or self._managed_matches(stale, entry):
                                self.stage_removal(stale)
                                self.messages.append(f"Remove {reason} skill: {stale}")
                            else:
                                self.messages.append(
                                    f"Preserve locally changed {reason} skill: {stale}"
                                )
                    if (
                        not skills_only
                        and agent not in native_only
                        and not (self.keep_registration and known)
                    ):
                        self._config(agent, hub)
                except (InstallError, ValueError, OSError) as exc:
                    if not partial:
                        raise
                    self.manifest = before
                    self.config_baselines = baselines
                    del self.operations[count:]
                    del self.messages[messages:]
                    reason = (
                        "external_path"
                        if "symlink" in str(exc) or "escapes" in str(exc)
                        else "local_conflict"
                    )
                    self.skipped[agent] = reason
                    self.messages.append(f"Skipped {agent}: {reason}")
                else:
                    accepted.append(agent)
            selected = accepted
            self.manifest["agents"] = sorted(set(self.manifest.get("agents", [])) | set(selected))
            skipped = self.manifest.setdefault("skipped_agents", {})
            for agent in selected:
                skipped.pop(agent, None)
            skipped.update(self.skipped)
            if not selected and not self.skipped:
                self.messages.append(
                    "No existing agents detected. Rerun install after adding an agent."
                )
            self._apply(record_source=not keep_hub)
            self.messages.append("Components: " + ", ".join(active))
            if self.manifest.get("wsl_backend"):
                self.messages.append(
                    "MCP components and search sources are managed "
                    "in WSL. Run joongi-skills status there."
                )
            elif "hub" in active:
                self.messages.append(
                    "Hub bundled search source: "
                    + (", ".join(self.status()["bundled_source"]) or "(empty)")
                )
            if previous != active and self.original_manifest:
                self.messages.append(
                    "Reconnect MCP clients. If an HTTP Hub is running, "
                    "restart it to use the new components."
                )

    def _unregister(self):
        configs = self.manifest.get("configs", {})
        for agent, entry in list(configs.items()):
            path = self.home / entry["path"]
            self._key(path)
            if not path.exists():
                del self.manifest["configs"][agent]
                continue
            self.config_baselines[path] = path.read_bytes()
            original = self.config_baselines[path].decode("utf-8")
            if "block" in entry:
                if entry["block"] not in original:
                    self.messages.append(f"Preserve modified MCP registration: {path}")
                    continue
                updated = original.replace(entry["block"], "", 1)
            else:
                data = jsonc_data(original) if entry.get("jsonc") else json.loads(original)
                container = entry.get("container", "mcpServers")
                if data.get(container, {}).get(MCP_NAME) != entry["value"]:
                    self.messages.append(f"Preserve modified MCP registration: {path}")
                    continue
                del data[container][MCP_NAME]
                updated = (
                    jsonc_update(original, container, MCP_NAME, None)
                    if entry.get("jsonc")
                    else json.dumps(data, ensure_ascii=False, indent=2) + "\n"
                )
            self.operations.append((path, updated.encode(), None))
            del self.manifest["configs"][agent]
            self.messages.append(f"Unregister MCP for {agent}: {path}")

    def uninstall(self, *, skills_only: bool = False) -> None:
        if not skills_only and "runtime" in installed_components(self.manifest):
            self._check_runtime_idle()
        keep_hub = skills_only and self.hub_installed()
        if keep_hub:
            self._pause_native()
        for key, entry in list(self.manifest["entries"].items()):
            if keep_hub and not any(key.startswith(folder + "/") for _, folder in AGENTS.values()):
                continue
            path = self.home / key
            if not path.exists():
                self.stage_removal(path, keep_origin=keep_hub)
            elif self._managed_matches(path, entry):
                self.stage_removal(path, keep_origin=keep_hub)
                self.messages.append(f"Remove {path}")
            else:
                self.messages.append(f"Preserve locally changed path: {path}")
        if not keep_hub:
            self._unregister()
        self.manifest["agents"] = [
            name
            for name in self.manifest.get("agents", [])
            if keep_hub or name in self.manifest.get("configs", {}) or self._has_native_copies(name)
        ]
        if not self.manifest["entries"] and not self.manifest.get("configs"):
            for field in (
                "skills_only",
                "components",
                "bundled_names",
                "separate_native",
                "native_only_agents",
                "skill_names",
                "download_base",
                "source",
                "release_revision",
                "wsl_backend",
                "install_id",
                "skill_overrides",
                "skill_selection_version",
                "agent_selection",
                "skipped_agents",
                "native_skills_disabled",
                "paused_native_default",
                "skill_pins",
                "skill_versions",
                "custom_skills",
                "excluded_categories",
            ):
                self.manifest.pop(field, None)
        self._apply(record_source=False)

    def _check_manifest(self):
        self._check_state_path(self.manifest_path)
        current = self.manifest_path.read_bytes() if self.manifest_path.exists() else None
        if current != self.original_manifest:
            raise InstallError("Installation changed during planning; rerun the command")

    def _check_baseline(self, path, backup=None):
        actual = backup or path
        self._check_path(actual)
        if path in self.config_baselines:
            current = actual.read_bytes() if actual.exists() else None
            if current != self.config_baselines[path]:
                raise InstallError(f"Agent settings changed during planning; rerun: {path}")
        else:
            expected = self.path_baselines[path]
            if (expected is None and actual.exists()) or (
                expected is not None
                and not self._managed_matches(actual, expected, runtime=path == self.runtime)
            ):
                raise InstallError(f"Managed path changed during planning; rerun: {path}")

    @staticmethod
    def _move_new(source: Path, target: Path) -> None:
        # A concurrent editor can save to the original path after we moved it aside.
        if os.name == "nt" or source.is_dir():
            source.rename(target)
            return
        try:
            os.link(source, target)
        except OSError as error:
            if error.errno not in {errno.EPERM, errno.EOPNOTSUPP, errno.ENOSYS}:
                raise
            mode = source.stat().st_mode & 0o700
            fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, mode)
            with os.fdopen(fd, "wb") as out, source.open("rb") as original:
                shutil.copyfileobj(original, out)
        source.unlink()

    def _rollback(self, applied):
        failures = []
        for path, backup, written in reversed(applied):
            try:
                self._check_path(path)
                if path.exists():
                    if not written or not self._managed_matches(path, written):
                        raise InstallError("Destination changed during installation")
                    if path.is_dir():
                        shutil.rmtree(path)
                    else:
                        path.unlink()
                if backup:
                    self._move_new(backup, path)
            except (InstallError, OSError) as error:
                # Keep each unrestored original even if another path can be restored.
                failures.append(f"{path} (backup: {backup}, {type(error).__name__})")
        return failures

    def _apply(self, *, record_source: bool = True) -> None:
        if self.dry_run:
            return
        self._check_state_path(self.state)
        self.state.mkdir(parents=True, exist_ok=True, mode=0o700)
        lock = self.state / "install.lock"
        try:
            descriptor = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        except FileExistsError as error:
            raise InstallError(f"Another installer is running; inspect {lock}") from error
        os.close(descriptor)
        applied: list[tuple[Path, Path | None, dict | None]] = []
        committed = False
        try:
            self._check_manifest()
            for path in self.config_baselines:
                self._check_baseline(path)
            for path, _, _ in self.operations:
                if path not in self.config_baselines:
                    self._check_baseline(path)
            for path, value, entry in self.operations:
                self._check_path(path)
                path.parent.mkdir(parents=True, exist_ok=True)
                with tempfile.TemporaryDirectory(prefix=".joongi-stage-", dir=path.parent) as tmp:
                    staged = Path(tmp) / path.name
                    written = entry
                    if isinstance(value, Path):
                        shutil.copytree(value, staged)
                    elif isinstance(value, bytes):
                        staged.write_bytes(value)
                        if path in self.config_baselines and path.exists():
                            staged.chmod(path.stat().st_mode & 0o777)
                        else:
                            staged.chmod(0o700 if path.parent == self.bin_dir else 0o600)
                        written = {"kind": "file", "sha256": digest(value)}
                    self._check_baseline(path)
                    backup = None
                    if path.exists():
                        folder = tempfile.mkdtemp(
                            prefix=".joongi-backup-", suffix="-" + path.name, dir=path.parent
                        )
                        backup = Path(folder) / "original"
                        path.rename(backup)
                    applied.append((path, backup, None))
                    if backup:
                        self._check_baseline(path, backup)
                    if value is not None:
                        self._move_new(staged, path)
                        applied[-1] = (path, backup, written)
                    if entry:
                        self.manifest["entries"][self._key(path)] = entry
            if self.health_check:
                self.health_check(self)
            if record_source:
                self.manifest["source"] = str(
                    self.runtime if self.manifest.get("release_revision") else self.source
                )
            content = json.dumps(self.manifest, ensure_ascii=False, indent=2) + "\n"
            with tempfile.TemporaryDirectory(
                prefix=".joongi-record-", dir=self.state, ignore_cleanup_errors=True
            ) as tmp:
                staged = Path(tmp) / "installation.json"
                staged.write_text(content, encoding="utf-8")
                staged.chmod(0o600)
                # An editor may have kept a handle to the original file after the rename.
                for path, backup, written in applied:
                    if backup:
                        self._check_baseline(path, backup)
                    self._check_path(path)
                    if written and not self._managed_matches(path, written):
                        raise InstallError(f"Installed path changed during verification: {path}")
                    if not written and path.exists():
                        raise InstallError(
                            f"Removed path was recreated during verification: {path}"
                        )
                self._check_manifest()
                staged.replace(self.manifest_path)
            committed = True
        except BaseException as cause:
            failures = self._rollback(applied)
            if failures:
                raise RollbackError(RollbackError.notice + "\n" + "\n".join(failures)) from cause
            raise
        finally:
            for _, backup, _ in applied:
                if backup:
                    try:
                        if committed:
                            shutil.rmtree(backup.parent)
                        else:
                            # rmdir cannot discard an original left after a failed restore.
                            backup.parent.rmdir()
                    except OSError:
                        self.messages.append(f"Inspect retained backup: {backup}")
            lock.unlink(missing_ok=True)

    def status(self) -> dict:
        entries = self.manifest["entries"].copy()
        if self.dry_run:
            entries.update({self._key(p): entry for p, _, entry in self.operations if entry})
        installed = self._key(self.runtime) in entries
        active = installed_components(self.manifest) if installed else []
        files = entries.get(self._key(self.runtime), {}).get("files", {})
        return {
            "components": active,
            "delegated_to_wsl": bool(self.manifest.get("wsl_backend")),
            "bundled_source": None
            if self.manifest.get("wsl_backend")
            else sorted(
                path.split("/")[1]
                for path in files
                if "hub" in active and re.fullmatch(r"skills/[^/]+/SKILL\.md", path)
            ),
            "native_copies": {
                agent: sorted(
                    key[len(folder) + 1 :] for key in entries if key.startswith(folder + "/")
                )
                for agent, (_, folder) in AGENTS.items()
                if agent in self.manifest.get("agents", ())
            },
            "detected_agents": self.detect(),
            "skipped_agents": self.manifest.get("skipped_agents", {}),
            "native_skills_disabled": self.manifest.get("native_skills_disabled", False),
            "installed_agents": self.manifest.get("agents", []),
            "native_only_agents": self.manifest.get("native_only_agents", []),
            "excluded_categories": self.manifest.get("excluded_categories", []),
            "skill_names": self.manifest.get("skill_names", []),
            "skills_only": self.manifest.get("skills_only", False),
            "managed_paths": len(self.manifest["entries"]),
            "runtime": str(self.runtime),
            "launcher": str(self.bin_dir / ("joongi-hub.cmd" if os.name == "nt" else "joongi-hub")),
        }


def report_result(installer):
    for message in installer.messages:
        print(message)
    if "local_conflict" in installer.skipped.values():
        print(
            "Some agents were skipped. Review local changes before retrying.",
            file=sys.stderr,
        )
        return 2
    return 0


def main(argv: list[str] | None = None) -> int:
    from joongi_hub.errors import RpcError
    from joongi_hub.skill_categories import CATEGORIES

    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="backslashreplace")
    if sys.version_info < (3, 10):  # noqa: UP036 - explain unsupported direct invocations
        print("Python 3.10+ is required", file=sys.stderr)
        return 1
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "action", choices=["install", "update", "uninstall", "status"], nargs="?", default="install"
    )
    parser.add_argument("--home", type=Path, default=Path.home())
    parser.add_argument(
        "--source", type=Path, help="Local source checkout; overrides saved remote update URL"
    )
    parser.add_argument("--agent", action="append", choices=AGENTS)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--skills-only", dest="skills_only", action="store_true", default=None)
    mode.add_argument("--with-hub", dest="skills_only", action="store_false")
    mode.add_argument(
        "--components",
        help="Replace the installation with a comma-separated selection of skills,hub,runtime",
    )
    mode.add_argument("--hub-only", dest="components", action="store_const", const="hub")
    mode.add_argument("--runtime-only", dest="components", action="store_const", const="runtime")
    parser.add_argument(
        "--skill",
        action="append",
        help="Install or update this bundled skill; repeat to select more",
    )
    parser.add_argument(
        "--exclude-category",
        action="append",
        choices=CATEGORIES,
        help="Exclude bundled native skills in a category; repeat to add persistent exclusions",
    )
    parser.add_argument(
        "--reset-skill-selection",
        action="store_true",
        help="Reset saved skill names, category exclusions and per-agent choices before selection",
    )
    parser.add_argument(
        "--all", action="store_true", help="Explicitly install to every supported agent"
    )
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument(
        "--wsl-distribution",
        help="Windows: delegate Hub commands and state to an installed WSL Hub",
    )
    parser.add_argument("--download-base", help="Fetch latest bundle from an HTTPS Pages URL")
    parser.add_argument("--mode", choices=["stdio", "hybrid", "http"])
    parser.add_argument("--url", help="Local HTTP Hub base URL")
    parser.add_argument("--fallback", choices=["stdio", "error"])
    parser.add_argument(
        "--start", action="store_true", help="Start optional local HTTP Hub after installation"
    )
    parser.add_argument("--port", type=int, help="HTTP Hub port for --start")
    args = parser.parse_args(argv)
    if args.components is not None and args.action not in {"install", "update"}:
        parser.error("--components applies only to install or update")
    if args.action not in {"install", "update"} and (
        args.exclude_category or args.reset_skill_selection or args.skill
    ):
        parser.error("Skill selection options apply only to install or update")
    try:
        with contextlib.ExitStack() as stack:
            source = args.source or Path(__file__).resolve().parents[1]
            existing = Installer(args.home, source, args.dry_run)
            previous = existing.manifest
            installed_command = source.resolve() == existing.runtime and args.source is None
            components = None
            if args.components is not None:
                components = selection([value.strip() for value in args.components.split(",")])
            elif args.skills_only is False and args.action in {"install", "update"}:
                components = list(COMPONENTS)
            skills_only = args.skills_only is True or (
                components or installed_components(previous)
            ) == ["skills"]
            if skills_only and (
                args.wsl_distribution
                or args.start
                or args.port is not None
                or any(getattr(args, key) is not None for key in ("mode", "url", "fallback"))
            ):
                raise InstallError("Hub options require --with-hub")
            download_base = args.download_base
            if (
                (
                    args.action == "update"
                    or (
                        args.action == "install"
                        and installed_command
                        and (
                            components is not None
                            or not previous.get("download_base")
                            or previous.get("bundled_names")
                            or previous.get("separate_native")
                            or args.skills_only is True
                            or args.skill
                            or args.reset_skill_selection
                        )
                    )
                )
                and args.source is None
                and not download_base
                and not os.environ.get("JOONGI_INSTALL_DOWNLOAD_BASE")
            ):
                download_base = previous.get("download_base")
                previous_source = Path(previous.get("source", ""))
                if (
                    not download_base
                    and previous.get("source")
                    and (previous_source / "skills").is_dir()
                    and (installed_command or components is None)
                    and (
                        installed_command
                        or not legacy_checkout(previous_source)
                        and (skills_only or (previous_source / "joongi_hub/__main__.py").is_file())
                    )
                ):
                    source = previous_source
            if download_base and args.action in {"install", "update"}:
                temporary = stack.enter_context(
                    tempfile.TemporaryDirectory(
                        prefix="joongi-download-", dir=Path.home() if os.name == "nt" else None
                    )
                )
                source = download_bundle(download_base, Path(temporary))
            if (
                not skills_only
                and args.action in {"install", "update"}
                and not (
                    Path(__file__).resolve().parents[1] / "joongi_hub/connections.py"
                ).is_file()
            ):
                # A skills-only installation lacks Hub imports. Relaunch the selected
                # checkout or the freshly verified release rather than mixing versions.
                manager = source / "scripts/install_manager.py"
                if (
                    not (source / "joongi_hub/connections.py").is_file()
                    or not manager.is_file()
                    or manager.is_symlink()
                    or manager.resolve() == Path(__file__).resolve()
                ):
                    raise InstallError(
                        "Use the official bootstrap or --source with a full checkout"
                    )
                forwarded = list(argv if argv is not None else sys.argv[1:])
                env = dict(os.environ)
                if download_base:
                    forwarded = [x for x in forwarded if not x.startswith("--download-base=")]
                    if "--download-base" in forwarded:
                        pos = forwarded.index("--download-base")
                        del forwarded[pos : pos + 2]
                    env["JOONGI_INSTALL_DOWNLOAD_BASE"] = download_base
                return subprocess.call(
                    [sys.executable, "-I", "-B", str(manager), *forwarded], env=env
                )
            installer = Installer(args.home, source, args.dry_run)
            installer.updating = args.action == "update"
            # Ordinary updates preserve the state and skill directories chosen in the Hub.
            installer.keep_registration = not any(
                (args.mode, args.url, args.fallback, args.wsl_distribution)
            )
            if args.wsl_distribution:
                installer.manifest["wsl_backend"] = discover_wsl_backend(args.wsl_distribution)
            if (
                args.action in {"install", "update"}
                and not skills_only
                and installer.manifest.get("wsl_backend")
            ):
                if components or os.name == "nt":
                    expected = components or installed_components(previous)
                    run_wsl_hub(
                        installer.manifest["wsl_backend"],
                        ["components", "--expect", ",".join(expected)],
                    )
            saved_base = download_base or os.environ.get("JOONGI_INSTALL_DOWNLOAD_BASE")
            if args.action in {"install", "update"} and not (
                args.skills_only is True and installer.hub_installed()
            ):
                reuse_remote = (
                    installed_command
                    and source == installer.runtime
                    and not saved_base
                    and previous.get("download_base")
                )
                if not reuse_remote:
                    if saved_base:
                        installer.manifest["download_base"] = saved_base
                    else:
                        installer.manifest.pop("download_base", None)
                    installer.manifest.pop("release_revision", None)
                marker = source.parent / ".verified-revision"
                if saved_base and marker.is_file() and not marker.is_symlink():
                    verified_revision = marker.read_text(encoding="ascii")
                    if not re.fullmatch("[a-f0-9]{40}", verified_revision):
                        raise InstallError("Invalid verified release revision")
                    installer.manifest["release_revision"] = verified_revision
            if args.action == "status":
                print(json.dumps(installer.status(), ensure_ascii=False, indent=2))
                return 0
            if args.action == "uninstall" or skills_only:
                if args.action == "uninstall":
                    installer.uninstall(skills_only=skills_only)
                else:
                    installer.install(
                        args.agent,
                        args.all,
                        exclude_categories=args.exclude_category,
                        reset_skill_selection=args.reset_skill_selection,
                        skills_only=True,
                        partial=args.action == "update" and not args.agent and not args.all,
                        components=components,
                        skill_names=args.skill,
                    )
                return report_result(installer)
            from joongi_hub.connections import ConnectionSettings

            hub_state = installer.home / ".local/share/joongi-hub"
            backend = installer.manifest.get("wsl_backend")
            selected = (
                {"mode": "stdio", "url": "http://127.0.0.1:8765", "fallback": "stdio"}
                if backend
                else ConnectionSettings(hub_state).get()
            )
            for key in ("mode", "url", "fallback"):
                if getattr(args, key) is not None:
                    selected[key] = getattr(args, key)
            selected = ConnectionSettings.validate(selected)
            if selected["mode"] == "http":
                launcher = installer.bin_dir / (
                    "joongi-hub.cmd" if os.name == "nt" else "joongi-hub"
                )
                installer.connection = {
                    "command": str(launcher),
                    "args": ["stdio", "--mode", "http", "--url", selected["url"]],
                }
            elif selected["mode"] == "hybrid":
                launcher = installer.bin_dir / (
                    "joongi-hub.cmd" if os.name == "nt" else "joongi-hub"
                )
                installer.connection = {
                    "command": str(launcher),
                    "args": ["stdio", "--mode", "hybrid", "--fallback", selected["fallback"]],
                }
            if backend:
                installer.connection = {
                    "command": str(
                        installer.bin_dir / ("joongi-hub.cmd" if os.name == "nt" else "joongi-hub")
                    ),
                    "args": ["stdio"],
                }
            if args.action in {"install", "update"}:
                installer.install(
                    args.agent,
                    args.all,
                    partial=args.action == "update" and not args.agent and not args.all,
                    components=components,
                    exclude_categories=args.exclude_category,
                    reset_skill_selection=args.reset_skill_selection,
                    skill_names=args.skill,
                )
                if (
                    args.action == "update"
                    and not args.agent
                    and not args.all
                    and not args.exclude_category
                    and not args.skill
                    and not args.reset_skill_selection
                    and components is None
                    and sys.platform == "linux"
                    and installer.home == Path.home()
                    and (Path(__file__).resolve().parents[1] / "joongi_hub/updates.py").is_file()
                ):
                    from joongi_hub.updates import record_cli_update, windows_peer

                    peer = windows_peer(
                        source, installer.manifest.get("release_revision"), False, dry=args.dry_run
                    )
                    if peer:
                        installer.messages.append("Windows: " + json.dumps(peer))
                        if installed_command and download_base:
                            record_cli_update(installer, peer)
                        if peer.get("host") == "recovery_required":
                            print("Windows: " + RollbackError.notice, file=sys.stderr)
                            return 2
                        if peer.get("host") in {"failed", "components_mismatch"} or (
                            "local_conflict" in peer.values()
                        ):
                            print("Windows: " + json.dumps(peer), file=sys.stderr)
                            return 2
                if not args.dry_run and any(
                    getattr(args, key) is not None for key in ("mode", "url", "fallback")
                ):
                    if backend:
                        forwarded = ["configure"]
                        for key in ("mode", "url", "fallback"):
                            if getattr(args, key) is not None:
                                forwarded += ["--" + key, getattr(args, key)]
                        run_wsl_hub(backend, forwarded)
                    else:
                        installer._check_path(hub_state / "connection.json")
                        ConnectionSettings(hub_state).put(selected)
                if args.start and not args.dry_run and backend:
                    run_wsl_hub(
                        backend,
                        ["start", *(["--port", str(args.port)] if args.port is not None else [])],
                    )
                    installer.messages.append("Started the selected WSL Hub")
                if args.start and not args.dry_run and not backend:
                    from joongi_hub.lifecycle import start

                    print(
                        json.dumps(
                            start(
                                hub_state,
                                installer.runtime / "skills",
                                args.port,
                                source_root=installer.runtime,
                            ),
                            ensure_ascii=False,
                        )
                    )
            return report_result(installer)
    except (InstallError, OSError, ValueError, tarfile.TarError, RpcError) as error:
        print(f"Installation stopped: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
