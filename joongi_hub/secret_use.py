"""Owner-confirmed operations. Target suggestions never authorize a request."""

import base64
import configparser
import http.client
import ipaddress
import json
import os
import re
import secrets
import socket
import subprocess
from pathlib import Path
from urllib.parse import urlsplit

from joongi_hub.errors import RpcError
from joongi_hub.upstream import validate_url

FIELDS = {
    "api_key": ("key",),
    "password": ("password",),
    "bearer": ("token",),
    "basic": ("username", "password"),
    "access_key": ("access_key_id", "secret_access_key", "session_token"),
    "aws_sso": ("profile",),
    "database": ("host", "port", "username", "password"),
    "private_key": ("private_key", "passphrase"),
    "custom": ("json",),
}
OPTIONAL = {"session_token", "passphrase"}


def require(condition):
    if not condition:
        raise RpcError(-32602, "비밀 관리 요청의 범위와 입력 형식을 확인하세요.")


def validate(kind, values, mode, target):
    require(isinstance(values, dict) and set(values) == set(FIELDS[kind]))
    for field, value in values.items():
        require(isinstance(value, str) and len(value) <= 32768 and (value or field in OPTIONAL))
    require(len(json.dumps(values)) <= 65536)
    if kind == "custom":
        obj = json.loads(values["json"])
        require(
            isinstance(obj, dict)
            and 0 < len(obj) <= 32
            and all(isinstance(v, str) for v in obj.values())
        )
    validate_target(kind, mode, target)
    if mode == "aws" and kind == "aws_sso":
        require(re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", values["profile"]))
    if mode == "https":
        require(all(v.isascii() and v.isprintable() for v in values.values()))
        require(":" not in values.get("username", ""))


def validate_target(kind, mode, target):
    if mode in ("project", "store"):
        require(target == "")
        return
    require(
        isinstance(target, str)
        and 0 < len(target) <= 512
        and target.isascii()
        and not re.search(r"[\s\\?#@]", target)
    )
    if mode == "docker":
        require(kind != "aws_sso" and re.fullmatch(r"sha256:[0-9a-f]{64}", target))
    elif mode == "aws":
        require(
            kind in ("aws_sso", "access_key")
            and re.fullmatch(r"[a-z0-9][a-z0-9-]{1,61}[a-z0-9]", target)
        )
    else:
        require(mode == "https" and kind in ("api_key", "bearer", "basic"))
        try:
            url = urlsplit(target)
            port = url.port
        except ValueError:
            require(False)
        require(not re.search(r"[\x00-\x1f\x7f]", target))
        require(
            url.scheme == "https"
            and url.hostname
            and port in (None, 443)
            and re.fullmatch(r"[a-zA-Z0-9.-]+(:443)?", url.netloc)
        )


def probe(target, kind, fields):
    url = urlsplit(target)
    addresses = validate_url(target, timeout=4)
    for answer in addresses:
        ip = ipaddress.ip_address(answer[4][0])
        if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
            ip = ip.ipv4_mapped
        require(ip.is_global and not ip.is_multicast)
    headers = {}
    if kind == "api_key":
        headers["X-API-Key"] = fields["key"]
    elif kind == "bearer":
        headers["Authorization"] = "Bearer " + fields["token"]
    else:
        raw = (fields["username"] + ":" + fields["password"]).encode()
        headers["Authorization"] = "Basic " + base64.b64encode(raw).decode()
    conn = http.client.HTTPSConnection(url.hostname, timeout=8)
    # Pin the checked IP while preserving TLS hostname verification.
    conn._create_connection = lambda address, timeout, source_address: socket.create_connection(
        (addresses[0][4][0], 443), timeout
    )
    try:
        conn.request("GET", url.path or "/", headers=headers)
        status = conn.getresponse().status
        return {"ok": 200 <= status < 300, "http_status": status}
    finally:
        conn.close()


def quiet(args, env, *, payload=None, timeout=30):
    return (
        subprocess.run(
            args,
            env=env,
            input=payload,
            stdin=subprocess.DEVNULL if payload is None else None,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=timeout,
            check=False,
        ).returncode
        == 0
    )


def use(mode, target, kind, values):
    require(mode not in ("project", "store"))
    validate(kind, values, mode, target)
    if mode == "https":
        return probe(target, kind, values)
    env = {
        k: os.environ[k]
        for k in ("PATH", "SYSTEMROOT", "HOME", "USERPROFILE", "LOCALAPPDATA")
        if k in os.environ
    }
    if mode == "aws":
        env.update(
            AWS_EC2_METADATA_DISABLED="true",
            AWS_IGNORE_CONFIGURED_ENDPOINT_URLS="true",
            AWS_CLI_AUTO_PROMPT="off",
            AWS_PAGER="",
            AWS_SHARED_CREDENTIALS_FILE=os.devnull,
        )
        if kind == "aws_sso":
            profile = values["profile"]
            config = configparser.RawConfigParser()
            config.read(Path.home() / ".aws/config")
            row = config["profile " + profile if profile != "default" else profile]
            require(
                ("sso_session" in row or "sso_start_url" in row)
                and not set(row).intersection(
                    {
                        "credential_process",
                        "role_arn",
                        "aws_access_key_id",
                        "web_identity_token_file",
                    }
                )
            )
            env["AWS_PROFILE"] = profile
        else:
            env.update(
                AWS_CONFIG_FILE=os.devnull,
                AWS_DEFAULT_REGION="us-east-1",
                AWS_ACCESS_KEY_ID=values["access_key_id"],
                AWS_SECRET_ACCESS_KEY=values["secret_access_key"],
            )
            if values["session_token"]:
                env["AWS_SESSION_TOKEN"] = values["session_token"]
        return {"ok": quiet(["aws", "s3api", "head-bucket", "--bucket", target], env)}
    name = "joongi-once-" + secrets.token_hex(12)
    docker = ["docker", "--host", "unix:///var/run/docker.sock"]
    # Fixed image contract, no bind mounts, network, logs or secret-bearing argv.
    cmd = [
        *docker,
        "run",
        "--rm",
        "-i",
        "--name",
        name,
        "--pull=never",
        "--network=none",
        "--no-healthcheck",
        "--ulimit=core=0",
        "--read-only",
        "--log-driver=none",
        "--user=65534:65534",
        "--cap-drop=ALL",
        "--security-opt=no-new-privileges",
        "--pids-limit=48",
        "--cpus=0.5",
        "--memory=256m",
        "--memory-swap=256m",
        "--tmpfs=/run/hub:rw,noexec,nosuid,nodev,size=1m,uid=65534,gid=65534,mode=0700",
        "--entrypoint=/bin/sh",
        target,
        "-ec",
        "umask 077; cat > /run/hub/secret.json; exec /app/check",
    ]
    payload = json.dumps(json.loads(values["json"]) if kind == "custom" else values).encode()
    try:
        return {"ok": quiet(cmd, env, payload=payload, timeout=60)}
    except subprocess.TimeoutExpired:
        quiet([*docker, "rm", "-f", name], env)
        raise
