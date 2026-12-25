"""Derive a local, owner-only project review. Never return file contents to an MCP caller."""

import json
import os
import re
import secrets
import shutil
import sys
from decimal import Decimal, InvalidOperation
from pathlib import Path

from joongi_hub import environment
from joongi_hub import project_env as env
from joongi_hub.errors import RpcError
from joongi_hub.secret_manager import usable
from joongi_hub.secret_use import FIELDS

ACTIONS = ("propose", "status", "stop")
INTENTS = ("preview", "register", "run")
SCRIPTS = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9:_.-]{0,63}")
LOCAL_SECRETS = {"SESSION_SECRET", "COOKIE_SECRET", "JWT_SECRET"}
MAX_BINDINGS = 32


def check(condition, message="프로젝트 요청의 범위와 입력을 확인하세요."):
    if not condition:
        env.fail(message)


def estimate(raw):
    if raw is None:
        return None
    check(isinstance(raw, dict) and set(raw) == {"currency", "per_call", "calls"})
    count = raw["calls"]
    rate = raw["per_call"]
    check(
        type(count) is int
        and 1 <= count <= 10**9
        and raw["currency"] in ("KRW", "USD")
        and type(rate) in (float, int)
    )
    try:
        price = Decimal(str(rate))
        check(price.is_finite() and 0 < price <= 10**9 and price.as_tuple().exponent >= -10)
    except InvalidOperation:
        env.fail("요청당 단가와 호출 횟수를 확인하세요.")
    return {**raw, "estimated_total": format((price * count).normalize(), "f")}


def proposal(hub, args, local):
    check(set(args) <= {"action", "intent", "root", "bindings", "script", "estimate"})
    intent = args.get("intent", "preview")
    script = args.get("script")
    check(
        intent in INTENTS,
        "intent must be one word: run (explicit launch), register (register only) "
        "or preview (inspect only). Never include free text.",
    )
    check(script is None or (isinstance(script, str) and SCRIPTS.fullmatch(script)))
    registered = hub.ensure_registered()
    path = args.get("root")
    if path is None:
        if registered:
            path = registered["root"]
        elif local:
            path = str(Path.cwd())
    check(
        isinstance(path, str)
        and 0 < len(path) <= 2048
        and path.isprintable()
        and not path.startswith(("//", "\\\\"))
        and Path(path).is_absolute()
        and ".." not in Path(path).parts
        and Path(path).parent != Path(path),
        "현재 프로젝트의 절대 경로를 지정하세요.",
    )
    if registered:
        check(
            Path(path) == Path(registered["root"]),
            "이 연결은 등록된 프로젝트에서만 사용할 수 있습니다.",
        )
    bindings = args.get("bindings", {})
    check(isinstance(bindings, dict) and len(bindings) <= MAX_BINDINGS)
    check(
        intent != "register" or (not bindings and not script and "estimate" not in args),
        "등록만 할 때는 실행 명령과 키를 지정하지 마세요.",
    )
    for name, source in bindings.items():
        check(
            valid_name(name)
            and isinstance(source, str)
            and (source in ("input", "dotenv-live") or env.REF.fullmatch(source)),
            "환경변수 이름과 Hub 참조만 지정하세요. 실제 값은 전달하지 마세요.",
        )
    return {
        "root": str(Path(path)),
        "intent": intent,
        "script": script,
        "bindings": dict(bindings),
        "estimate": estimate(args.get("estimate")),
    }


def valid_name(name):
    return isinstance(name, str) and env.NAME.fullmatch(name) and not env.BLOCK.fullmatch(name)


def identity(root, projects):
    slug = re.sub("[^a-z0-9]+", "-", root.name.lower()).strip("-")[:40] or "project"
    taken = {p["id"] for p in projects} | {"global"}
    name = slug
    number = 1
    while name in taken:
        number += 1
        name = f"{slug}-{number}"
    return name


def project_info(hub, root):
    check(
        root.resolve(strict=True) == root and root.is_dir() and root != root.parent,
        "실제 프로젝트 폴더의 절대 경로를 확인하세요. 바로 가기와 symlink는 지원하지 않습니다.",
    )
    records = hub.projects.for_management()
    matches = [item for item in records if Path(item["root"]) == root]
    if hub.project:
        current = hub.ensure_registered()
        check(root == Path(current["root"]))
        matches = [item for item in matches if item["id"] == hub.profile_id]
    check(
        len(matches) <= 1,
        "같은 폴더에 연결이 여러 개 있습니다. 프로젝트 전용 연결에서 다시 요청하세요.",
    )
    if matches:
        return matches[0]
    check(not hub.project)
    return {
        "id": identity(root, records),
        "name": root.name.strip()[:100] or "project",
        "root": str(root),
    }


