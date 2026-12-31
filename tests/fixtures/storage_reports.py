"""Use the real storage response contract for the browser, with synthetic measurements."""

import json
import tempfile
import time
from pathlib import Path
from unittest.mock import Mock, patch

from joongi_hub import workspace_build_cache, workspace_retention, workspace_storage
from joongi_hub.service import Hub
from tests.test_workspace_storage import probe

GIB = 1024**3


def previews(directory):
    hub = Hub(directory / "skills", directory / "state")
    try:
        folder = directory / "project"
        folder.mkdir()
        project = hub.projects.put({"id": "demo", "root": str(folder)})
        ws = hub.workspace
        socket = str(directory / "no-socket")
        maintenance = {"builder": "joongi-test", "docker_socket": socket, "cache_mib": 2048}
        preset = {
            "kind": "job",
            "backend": "compose",
            "seconds": 600,
            "disk_mib": 24576,
            "docker_socket": socket,
            "components": {"app": {"image": "fixture:v1"}},
        }
        ws.configure(project, {"presets": {"load-test": preset}})
        with ws.db() as db:
            ws.save(db, "policy", {**workspace_storage.DEFAULTS, "maintenance": maintenance})
        builder = {
            "identity": "fixture-only",
            "entries": [
                {
                    "id": "a" * 25,
                    "size_bytes": GIB,
                    "last_used": int(time.time()) - 864000,
                    "uses": 1,
                    "token": "fixture",
                }
            ],
            "used_bytes": 3 * GIB,
            "excluded": {"in_use": 2, "shared": 1, "recent": 3, "unknown": 1, "linked": 1},
        }
        result = {}
        with (
            patch.object(workspace_retention, "Runtime", return_value=Mock(spec=[])),
            patch.object(workspace_build_cache, "scan", return_value=builder),
            patch.object(workspace_storage, "project_disk_available", return_value=40960),
            patch.object(workspace_storage.workspace_disks, "probe") as measure,
        ):

            def view(**kw):
                return workspace_storage.inspect(ws, project, kw)

            measure.side_effect = lambda *_: probe(28)
            result["current"] = workspace_storage.inspect(ws, None, {})
            result["cleanup"] = workspace_storage.inspect(
                ws, None, {"cleanup": True, "goal_mib": 1024}
            )
            for scenario in workspace_storage.SCENARIOS:
                sample = (
                    {} if scenario == "existing" else {"sample_count": 100000, "sample_mib": 160}
                )
                result[scenario] = view(
                    scenario=scenario,
                    count=10000000,
                    peak_extra_mib=6144,
                    safety_mib=2048,
                    **sample,
                )
            measure.side_effect = lambda *_: probe(40, host=20, vhd=None)
            result["preset"] = view(preset="load-test")
            measure.side_effect = OSError
            result["direct"] = view(requested_mib=1024)
        return result
    finally:
        hub.close()


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as tmp:
        print(json.dumps(previews(Path(tmp).resolve())))
