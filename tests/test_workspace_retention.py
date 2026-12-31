"""Owner, scheduler and recovery contracts using temporary SQLite and mock commands."""

import json
import subprocess
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from pathlib import Path, PurePosixPath
from threading import Event
from types import SimpleNamespace
from unittest.mock import Mock, patch

from joongi_hub import workspace_build_cache as cache
from joongi_hub import workspace_retention as retention
from joongi_hub import workspace_settings as settings
from joongi_hub.errors import RpcError
from joongi_hub.workspace import Workspace, get_policy
from tests import test_workspace_build_cache as fixtures

scan_records = cache.scan
remove_record = cache.remove
MIB = 1024**2
CONFIG = {"builder": fixtures.BUILDER, "docker_socket": fixtures.SOCKET, "cache_mib": 512}


def entries(*sizes):
    return [
        {
            "id": f"{i:025d}",
            "size_bytes": size,
            "last_used": 1740000000 + i,
            "uses": 1,
            "token": f"opaque-{i}",
        }
        for i, size in enumerate(sizes)
    ]


def disk(when, *, free=42, device="private-id"):
    return {
        "platform": "wsl",
        "sampled_at": when,
        "devices": [{"id": device, "free_mib": free, "roles": ["wsl_host"]}],
    }


class Retention(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        root = stack.enter_context(tempfile.TemporaryDirectory())
        self.ws = Workspace.__new__(Workspace)
        self.ws.directory = Path(root) / "workspace"
        self.ws.path = self.ws.directory / "jobs.sqlite3"
        self.now = fixtures.NOW
        clock = SimpleNamespace(time=lambda: self.now)
        for module in (retention, settings, cache, retention.disk):
            stack.enter_context(patch.object(module, "time", clock))
        stack.enter_context(patch("joongi_hub.workspace_inputs.sweep"))
        stack.enter_context(patch("joongi_hub.workspace_wakeup.notify"))
        self.runtime = Mock()
        self.runtime.command.side_effect = AssertionError("Unexpected external command")
        stack.enter_context(patch.object(retention, "Runtime", return_value=self.runtime))
        self.probe = stack.enter_context(
            patch.object(retention.workspace_disks, "probe", side_effect=lambda *_: disk(self.now))
        )
        # The simulated BuildKit daemon always uses a Linux socket path.
        with patch("joongi_hub.workspace.Path", PurePosixPath):
            self.policy = get_policy({"maintenance": CONFIG})
        self.save("policy", self.policy)
        self.snapshot = {
            "identity": "private-builder-id",
            "entries": entries(MIB, MIB),
            "used_bytes": 8192 * MIB,
            "excluded": {},
        }
        self.issued = []
        self.scan = stack.enter_context(patch.object(cache, "scan", return_value=self.snapshot))
        self.remove = stack.enter_context(patch.object(cache, "remove", side_effect=self.prune))

    def prune(self, runtime, config, identity, entry, *, authorize):
        self.assertEqual(identity, "private-builder-id")
        self.assertEqual(config, CONFIG)
        if not authorize(self.snapshot, entry):
            return False
        self.issued.append(entry["id"])
        return True

    def read(self, key):
        with self.ws.db(write=False) as db:
            return self.ws.setting(db, key)

    def save(self, key, value):
        with self.ws.db() as db:
            self.ws.save(db, key, value)

    def owner(self, decision, **kwargs):
        return settings.owner(self.ws, None, {"decision": decision, **kwargs})

    def view(self, goal=2):
        return retention.preview(self.ws, None, goal)

    def target(self, goal=2):
        return {"goal_mib": goal, "revision": self.view(goal)["revision"]}

    def enable(self, goal=2):
        return self.owner("enable_cleanup", dedicated=True, **self.target(goal))

    def auto(self):
        return retention.execute(self.ws, self.runtime)

    def propose(self, target=None):
        return settings.request(self.ws, None, {"cleanup": target or self.target()})

    def apply(self, proposal):
        return self.owner("apply_cleanup", dedicated=True, id=proposal["proposal_id"])

    def test_preview_read_only_owner_scope_and_minimal_public_data(self):
        with patch.object(self.ws, "save", side_effect=AssertionError):
            report = self.view()
            self.assertEqual(report["state"], "preview")
            self.assertEqual(report["expires"], self.now + 900)
            self.assertEqual(report["estimated_bytes"], 2 * MIB)
            self.assertEqual(len(report["candidates"]), 2)
            candidate = report["candidates"][0]
            self.assertEqual(candidate["owner"], "dedicated_builder_unconfirmed")
            self.assertFalse(candidate["dedicated_confirmed"])
            self.assertIsNone(candidate["regenerable"])
            self.assertEqual(report["execution"], "not_started")
            self.assertFalse(report["auto_enabled"])
            for value in ("opaque-0", "private-builder-id", fixtures.SOCKET, fixtures.BUILDER):
                self.assertNotIn(value, json.dumps(report))
            self.assertEqual(
                set(report["excluded"]),
                {
                    "images",
                    "database_volumes",
                    "personal_files",
                    "hub_state",
                },
            )
            self.assertEqual(
                retention.preview(self.ws, {"id": "fixture"}, 1)["state"], "owner_scope_required"
            )
        self.assertEqual(self.auto()["state"], "skipped")
        self.assertEqual(self.scan.call_count, 1)
        self.probe.assert_not_called()
        self.remove.assert_not_called()

    def test_goal_and_floor_exclude_oversized_records_even_first_or_last(self):
        self.snapshot["entries"] = entries(6 * MIB, MIB + 1, MIB - 1, 2, 1)
        view = self.view(1)
        self.assertEqual([c["bytes"] for c in view["candidates"]], [MIB - 1, 1])
        self.snapshot["used_bytes"] = 512 * MIB + 2
        self.assertEqual([c["bytes"] for c in self.view()["candidates"]], [2])
        self.snapshot["used_bytes"] = 512 * MIB
        self.assertFalse(self.view()["candidates"])
        with self.assertRaises(RpcError):
            self.enable()
        self.assertIsNone(self.read("cache_auto"))

    def test_auto_caps_follow_owner_goal_count_and_bytes_each_run(self):
        self.snapshot["entries"] = entries(MIB - 4)
        limits = self.enable(1)["auto_limits"]
        self.assertEqual(limits, {"goal_mib": 1, "max_records": 1, "max_bytes": MIB - 4})
        self.snapshot["entries"] = entries(MIB, *([MIB // 4] * 8))
        self.assertEqual(self.view(1024)["auto_limits"], limits)
        report = self.auto()
        self.assertEqual(report["goal_mib"], 1)
        self.assertEqual(report["removed_record_bytes"], MIB // 4)
        self.assertEqual(report["removed"], 1)
        self.assertEqual(self.issued, [f"{1:025d}"])
        self.assertEqual(report["observed"], [{"roles": ["wsl_host"], "free_change_mib": 0}])
        self.assertEqual(self.auto()["state"], "skipped")
        self.assertEqual(self.remove.call_count, 1)
        self.now += 3601
        self.snapshot["entries"] = entries(MIB, 2 * MIB)
        self.assertEqual(self.auto()["state"], "skipped")
        self.assertEqual(self.remove.call_count, 1)
        self.assertTrue(self.view()["auto_enabled"])

    def test_batch_size_and_record_totals_never_exceed_preview(self):
        self.snapshot["entries"] = entries(*([MIB] * 12))
        self.assertEqual(len(self.view(2048)["candidates"]), 8)
        self.enable(2048)
        self.snapshot["entries"] = entries(4 * MIB, 5 * MIB, 4 * MIB, MIB)
        report = self.auto()
        self.assertEqual(report["removed"], 2)
        self.assertEqual(report["removed_record_bytes"], 8 * MIB)

    def test_expired_future_replayed_or_modified_previews_refused(self):
        target = self.target()
        self.now -= 1
        with self.assertRaises(RpcError):
            self.propose(target)
        self.assertEqual(self.scan.call_count, 1)
        self.now += 1
        for changed in (
            {**target, "goal_mib": 3},
            {**target, "revision": "a" * 64},
            {**target, "revision": None},
            {**target, "goal_mib": False},
        ):
            with self.subTest(changed=changed), self.assertRaises(RpcError):
                self.owner("enable_cleanup", dedicated=True, **changed)
        self.scan.reset_mock()
        self.now += 900
        with self.assertRaises(RpcError):
            self.propose(target)
        with self.assertRaises(RpcError):
            self.owner("enable_cleanup", dedicated=True, **target)
        self.scan.assert_not_called()
        fresh = self.target()
        self.assertNotEqual(target, fresh)
        self.owner("enable_cleanup", dedicated=True, **fresh)
        self.owner("disable_cleanup")
        with self.assertRaises(RpcError):
            self.owner("enable_cleanup", dedicated=True, **fresh)
        self.assertIsNone(self.read("cache_auto"))

    def test_approval_never_extends_preview_expiry(self):
        target = self.target()
        self.now += 899
        proposal = self.propose(target)
        self.assertEqual(proposal["expires"], self.now + 1)
        self.now += 1
        with self.assertRaises(RpcError):
            self.apply(proposal)
        self.assertFalse(self.remove.called)
        new_proposal = self.propose()
        self.assertNotEqual(new_proposal["proposal_id"], proposal["proposal_id"])
        self.assertEqual(self.apply(new_proposal)["state"], "completed")

    def test_pending_review_blocks_auto_and_only_owner_can_apply_once(self):
        self.enable()
        proposal = self.propose()
        self.assertIsNone(self.read("cache_auto"))
        self.assertEqual(self.auto()["state"], "skipped")
        self.assertFalse(self.remove.called)
        for invalid in (
            {"decision": "apply_cleanup", "id": proposal["proposal_id"]},
            {"decision": "apply_cleanup", "id": "changed", "dedicated": True},
            {"decision": "apply_cleanup", "id": proposal["proposal_id"], "dedicated": 1},
            {"decision": "unknown", "id": proposal["proposal_id"], "dedicated": True},
        ):
            with self.subTest(invalid=invalid), self.assertRaises(RpcError):
                retention.owner(self.ws, None, invalid)
        with self.assertRaises(RpcError):
            retention.owner(self.ws, {"id": "fixture"}, {"decision": "disable_cleanup"})
        with self.assertRaises(RpcError):
            settings.request(self.ws, None, {"decision": "apply_cleanup"})
        outcome = self.apply(proposal)
        self.assertEqual(outcome["removed"], 2)
        self.assertEqual(outcome["state"], "completed")
        self.assertEqual(outcome["observed"][0]["free_change_mib"], 0)
        self.assertNotIn("private-id", json.dumps(outcome))
        self.assertEqual(self.read(retention.REVIEW)["outcome"], outcome)
        with self.assertRaises(RpcError):
            self.apply(proposal)
        self.assertEqual(self.remove.call_count, 2)
        self.assertIsNone(self.read("cache_auto"))

    def test_manual_rejection_withdrawal_or_expiry_never_reactivates_auto(self):
        for decision in ("reject", "withdraw", "expire"):
            with self.subTest(decision=decision):
                self.enable()
                target = self.target()
                proposal = self.propose(target)
                self.assertIsNone(self.read("cache_auto"))
                proposal_id = proposal["proposal_id"]
                with self.assertRaises(RpcError):
                    self.owner("enable_cleanup", dedicated=True, **target)
                if decision == "reject":
                    self.owner(
                        "reject", id=proposal_id, revision=self.read(retention.REVIEW)["revision"]
                    )
                elif decision == "withdraw":
                    settings.request(self.ws, None, {"withdraw": proposal_id})
                else:
                    self.now += 900
                status = settings.request(self.ws, None, {"proposal_id": proposal_id})
                self.assertEqual(
                    status["status"],
                    {"reject": "rejected", "withdraw": "withdrawn", "expire": "expired"}[decision],
                )
                with self.assertRaises(RpcError):
                    self.owner("enable_cleanup", dedicated=True, **target)
                self.assertEqual(self.auto()["state"], "skipped")
                self.assertIsNone(self.read("cache_auto"))
                self.remove.assert_not_called()

    def test_withdrawn_and_expired_status_matches_execution_after_policy_change(self):
        target = self.target()
        proposal = self.propose(target)
        settings.request(self.ws, None, {"withdraw": proposal["proposal_id"]})
        with self.assertRaises(RpcError):
            self.apply(proposal)
        self.enable()
        proposal = self.propose()
        pending = self.read(retention.REVIEW)
        updated = {**self.policy, "disk_reserve": 700}
        # Simulate a legacy writer that did not invalidate the stored proposal.
        with self.ws.db() as db:
            db.execute("UPDATE setting SET value=? WHERE key='policy'", (json.dumps(updated),))
        status = settings.request(self.ws, None, {"proposal_id": proposal["proposal_id"]})
        self.assertEqual(status["status"], "expired")
        with self.assertRaises(RpcError):
            self.apply(proposal)
        with self.assertRaises(RpcError):
            retention.execute(self.ws, self.runtime, proposal=pending)
        self.save("policy", self.policy)
        self.assertIsNone(self.read("cache_auto"))
        with self.assertRaises(RpcError):
            self.apply(proposal)
        with self.assertRaises(RpcError):
            self.propose(target)
        self.assertFalse(self.remove.called)

    def test_changed_candidate_or_builder_blocks_proposal(self):
        proposal = self.propose()
        self.snapshot["entries"][0]["token"] = "different"
        with self.assertRaises(RpcError):
            self.apply(proposal)
        self.assertEqual(self.read(retention.REVIEW)["status"], "expired")
        self.snapshot["entries"] = entries(MIB, MIB)
        replacement = self.propose()
        self.assertNotEqual(proposal["proposal_id"], replacement["proposal_id"])
        with self.assertRaises(RpcError):
            self.apply(proposal)
        self.assertEqual(self.read(retention.REVIEW)["status"], "pending")
        self.snapshot["identity"] = "other"
        with self.assertRaises(RpcError):
            self.apply(replacement)
        self.assertEqual(self.read(retention.REVIEW)["status"], "expired")
        self.assertEqual(self.propose()["status"], "pending")
        self.assertFalse(self.remove.called)

    def test_policy_change_during_scan_stops_preview_and_owner_enable(self):
        target = self.target()

        def changed(*args, **kwargs):
            self.save("policy", {**self.policy, "disk_reserve": 300})
            return self.snapshot

        self.scan.side_effect = changed
        report = self.view()
        self.assertNotIn("revision", report)
        self.assertFalse(report["candidates"])
        self.save("policy", self.policy)
        with self.assertRaises(RpcError):
            self.owner("enable_cleanup", dedicated=True, **target)
        self.assertIsNone(self.read("cache_auto"))
        self.remove.assert_not_called()

    def test_auto_revoked_on_changed_builder_or_unavailable_scan(self):
        self.enable()
        self.snapshot["identity"] = "other"
        self.assertEqual(self.auto()["state"], "unconfirmed")
        self.assertIsNone(self.read("cache_auto"))
        self.snapshot["identity"] = "private-builder-id"
        self.assertFalse(self.view()["auto_enabled"])
        self.now += 3601
        self.enable()
        self.scan.side_effect = subprocess.TimeoutExpired("fixture", 1)
        self.assertEqual(self.auto()["state"], "unconfirmed")
        self.assertIsNone(self.read("cache_auto"))
        self.assertFalse(self.remove.called)

    def test_legacy_unbounded_auth_never_issues_any_cleanup(self):
        self.save("cache_auto", {"policy": retention.fingerprint(CONFIG), "identity": "old"})
        self.assertEqual(self.auto()["state"], "skipped")
        self.assertFalse(self.scan.called)
        self.assertFalse(self.remove.called)

    def test_failed_manual_scan_also_revokes_existing_automatic_permission(self):
        for issue in ("timeout", "changed"):
            with self.subTest(issue=issue):
                self.enable()
                old_auth = self.read("cache_auto")
                proposal = self.propose()
                # Simulate a pending review left by a writer predating revocation on save.
                self.save("cache_auto", old_auth)
                if issue == "timeout":
                    self.scan.side_effect = subprocess.TimeoutExpired("fixture", 1)
                else:
                    self.snapshot["identity"] = "changed"
                with self.assertRaises(RpcError):
                    self.apply(proposal)
                self.assertEqual(self.read(retention.REVIEW)["status"], "expired")
                self.assertIsNone(self.read("cache_auto"))
                self.scan.side_effect = None
                self.snapshot["identity"] = "private-builder-id"
                self.assertEqual(self.auto()["state"], "skipped")
                self.remove.assert_not_called()

    def test_unknown_result_disables_auto_without_retry(self):
        self.enable()
        self.remove.side_effect = ValueError("synthetic failure")
        report = self.auto()
        self.assertEqual(report["state"], "unconfirmed")
        self.assertTrue(report["unconfirmed"])
        self.assertIsNone(self.read("cache_auto"))
        self.now += 3601
        self.assertEqual(self.auto()["state"], "skipped")
        self.assertEqual(self.read("maintenance"), report)
        self.assertEqual(self.remove.call_count, 1)

    def test_partial_failure_retains_only_confirmed_progress(self):
        def fail_next(*args, **kwargs):
            self.assertTrue(self.prune(*args, **kwargs))
            if len(self.issued) == 2:
                marker = self.read("cache_in_progress")
                self.assertTrue(marker["in_flight"])
                self.assertEqual(marker["removed"], 1)
                self.assertEqual(marker["removed_record_bytes"], MIB)
                raise subprocess.TimeoutExpired("fixture", 1)
            return True

        self.enable()
        self.remove.side_effect = fail_next
        report = self.auto()
        self.assertEqual(report["state"], "partial")
        self.assertEqual(report["removed"], 1)
        self.assertEqual(report["removed_record_bytes"], MIB)
        self.assertTrue(report["unconfirmed"])
        self.assertIsNone(self.read("cache_auto"))
        self.assertIsNone(self.read("cache_in_progress"))

    def test_recovery_records_partial_count_and_blocks_replay(self):
        self.enable()
        proposal = self.propose()

        def crash(*args, **kwargs):
            self.assertTrue(self.prune(*args, **kwargs))
            if len(self.issued) == 2:
                raise KeyboardInterrupt()
            return True

        self.remove.side_effect = crash
        with self.assertRaises(KeyboardInterrupt):
            self.apply(proposal)
        self.assertEqual(self.view()["state"], "cleaning")
        self.assertTrue(self.read("cache_in_progress")["in_flight"])
        with self.assertRaises(RpcError):
            self.auto()
        self.assertFalse(self.owner("recover_cleanup")["in_progress"])
        report = self.read("maintenance")
        self.assertEqual(report["state"], "interrupted")
        self.assertEqual(report["removed"], 1)
        self.assertEqual(report["removed_record_bytes"], MIB)
        self.assertTrue(report["unconfirmed"])
        self.assertIsNone(report["observed"])
        self.assertIsNone(self.read("cache_auto"))
        self.assertIsNone(self.read("cache_in_progress"))
        self.assertEqual(self.read(retention.REVIEW)["outcome"], report)
        with self.assertRaises(RpcError):
            self.apply(proposal)
        self.assertEqual(self.remove.call_count, 2)

    def test_recover_after_verified_record_before_disk_sample(self):
        self.enable()
        self.probe.side_effect = [disk(self.now), KeyboardInterrupt()]
        with self.assertRaises(KeyboardInterrupt):
            self.auto()
        self.assertFalse(self.read("cache_in_progress")["in_flight"])
        retention.recover(self.ws)
        report = self.read("maintenance")
        self.assertEqual(report["removed"], 1)
        self.assertFalse(report["unconfirmed"])
        self.assertIsNone(self.read("cache_auto"))
        self.assertEqual(self.remove.call_count, 1)

    def test_policy_change_and_expiry_checked_at_each_command(self):
        self.enable()

        def change(*args, **kwargs):
            if self.issued:
                self.save("policy", {**self.policy, "disk_reserve": 900})
            return self.prune(*args, **kwargs)

        self.remove.side_effect = change
        self.assertEqual(self.auto()["state"], "partial")
        self.assertEqual(len(self.issued), 1)
        self.assertIsNone(self.read("cache_auto"))
        self.issued.clear()
        proposal = self.propose()

        def expire(*args, **kwargs):
            if self.issued:
                self.now += 900
            return self.prune(*args, **kwargs)

        self.remove.side_effect = expire
        self.assertEqual(self.apply(proposal)["state"], "partial")
        self.assertEqual(len(self.issued), 1)

    def test_builder_identity_and_free_cache_floor_checked_at_each_command(self):
        changes: list[dict[str, object]] = [
            {"identity": "other"},
            {"used_bytes": 512 * MIB},
            {"entries": []},
        ]
        for update in changes:
            self.enable()

            def changed(runtime, config, identity, entry, *, authorize, update=update):
                return authorize({**self.snapshot, **update}, entry)

            self.remove.side_effect = changed
            self.assertEqual(self.auto()["state"], "skipped")
            self.assertIsNone(self.read("cache_auto"))
            self.now += 3601

    def test_live_activity_blocks_preview_and_prevents_dispatch(self):
        self.enable()
        with self.ws.db() as db:
            db.execute(
                "INSERT INTO jobs(id,profile,root,name,config,state,note,created) "
                "VALUES ('fake','demo','/fake','test','{}','running','',1)"
            )
        self.assertEqual(self.view()["state"], "active_jobs")
        self.assertEqual(self.auto()["state"], "skipped")
        self.assertFalse(self.remove.called)
        with self.ws.db() as db:
            db.execute("UPDATE jobs SET state='queued',note='disk_pressure'")

        def start(*args, **kwargs):
            with self.ws.db() as db:
                db.execute("UPDATE jobs SET state='starting',note=''")
            return self.prune(*args, **kwargs)

        self.remove.side_effect = start
        self.assertEqual(self.auto()["state"], "skipped")
        self.assertFalse(self.issued)

    def test_disable_reports_one_reserved_command_and_prevents_next(self):
        self.enable()
        reserved, resume = Event(), Event()

        def wait_before_issue(runtime, config, identity, entry, *, authorize):
            if not authorize(self.snapshot, entry):
                return False
            reserved.set()
            self.assertTrue(resume.wait(10))
            self.issued.append(entry["id"])
            return True

        self.remove.side_effect = wait_before_issue
        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(self.auto)
            try:
                self.assertTrue(reserved.wait(10))
                self.assertTrue(self.view()["in_flight"])
                self.assertTrue(self.owner("recover_cleanup")["in_progress"])
                with self.assertRaises(RpcError):
                    self.auto()
                disabled = self.owner("disable_cleanup")
                self.assertEqual(disabled["state"], "stopping")
                self.assertTrue(disabled["in_flight"])
                self.assertTrue(disabled["in_progress"])
                self.assertFalse(disabled["auto_enabled"])
                self.assertEqual(self.issued, [])
            finally:
                resume.set()
            result = future.result(timeout=10)
        self.assertEqual(result["state"], "partial")
        self.assertEqual(result["removed"], 1)
        self.assertEqual(len(self.issued), 1)
        self.assertEqual(self.remove.call_count, 1)
        self.assertIsNone(self.read("cache_auto"))
        self.assertFalse(self.owner("disable_cleanup")["in_progress"])

    def test_disable_before_authorization_cancels_all_outstanding_commands(self):
        self.enable()

        def disable(*args, **kwargs):
            reply = self.owner("disable_cleanup")
            self.assertEqual(reply["state"], "stopping")
            self.assertFalse(reply["in_flight"])
            return self.prune(*args, **kwargs)

        self.remove.side_effect = disable
        self.assertEqual(self.auto()["state"], "skipped")
        self.assertEqual(self.issued, [])

    def test_unknown_or_changed_device_never_converts_record_bytes_to_free_space(self):
        self.enable()
        self.probe.side_effect = [disk(self.now), disk(self.now, device="new-id", free=900)]
        result = self.auto()
        self.assertEqual(result["state"], "unconfirmed")
        self.assertIsNone(result["observed"])
        self.assertEqual(result["removed"], 1)
        self.assertIsNone(self.read("cache_auto"))
        self.now += 3601
        self.enable()
        self.probe.side_effect = OSError
        self.assertEqual(self.auto()["state"], "unconfirmed")
        self.assertEqual(self.remove.call_count, 1)

    def test_stale_and_future_samples_never_start_cleanup(self):
        for delta in (-retention.disk.MAX_AGE - 1, 1):
            with self.subTest(delta=delta):
                self.enable()
                self.probe.side_effect = [disk(self.now + delta)]
                self.assertEqual(self.auto()["state"], "unconfirmed")
                self.assertIsNone(self.read("cache_auto"))
                self.remove.assert_not_called()
                self.now += 3601

    def test_goal_met_reports_remaining_count_and_keeps_automatic_approval(self):
        self.enable()
        self.probe.side_effect = [disk(self.now), disk(self.now, free=44)]
        result = self.auto()
        self.assertEqual(result["state"], "completed")
        self.assertEqual(result["stop_reason"], "goal_met")
        self.assertEqual(result["removed"], 1)
        self.assertEqual(result["removed_record_bytes"], MIB)
        self.assertEqual(result["skipped"], 1)
        self.assertEqual(self.remove.call_count, 1)
        self.assertTrue(self.view()["auto_enabled"])

    def test_owner_to_buildctl_contract_with_real_adapters_and_fake_engine(self):
        engine = fixtures.Engine()
        self.runtime.command = engine.command
        self.scan.side_effect = scan_records
        self.remove.side_effect = remove_record
        with patch.object(cache, "_socket", return_value=(1, 2, 3, 4)):
            proposal = self.propose(self.target(64))
            self.assertFalse(engine.mutations())
            result = self.apply(proposal)
            self.assertEqual(result["state"], "completed")
            self.assertEqual(result["removed_record_bytes"], 64 * MIB)
            self.assertEqual(result["removed"], 1)
            self.assertEqual(result["observed"][0]["free_change_mib"], 0)
            self.assertEqual(len(engine.mutations()), 1)
            self.assertEqual([r["id"] for r in engine.rows], [fixtures.OTHER])
            self.assertFalse(self.view(64)["candidates"])
        for private in (fixtures.KEY, fixtures.DAEMON, fixtures.SOCKET, "private build details"):
            self.assertNotIn(private, json.dumps(proposal))
            self.assertNotIn(private, json.dumps(result))

    def test_all_rechecks_refuse_changed_container_before_first_exec(self):
        self.scan.side_effect = scan_records
        self.remove.side_effect = remove_record
        with patch.object(cache, "_socket", return_value=(1, 2, 3, 4)):
            for action in ("prepare", "enable", "apply", "automatic"):
                with self.subTest(action=action):
                    engine = fixtures.Engine()
                    self.runtime.command = engine.command
                    self.assertEqual(self.auto()["state"], "skipped")
                    self.assertEqual(engine.calls, [])
                    target = self.target(64)
                    if action == "apply":
                        proposal = self.propose(target)
                    elif action == "automatic":
                        self.owner("enable_cleanup", dedicated=True, **target)
                    engine.calls.clear()
                    engine.uid = "e" * 64
                    if action == "automatic":
                        self.assertEqual(self.auto()["state"], "unconfirmed")
                    else:
                        with self.assertRaises(RpcError):
                            if action == "apply":
                                self.apply(proposal)
                            elif action == "enable":
                                self.owner("enable_cleanup", dedicated=True, **target)
                            else:
                                self.propose(target)
                    self.assertTrue(engine.calls)
                    self.assertFalse(any(cmd[0] == "exec" for cmd in engine.calls))
                    self.assertIsNone(self.read("cache_auto"))
