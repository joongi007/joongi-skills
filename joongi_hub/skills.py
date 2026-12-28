"""Progressive disclosure of local skill sources, with path confinement."""

import base64
import hashlib
import math
import mimetypes
import os
import re
from pathlib import Path
from urllib.parse import quote, unquote, urlparse

from joongi_hub._vendor import yaml
from joongi_hub.errors import RpcError
from scripts.install_manager import public_file

NAME_PATTERN = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
MAX_FILE_BYTES = 1024 * 1024


class MetadataLoader(yaml.SafeLoader):
    """Bound YAML aliases, nesting and nodes before constructing untrusted data."""

    def __init__(self, stream):
        super().__init__(stream)
        self.node_count = 0
        self.node_depth = 0

    def compose_node(self, parent, index):
        self.node_count += 1
        self.node_depth += 1
        if self.node_count > 10000 or self.node_depth > 40:
            raise yaml.YAMLError("Skill metadata exceeds structural limits")
        try:
            return super().compose_node(parent, index)
        finally:
            self.node_depth -= 1

    def construct_mapping(self, node, deep=False):
        if any(key.tag == "tag:yaml.org,2002:merge" for key, _ in node.value):
            raise yaml.YAMLError("YAML merge keys are not supported in skill metadata")
        return super().construct_mapping(node, deep=deep)


def frontmatter(text):
    lines = text.splitlines()
    if not lines or lines[0] != "---":
        raise RpcError(-32602, "SKILL.md requires YAML frontmatter")
    try:
        end = lines.index("---", 1)
        loader = MetadataLoader("\n".join(lines[1:end]))
        try:
            fields = loader.get_single_data()
        finally:
            loader.dispose()
    except (ValueError, yaml.YAMLError, RecursionError) as exc:
        raise RpcError(-32602, "Invalid or overly complex YAML frontmatter") from exc
    visits = [0]

    def check(value, ancestors=()):
        visits[0] += 1
        if visits[0] > 10000 or len(ancestors) > 40:
            raise RpcError(-32602, "Metadata aliases expand beyond the supported limit")
        if isinstance(value, (dict, list)):
            if id(value) in ancestors:
                raise RpcError(-32602, "Recursive YAML aliases are not supported")
            lineage = (*ancestors, id(value))
            if isinstance(value, dict):
                if not all(isinstance(key, str) for key in value):
                    raise RpcError(-32602, "Metadata object keys must be strings")
                for item in value.values():
                    check(item, lineage)
            else:
                for item in value:
                    check(item, lineage)
        elif isinstance(value, float) and not math.isfinite(value):
            raise RpcError(-32602, "Non-finite metadata numbers are not valid JSON")
        elif value is not None and not isinstance(value, (str, int, float, bool)):
            raise RpcError(-32602, "Metadata must contain JSON-compatible YAML values")

    check(fields)
    if not isinstance(fields, dict):
        raise RpcError(-32602, "Skill frontmatter must be an object")
    if not isinstance(fields.get("name"), str) or not NAME_PATTERN.fullmatch(fields["name"]):
        raise RpcError(-32602, "Invalid skill metadata name")
    if len(fields["name"]) > 64:
        raise RpcError(-32602, "Skill names must be at most 64 characters")
    description = fields.get("description")
    if not isinstance(description, str) or not description or len(description) > 1024:
        raise RpcError(-32602, "Skill description must be text (up to 1024 characters)")
    return fields


