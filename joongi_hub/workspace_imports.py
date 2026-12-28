"""Bounded previews of common deployment files. No templating or resource adoption."""

import math
import os
import re
import stat
from pathlib import Path

from joongi_hub._vendor import yaml
from joongi_hub.errors import RpcError
from joongi_hub.kube_resources import KEYS, RANGE, quantity

KINDS = ("compose", "kubernetes", "helm")
PREVIEW_SCHEMA = {
    "type": "object",
    "properties": {
        "format": {"type": "string", "enum": list(KINDS)},
        "path": {
            "type": "string",
            "maxLength": 240,
            "description": "Existing project-relative deployment YAML only.",
        },
    },
    "required": ["format", "path"],
    "additionalProperties": False,
}
FILES = {
    "compose": r"(?:docker-)?compose(?:\.[a-z0-9-]{1,32})?",
    "kubernetes": r"(?:deployment|job|kubernetes|k8s|manifest|pod)(?:[-.][a-z0-9-]{1,32})?",
    "helm": r"values(?:[.-][a-z0-9-]{1,32})?",
}
RISK = {
    "ports",
    "expose",
    "depends_on",
    "healthcheck",
    "networks",
    "links",
    "startupProbe",
    "readinessProbe",
    "livenessProbe",
    "restart",
    "profiles",
    "extra_hosts",
    "user",
    "restart_policy",
    "working_dir",
    "volumes",
    "volumeMounts",
    "hostNetwork",
    "hostPath",
    "hostPID",
    "privileged",
    "securityContext",
    "cap_add",
    "devices",
    "pid",
    "network_mode",
    "env_file",
    "env",
    "environment",
    "secrets",
    "envFrom",
    "command",
    "args",
    "entrypoint",
    "initContainers",
    "serviceAccountName",
    "configs",
    "build",
    "extends",
}


def identity(info):
    # Access time may change on open, including between stat and fstat on Windows.
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise ValueError
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns


