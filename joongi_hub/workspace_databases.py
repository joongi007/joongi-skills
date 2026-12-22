"""First-boot credentials for dedicated local PostgreSQL 17 and Valkey 8 data volumes."""

import hashlib
import json
import os
import secrets
import stat
from pathlib import Path

from joongi_hub.workspace_volumes import volume_path

ENGINES = {"postgres17": (5432, "/var/lib/postgresql/data"), "valkey8": (6379, "/data")}


def directory(job):
    return volume_path(job["root"], job["profile"], job["name"], "db").parent / "db-access"


def write_private(target, content):
    fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as stream:
        stream.write(content)


def prepare(job):
    from joongi_hub.workspace_volumes import checked_directory

    preset = job["preset"]
    dest = directory(job)
    checked_directory(Path(job["root"]), dest, create=True)
    info = dest.stat()
    if info.st_uid != os.getuid() or info.st_mode & 0o077 or not os.getuid():
        raise ValueError("A private Linux directory and non-root worker are required")
    engine = preset["database"]
    peers = preset["peers"]
    marker = dest / "ready"
    signature = hashlib.sha256(json.dumps([engine, peers], sort_keys=True).encode()).hexdigest()
    files = [marker, dest / "bootstrap", *(dest / (peer + ".json") for peer in peers)]
    if engine == "postgres17":
        files.append(dest / "admin")
    if marker.exists():
        for path in files:
            info = path.lstat()
            if (
                not stat.S_ISREG(info.st_mode)
                or info.st_mode & 0o077
                or info.st_uid != os.getuid()
                or info.st_nlink != 1
            ):
                raise ValueError("Unsafe credentials")
        if marker.read_text() != signature:
            raise ValueError("Use a new preset for a different tenant set")
        return
    if any(dest.iterdir()) or any((dest.parent / "db").iterdir()):
        raise ValueError("Refusing to initialize existing data")
    lines = ["user default off"]
    if engine == "postgres17":
        lines = ["REVOKE CONNECT ON DATABASE postgres,template1 FROM PUBLIC;"]
        write_private(dest / "admin", secrets.token_hex(32))
    for peer in peers:
        user = "jh_" + secrets.token_hex(10)
        password = secrets.token_hex(32)
        credentials = {"user": user, "password": password}
        if engine == "postgres17":
            credentials["database"] = user
            lines.extend(
                [
                    f"CREATE ROLE {user} LOGIN PASSWORD '{password}';",
                    f"CREATE DATABASE {user} OWNER {user};",
                    f"REVOKE CONNECT ON DATABASE {user} FROM PUBLIC;",
                ]
            )
        else:
            credentials["prefix"] = user + ":"
            digest = hashlib.sha256(password.encode()).hexdigest()
            lines.append(
                f"user {user} on #{digest} ~{user}:* -@all +ping +get +set +del "
                f"+exists +expire +ttl +incr +decr +mget +mset"
            )
        write_private(dest / (peer + ".json"), json.dumps(credentials))
    write_private(dest / "bootstrap", "\n".join(lines) + "\n")
    write_private(marker, signature)


def configure(service, job):
    def mount(source, target):
        service["volumes"].append(
            {
                "type": "bind",
                "source": str(directory(job) / source).replace("$", "$$"),
                "target": target,
                "read_only": True,
                "bind": {"create_host_path": False},
            }
        )

    if job["preset"]["database"] == "postgres17":
        mount("admin", "/run/jh-password")
        mount("bootstrap", "/docker-entrypoint-initdb.d/10-tenants.sql")
        service["environment"] = {
            "POSTGRES_PASSWORD_FILE": "/run/jh-password",
            "POSTGRES_INITDB_ARGS": "--auth-host=scram-sha-256",
        }
        service["tmpfs"].append("/var/run/postgresql:mode=1777,size=4m")
        service["healthcheck"] = {
            "test": ["CMD", "pg_isready", "-h", "127.0.0.1", "-U", "postgres"],
            "interval": "5s",
            "timeout": "3s",
            "retries": 12,
        }
    else:
        mount("bootstrap", "/run/jh-acl")
        service["entrypoint"] = ["valkey-server"]
        service["command"] = ["--aclfile", "/run/jh-acl", "--appendonly", "yes", "--dir", "/data"]