class Skills:
    def __init__(self, directory: Path, *, bundled=False):
        self.bundled = bundled
        self.directory = directory.resolve()

    def _metadata(self, name):
        try:
            fields = frontmatter(self.read_bytes(name).decode("utf-8"))
        except UnicodeDecodeError as exc:
            raise RpcError(-32602, "SKILL.md must be UTF-8") from exc
        metadata = fields.get("metadata")
        if metadata is not None and (
            not isinstance(metadata, dict)
            or not all(isinstance(value, str) for value in metadata.values())
        ):
            raise RpcError(-32602, "Agent Skills metadata must map names to strings")
        if fields.get("name") != name or not fields.get("description"):
            raise RpcError(-32602, "Invalid skill metadata")
        return fields

    def _files(self, name):
        folder = self.directory / name
        files = []
        size = 0

        def fail(error):
            raise error

        for parent, dirs, names in os.walk(folder, onerror=fail):
            directory = Path(parent)
            dirs[:] = [
                d
                for d in dirs
                if public_file((directory / d).relative_to(folder), directory=True)
                and not (directory / d).is_symlink()
            ]
            for filename in names:
                path = directory / filename
                if not public_file(path.relative_to(folder)):
                    continue
                if path.is_symlink() or not path.is_file():
                    raise RpcError(-32602, "Skill manifests need regular files")
                length = path.stat().st_size
                size += length
                if length > MAX_FILE_BYTES or len(files) >= 512 or size > 16 * 1024 * 1024:
                    raise RpcError(-32602, "Skill file or manifest exceeds size limits")
                files.append(path.relative_to(folder).as_posix())
        if "SKILL.md" not in files:
            raise RpcError(-32602, "Missing SKILL.md")
        return sorted(files)

    def list(self, warnings=None):
        result = []
        try:
            folders = sorted(self.directory.iterdir()) if self.directory.exists() else []
        except OSError:
            if warnings is not None:
                warnings.append("스킬 폴더를 열 수 없습니다. 경로와 읽기 권한을 확인하세요.")
            return result
        for folder in folders:
            if not NAME_PATTERN.fullmatch(folder.name):
                continue
            try:
                if folder.is_symlink() or not (folder / "SKILL.md").is_file():
                    continue
                fields = self._metadata(folder.name)
                files = self._files(folder.name)
            except (RpcError, OSError, ValueError, RuntimeError):
                if warnings is not None:
                    warnings.append(
                        f"{folder.name} 스킬을 제외했습니다. "
                        "SKILL.md의 UTF-8 인코딩과 이름, 메타데이터, 파일 형식·크기를 확인하세요."
                    )
                continue
            result.append(
                {
                    "name": folder.name,
                    "description": fields["description"],
                    "files": files,
                    "uri": self.uri(folder.name),
                }
            )
        return result

    def source_items(self, warnings=None):
        # Keep the base slot's persisted filter ID when a custom directory is selected.
        origin = {"bundled": self.bundled}
        if not self.bundled:
            origin.update(source_name="사용자가 지정한 스킬 폴더", categories=[])
        return {
            item["name"]: (self, item["name"], "builtin", {**item, **origin})
            for item in self.list(warnings)
        }

    @staticmethod
    def uri(name, path="SKILL.md"):
        return "skill://" + name + "/" + quote(path, safe="/")

    def read_bytes(self, name, path="SKILL.md"):
        if not isinstance(name, str) or not NAME_PATTERN.fullmatch(name):
            raise RpcError(-32602, "Invalid skill name")
        if (
            not isinstance(path, str)
            or not path
            or "\\" in path
            or "\x00" in path
            or Path(path).is_absolute()
            or ".." in path.split("/")
        ):
            raise RpcError(-32602, "Invalid skill path")
        folder = self.directory / name
        target = folder / path
        resolved = target.resolve()
        if (
            folder.is_symlink()
            or not resolved.is_relative_to(folder.resolve())
            or not folder.resolve().is_relative_to(self.directory)
            or not resolved.is_file()
            or not public_file(target.relative_to(folder))
        ):
            raise RpcError(-32602, "Skill file not found")
        if any(
            part.is_symlink()
            for part in [target, *target.parents]
            if part != self.directory and part.is_relative_to(self.directory)
        ):
            raise RpcError(-32602, "Symlink skill files are not served")
        if resolved.stat().st_size > MAX_FILE_BYTES:
            raise RpcError(-32602, "Skill file exceeds 1 MiB")
        return resolved.read_bytes()

    def read(self, name, path="SKILL.md"):
        raw = self.read_bytes(name, path)
        mime = mimetypes.guess_type(path)[0] or "application/octet-stream"
        result = {"name": name, "path": path, "mimeType": mime}
        try:
            result["content"] = raw.decode("utf-8")
        except UnicodeDecodeError:
            result["blob"] = base64.b64encode(raw).decode("ascii")
        return result

    def read_uri(self, uri):
        parsed = urlparse(uri)
        if parsed.scheme != "skill" or parsed.query or parsed.fragment:
            raise RpcError(-32602, "Invalid skill URI")
        return self.read(parsed.netloc, unquote(parsed.path.lstrip("/")))

    def read_directory(self, uri):
        parsed = urlparse(uri)
        name = parsed.netloc
        relative = unquote(parsed.path.lstrip("/"))
        if (
            parsed.scheme != "skill"
            or not NAME_PATTERN.fullmatch(name)
            or parsed.query
            or parsed.fragment
            or "\\" in relative
            or ".." in relative.split("/")
            or not public_file(Path(relative), directory=True)
        ):
            raise RpcError(-32602, "Invalid skill directory URI")
        folder = self.directory / name
        target = folder / relative
        if (
            not target.is_dir()
            or folder.is_symlink()
            or not target.resolve().is_relative_to(folder.resolve())
            or not folder.resolve().is_relative_to(self.directory)
            or any(
                part.is_symlink()
                for part in [target, *target.parents]
                if part.is_relative_to(self.directory)
            )
        ):
            raise RpcError(-32602, "Skill directory not found")
        result = []
        for child in sorted(target.iterdir()):
            if child.is_symlink() or not public_file(
                child.relative_to(folder), directory=child.is_dir()
            ):
                continue
            result.append(
                {
                    "name": child.name,
                    "uri": self.uri(name, child.relative_to(folder).as_posix()),
                    "mimeType": "inode/directory"
                    if child.is_dir()
                    else mimetypes.guess_type(child.name)[0] or "application/octet-stream",
                }
            )
        return result

    def entry(self, name):
        """Native skill entry with safe YAML and byte-exact supporting-file manifests."""
        fields = self._metadata(name)
        resources = []
        for relative in self._files(name):
            content = self.read_bytes(name, relative)
            resources.append(
                {
                    "uri": self.uri(name, relative),
                    "size": len(content),
                    "digest": "sha256:" + hashlib.sha256(content).hexdigest(),
                }
            )
            if len(resources) > 512 or sum(item["size"] for item in resources) > 16 * 1024 * 1024:
                raise RpcError(-32602, "A skill may contain at most 512 files and 16 MiB")
        return {"uri": self.uri(name), "frontmatter": fields, "resources": resources}

    def entries(self):
        entries = []
        for skill in self.list():
            try:
                entries.append(self.entry(skill["name"]))
            except (RpcError, OSError, ValueError, RuntimeError):
                continue
        return entries
