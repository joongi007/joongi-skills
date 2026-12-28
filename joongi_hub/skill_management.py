"""Reviewed skill plans with scoped ownership, frozen sources and version pins."""

import hashlib
import json
import os
import re
import secrets
import shutil
import tempfile
import time
from contextlib import ExitStack
from pathlib import Path

from joongi_hub import execution
from joongi_hub.credential_lock import CredentialLock
from joongi_hub.errors import RpcError
from joongi_hub.skills import NAME_PATTERN, Skills
from joongi_hub.storage import atomic_json
from scripts.install_manager import (
    AGENTS,
    UNVERIFIED_SOURCE,
    Installer,
    InstallError,
    RollbackError,
    copy_tree,
    tree_files,
)

BUNDLED = Path(__file__).resolve().parents[1] / "skills"
PROJECT_DESTINATIONS = {
    "claude": ".claude/skills",
    "codex": ".agents/skills",
    "cursor": ".cursor/skills",
    "copilot": ".github/skills",
    "gemini": ".gemini/skills",
    "opencode": ".opencode/skills",
}


def digest(value):
    return hashlib.sha256(value or b"").hexdigest()


class SkillManager:
    def __init__(self, hub, home=None):
        self.hub = hub
        self.home = Path(home or os.environ.get("JOONGI_HUB_MANAGED_HOME") or Path.home()).resolve()
        self.directory = hub.state_dir / "skill-management"
        self.lock = CredentialLock(self.directory / "plans.lock")

    def _installer(self, source=None):
        root = Path(self.hub.project["root"]) if self.hub.project else self.home
        installer = Installer(
            root,
            source or self.hub.common_skills.directory.parent,
            state_dir=self.hub.projects.installation_directory(self.hub.project)
            / "managed-installations/skills"
            if self.hub.project
            else None,
        )
        return installer

    def _destinations(self, installer):
        return (
            PROJECT_DESTINATIONS
            if self.hub.project
            else {name: paths[1] for name, paths in AGENTS.items()}
        )

    def _available(self):
        # Only the approved common source is installable. Project-authored skills
        # remain where they are and are never promoted or copied to user scope.
        available = {s["name"] for s in self.hub.common_skills.list()}
        project = self.hub.ensure_registered()
        return available & set(project["common_skills"]) if project else available

    def has_source_or_installation(self):
        if self._available():
            return True
        try:
            installer = self._installer()
            prefixes = tuple(p + "/" for p in self._destinations(installer).values())
            return any(path.startswith(prefixes) for path in installer.manifest["entries"])
        except (InstallError, OSError, ValueError):
            return False

    def _collect_plans(self):
        root = self.directory / "plans"
        if root.is_symlink():
            raise RpcError(-32602, "설치 계획 경로를 확인하세요.")
        if not root.is_dir():
            return
        for folder in root.iterdir():
            if not re.fullmatch(r"[a-f0-9]{40}", folder.name) or folder.is_symlink():
                continue
            path = folder / "plan.json"
            if path.is_symlink() or not path.is_file():
                continue
            try:
                plan = json.loads(path.read_text(encoding="utf-8"))
                if plan.get("id") != folder.name or plan.get("scope") != self.hub.profile_id:
                    continue
                if plan.get("status") == "planned" and plan["expires_at"] >= time.time():
                    continue
            except (ValueError, KeyError, TypeError, OSError, AttributeError):
                continue
            shutil.rmtree(folder, ignore_errors=True)

    def _custom_source(self, installer):
        directory = self.hub.common_skills.directory
        saved = installer.manifest.get("source")
        if directory in (BUNDLED, installer.runtime / "skills"):
            return False
        return not saved or directory != Path(saved) / "skills"

    def _source(self, installer):
        directory = self.hub.common_skills.directory
        saved = installer.manifest.get("source")
        if (
            directory == installer.runtime / "skills"
            and saved
            and (Path(saved) / "skills").is_dir()
        ):
            return Path(saved) / "skills"
        return directory

    def status(self, *, include_paths=True):
        try:
            installer = self._installer()
            destinations = self._destinations(installer)
            result = []
            for agent, relative in destinations.items():
                prefix = relative + "/"
                for key, entry in installer.manifest["entries"].items():
                    if key.startswith(prefix) and entry.get("kind") == "tree":
                        path = installer.home / key
                        result.append(
                            {
                                "agent": agent,
                                "name": key[len(prefix) :],
                                "path": str(path),
                                "modified": not installer._managed_matches(path, entry),
                                "pinned": installer.manifest.get("skill_pins", {}).get(key, False),
                                "version": installer.manifest.get("skill_versions", {}).get(key),
                            }
                        )
            if not include_paths:
                for item in result:
                    item.pop("path", None)
            return {
                "scope": self.hub.profile_id,
                "installed": result,
                "available": sorted(self._available()),
                **({"source": str(self._source(installer))} if include_paths else {}),
                "agents": list(destinations),
            }
        except (InstallError, OSError, ValueError) as exc:
            raise RpcError(-32602, "스킬 설치 상태를 읽을 수 없습니다.") from exc

    def plan(self, operation="install", names=None, agents=None, refresh=False, *, session=None):
        if (
            operation not in {"install", "update", "remove", "pin", "unpin"}
            or type(refresh) is not bool
        ):
            raise RpcError(-32602, "지원하지 않는 스킬 작업입니다.")
        execution.allowed(self.hub.state_dir)
        with self.lock, ExitStack() as stack:
            self._collect_plans()
            directory = None
            committed = False
            try:
                installer = self._installer()
                origin = self._source(installer)
                source = origin
                custom = self._custom_source(installer)
                download = (
                    installer.manifest.get("download_base") if refresh and not custom else None
                )
                if download:
                    from scripts.install_manager import download_bundle

                    target = stack.enter_context(
                        tempfile.TemporaryDirectory(prefix="download-", dir=self.directory)
                    )
                    source = download_bundle(download, Path(target)) / "skills"
                catalog = Skills(source)
                available = self._available() & {s["name"] for s in catalog.list()}
                if operation in {"remove", "pin", "unpin"}:
                    for relative in self._destinations(installer).values():
                        prefix = relative + "/"
                        available.update(
                            key[len(prefix) :]
                            for key, entry in installer.manifest["entries"].items()
                            if key.startswith(prefix) and entry.get("kind") == "tree"
                        )
                only_installed = names is None and operation != "install"
                names = sorted(available) if names is None else names
                if (
                    not isinstance(names, list)
                    or not names
                    or len(names) > 100
                    or not all(
                        isinstance(n, str) and NAME_PATTERN.fullmatch(n) and n in available
                        for n in names
                    )
                    or len(set(names)) != len(names)
                ):
                    raise RpcError(-32602, "현재 범위에서 사용할 스킬 이름을 선택하세요.")
                destinations = self._destinations(installer)
                if agents is None:
                    agents = [a for a in destinations if (self.home / AGENTS[a][0]).is_dir()]
                    if self.hub.project and not agents:
                        agents = ["codex"]
                if (
                    not isinstance(agents, list)
                    or not agents
                    or not all(a in destinations for a in agents)
                    or len(agents) != len(set(agents))
                ):
                    raise RpcError(-32602, "설치할 에이전트를 선택하세요.")
                identity = secrets.token_hex(20)
                directory = self.directory / "plans" / identity
                snapshot = directory / "source"
                (snapshot / "skills").mkdir(parents=True, mode=0o700)
                version = (
                    (source.parent / "VERSION").read_text(encoding="utf-8").strip()
                    if not custom and (source.parent / "VERSION").is_file()
                    else "local"
                )
                actions = []
                for name in names:
                    if operation in {"install", "update"}:
                        catalog.entry(name)  # Validate manifest and reject symlinks.
                        copy_tree(source / name, snapshot / "skills" / name)
                for agent in agents:
                    for name in names:
                        target = installer.home / destinations[agent] / name
                        installer._check_path(target)
                        key = installer._key(target)
                        previous = installer.manifest["entries"].get(key)
                        if only_installed and not previous:
                            continue
                        pinned = installer.manifest.get("skill_pins", {}).get(key, False)
                        current = tree_files(target) if target.is_dir() else None
                        incoming = (
                            tree_files(snapshot / "skills" / name)
                            if operation in {"install", "update"}
                            else None
                        )
                        reason = None
                        prior_origin = installer.manifest.get("custom_skills", {}).get(key)
                        if (
                            previous
                            and operation in {"install", "update"}
                            and (prior_origin != (str(origin) if custom else None))
                            and not (
                                prior_origin == UNVERIFIED_SOURCE
                                and operation == "install"
                                and incoming == current
                            )
                        ):
                            reason = (
                                "이전 출처가 불분명합니다. 같은 내용의 원본에서 설치하세요."
                                if prior_origin == UNVERIFIED_SOURCE
                                else "다른 출처에서 관리하는 스킬"
                            )
                        elif target.exists() and previous is None:
                            reason = "다른 도구 또는 프로젝트가 소유한 스킬"
                        elif previous and current != previous.get("files"):
                            reason = "직접 수정되었거나 파일이 누락된 스킬"
                        elif operation == "update" and previous is None:
                            reason = "아직 설치되지 않은 스킬"
                        elif operation in {"remove", "pin", "unpin"} and previous is None:
                            reason = "관리 중인 설치가 없음"
                        elif operation in {"install", "update"} and pinned and current != incoming:
                            reason = "프로젝트 또는 사용자가 버전을 고정한 스킬"
                        action = (
                            "blocked"
                            if reason
                            else "unchanged"
                            if operation in {"install", "update"} and current == incoming
                            else operation
                        )
                        actions.append(
                            {
                                "agent": agent,
                                "name": name,
                                "path": str(target),
                                "key": key,
                                "action": action,
                                "reason": reason,
                                "pinned": pinned,
                                "incoming": incoming,
                                "current": current,
                                "file_changes": sum(
                                    (current or {}).get(k) != (incoming or {}).get(k)
                                    for k in set(current or {}) | set(incoming or {})
                                )
                                if operation in {"install", "remove", "update"}
                                else 0,
                                "source_digest": digest(
                                    json.dumps(incoming, sort_keys=True).encode()
                                ),
                            }
                        )
                if not actions:
                    raise RpcError(-32602, "선택한 에이전트에 관리 중인 스킬이 없습니다.")
                plan = {
                    "id": identity,
                    "session": session,
                    "scope": self.hub.profile_id,
                    "registration": self.hub.registration,
                    "expires_at": time.time() + 900,
                    "operation": operation,
                    "source": str(origin),
                    "download": download,
                    "custom_source": custom,
                    "snapshot": str(snapshot),
                    "manifest_digest": digest(installer.original_manifest),
                    "version": version,
                    "actions": actions,
                    "status": "planned",
                }
                atomic_json(directory / "plan.json", plan)
                committed = True
                return self.public(plan)
            except (InstallError, OSError, ValueError) as exc:
                raise RpcError(
                    -32602, "스킬 계획을 만들 수 없습니다. 출처·경로·소유권을 확인하세요."
                ) from exc
            finally:
                if not committed and directory is not None and not directory.is_symlink():
                    shutil.rmtree(directory, ignore_errors=True)

    @staticmethod
    def public(plan):
        return {
            k: v
            for k, v in plan.items()
            if k not in {"snapshot", "manifest_digest", "registration", "session"}
        } | {
            "actions": [
                {k: v for k, v in action.items() if k not in {"incoming", "current", "key"}}
                for action in plan["actions"]
            ]
        }

    def _reviewed(self, identity, session):
        if not isinstance(identity, str) or not re.fullmatch(r"[a-f0-9]{40}", identity):
            raise RpcError(-32602, "설치 계획 ID가 올바르지 않습니다.")
        self._collect_plans()
        directory = self.directory / "plans" / identity
        path = directory / "plan.json"
        if path.is_symlink() or directory.is_symlink() or not path.is_file():
            raise RpcError(-32602, "설치 계획을 찾을 수 없습니다.")
        plan = json.loads(path.read_text(encoding="utf-8"))
        if (
            plan.get("id") != identity
            or plan.get("snapshot") != str(directory / "source")
            or plan["scope"] != self.hub.profile_id
            or plan.get("registration") != self.hub.registration
            or plan.get("session") != session
            or not plan.get("actions")
            or plan["expires_at"] < time.time()
            or plan["status"] != "planned"
        ):
            raise RpcError(-32602, "설치 계획의 범위·유효 기간·상태를 확인하세요.")
        self.hub.ensure_registered()
        return plan, path

    def review(self, identity, session):
        with self.lock:
            plan, _ = self._reviewed(identity, session)
            if any(a["action"] == "blocked" for a in plan["actions"]):
                raise RpcError(-32602, "보호할 파일이 있어 이 계획을 적용할 수 없습니다.")
            return self.public(plan), digest(json.dumps(plan, sort_keys=True).encode())

    def apply(self, identity, *, session=None, revision=None):
        with self.hub.projects.lock, self.lock:
            execution.allowed(self.hub.state_dir)
            plan, path = self._reviewed(identity, session)
            directory = path.parent
            if session and revision != digest(json.dumps(plan, sort_keys=True).encode()):
                raise RpcError(-32043, "승인할 때 본 계획이 달라졌습니다. 다시 확인하세요.")
            if (
                plan["operation"] in {"install", "update"}
                and not {a["name"] for a in plan["actions"]} <= self._available()
            ):
                raise RpcError(-32602, "허용된 공용 스킬이 바뀌었습니다. 계획을 다시 만드세요.")
            if any(a["action"] == "blocked" for a in plan["actions"]):
                raise RpcError(
                    -32602, "보호할 파일이 있어 적용하지 않았습니다. 대상과 충돌을 확인하세요."
                )
            try:
                installer = self._installer(Path(plan["snapshot"]))
                if digest(installer.original_manifest) != plan["manifest_digest"]:
                    raise RpcError(-32602, "설치 상태가 바뀌었습니다. 계획을 다시 만드세요.")
                if plan["operation"] in {"install", "update"} and (
                    plan.get("custom_source") != self._custom_source(installer)
                    or plan["source"] != str(self._source(installer))
                ):
                    raise RpcError(-32602, "공용 스킬 출처가 바뀌었습니다. 다시 확인하세요.")
                pins = installer.manifest.setdefault("skill_pins", {})
                versions = installer.manifest.setdefault("skill_versions", {})
                for action in plan["actions"]:
                    target = Path(action["path"])
                    installer._check_path(target)
                    current = tree_files(target) if target.is_dir() else None
                    if current != action["current"]:
                        raise RpcError(-32602, "대상 파일이 계획 이후 변경되었습니다.")
                    source = Path(plan["snapshot"]) / "skills" / action["name"]
                    if action["incoming"] is not None and tree_files(source) != action["incoming"]:
                        raise RpcError(-32602, "출처 스냅샷이 계획 이후 변경되었습니다.")
                    key = action["key"]
                    if not self.hub.project and plan["operation"] in {"install", "remove"}:
                        if plan["operation"] == "install":
                            installer.record_native_agent(action["agent"], names=[action["name"]])
                        installer.manifest.setdefault("skill_overrides", {})[key] = (
                            plan["operation"] == "install"
                        )
                    if plan["operation"] in {"install", "update"}:
                        if plan.get("custom_source"):
                            installer.manifest.setdefault("custom_skills", {})[key] = plan["source"]
                        else:
                            installer.manifest.get("custom_skills", {}).pop(key, None)
                    if action["action"] in {"install", "update"}:
                        staged = installer._stage(target, source, "tree")
                        if staged["files"] != action["incoming"]:
                            raise RpcError(-32602, "승인한 파일과 적용할 파일이 다릅니다.")
                        pins[key] = pins.get(key, bool(self.hub.project))
                        versions[key] = {
                            "version": plan["version"],
                            "digest": action["source_digest"],
                        }
                    elif action["action"] == "unchanged" and not pins.get(key):
                        versions[key] = {
                            "version": plan["version"],
                            "digest": action["source_digest"],
                        }
                    elif action["action"] == "remove":
                        installer.stage_removal(target)
                        pins.pop(key, None)
                        versions.pop(key, None)
                    elif action["action"] in {"pin", "unpin"}:
                        pins[key] = action["action"] == "pin"
                # _apply owns the existing installer lock, backup and rollback.
                # Remember the trusted origin rather than the temporary snapshot.
                installer.source = Path(plan["source"]).parent
                if self.hub.project:
                    keys = {
                        key
                        for key, entry in installer.manifest["entries"].items()
                        if entry["kind"] == "tree"
                    }
                    for action in plan["actions"]:
                        if action["action"] in {"install", "update"}:
                            keys.add(action["key"])
                        elif action["action"] == "remove":
                            keys.discard(action["key"])
                    lock = {
                        "schema": 1,
                        "skills": [
                            {"path": key, **versions.get(key, {}), "pinned": pins.get(key, False)}
                            for key in sorted(keys)
                        ],
                    }
                    installer._stage(
                        Path(self.hub.project["root"]) / "joongi-skills.lock.json",
                        (json.dumps(lock, ensure_ascii=False, indent=2) + "\n").encode(),
                        "file",
                    )
                execution.allowed(self.hub.state_dir)
                installer._apply(
                    record_source=not plan.get("custom_source")
                    and not installer.manifest.get("source")
                )
                plan["status"] = "applied"
                atomic_json(path, plan)
                shutil.rmtree(directory, ignore_errors=True)
                return self.public(plan)
            except RollbackError as exc:
                raise RpcError(-32602, exc.notice) from exc
            except (InstallError, OSError, ValueError) as exc:
                raise RpcError(
                    -32602, "설치를 완료하지 못했습니다. 설치 상태와 대상 파일을 확인하세요."
                ) from exc
