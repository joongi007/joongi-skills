"""Disposable browser fixture: own home/project, independent OAuth HTTP provider."""

import json
import os
import subprocess
import sys
import threading
from pathlib import Path

from joongi_hub.local_auth import local_token, ui_url
from joongi_hub.server import HubServer
from joongi_hub.service import Hub
from tests.fixtures.credential_store import test_store
from tests.fixtures.oauth_server import OAuthProvider

root = Path(sys.argv[1])
os.environ["JOONGI_HUB_MANAGED_HOME"] = str(root / "home")
(root / "home/.codex").mkdir(parents=True)
(root / "project").mkdir()
provider = OAuthProvider()
threading.Thread(target=provider.serve_forever, daemon=True).start()
hub = Hub(Path.cwd() / "skills", root / "state", credential_store_factory=test_store)
workspace = {}
if sys.argv[2:] == ["workspace"]:
    for project_name in ("api", "web"):
        directory = root / project_name
        (directory / "docs/wiki").mkdir(parents=True)
        subprocess.run(["git", "init", "-q", str(directory)], check=True)
        (directory / ".gitignore").write_text(".local/\n", encoding="utf-8")
        (directory / ".local/wiki").mkdir(parents=True)
        (directory / ".local/wiki/private.md").write_text("개인 메모", encoding="utf-8")
        (directory / ".env.example").write_text("BILLING_KEY=\n")
        project = hub.projects.put(
            {"id": project_name, "root": str(directory), "common_skills": ["usual-korean"]}
        )
        hub.workspace.configure(
            project,
            {
                "presets": {
                    "dev": {
                        "backend": "compose",
                        "kind": "service",
                        "components": {"web": {"image": "fixture:v1", "data": "/data"}},
                    },
                }
            },
        )
    (root / "api/docs/wiki/auth.md").write_text(
        "# 인증 계약\nAliases: oauth\n세션 만료 기준\n\n<strong>공유 본문</strong>\n",
        encoding="utf-8",
    )
    if os.environ.get("JOONGI_MONITOR_CAPTURE"):
        import time

        demo = hub.workspace.submit(hub.projects.get("api"), "dev")
        hub.workspace.stop(hub.projects.get("api"), demo["id"])
        with hub.workspace.db() as db:
            hub.workspace.save(
                db,
                "stats:" + demo["id"],
                {
                    "points": [
                        {"cpu_millicores": 90 + i * 5, "memory_mib": 190 + i * 4} for i in range(20)
                    ],
                    "peak": 266,
                    "last": {"time": time.time()},
                },
            )
    workspace["mcp_token"] = local_token(hub.state_dir, "web")
hub.register(
    {
        "id": "protected",
        "name": "인증 검증 서버",
        "transport": "http",
        "url": provider.resource,
        "auth": {"type": "oauth", "client_id": "registered-client"},
        "policy": {"allowed_tools": ["echo"]},
    }
)
if sys.argv[2:] == ["setup"]:
    from unittest.mock import patch

    project = root / "project" / "aurora"
    project.mkdir()
    (project / ".env.example").write_text("BILLING_API_KEY=\nSESSION_SECRET=\n", encoding="utf-8")
    (project / "main.py").write_text(
        "import os\nfrom pathlib import Path\n"
        "assert os.environ['BILLING_API_KEY']=='sample-only'\n"
        "assert len(os.environ['SESSION_SECRET'])>=32\n"
        "with Path('ran').open('a') as out: out.write('started\\n')\n",
        encoding="utf-8",
    )
    hub.secret_manager.manage(dict(action="enable", profile="global"))
    hub.secret_manager.manage(
        dict(
            action="save",
            profile="global",
            kind="api_key",
            alias="billing",
            mode="store",
            values={"key": "sample-only"},
        )
    )
    hub.project_setup.wait_seconds = 0
    with patch("joongi_hub.agent_panel.open_browser", return_value=True) as opened:
        hub.project_setup.call(
            {
                "action": "propose",
                "root": str(project),
                "intent": "run",
                "estimate": {"currency": "KRW", "per_call": 2.5, "calls": 60},
            },
            "stdio-fixture",
            True,
        )
        workspace["setup_url"] = opened.call_args.args[0]
    workspace["mcp_token"] = local_token(hub.state_dir, "global")
panel = HubServer(("127.0.0.1", 0), hub)
print(
    json.dumps(
        {
            "url": f"http://127.0.0.1:{panel.server_port}",
            "ui_url": ui_url(f"http://127.0.0.1:{panel.server_port}", root / "state"),
            "project": str(root / "project"),
            **workspace,
        }
    ),
    flush=True,
)
try:
    panel.serve_forever()
except KeyboardInterrupt:
    pass
finally:
    panel.server_close()
    hub.close()
    provider.shutdown()
    provider.server_close()
