"""Reversible upstream namespaces that preserve native skill directory paths."""

import base64
import re
from urllib.parse import quote, unquote

from joongi_hub.errors import RpcError


def validate_remote_skills(entries):
    names, roots = set(), set()
    for entry in entries:
        if not isinstance(entry, dict) or not isinstance(entry.get("frontmatter"), dict):
            raise RpcError(-32000, "Invalid upstream skill metadata")
        fields = entry["frontmatter"]
        name, uri = fields.get("name"), entry.get("uri")
        if (
            not isinstance(name, str)
            or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}", name)
            or not isinstance(fields.get("description", ""), str)
            or not isinstance(uri, str)
            or len(uri) > 8192
            or not uri
            or uri in roots
            or name in names
        ):
            raise RpcError(-32000, "Invalid or ambiguous upstream skill")
        names.add(name)
        roots.add(uri)
        resource_uri("check", uri)
        resources = entry.get("resources", "dynamic")
        if resources != "dynamic":
            if not isinstance(resources, list):
                raise RpcError(-32000, "Invalid upstream skill manifest")
            paths = set()
            for item in resources:
                path = item.get("uri") if isinstance(item, dict) else None
                if (
                    not isinstance(path, str)
                    or len(path) > 8192
                    or path in paths
                    or type(item.get("size")) is not int
                    or item["size"] < 0
                    or not isinstance(item.get("digest"), str)
                    or not re.fullmatch(r"sha256:[0-9a-f]{64}", item["digest"])
                ):
                    raise RpcError(-32000, "Invalid upstream skill resource")
                resource_uri("check", path)
                paths.add(path)
        skill_resources(entry)


def skill_resources(entry):
    """Map remote names to advertised URIs without constructing upstream paths."""
    root = entry.get("uri")
    if not isinstance(root, str) or not root:
        return {}
    files = {"SKILL.md": root}
    resources = entry.get("resources")
    if not root.endswith("/SKILL.md") or not isinstance(resources, list):
        return files
    prefix = root[: -len("SKILL.md")]
    for item in resources:
        uri = item.get("uri") if isinstance(item, dict) else None
        if not isinstance(uri, str) or not uri.startswith(prefix) or uri == root:
            continue
        path = unquote(uri[len(prefix) :])
        if any(part in ("", ".", "..") for part in path.split("/")) or any(
            c in path for c in "\\\0?#"
        ):
            continue
        if path in files:
            raise RpcError(-32000, "Ambiguous remote skill resource")
        files[path] = uri
    return files


def resource_uri(server_id, original):
    # Split only the scheme and authority. Preserve opaque paths, params and empty delimiters.
    match = re.match(r"^[A-Za-z][A-Za-z0-9+.\-]*:(?://[^/?#]*)?", original)
    if not match:
        raise RpcError(-32602, "Invalid upstream resource URI")
    origin = "skill://" if original.startswith("skill://") else match.group()
    suffix = original[len(origin) :]
    encoded = base64.urlsafe_b64encode(origin.encode()).decode().rstrip("=")
    scheme = "ui" if original.startswith("ui://") else "mcp-resource"
    return f"{scheme}://hub/{server_id}/{encoded}/" + quote(suffix, safe="/")


def unwrap_resource(uri):
    try:
        _, _, host, server_id, tail = uri.split("/", 4)
        if host != "hub":
            raise ValueError
        encoded, separator, suffix = tail.partition("/")
        original = base64.urlsafe_b64decode(encoded + "=" * (-len(encoded) % 4)).decode()
        if separator:
            original += unquote(suffix)
        return server_id, original
    except (ValueError, UnicodeError) as exc:
        raise RpcError(-32602, "Invalid proxied resource URI") from exc
