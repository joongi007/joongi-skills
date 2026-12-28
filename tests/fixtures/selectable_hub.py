"""Serve only temporary profiles. Worker state is simulated without launching containers."""

import json
import os
import signal
import sys
import time
from pathlib import Path
from unittest.mock import patch

from joongi_hub.local_auth import local_token, ui_url
from joongi_hub.server import HubServer
from joongi_hub.service import Hub
from tests.fixtures.credential_store import test_store
from tests.test_workload_steps import suite
from tests.test_workspace import sample


def prepare(hub, root):
    queue = hub.workspace
    queue.apply_policy({"parallel": 1, "per_project": 1, "observability": True, "routing": True})
    for name in ("storefront", "checkout"):
        folder = root / name
        folder.mkdir()
        project = hub.projects.put(
            {"id": name, "root": str(folder), "common_skills": ["team-guide"]}
        )
        preset = {
            "backend": "compose",
            "kind": "service",
            "components": {"web": {"image": "demo:local", "port": 8080, "host_port": 31421}},
        }
        queue.configure(project, {"presets": {"web": preset, "verify": suite()}})
        if name == "storefront":
            running = queue.submit(project, "web")
        else:
            revision = next(
                item["revision"]
                for item in queue.status(project)["presets"]
                if item["name"] == "verify"
            )
            waiting = queue.submit(project, "verify", revision=revision, request_id="fixture")
    with queue.db() as db:
        now = time.time()
        db.execute(
            "UPDATE jobs SET state='running',started=?,note='' WHERE id=?", (now, running["id"])
        )
        db.execute("UPDATE jobs SET note='concurrency_limit' WHERE id=?", (waiting["id"],))
        queue.save(db, "capacity", sample())
        queue.save(db, "check:" + running["id"], now)
        queue.save(
            db,
            "stats:" + running["id"],
            {"points": [{"cpu_millicores": 180, "memory_mib": 227, "time": now}]},
        )


def main(root, mode):
    os.environ["JOONGI_HUB_MANAGED_HOME"] = str(root / "home")
    (root / "home/.codex").mkdir(parents=True)
    (root / "sample").mkdir()
    with patch("joongi_hub.components.installed", return_value=(mode,)):
        hub = Hub(root / "empty", root / "state", credential_store_factory=test_store)
    if mode == "runtime":
        prepare(hub, root)
    panel = HubServer(("127.0.0.1", 0), hub)
    base = f"http://127.0.0.1:{panel.server_port}"
    print(
        json.dumps(
            {
                "url": base,
                "ui_url": ui_url(base, root / "state"),
                "token": local_token(hub.state_dir, "checkout") if mode == "runtime" else None,
                "root": str(root / "sample"),
            }
        ),
        flush=True,
    )
    signal.signal(signal.SIGTERM, signal.default_int_handler)
    try:
        panel.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        panel.server_close()
        hub.close()


if __name__ == "__main__":
    main(Path(sys.argv[1]), sys.argv[2])