def candidates(root, script):
    paths = []
    data = env.read(root, "package.json", 8 * 1024 * 1024)
    if data:
        package = json.loads(data.decode("utf-8-sig"))
        scripts = package.get("scripts", {})
        check(isinstance(scripts, dict), "package.json의 scripts를 확인하세요.")
        preferred = str(package.get("packageManager", "")).partition("@")[0]
        runner = (
            preferred
            if preferred in ("npm", "pnpm", "yarn", "bun")
            else next(
                (
                    value
                    for marker, value in (
                        ("pnpm-lock.yaml", "pnpm"),
                        ("yarn.lock", "yarn"),
                        ("bun.lock", "bun"),
                    )
                    if (root / marker).is_file()
                ),
                "npm",
            )
        )
        for key in [script] if script else ["dev", "start", "serve"]:
            if isinstance(scripts.get(key), str) and scripts[key].strip():
                paths.append([runner, "run", key])
    if not paths:
        for name in (
            [script] if script else ["main.py", "app.py", "server.py", "server.js", "index.js"]
        ):
            if not name.endswith((".py", ".js", ".mjs", ".cjs")) or not (root / name).is_file():
                continue
            if name.endswith(".py"):
                venv = root / (
                    ".venv/Scripts/python.exe" if os.name == "nt" else ".venv/bin/python"
                )
                program = (
                    str(venv)
                    if venv.is_file()
                    else (
                        "python3" if os.name != "nt" and shutil.which("python3") else sys.executable
                    )
                )
            else:
                program = "node"
            paths.append([program, name])
    return paths


def command_info(root, script, override):
    options = candidates(root, script)
    command = override if override is not None else next(iter(options), [])
    info = {"command": command, "choices": options, "binding": None}
    if not command:
        info["warning"] = "실행 명령을 찾지 못했습니다. 실행 파일과 인수를 확인하세요."
        return info
    try:
        info["binding"] = env.setup_binding(root, command)
    except RpcError as exc:
        if override is not None:
            raise
        info["warning"] = str(exc)
        return info
    return info


def key_choices(state, common):
    options = {}
    for scope, origin in (("project", state), ("global", common)):
        if not origin["enabled"]:
            continue
        for alias, item in sorted(origin["saved"].items()):
            if usable(item):
                for field in FIELDS[item["kind"]]:
                    key = f"hub://{scope}/{alias}/{field}"
                    options[key] = {
                        "ref": item["ref"],
                        "expires_at": item.get("expires_at"),
                        "env": [k for k, v in item.get("env", {}).items() if v == field],
                    }
    return options


def suggest(name, raw, requested, options, state, common):
    live = bool(raw.get(name)) and not raw[name].startswith("hub://")
    source = requested or (raw.get(name) if env.REF.fullmatch(raw.get(name, "")) else None)
    if source:
        if source == "input" or source in options or (live and source == "dotenv-live"):
            return source, ""
        match = env.REF.fullmatch(source)
        if match and match[4] and live:
            origin = common if match[1] == "global" else state
            if (
                origin["enabled"]
                and match[2] not in origin["saved"]
                and match[3] in {f for fields in FIELDS.values() for f in fields}
            ):
                return source, "승인 시 별칭이 없으면 .env에서 읽습니다."
        if match and match[4] and source.partition("?")[0] in options:
            return source.partition("?")[0], ""
        return (
            "input",
            "요청한 출처를 사용할 수 없습니다. 키 상태를 확인하거나 이번에 쓸 값을 입력하세요.",
        )
    if raw.get(name, "").startswith("hub://"):
        return "input", "프로젝트의 Hub 참조를 확인하세요."
    mapped = [key for key, spec in options.items() if name in spec["env"]]
    if len(mapped) == 1:
        return mapped[0], ""
    matches = []
    for ref in options:
        _, alias, field, _ = env.REF.fullmatch(ref).groups()
        base = alias.upper().replace("-", "_")
        if name.upper() in {base, f"{base}_{field.upper()}"} or (
            field == "key" and name.upper() == f"{base}_API_KEY"
        ):
            matches.append(ref)
    if not mapped and len(matches) == 1:
        return matches[0], ""
    if mapped or matches:
        return "input", "후보가 여러 개입니다. 출처를 선택하세요."
    if live:
        return "omit", "기존 .env 값은 선택한 경우만 Hub가 전달합니다."
    return ("generate" if name in LOCAL_SECRETS else "input"), ""


