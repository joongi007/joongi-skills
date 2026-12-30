"""Local queue evidence and notifications. No credentials, GPU or container engine."""

import json
import sqlite3
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from joongi_hub import compose_objects, workspace_metrics, workspace_queue, workspace_wakeup
from joongi_hub import workspace as hub
from joongi_hub.workspace_runtime import Runtime


class ObservationTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.ws = hub.Workspace(self.root)
        self.clock = 1000
        self.idle = 0
        self.observed = hub.get_policy({"observability": True})
        for mock in (
            patch("time.time", new=lambda: self.clock),
            patch.object(workspace_queue, "asleep", new=lambda: self.idle),
        ):
            mock.start()
            self.addCleanup(mock.stop)
        with self.ws.db() as db:
            self.ws.save(db, "policy", self.observed)

    def enqueue(self, identity="a", *, profile="project", kind="job"):
        config = {
            "kind": kind,
            "level": "quick",
            "seconds": 600,
            "backend": "compose",
            "disk_mib": 128,
            "components": {
                "app": {
                    "cpu_millicores": 200,
                    "memory_mib": 128,
                    "command": ["private-command"],
                    "env": {"OPTION": "private-value"},
                }
            },
        }
        with self.ws.db() as db:
            db.execute(
                "INSERT INTO jobs(id,profile,root,name,config,state,note,created) "
                "VALUES(?,?,?,'check',?,'queued','awaiting_worker',?)",
                (identity, profile, str(self.root / profile), json.dumps(config), self.clock),
            )

    def update(self, state, note="", *, identity="a", done=False):
        with self.ws.db() as db:
            db.execute(
                "UPDATE jobs SET state=?,note=?,started=CASE WHEN ?='starting' THEN ? "
                "WHEN ?='queued' THEN NULL ELSE started END,finished=? WHERE id=?",
                (state, note, state, self.clock, state, self.clock if done else None, identity),
            )

    def evidence(self, identity="a"):
        with self.ws.db(write=False) as db:
            return self.ws.setting(db, "queue:" + identity)

    def test_suspend_eligibility_retry_release_and_restart_use_distinct_clocks(self):
        self.enqueue()
        self.clock += 2
        self.update("queued", "paused_by_owner")
        self.clock += 5
        self.update("queued", "awaiting_dispatch")
        self.clock += 61
        self.idle += 60
        self.update("starting", "launching")
        self.clock += 1
        self.update("queued", "node_capacity")
        self.ws = hub.Workspace(self.root)
        self.clock += 5
        self.update("starting", "launching")
        self.clock += 1
        self.update("running")
        self.clock += 8
        self.update("cleaning")
        self.clock += 3
        self.update("cleaning", "cleanup_retry")
        self.assertNotIn("released", self.evidence())
        self.clock += 12
        self.idle += 10
        self.update("succeeded", done=True)
        log = workspace_queue.timeline(self.evidence())
        self.assertEqual(
            [log[k] for k in ("reserved", "ready", "terminal", "released")],
            [1074, 1075, 1083, 1098],
        )
        self.assertEqual(log["wait_seconds"], 14)
        self.assertEqual(log["elapsed_seconds"], 14)
        self.assertEqual(log["suspended_seconds"], 70)
        self.assertEqual(log["dispatch_delay_seconds"], 1)
        self.assertEqual(log["retries"], 1)
        self.assertEqual(
            [x[1] for x in log["changes"]],
            ["awaiting_worker", "paused_by_owner", "awaiting_dispatch", "node_capacity"],
        )
        self.assertNotIn("private", json.dumps(log))

    def test_rolled_back_transactions_and_disabled_observation_write_no_history(self):
        with self.assertRaises(sqlite3.IntegrityError), self.ws.db() as db:
            db.execute(
                "INSERT INTO jobs(id,profile,root,name,config,state,note,created) "
                "VALUES('a','p','r','n','{}','queued','awaiting_worker',0)"
            )
            db.execute("INSERT INTO jobs(id) VALUES ('a')")
        self.assertIsNone(self.evidence())
        with self.ws.db() as db:
            self.ws.save(db, "policy", hub.DEFAULTS)
        self.enqueue()
        self.update("queued", "memory_mib_budget")
        self.assertIsNone(self.evidence())
        with self.ws.db() as db:
            self.ws.save(db, "queue:a", {"overtakes": 3})
        self.update("cancelled", done=True)
        self.assertIsNone(self.evidence())

    def test_group_scope_expiry_bounded_reasons_and_history_cleanup(self):
        self.enqueue()
        for i in range(40):
            self.clock += 1
            self.update("queued", "cpu_millicores_budget" if i % 2 else "memory_mib_budget")
        self.update("queued", "private-detail:private-value")
        self.assertEqual(len(self.evidence()["changes"]), 32)
        self.assertNotIn("private", json.dumps(self.evidence()))
        self.update("starting")
        self.clock += 30
        self.update("succeeded", done=True)
        self.enqueue("b", kind="service")
        self.update("starting", identity="b")
        self.update("stopped", identity="b", done=True)
        self.enqueue("c", profile="foreign")
        self.update("cancelled", identity="c", done=True)
        self.enqueue("d")
        self.idle += 70
        self.clock += 70
        with self.ws.db() as db:
            self.assertTrue(
                hub.Workspace.queue_expired(
                    db.execute("SELECT * FROM jobs WHERE id='d'").fetchone(),
                    dict(self.observed, queue_seconds=60),
                )
            )
        self.update("failed", "queue_expired", identity="d", done=True)
        project = {"id": "project", "root": str(self.root / "project")}
        with self.ws.db() as db:
            result = workspace_queue.statistics(db, workspace_queue.past(db, project))
            self.assertNotIn("foreign", json.dumps(result))
            self.assertEqual(result["count"], 3)
            self.assertEqual(result["expired"], 1)
            self.assertEqual(result["wait_seconds"]["count"], 2)
            groups = {g["level"]: g["wait_seconds"]["mean"] for g in result["groups"]}
            self.assertEqual(groups, {"quick": 40, "service": 0})
            self.clock += 7 * 86400 + 1
            hub.prune_history(db)
            self.assertFalse(workspace_queue.past(db))
            self.assertFalse(
                db.execute("SELECT 1 FROM setting WHERE key LIKE 'queue:%'").fetchone()
            )

    def test_peak_and_oom_survive_sample_eviction(self):
        self.enqueue()
        self.update("starting")
        samples: dict = {}
        with patch.object(workspace_metrics, "WINDOW", 2):
            for t, memory in enumerate((120, 80, 30)):
                workspace_metrics.record(
                    samples,
                    {
                        "memory_mib": memory,
                        "time": self.clock + t,
                        "group": "job",
                        "oom": int(t == 0),
                    },
                )
        self.assertEqual(len(samples["points"]), 2)
        with self.ws.db() as db:
            self.ws.save(db, "stats:a", samples)
        self.clock += 10
        self.update("failed", done=True)
        self.assertEqual(self.evidence()["peak_memory_mib"], 120)
        self.assertTrue(self.evidence()["oom"])

    def test_oom_requires_explicit_runtime_evidence_for_an_owned_component(self):
        preset = {"kind": "job", "components": {"check": {}}}
        for flag in ("", "|oom"):
            state = {"preset": preset}
            with (
                patch.object(compose_objects, "objects", return_value={"check": "uid"}),
                patch.object(
                    compose_objects, "docker", return_value="uid|exited|137||start|end" + flag
                ),
            ):
                self.assertEqual(compose_objects.phase(None, state), "failed")
                self.assertEqual(bool(state.get("observed_oom")), bool(flag))
        for name, reason in (("check", "Error"), ("sidecar", "OOMKilled"), ("check", "OOMKilled")):
            state = {"preset": preset}
            unit = {"name": name, "lastState": {"terminated": {"exitCode": 137, "reason": reason}}}
            Runtime.observe_oom(state, [{"status": {"initContainerStatuses": [unit]}}])
            self.assertEqual(
                bool(state.get("observed_oom")), name == "check" and reason == "OOMKilled"
            )

    @unittest.skipUnless(sys.platform.startswith("linux"), "Linux and WSL abstract sockets")
    def test_committed_changes_wake_another_workspace_and_remove_listener_on_exit(self):
        worker = hub.Workspace(self.root)
        with workspace_wakeup.listener(worker, False) as pause:
            with self.ws.db(write=False) as db:
                self.assertTrue(self.ws.setting(db, "worker_wake"))
            for change in (self.enqueue, lambda: self.update("cancelled", done=True)):
                change()
                start = time.monotonic()
                pause(2)
                self.assertLess(time.monotonic() - start, 1)
        with self.ws.db(write=False) as db:
            self.assertIsNone(self.ws.setting(db, "worker_wake"))
        with workspace_wakeup.listener(worker, True) as once:
            self.assertIs(once, time.sleep)
