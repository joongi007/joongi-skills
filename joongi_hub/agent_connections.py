"""Reviewed MCP registration changes with installer ownership and rollback."""

import hashlib
import json
import os
import re
import secrets
import sys
import time
from pathlib import Path

from joongi_hub.connections import configuration
from joongi_hub.errors import RpcError
from joongi_hub.storage import atomic_json


class AgentConnections:
    def __init__(self, hub):
        self.hub = hub
        self.home = Path(os.environ.get("JOONGI_HUB_MANAGED_HOME") or Path.home()).resolve()
        self.directory = hub.state_dir / "connection-plans"

    def installer(self):
        from scripts.install_manager import Installer

        project = self.hub.ensure_registered()
        manager = Installer(
            Path(project["root"]) if project else self.home,
            self.hub.root_hub.common_skills.directory.parent,
            state_dir=self.hub.projects.installation_directory(project)
            / "managed-installations/connections"
            if project
            else None,
        )
        if project:
            manager.project_scope = True
        manager.connection = configuration(self.hub.root_hub, self.hub.profile_id)
        return manager

    def _collect_expired(self):
        if self.directory.is_symlink():
            raise RpcError(-32602, "에이전트 연결 계획 경로를 확인하세요.")
        for path in self.directory.glob("*.json"):
            if path.is_symlink() or not re.fullmatch(r"[a-f0-9]{40}", path.stem):
                continue
            try:
                plan = json.loads(path.read_bytes())
                if (
                    plan.get("id") == path.stem
                    and plan.get("scope") == self.hub.profile_id
                    and plan["expires_at"] <= time.time()
                ):
                    path.unlink(missing_ok=True)
            except (ValueError, KeyError, TypeError, AttributeError, OSError):
                continue

    def plan(self, agents):
        from scripts.install_manager import AGENTS, InstallError

        if (
            not isinstance(agents, list)
            or not agents
            or not all(isinstance(a, str) and a in AGENTS for a in agents)
            or len(set(agents)) != len(agents)
        ):
            raise RpcError(-32602, "등록할 에이전트를 선택하세요.")
        try:
            self._collect_expired()
            manager = self.installer()
            for agent in agents:
                manager._config(agent, Path(sys.executable))
            identity = secrets.token_hex(20)
            plan = {
                "id": identity,
                "scope": self.hub.profile_id,
                "registration": self.hub.registration,
                "expires_at": time.time() + 900,
                "settings": self.hub.connection_settings.get(),
                "agents": agents,
                "manifest": hashlib.sha256(manager.original_manifest or b"").hexdigest(),
                "baselines": {
                    str(p): hashlib.sha256(v or b"").hexdigest()
                    for p, v in manager.config_baselines.items()
                },
                "paths": [str(p) for p, _, _ in manager.operations],
                "status": "planned",
            }
            atomic_json(self.directory / (identity + ".json"), plan)
            return self.public(plan)
        except (InstallError, OSError, ValueError) as exc:
            raise RpcError(
                -32602, "기존 또는 수정된 MCP 설정을 보호했습니다. 연결 설정을 확인하세요."
            ) from exc

    @staticmethod
    def public(plan):
        return {
            key: plan[key] for key in ("id", "scope", "expires_at", "agents", "status", "paths")
        }

    def apply(self, identity):
        from scripts.install_manager import InstallError, RollbackError

        if not isinstance(identity, str) or not re.fullmatch(r"[a-f0-9]{40}", identity):
            raise RpcError(-32602, "연결 계획 ID를 확인하세요.")
        path = self.directory / (identity + ".json")
        if self.directory.is_symlink() or path.is_symlink() or not path.is_file():
            raise RpcError(-32602, "연결 계획을 찾을 수 없습니다.")
        plan = json.loads(path.read_text(encoding="utf-8"))
        if (
            plan.get("id") != identity
            or plan["status"] != "planned"
            or plan["scope"] != self.hub.profile_id
            or plan.get("registration") != self.hub.registration
            or plan["expires_at"] < time.time()
            or plan["settings"] != self.hub.connection_settings.get()
        ):
            raise RpcError(-32602, "연결 계획이 만료되었거나 설정이 바뀌었습니다. 다시 확인하세요.")
        try:
            manager = self.installer()
            if hashlib.sha256(manager.original_manifest or b"").hexdigest() != plan["manifest"]:
                raise RpcError(-32602, "등록 상태가 바뀌었습니다. 계획을 다시 만드세요.")
            for agent in plan["agents"]:
                manager._config(agent, Path(sys.executable))
            current = {
                str(p): hashlib.sha256(v or b"").hexdigest()
                for p, v in manager.config_baselines.items()
            }
            if current != plan["baselines"]:
                raise RpcError(-32602, "에이전트 설정이 계획 이후 바뀌었습니다.")
            previous = set(manager.manifest.get("agents", []))
            if not self.hub.project:
                for agent in set(plan["agents"]) - previous:
                    if not manager._has_native_copies(agent):
                        manager.manifest.setdefault("agent_selection", {}).setdefault(
                            agent, {"mode": "connection"}
                        )
            manager.manifest["agents"] = sorted(previous | set(plan["agents"]))
            for agent in plan["agents"]:
                manager.manifest.get("skipped_agents", {}).pop(agent, None)
            self.hub.ensure_registered()
            manager._apply(record_source=False)
            plan["status"] = "applied"
            path.unlink(missing_ok=True)
            return self.public(plan)
        except RollbackError as exc:
            raise RpcError(-32602, exc.notice) from exc
        except (InstallError, OSError, ValueError) as exc:
            raise RpcError(
                -32602, "연결 등록을 완료하지 못했습니다. 현재 설정과 등록 상태를 확인하세요."
            ) from exc
