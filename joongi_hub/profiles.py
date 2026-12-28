"""Registered project boundaries and a read-only common/project skill overlay."""

import hashlib
import json
import re
import secrets
from contextlib import nullcontext
from pathlib import Path
from urllib.parse import urlparse

from joongi_hub.credential_lock import CredentialLock
from joongi_hub.errors import RpcError
from joongi_hub.skills import Skills
from joongi_hub.storage import Registry, atomic_json

CATALOG_SKILL_ID = re.compile(r"^(?:[a-z0-9][a-z0-9-]{0,31}__)?[a-z0-9]+(?:-[a-z0-9]+)*$")
PROFILE_ID = re.compile(r"^[a-z0-9][a-z0-9-]{0,47}$")
PROJECT_SKILL_PATHS = [
    ".agents/skills",
    ".claude/skills",
    ".cursor/skills",
    ".github/skills",
    ".gemini/skills",
    ".opencode/skills",
]


def confined(root, relative):
    root = Path(root).resolve()
    path = root / relative
    if (
        Path(relative).is_absolute()
        or ".." in Path(relative).parts
        or not path.resolve().is_relative_to(root)
    ):
        raise RpcError(-32602, "프로젝트 범위를 벗어난 경로입니다.")
    if any(p.is_symlink() for p in [path, *path.parents] if p.is_relative_to(root)):
        raise RpcError(-32602, "프로젝트 스킬 경로의 symlink는 지원하지 않습니다.")
    return path


class Projects:
    def __init__(self, directory):
        self.directory = Path(directory)
        self.path = self.directory / "projects.json"
        self.lock = CredentialLock(self.directory / "projects.lock")
        self.on_attach = lambda project: None
        self.on_detach = lambda project: nullcontext()
        self.on_unselect = lambda project, ids: None

    def _records(self):
        if not self.path.exists():
            return []
        if self.path.is_symlink():
            raise RpcError(-32602, "프로젝트 설정의 symlink는 지원하지 않습니다.")
        return json.loads(self.path.read_text(encoding="utf-8"))

    def list(self):
        return [{k: v for k, v in item.items() if k != "_registration"} for item in self._records()]

    def registrations(self):
        return {
            item["id"]: (item["root"], item.get("_registration", "legacy"))
            for item in self._records()
        }

    def registration(self, identity):
        project = next((p for p in self._records() if p["id"] == identity), None)
        if project is None:
            raise RpcError(-32602, "등록되지 않은 프로젝트입니다.")
        return project, project.pop("_registration", "legacy")

    def get(self, identity):
        return self.registration(identity)[0]

    @staticmethod
    def revision(project):
        payload = json.dumps(project, sort_keys=True, ensure_ascii=False)
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()

    def for_management(self):
        return [
            {
                **{k: v for k, v in item.items() if k != "_registration"},
                "registration": item.get("_registration", "legacy"),
                "revision": self.revision(item),
            }
            for item in self._records()
        ]

    def save_reviewed(self, value, revision, *, runtime_only=False):
        with self.lock:
            current = next((p for p in self._records() if p["id"] == value.get("id")), None)
            if current is not None and revision is None:
                raise RpcError(
                    -32602, "이미 등록된 프로젝트 ID입니다. 해당 프로젝트의 설정을 여세요."
                )
            if revision != (self.revision(current) if current is not None else None):
                raise RpcError(-32602, "프로젝트가 바뀌었습니다. 새로고침 후 다시 선택하세요.")
            if runtime_only:
                if set(value) - {"id", "name", "root"}:
                    raise RpcError(
                        -32602, "실행 관리 전용 설치에서는 도구 출처를 바꿀 수 없습니다."
                    )
                if current:
                    if value.get("root") != current["root"]:
                        raise RpcError(-32602, "다른 경로는 새 프로젝트로 등록하세요.")
                    value = {**current, **value}
                    value.pop("_registration", None)
            return self.put(value)

    def delete_reviewed(self, identity, revision):
        with self.lock:
            current = next((p for p in self._records() if p["id"] == identity), None)
            if not current or self.revision(current) != revision:
                raise RpcError(-32602, "프로젝트가 바뀌었습니다. 새로고침 후 다시 선택하세요.")
            self.delete(identity)

    def put(self, value):
        allowed = {"id", "name", "root", "common_skills", "common_servers", "skill_paths"}
        if not isinstance(value, dict) or set(value) - allowed:
            raise RpcError(-32602, "프로젝트 설정 필드를 확인하세요.")
        identity = value.get("id")
        if (
            not isinstance(identity, str)
            or not PROFILE_ID.fullmatch(identity)
            or identity == "global"
        ):
            raise RpcError(-32602, "프로젝트 ID는 영문 소문자·숫자·하이픈으로 지정하세요.")
        if not isinstance(value.get("root"), str) or not Path(value["root"]).is_absolute():
            raise RpcError(-32602, "프로젝트의 절대 경로를 지정하세요.")
        root = Path(value["root"]).resolve()
        if not root.is_dir():
            raise RpcError(-32602, "존재하는 프로젝트 폴더를 선택하세요.")
        skills = value.get("common_skills", [])
        servers = value.get("common_servers", [])
        paths = value.get("skill_paths", PROJECT_SKILL_PATHS)
        for items, pattern in ((skills, CATALOG_SKILL_ID), (servers, PROFILE_ID)):
            if (
                not isinstance(items, list)
                or len(items) > 100
                or not all(isinstance(item, str) and pattern.fullmatch(item) for item in items)
                or len(items) != len(set(items))
            ):
                raise RpcError(-32602, "공용 스킬·서버는 중복 없는 ID 배열로 지정하세요.")
        if (
            not isinstance(paths, list)
            or not paths
            or len(paths) > 12
            or not all(isinstance(path, str) and path in PROJECT_SKILL_PATHS for path in paths)
            or len(paths) != len(set(paths))
        ):
            raise RpcError(-32602, "지원하는 프로젝트 스킬 경로를 순서대로 지정하세요.")
        for path in paths:
            confined(root, path)
        name = value.get("name", identity)
        if not isinstance(name, str) or not name.strip() or len(name) > 100:
            raise RpcError(-32602, "프로젝트 표시 이름을 확인하세요.")
        result = {
            "id": identity,
            "name": name,
            "root": str(root),
            "common_skills": skills,
            "common_servers": servers,
            "skill_paths": paths,
        }
        with self.lock:
            current = self._records()
            old = next((p for p in current if p["id"] == identity), None)
            projects = [p for p in current if p["id"] != identity]
            changed = old and old["root"] != result["root"]
            registration = old.pop("_registration", "legacy") if old else None
            if not old:
                self.on_attach(result)
            if not old or changed:
                registration = secrets.token_hex(16)
            elif removed := set(old["common_servers"]) - set(servers):
                self.on_unselect(old, removed)
            with self.on_detach(old) if changed else nullcontext():
                atomic_json(self.path, [*projects, {**result, "_registration": registration}])
        return result

    def installation_directory(self, project):
        root_hash = hashlib.sha256(project["root"].encode()).hexdigest()[:16]
        return self.directory / "projects" / (project["id"] + "-" + root_hash)

    def state_directory(self, project, registration=None):
        if registration is None:
            current, registration = self.registration(project["id"])
            if current["root"] != project["root"]:
                raise RpcError(-32602, "프로젝트 경로를 다시 확인하세요.")
        base = self.installation_directory(project)
        if registration == "legacy":
            return base
        if not isinstance(registration, str) or not re.fullmatch("[0-9a-f]{32}", registration):
            raise RpcError(-32602, "프로젝트 등록 정보를 확인하세요.")
        return base / "registrations" / registration

    def delete(self, identity):
        with self.lock:
            with self.on_detach(self.get(identity)):
                atomic_json(self.path, [p for p in self._records() if p["id"] != identity])


