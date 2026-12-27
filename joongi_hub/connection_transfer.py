"""Portable, inactive remote registrations for the local settings screen."""

from urllib.parse import urlsplit

from joongi_hub.errors import RpcError
from joongi_hub.upstream import SERVER_ID, VERSIONS

MAX_CONNECTIONS = 200
PORTABLE_AUTH = {"none", "oauth", "bearer", "api_key", "basic", "device_code", "external"}
ENTRY_FIELDS = {"id", "name", "url", "auth", "protocol_version"}


def portable_url(value):
    if (
        not isinstance(value, str)
        or len(value) > 2048
        or any(char.isspace() or char in "?#\\" or ord(char) < 32 for char in value)
    ):
        return False
    try:
        url = urlsplit(value)
        return bool(
            url.scheme == "https" and url.hostname and "@" not in url.netloc and url.port != 0
        )
    except ValueError:
        return False


def export_connections(registry):
    entries = []
    omitted = 0
    for server in registry.list():
        auth = server.get("auth", {}).get("type", "none")
        name = server.get("name", server["id"])
        if (
            server.get("inherited")
            or server["transport"] != "http"
            or not portable_url(server.get("url"))
            or auth not in PORTABLE_AUTH
            or len(name) > 100
            or len(entries) == MAX_CONNECTIONS
        ):
            omitted += 1
            continue
        entries.append(
            {
                "id": server["id"],
                "name": name,
                "url": server["url"],
                "auth": auth,
                "protocol_version": server.get("protocol_version", "auto"),
                **({"public_only": True} if server.get("public_only") else {}),
            }
        )
    return {"file": {"schema": 1, "servers": entries}, "omitted": omitted}


def import_connections(body):
    rows = body.get("servers")
    if (
        set(body) != {"schema", "servers"}
        or type(body["schema"]) is not int
        or body["schema"] != 1
        or not isinstance(rows, list)
        or len(rows) > MAX_CONNECTIONS
    ):
        raise RpcError(-32602, "Hub에서 내보낸 연결 설정 파일을 선택하세요.")
    records = []
    identities = set()
    for row in rows:
        if not isinstance(row, dict) or (
            set(row) != ENTRY_FIELDS
            and (set(row) != ENTRY_FIELDS | {"public_only"} or row["public_only"] is not True)
        ):
            raise RpcError(-32602, "연결 파일의 등록 항목 형식을 확인하세요.")
        identity, name = row["id"], row["name"]
        if (
            not isinstance(identity, str)
            or not SERVER_ID.fullmatch(identity)
            or identity in identities
            or not isinstance(name, str)
            or len(name) > 100
            or not portable_url(row["url"])
            or row["protocol_version"] not in ["auto", *VERSIONS]
            or not isinstance(row["auth"], str)
            or row["auth"] not in PORTABLE_AUTH
        ):
            raise RpcError(-32602, "연결 파일의 ID·주소·인증 방식·프로토콜 버전을 확인하세요.")
        identities.add(identity)
        records.append(
            {
                **row,
                "transport": "http",
                "enabled": False,
                "auth": {"type": row["auth"]},
                "policy": {},
            }
        )
    return records