def documents(root, path, kind):
    if (
        not isinstance(path, str)
        or not 1 <= len(path) <= 240
        or kind not in KINDS
        or not re.fullmatch(r"(?:[a-zA-Z0-9][\w-]{0,47}/){0,4}" + FILES[kind] + r"\.ya?ml", path)
    ):
        raise ValueError
    target = root / path
    if target.resolve(strict=True) != target:
        raise ValueError
    before = identity(target.stat())
    fd = os.open(target, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
    with os.fdopen(fd, "rb") as src:
        if identity(os.fstat(fd)) != before or target.resolve(strict=True) != target:
            raise ValueError
        text = src.read(65537)
        if (
            identity(os.fstat(fd)) != before
            or identity(target.stat()) != before
            or target.resolve(strict=True) != target
        ):
            raise ValueError
    if len(text) > 65536:
        raise ValueError
    # Disallow aliases, explicit tags, merge keys and duplicate keys before constructing objects.
    depth = 0
    for count, event in enumerate(yaml.parse(text, Loader=yaml.SafeLoader)):
        if (
            count > 8000
            or getattr(event, "value", None) == "<<"
            or getattr(event, "anchor", None)
            or getattr(event, "tag", None)
        ):
            raise ValueError
        if isinstance(event, (yaml.MappingStartEvent, yaml.SequenceStartEvent)):
            depth += 1
        if isinstance(event, (yaml.MappingEndEvent, yaml.SequenceEndEvent)):
            depth -= 1
        if depth > 24:
            raise ValueError

    class UniqueLoader(yaml.SafeLoader):
        def construct_mapping(self, node, deep=False):
            values = super().construct_mapping(node, deep)
            if len(node.value) != len(values) or not all(isinstance(k, str) for k in values):
                raise ValueError
            return values

    values = [v for v in yaml.load_all(text, Loader=UniqueLoader) if v is not None]
    if not 1 <= len(values) <= 12 or not all(isinstance(v, dict) for v in values):
        raise ValueError
    return values


def name(value):
    if not isinstance(value, str) or not re.fullmatch(r"[a-z][a-z0-9-]{0,15}", value):
        raise ValueError
    return value


def warnings(data, ignored):
    if isinstance(data, dict):
        ignored.update(RISK & data.keys())
        for v in data.values():
            warnings(v, ignored)
    elif isinstance(data, list):
        for v in data:
            warnings(v, ignored)


def image(data, kind):
    ref = data.get("image")
    if kind == "helm" and isinstance(ref, dict):
        ref = ref["repository"] + ":" + str(ref["tag"])
    if not isinstance(ref, str) or not re.fullmatch(
        r"[a-zA-Z0-9][a-zA-Z0-9./:_-]{0,125}(?:@sha256:[a-f0-9]{64})?", ref
    ):
        raise ValueError
    return ref


def amount(values, requests=False):
    result = {}
    for k, field in KEYS.items():
        if field not in values:
            continue
        size = quantity(values[field], field)
        if not (1 if requests else RANGE[k][0]) <= size <= RANGE[k][1]:
            raise ValueError
        result[k] = size
    return result


def compose(data):
    services = data["services"]
    if not 1 <= len(services) <= 8:
        raise ValueError
    units = {}
    for key, service in services.items():
        unit = {"image": image(service, "compose")}
        limits = service.get("deploy", {}).get("resources", {}).get("limits", {})
        cpu = service.get("cpus", limits.get("cpus"))
        mem = service.get("mem_limit", limits.get("memory"))
        if cpu is not None:
            count = math.ceil(float(cpu) * 1000)
            if not 100 <= count <= 64000:
                raise ValueError
            unit["cpu_millicores"] = count
        if mem is not None:
            match = re.fullmatch(r"(\d+)([kKmMgG]?)[bB]?", str(mem))
            if not match:
                raise ValueError
            value = math.ceil(
                int(match[1]) * 1024 ** (" kmg".index(match[2].lower() or " ")) / 1048576
            )
            if not 64 <= value <= 262144:
                raise ValueError
            unit["memory_mib"] = value
        units[name(key)] = unit
    return {"backend": "compose", "kind": "service", "network": "none", "components": units}


def cluster(data, kind):
    task = False
    if kind == "helm":
        containers = [data]
        copies = data.get("replicaCount", 1)
    else:
        if data["kind"] not in ("Deployment", "Job", "Pod"):
            raise ValueError
        task = data["kind"] != "Deployment"
        spec = data["spec"]
        copies = spec.get("replicas", 1)
        pod = spec if data["kind"] == "Pod" else spec["template"]["spec"]
        containers = pod["containers"]
    if (
        not 1 <= len(containers) <= (1 if task else 8)
        or type(copies) is not int
        or not 1 <= copies <= (1 if task else 16)
    ):
        raise ValueError
    units = {}
    for c in containers:
        key = name(c.get("name", "app")) if kind == "kubernetes" else "app"
        if key in units:
            raise ValueError
        raw = c.get("resources", {})
        units[key] = {
            "image": image(c, kind),
            "replicas": copies,
            "limits": amount(raw.get("limits", {})),
            "requests": amount(raw.get("requests", {}), True),
        }
    return {"backend": "k3s", "kind": "job" if task else "service", "components": units}


def preview(project, request):
    if not project or not isinstance(request, dict) or set(request) != {"format", "path"}:
        raise RpcError(-32602, "프로젝트와 배포 파일 형식을 선택하세요.")
    kind = request["format"]
    try:
        values = documents(Path(project["root"]), request["path"], kind)
        ignored = set()
        warnings(values, ignored)
        omitted = {}
        result = {}
        skipped = 0
        for i, value in enumerate(values):
            if kind == "kubernetes" and value.get("kind") not in ("Pod", "Deployment", "Job"):
                skipped += 1
                continue
            result["review-" + str(i + 1)] = (
                compose(value) if kind == "compose" else cluster(value, kind)
            )
            if kind == "compose":
                omitted["review-" + str(i + 1)] = {
                    name(service): sorted(RISK & definition.keys())
                    for service, definition in value["services"].items()
                    if RISK & definition.keys()
                }
        if not result:
            raise ValueError
    except (
        OSError,
        ValueError,
        TypeError,
        AttributeError,
        KeyError,
        OverflowError,
        RuntimeError,
        yaml.YAMLError,
    ):
        raise RpcError(
            -32602,
            "프로젝트 안의 일반 배포 YAML과 지원하는 리소스 값을 "
            "확인하세요. 템플릿·참조·중복 키는 지원하지 않습니다.",
        ) from None
    return {
        "status": "preview",
        "saved": False,
        "executed": False,
        "draft": {"presets": result},
        "excluded": sorted(ignored),
        "excluded_by_service": omitted,
        "skipped_documents": skipped,
        "required": [] if kind == "compose" else ["context", "namespace", "kubeconfig"],
        "notice": "이미지와 지원 자원만 추출했습니다. 명령·포트·네트워크·마운트·인증정보는 "
        "제외했습니다. 의존 관계와 상태 검사도 적용되지 않습니다. 순서가 중요하면 "
        "steps와 각 서비스의 ready 명령을 검토한 뒤 별도로 제안하세요.",
    }