def inventory(root, bindings, state, common):
    keys, raw, _ = env.scan(root)
    options = key_choices(state, common)
    variables = []
    for key in sorted(set(keys) | set(bindings)):
        if not valid_name(key):
            continue
        requested = bindings.get(key)
        source, note = suggest(key, raw, requested, options, state, common)
        variables.append(
            {
                "name": key,
                "source": source,
                "note": note,
                "requested": requested,
                "live": bool(raw.get(key)) and not raw[key].startswith("hub://"),
            }
        )
    return {
        "variables": variables,
        "blocked": [key for key in keys if not valid_name(key)],
        "options": options,
        "vault_enabled": state["enabled"],
        "epoch": state.get("env_epoch", 0),
        "common_enabled": common["enabled"],
        "common_epoch": common.get("env_epoch", 0),
    }


def variables_from_owner(plan, choices, state, common):
    check(isinstance(choices, dict))
    variables = {v["name"]: v for v in plan["variables"]}
    check(set(choices) == set(variables), "환경변수 목록이 바뀌었습니다. 다시 검토하세요.")
    active = [k for k in choices if choices[k] != {"source": "omit"}]
    check(
        len(active) <= MAX_BINDINGS and len(set(k.upper() for k in active)) == len(active),
        "중복 없이 환경변수를 32개까지 선택하세요.",
    )
    values = {}
    links = {}
    raw = None
    for name in active:
        choice = choices[name]
        check(isinstance(choice, dict))
        source = choice.get("source")
        check(isinstance(source, str))
        if source == "input":
            value = choice.get("value")
            check(
                set(choice) == {"source", "value"}
                and isinstance(value, str)
                and 0 < len(value) <= 32768
                and "\0" not in value,
                "이번에 사용할 값을 입력하세요.",
            )
            values[name] = value
            continue
        check(set(choice) == {"source"})
        if source == "generate":
            check(name in LOCAL_SECRETS)
            values[name] = secrets.token_urlsafe(32)
            continue
        check(
            source in plan["options"]
            or source == variables[name]["source"]
            or (source == "dotenv-live" and variables[name]["live"])
        )
        if raw is None and (source == "dotenv-live" or source.endswith("?fallback=dotenv")):
            _, raw, _ = env.scan(Path(plan["project"]["root"]))
        if source.startswith("hub://global/"):
            check(common["enabled"])
        links[name] = environment.pin_source(state, name, source, raw or {}, common)
    return values, links


def catalog(origin):
    return {
        "skills": sorted({item["name"] for item in origin.skills.list()}),
        "servers": sorted(
            item["id"]
            for item in origin.registry.list()
            if item["enabled"] and origin.catalog_server_enabled(item)
        ),
    }


def build(hub, project, spec, command, state, common):
    root = Path(project["root"])
    origin = hub.root_hub
    folder = root.stat()
    plan = {
        "project": project,
        "intent": spec["intent"],
        "existing": "revision" in project,
        "folder": [folder.st_dev, folder.st_ino],
        "script": spec.get("script"),
        "estimate": spec.get("estimate"),
    }
    if "revision" not in project:
        plan.update(catalog(origin))
    if spec["intent"] != "register":
        plan.update(command_info(root, spec["script"], command))
        plan.update(inventory(root, spec["bindings"], state, common))
    plan["revision"] = hub.projects.revision(plan)
    return plan


def public(plan):
    data = {
        k: v
        for k, v in plan.items()
        if k not in ("options", "folder", "epoch", "common_epoch", "binding")
    }
    data["options"] = {ref: meta["expires_at"] for ref, meta in plan.get("options", {}).items()}
    data["executable"] = (plan.get("binding") or {}).get("target")
    return data


def registration(plan, body):
    if plan["existing"]:
        check(
            "common_servers" not in body and "common_skills" not in body,
            "기존 프로젝트의 공용 목록은 별도 설정에서 변경하세요.",
        )
        return None
    record = dict(plan["project"])
    for field in ("skills", "servers"):
        key = "common_" + field
        chosen = body.get(key)
        check(
            isinstance(chosen, list)
            and len(chosen) <= 100
            and all(isinstance(item, str) and item in plan[field] for item in chosen)
            and len(chosen) == len(set(chosen)),
            "등록할 공용 목록을 확인하세요.",
        )
        record[key] = chosen
    return record