class ProjectRegistry(Registry):
    def __init__(self, directory, common, selected):
        super().__init__(directory)
        self.common = common
        self.selected = set(selected)

    def list(self):
        inherited = {
            c["id"]: {**c, "inherited": True}
            for c in self.common.list()
            if c["id"] in self.selected
        }
        local = super().list()
        inherited.update({c["id"]: c for c in local})
        return list(inherited.values())

    def save(self, servers):
        atomic_json(self.path, servers)

    def add_missing(self, servers, reserved=()):
        with self.common.lock:
            inherited = {item["id"] for item in self.common.list()} & self.selected
            return super().add_missing(servers, inherited | set(reserved))

    def put(self, server):
        with self.lock:
            # Registry.put calls list dynamically, so write only local entries here.
            local = Registry.list(self)
            self.save([c for c in local if c["id"] != server["id"]] + [server])

    def delete(self, identity):
        with self.lock:
            local = Registry.list(self)
            if not any(c["id"] == identity for c in local):
                raise RpcError(-32602, "공용 연결은 프로젝트의 공용 서버 선택에서 제외하세요.")
            self.save([c for c in local if c["id"] != identity])


class ProjectSkills:
    def __init__(self, common, project):
        self.common = common
        self.project = project
        self.directory = common.directory

    def source_items(self, warnings=None):
        selected = set(self.project["common_skills"])
        result = {}
        if selected:
            for name, (source, original, source_id, item) in self.common.source_items(
                warnings
            ).items():
                if name in selected:
                    result[name] = (source, original, source_id, {**item, "scope": "common"})
        # Explicit project folders take precedence in the configured order.
        local = {}
        for relative in self.project["skill_paths"]:
            source = Skills(confined(self.project["root"], relative))
            for item in source.list(warnings):
                name = item["name"]
                local.setdefault(name, (source, name, "project", {**item, "scope": "project"}))
        result.update(local)
        return result

    def _source(self, name):
        item = self.source_items().get(name)
        if item is None:
            raise RpcError(-32602, "이 프로젝트에 노출되지 않은 스킬입니다.")
        return self.common if item[3]["scope"] == "common" else item[0]

    def list(self):
        return [item for _, (_, _, _, item) in sorted(self.source_items().items())]

    def read(self, name, path="SKILL.md"):
        return self._source(name).read(name, path)

    def read_bytes(self, name, path="SKILL.md"):
        return self._source(name).read_bytes(name, path)

    def read_uri(self, uri):
        return self._source(urlparse(uri).netloc).read_uri(uri)

    def read_directory(self, uri):
        return self._source(urlparse(uri).netloc).read_directory(uri)

    def entry(self, name):
        return self._source(name).entry(name)

    def entries(self):
        return [self.entry(item["name"]) for item in self.list()]
