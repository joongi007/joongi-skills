"""All capacity, WSL and benchmark data are synthetic. No resource creation or cache removal."""

import argparse
import json
import os
import tempfile
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from unittest.mock import Mock, patch

from joongi_hub import workspace as ws
from joongi_hub import workspace_disk_budget as budget
from joongi_hub import workspace_footprint, workspace_modules, workspace_settings, workspace_storage
from joongi_hub.errors import RpcError
from joongi_hub.kube_resources import AdmissionError
from joongi_hub.service import Hub
from joongi_hub.workspace_runtime import Runtime
from tests import test_hub
from tests.test_workspace import Backend, sample

G = 1024


def probe(free=60, *, host=None, guest_used=60, vhd=75, device="private-device-serial", when=None):
    data = {"id": device, "roles": ["hub"], "free_mib": free * G, "used_mib": guest_used * G}
    snapshot: dict = {
        "platform": "linux",
        "sampled_at": when if when is not None else time.time(),
        "devices": [data],
        "wsl_vhd_mib": None,
    }
    if host is not None:
        data["roles"].append("wsl_root")
        snapshot.update(platform="wsl", wsl_vhd_mib=None if vhd is None else vhd * G)
        snapshot["devices"].append(
            {"id": "host-secret", "roles": ["wsl_host"], "free_mib": host * G, "used_mib": 900 * G}
        )
    return snapshot


def measured(policy, *args, **kw):
    evidence = probe(*args, **kw)
    return sample(
        disk_mib=min(i["free_mib"] for i in evidence["devices"]),
        _disks=evidence,
        _disk_policy=budget.signature(policy),
    )


class StorageTransport(test_hub.HttpHubFixture):
    hub: Hub
    server: test_hub.HubServer

    def test_panel_rejects_a_submission_without_a_retry_identity(self):
        with patch.object(self.hub.workspace, "invoke", side_effect=AssertionError):
            status, _, response = self.request(
                "POST",
                "/api/v1/workspace/submit",
                {"preset": "daily", "revision": "a" * 64},
                {"X-Hub-Token": self.server.token},
            )
        self.assertEqual(status, 400)
        self.assertIn("request_id", str(response))

    def test_http_panel_and_mcp_return_the_same_boundary_without_admission(self):
        path = "/api/v1/workspace/storage"
        query = {"requested_mib": 3 * G}
        headers = {"X-Hub-Token": self.server.token}
        call = {
            "jsonrpc": "2.0",
            "id": 11,
            "method": "tools/call",
            "params": {
                "name": workspace_modules.CAPACITY,
                "arguments": {"storage": query},
                "_meta": {"io.modelcontextprotocol/protocolVersion": test_hub.MODERN},
            },
        }
        with (
            patch.object(ws.workspace_disks, "probe", return_value=probe(50, host=12)) as meter,
            patch.object(self.hub.workspace, "wake", side_effect=AssertionError),
        ):
            self.assertEqual(self.request("POST", path, query)[0], 403)
            self.assertEqual(self.request("POST", path, {"requested_mib": -1}, headers)[0], 400)
            status, _, panel_body = self.request("POST", path, query, headers)
            self.assertEqual(status, 200, panel_body)
            status, _, mcp_body = self.request("POST", "/mcp", call)
            self.assertEqual(status, 200, mcp_body)
            self.assertEqual(meter.call_count, 2)
        panel = json.loads(panel_body)
        routed = json.loads(json.loads(mcp_body)["result"]["content"][0]["text"])
        expected = {
            "state": "waiting",
            "boundary": "windows",
            "available_mib": 2 * G,
            "shortfall_mib": G,
            "execution": "not_started",
        }
        for payload in (panel, routed):
            self.assertEqual({k: payload[k] for k in expected}, expected)
            self.assertNotIn("private-device-serial", json.dumps(payload))
            self.assertNotIn("host-secret", json.dumps(payload))
        self.assertEqual(panel["measured_at"], routed["measured_at"])
        self.assertEqual(routed, workspace_storage.brief_report(panel))
        self.assertEqual(panel["protected_free_mib"], 10 * G)
        self.assertNotIn("workspace_state", routed)
        self.assertIn("workspace_state", panel)
        self.assertFalse(self.hub.workspace.path.exists())


class Estimate(unittest.TestCase):
    def test_ten_million_is_the_target_not_a_sample_size_or_a_result(self):
        same = {"count": 10_000_000, "peak_extra_mib": 6144, "safety_mib": 2048}
        scale = {"sample_count": 100_000, "sample_mib": 160}
        load = workspace_storage.estimate({"scenario": "load", **same, **scale})
        self.assertEqual(load["estimated_peak_mib"], 24192)
        self.assertEqual(load["requested_mib"], 24 * G)
        self.assertFalse(load["measured"])
        query = workspace_storage.estimate({"scenario": "existing", **same})
        self.assertEqual(query["requested_mib"], 8 * G)
        requests = workspace_storage.estimate({"scenario": "requests", **same, **scale})
        self.assertIn("요청률", requests["guidance"])
        self.assertNotEqual(load["guidance"], query["guidance"])
        for bad in (
            {"scenario": "existing", **same, **scale},
            {"scenario": "load", **same},
            {"requested_mib": True},
            {"requested_mib": -1},
            {"scenario": "requests", "count": 1},
            {"requested_mib": 10, "preset": "task"},
            {"scenario": "load", **same, **scale, "count": 0},
        ):
            with self.subTest(bad=bad), self.assertRaises(RpcError):
                workspace_storage.estimate(bad)

    def test_preset_retry_and_exact_fit_do_not_confuse_reservation_with_output(self):
        for strict in (False, True):
            preset = {"preset": "tiny"}
            if strict:
                preset["require_quota"] = True
            with self.assertRaises(RpcError) as context:
                workspace_storage.estimate({**preset, "requested_mib": 1})
            retry = json.dumps({"storage": preset}, separators=(",", ":"))
            self.assertIn(retry, str(context.exception))
        report = {
            "estimate": {"preset": "tiny"},
            "state": "available",
            "requested_mib": 128,
            "available_mib": 128,
        }
        preview = workspace_storage.brief_report(report)["preview"]
        self.assertIn("남는 예약 가능량은 0 MiB", preview)
        waiting = workspace_storage.brief_report(
            {**report, "state": "waiting", "available_mib": 64}
        )
        self.assertIn("제출 시 대기 예상", waiting["preview"])
        direct = workspace_storage.brief_report({**report, "estimate": {"requested_mib": 128}})
        self.assertIn("입력량만", direct["preview"])
        self.assertIn('"preset":"NAME"', direct["preview"])
        for state, available in (("unknown", None), ("waiting", 127), ("blocked", 1024)):
            preview = workspace_storage.brief_report(
                {**report, "state": state, "available_mib": available}
            )["preview"]
            self.assertNotIn("남는 예약 가능량", preview)

    def test_windows_and_guest_are_not_added_to_each_other(self):
        policy = ws.get_policy({})
        for free in (100, 105):
            state = workspace_storage.disk_report(
                policy, probe(free, host=12), [], [], requested=3 * G
            )
            self.assertEqual(state["available_mib"], 2 * G)
            self.assertEqual(state["shortfall_mib"], G)
            self.assertEqual(state["boundary"], "windows")
            self.assertIsNone(state["wsl"]["physical_reclaimed_mib"])
            focused = workspace_storage.brief_report(state)
            self.assertEqual(focused["devices"][-1]["free_mib"], 12 * G)
            self.assertIn("빼기 전", focused["device_note"])
            self.assertEqual(focused["available_mib"], 2 * G)
            self.assertNotIn("host-secret", json.dumps(state))
        for key in ("wsl_limit_mib", "wsl_vhd_limit_mib"):
            policy = ws.get_policy({key: (61 if key == "wsl_limit_mib" else 76) * G})
            state = workspace_storage.disk_report(
                policy, probe(100, host=30), [], [], requested=2 * G
            )
            self.assertEqual(state["shortfall_mib"], G)
            self.assertEqual(state["state"], "waiting")
            self.assertEqual(
                workspace_storage.disk_report(policy, probe(100), [], [])["available_mib"], 20 * G
            )
        for invalid in (
            probe(100, host=30, vhd=None),
            probe(when=time.time() + 600),
            probe(when=1),
        ):
            result = workspace_storage.disk_report(policy, invalid, [], [])
            self.assertEqual(result["state"], "unknown")
            self.assertIsNone(result["available_mib"])

    def test_global_view_uses_the_per_job_ceiling_without_charging_another_project(self):
        policy = ws.get_policy({"project_disk_mib": 8 * G})
        view = workspace_storage.disk_report(
            policy, probe(), [{"profile": "other"}], [{"disk_mib": 5 * G}], requested=12 * G
        )
        self.assertEqual(view["state"], "blocked")
        self.assertEqual(view["project_limit_mib"], 8 * G)
        self.assertEqual(view["available_mib"], 8 * G)
        self.assertEqual(view["shortfall_mib"], 4 * G)
        self.assertIn("project_scope", view)
        self.assertNotIn("project_reserved_mib", view)

    def test_unknown_is_not_zero_and_bad_config_fails(self):
        for key in (*budget.OPTIONS, "cache_preview"):
            with self.subTest(key=key), self.assertRaises(RpcError):
                ws.get_policy({key: "false"})
        for p in (
            {"maintenance": {"docker_socket": "/socket", "builder": "x"}},
            {"maintenance": {"docker_socket": "/socket", "builder": "joongi-dev", "cache_days": 0}},
        ):
            with self.assertRaises(RpcError):
                ws.get_policy(p)
        report = workspace_storage.disk_report(ws.get_policy({}), None, [], [])
        self.assertEqual(report["state"], "unknown")
        self.assertIsNone(report["available_mib"])


class Storage(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()
        self.hub = Hub(self.root / "skills", self.root / "state")
        self.addCleanup(self.hub.close)
        self.ws = self.hub.workspace
        self.projects = {}
        for name in ("one", "two"):
            path = self.root / name
            path.mkdir()
            self.projects[name] = self.hub.projects.put({"id": name, "root": str(path)})
        self.a = self.projects["one"]
        self.b = self.projects["two"]
        self.roots = {k: v["root"] for k, v in self.projects.items()}
        self.policy = ws.get_policy({})

    def configure(self, *names, amount=16, project=None, kind="job"):
        p = project or self.a
        config = {
            "backend": "compose",
            "kind": kind,
            "disk_mib": amount * G,
            "docker_socket": str(self.root / "no-socket"),
            "components": {"app": {"image": "demo:v1"}},
        }
        self.ws.configure(p, {"presets": {name: config for name in names}})
        return self.ws.status(p)["presets"][0]["revision"]

    def policy_update(self, **opts):
        self.policy = ws.get_policy({**self.policy, **opts})
        self.ws.apply_policy(self.policy)

    def preview(self, **args):
        return workspace_modules.invoke(
            self.ws, self.a, workspace_modules.CAPACITY, {"storage": args}
        )

    def start(self, *args, **kwargs):
        return ws.reserve_launches(self.ws, measured(self.policy, *args, **kwargs), self.roots, 2)

    def propose(self):
        revision = self.configure("big", amount=24)
        target = {"preset": "big", "revision": revision, "request_id": "same-id"}
        result = workspace_settings.request(self.ws, self.a, {"disk_once": target})
        self.assertEqual(result["disk_once"]["extra_mib"], 4 * G)
        self.assertEqual(result["execution"], "not_started")
        return target, result["proposal_id"]

    def decide(self, identity, action="accept"):
        state = workspace_settings.owner(self.ws, self.a)
        return workspace_settings.owner(
            self.ws, self.a, {"id": identity, "decision": action, "revision": state["revision"]}
        )

    def test_deficit_includes_protected_floor_and_matches_live_admission(self):
        self.configure("daily", amount=3)
        job = self.ws.submit(self.a, "daily")
        for host, shortfall in ((9, 4), (12, 1), (13, 0)):
            with (
                self.subTest(host=host),
                patch.object(
                    ws.workspace_disks, "probe", side_effect=lambda *_, host=host: probe(host=host)
                ),
            ):
                self.assertEqual(
                    self.preview(preset="daily").get("shortfall_mib", 0), shortfall * G
                )
                start = self.start(host=host)
                if shortfall:
                    self.assertFalse(start)
                    item = self.ws.status(self.a, job["id"])
                    self.assertEqual(item["schedule"]["disk_shortfall_mib"], shortfall * G)
                else:
                    self.assertEqual(start[0]["id"], job["id"])

    def test_resume_margin_matches_on_the_first_low_measurement(self):
        self.policy_update(disk_resume_mib=4 * G)
        self.configure("quick", amount=1)
        job = self.ws.submit(self.a, "quick")
        with patch.object(ws.workspace_disks, "probe", side_effect=lambda *_: probe(host=9)):
            before = self.preview(preset="quick")
            self.assertEqual(before["resume_shortfall_mib"], 5 * G)
            self.assertEqual(before["shortfall_mib"], 5 * G)
            self.assertEqual(before["physical_shortfall_mib"], 2 * G)
            self.assertFalse(self.start(host=9))
            item = self.ws.status(self.a, job["id"])
            self.assertEqual(item["schedule"]["disk_shortfall_mib"], 5 * G)
            self.assertEqual(self.preview(preset="quick")["shortfall_mib"], 5 * G)
        self.assertFalse(self.start(host=13))
        self.assertEqual(self.start(host=14)[0]["id"], job["id"])

    def test_estimation_requirements_never_probe_disks_or_fabricate_data(self):
        with patch.object(ws.workspace_disks, "probe", side_effect=AssertionError):
            for scenario in workspace_storage.SCENARIOS:
                response = self.preview(scenario=scenario)
                self.assertEqual(response["state"], "inputs_required")
                self.assertNotIn("requested_mib", response)
                self.assertIn("추측하지", response["next"])
                self.assertEqual(response["execution"], "not_started")
            self.assertFalse(self.ws.path.exists())
            with self.assertRaisesRegex(RpcError, "대표 표본.*임시 공간.*재시도"):
                self.preview(scenario="load", count=10_000_000)

    def test_clock_regression_holds_until_the_previous_observation_has_passed(self):
        self.configure("daily", amount=3)
        self.ws.submit(self.a, "daily")
        now = time.time()
        with patch.object(time, "time", return_value=now + 3):
            self.assertFalse(self.start(host=9))
        with patch.object(ws.workspace_disks, "probe", side_effect=lambda *_: probe(host=9)):
            with patch.object(time, "time", return_value=now):
                view = self.preview(preset="daily")
                self.assertEqual(view["measurement_error"], "clock_skew")
                self.assertIsNone(view["available_mib"])
                self.assertNotIn("shortfall_mib", view)
                self.assertFalse(self.start(host=50))
            with patch.object(time, "time", return_value=now + 4):
                self.assertEqual(self.preview(preset="daily")["shortfall_mib"], 4 * G)

    def test_stale_measurement_never_claims_zero_deficit(self):
        self.configure("daily", amount=3)
        job = self.ws.submit(self.a, "daily")
        self.assertFalse(self.start(host=11))
        with patch.object(time, "time", return_value=time.time() + 46):
            view = self.ws.status(self.a, job["id"])["schedule"]
            self.assertNotIn("disk_shortfall_mib", view)
            self.assertIn("미측정", view["disk_status"])

    def test_small_estimate_does_not_silently_change_registered_reservations(self):
        self.configure("original", amount=1)
        with patch.object(ws.workspace_disks, "probe", side_effect=lambda *_: probe()):
            for peak, rounded in (
                (1, 128),
                (128, 128),
                (129, 256),
                (1023, 1024),
                (1024, 1024),
                (1025, 2048),
            ):
                report = self.preview(
                    scenario="existing", count=100, peak_extra_mib=peak, safety_mib=0
                )
                self.assertEqual(report["requested_mib"], rounded)
                self.assertEqual(report["estimate"]["estimated_peak_mib"], peak)
            self.assertEqual(self.preview(preset="original")["requested_mib"], G)
            self.assertEqual(self.preview(requested_mib=1)["requested_mib"], 1)

    def test_available_bytes_do_not_authorize_unknown_or_guessed_job_names(self):
        revision = self.configure("daily", amount=3)
        with patch.object(ws.workspace_disks, "probe", side_effect=lambda *_: probe(host=12)):
            self.assertEqual(self.preview(requested_mib=G)["state"], "available")
            self.assertEqual(self.preview(preset="daily")["shortfall_mib"], G)
            with self.assertRaises(RpcError):
                self.preview(preset="nightly")
            with self.assertRaises(RpcError):
                self.ws.invoke(
                    self.a,
                    ws.NAMES[1],
                    dict(preset="nightly", revision=revision, request_id="missing"),
                )
        self.assertEqual(self.ws.status(self.a)["jobs"], [])

    def test_parallel_public_submissions_require_an_explicit_fresh_predecessor(self):
        revision = self.configure("check", amount=1)

        def send(request, **kw):
            return self.ws.invoke(
                self.a,
                ws.NAMES[1],
                dict(preset="check", revision=revision, request_id=request, **kw),
            )

        def race(n, **kw):
            try:
                return send(f"req-{n}", **kw)["id"]
            except RpcError as exc:
                self.assertIn("이미 접수", str(exc))
                return None

        with patch.object(self.ws, "wake"), ThreadPoolExecutor(max_workers=4) as pool:
            accepted = list(pool.map(race, range(8)))
            self.assertEqual(accepted.count(None), 7)
            i = next(i for i, result in enumerate(accepted) if result)
            first = accepted[i]
            self.assertEqual(send(f"req-{i}")["id"], first)
            more = list(pool.map(lambda n: race(n, additional_after=first), range(8, 16)))
            self.assertEqual(more.count(None), 7)
            j = next(i for i, result in enumerate(more) if result)
            self.assertEqual(send(f"req-{8 + j}", additional_after=first)["id"], more[j])
            with self.assertRaises(RpcError):
                send(f"req-{8 + j}")
            with self.assertRaises(RpcError):
                send(f"req-{i}", additional_after=more[j])
            current = self.ws.status(self.a)
            self.assertEqual(current["active_counts"], {"queued": 2})
            self.assertEqual(self.ws.status()["active_counts"], {"queued": 2})
            self.assertEqual(self.ws.status(self.b)["active_counts"], {})
            for item in current["jobs"]:
                self.ws.stop(self.a, item["id"])
            for invalid in (first, None, False, "missing"):
                with self.assertRaises(RpcError):
                    send("stale", additional_after=invalid)
            self.assertFalse(self.ws.status(self.a)["active_counts"])

    def test_same_name_across_kinds_never_permits_a_parallel_submission(self):
        with patch.object(self.ws, "wake"):
            for before, after in (("service", "job"), ("job", "service")):
                with self.subTest(existing=before):
                    self.configure("daily", amount=1, kind=before)
                    active = self.ws.submit(self.a, "daily")
                    revision = self.configure("daily", amount=1, kind=after)
                    args = {"preset": "daily", "request_id": before, "revision": revision}
                    with self.assertRaisesRegex(RpcError, "같은 이름"):
                        self.ws.invoke(self.a, ws.NAMES[1], args)
                    with self.assertRaises(RpcError):
                        self.ws.invoke(
                            self.a, ws.NAMES[1], dict(args, additional_after=active["id"])
                        )
                    self.assertEqual(self.ws.status(self.a)["active_counts"], {"queued": 1})
                    self.ws.stop(self.a, active["id"])
                    success = self.ws.invoke(self.a, ws.NAMES[1], args)
                    self.assertEqual(success["kind"], after)
                    self.ws.stop(self.a, success["id"])

    def test_extra_check_needs_a_separate_disk_grant(self):
        first, ticket = self.propose()
        self.decide(ticket)
        with patch.object(self.ws, "wake"):
            job = self.ws.invoke(self.a, ws.NAMES[1], first)
            again = dict(first, request_id="second")
            extra = dict(again, additional_after=job["id"])
            with self.assertRaises(RpcError) as blocked:
                self.ws.invoke(self.a, ws.NAMES[1], extra)
            self.assertEqual(blocked.exception.data["reason"], "disk_limit_exceeded")
            proposal = workspace_settings.request(self.ws, self.a, {"disk_once": again})
            self.decide(proposal["proposal_id"])
            accepted = self.ws.invoke(self.a, ws.NAMES[1], extra)
            self.assertNotEqual(job["id"], accepted["id"])
            self.assertEqual(self.ws.status(self.a)["active_counts"], {"queued": 2})

    def test_cli_preview_replay_and_guarded_queue_cancel(self):
        revision = self.configure("quick", amount=1)
        parser = argparse.ArgumentParser()
        ws.register(parser.add_subparsers(dest="command"), self.ws.directory.parent)

        def command(*params):
            args = parser.parse_args(["workspace", *params])
            with redirect_stdout(StringIO()) as out:
                self.assertEqual(ws.cli(args), 0)
            return json.loads(out.getvalue())

        with (
            patch.object(ws.Workspace, "wake"),
            patch.object(ws.worktrees, "ensure_scope"),
            patch.object(ws.workspace_disks, "probe", side_effect=lambda *_: probe(host=9)),
        ):
            self.assertEqual(
                command("capacity", "--project", "one", "--storage", '{"preset":"quick"}')[
                    "shortfall_mib"
                ],
                2 * G,
            )
            request = ("submit", "one", "quick", "--revision", revision, "--request-id")
            first = command(*request, "one-a")
            again = (*request, "one-b", "--additional-after", first["id"])
            second = command(*again)
            self.assertEqual(command(*again)["id"], second["id"])
            self.assertEqual(
                command("stop", first["id"], "--if-state", "queued")["state"], "cancelled"
            )
            self.assertEqual(command("status", "--project", "one")["active_counts"], {"queued": 1})

    def test_pressure_stop_is_opt_in_and_needs_two_distinct_consecutive_samples(self):
        job = dict(
            backend="compose",
            kind="job",
            disk_mib=128,
            docker_socket=str(self.root / "no-socket"),
            components={"app": {"image": "demo:v1"}},
        )
        self.ws.configure(
            self.a, {"presets": {"basic": job, "temporary": dict(job, stop_on_disk_pressure=True)}}
        )
        for extra in (
            {"kind": "service", "stop_on_disk_pressure": True},
            {"stop_on_disk_pressure": "yes"},
        ):
            with self.assertRaises(RpcError):
                ws.get_preset({**job, **extra}, self.a["root"])
        ids = [self.ws.submit(self.a, name)["id"] for name in ("basic", "temporary")]
        runtime = Backend()
        base = time.time() + 1

        def observe(offset, free, **kw):
            with patch.object(time, "time", return_value=base + offset):
                ws.tick(self.ws, runtime, measured(self.policy, host=free, **kw))
                return self.ws.status(self.a)

        self.assertEqual(observe(0, 13)["active_counts"], {"starting": 2})
        self.assertEqual(observe(0.5, 13)["active_counts"], {"running": 2})
        first = observe(1, 11)
        for item in first["jobs"]:
            self.assertEqual(item["disk_watch"]["headroom_drop_mib"], 2 * G)
        danger = observe(2, 9)
        self.assertEqual(danger["capacity"]["disk_watch"]["floor_deficit_mib"], G)
        self.assertEqual(observe(2, 9)["active_counts"], {"running": 2})
        observe(4, 13)
        observe(10, 9)
        observe(14, 9, device="replaced")
        observe(18, 9)
        self.assertEqual(observe(22, 9)["active_counts"], {"running": 2})
        stopped = observe(23, 9)
        self.assertEqual(stopped["active_counts"], {"running": 1})
        by_id = {item["id"]: item for item in stopped["jobs"]}
        self.assertEqual(by_id[ids[1]]["state"], "cancelled")
        self.assertEqual(by_id[ids[1]]["note"], "disk_floor_stop")
        self.assertEqual(runtime.states, {ids[0]: "running"})

    def test_critical_readings_must_overlap_in_time_on_the_same_device(self):
        self.ws.configure(
            self.a,
            {
                "presets": {
                    "only": {
                        "backend": "compose",
                        "kind": "job",
                        "disk_mib": 128,
                        "stop_on_disk_pressure": True,
                        "docker_socket": str(self.root / "no-socket"),
                        "components": {"app": {"image": "demo:v1"}},
                    }
                }
            },
        )
        self.ws.submit(self.a, "only")
        runtime = Backend()
        base = time.time() + 1

        def tick(offset, first=20, second=20, lag=0):
            with patch.object(time, "time", return_value=base + offset):
                m = measured(self.policy, free=first, when=base + offset - lag)
                m["_disks"]["devices"].append(
                    {"id": "other", "roles": ["runtime"], "free_mib": second * G}
                )
                m["disk_mib"] = min(first, second) * G
                ws.tick(self.ws, runtime, m)
                return self.ws.status(self.a)

        tick(0)
        self.assertEqual(tick(1)["active_counts"], {"running": 1})
        tick(2, first=9)
        self.assertEqual(tick(7, second=9)["active_counts"], {"running": 1})
        # At t=57 the second reading is valid, but the earlier reading at t=7 has expired.
        self.assertEqual(tick(57, second=9, lag=6)["active_counts"], {"running": 1})
        tick(58)
        with patch.object(workspace_footprint, "guard", return_value="state_size_limit"):
            blocked = tick(59, second=9)
            self.assertEqual(blocked["capacity"]["error"], "state_size_limit")
            self.assertEqual(blocked["capacity"]["disk_watch"]["floor_deficit_mib"], G)
            self.assertEqual(blocked["jobs"][0]["disk_watch"]["floor_deficit_mib"], G)
            self.assertNotIn("available", blocked["capacity"])
            self.assertEqual(tick(64, second=9)["jobs"][0]["note"], "disk_floor_stop")

    def test_mcp_cleanup_only_does_not_offer_available_space_as_reclaimable(self):
        args = {"cleanup": True, "goal_mib": 5120}
        with patch.object(ws.workspace_disks, "probe", return_value=probe(host=15)):
            full = workspace_storage.inspect(self.ws, None, args)
            focused = workspace_modules.invoke(
                self.ws, None, workspace_modules.CAPACITY, {"storage": args}
            )
            combined = workspace_modules.invoke(
                self.ws,
                None,
                workspace_modules.CAPACITY,
                {"storage": {**args, "requested_mib": 128}},
            )
        self.assertEqual(full["available_mib"], 5120)
        self.assertEqual(combined["available_mib"], 5120)
        self.assertEqual(focused["cleanup"]["estimated_bytes"], 0)
        self.assertIn("추가 확보 예상량 0 MiB", focused["preview"])
        for key in ("available_mib", "physical_available_mib", "devices", "wsl"):
            self.assertNotIn(key, focused)
        pending = workspace_storage.brief_report(
            {**full, "cleanup": {"state": "unavailable", "estimated_bytes": 0}}
        )
        self.assertIn("확인하지 못했습니다", pending["preview"])

    def test_readonly_new_install_and_scope_privacy(self):
        with patch.object(workspace_storage.workspace_disks, "probe", return_value=probe()):
            report = self.preview(requested_mib=100)
            self.assertEqual(report["state"], "available")
            self.assertFalse(self.ws.path.is_file())
            self.assertEqual(self.ws.volumes(self.a)["volumes"], [])
            self.assertFalse(self.ws.path.is_file())
            self.configure("other", project=self.b)
            self.ws.submit(self.b, "other")
            self.start()
            with patch("joongi_hub.workspace_inputs.sweep", side_effect=AssertionError):
                other = self.preview(cleanup=True, goal_mib=5120)
                self.assertEqual(other["cleanup"]["estimated_bytes"], 0)
                self.assertEqual(other["reserved_mib"], 16 * G)
                self.assertEqual(other["project_reserved_mib"], 0)
                for key in ("private-device-serial", "other", "two", self.b["root"]):
                    self.assertNotIn(key, json.dumps(other))
                self.ws.volumes(self.a)
        with patch.object(workspace_storage.workspace_disks, "probe", side_effect=OSError):
            report = self.preview(requested_mib=2 * G)
            self.assertEqual(report["state"], "unknown")
            self.assertIsNone(report["available_mib"])

    def test_targeted_estimate_distinguishes_host_reserve_and_job_reservation(self):
        args = {
            "scenario": "requests",
            "count": 10_000_000,
            "sample_count": 100_000,
            "sample_mib": 30,
            "peak_extra_mib": 512,
            "safety_mib": 1024,
        }
        with patch.object(ws.workspace_disks, "probe", side_effect=lambda *_: probe()):
            full = self.preview()
            focused = self.preview(**args)
            self.assertIn("devices", full)
            self.assertIn("workspace_state", full)
            self.assertNotIn("devices", focused)
            self.assertNotIn("device_note", focused)
            self.assertNotIn("workspace_state", focused)
            self.assertEqual(focused["protected_free_mib"], 10240)
            self.assertEqual(focused["requested_mib"], 5120)
            self.assertEqual(focused["estimate"]["rounded_reservation_mib"], 5120)
            self.assertEqual(focused["estimate"]["estimated_peak_mib"], 4536)
            self.assertFalse(focused["estimate"]["measured"])
            note = focused["estimate"]["reservation_note"]
            self.assertIn("여유 포함) 4536 MiB", note)
            self.assertIn("올림 예약량 5120 MiB", note)
            self.assertIn("계산만", note)
            self.policy_update(workspace_state_mib=1)
            guarded = self.preview(**args)
            self.assertEqual(guarded["workspace_state"]["limit_mib"], 1)

    def test_cancel_while_queued_does_not_stop_a_job_dispatched_after_read(self):
        self.configure("build")
        identity = self.ws.submit(self.a, "build")["id"]
        args = {"id": identity, "if_state": "queued"}
        self.assertEqual(self.ws.status(self.a, identity)["state"], "queued")
        self.assertEqual(self.start()[0]["id"], identity)
        with self.assertRaisesRegex(RpcError, "중지하지 않았습니다"):
            self.ws.invoke(self.a, "hub_workspace_stop", args)
        self.assertEqual(self.ws.status(self.a, identity)["state"], "starting")
        with patch.object(workspace_storage.workspace_disks, "probe", return_value=probe()):
            self.assertEqual(self.preview()["reserved_mib"], 16 * G)
        self.assertEqual(self.ws.request_stop(self.a, {"id": identity})["state"], "cleaning")

    def test_queue_guard_rejects_invalid_conditions_and_wrong_scope(self):
        self.configure("test")
        identity = self.ws.submit(self.a, "test")["id"]
        for value in (True, None, "running", "", 1, "Queued"):
            with self.subTest(condition=value), self.assertRaises(RpcError):
                self.ws.request_stop(self.a, {"id": identity, "if_state": value})
        args = {"id": identity, "if_state": "queued"}
        with self.assertRaises(RpcError):
            self.ws.request_stop(self.b, args)
        self.assertEqual(self.ws.status(self.a, identity)["state"], "queued")
        self.assertEqual(self.ws.request_stop(self.a, args)["state"], "cancelled")

    def test_one_admission_despite_simultaneous_requests(self):
        self.policy_update(disk_mib=48 * G)
        self.configure("first", "second", amount=16)
        for key in ("first", "second"):
            self.ws.submit(self.a, key)
        shared = measured(self.policy, 30)
        with ThreadPoolExecutor(max_workers=2) as pool:
            work = list(
                pool.map(lambda _: ws.reserve_launches(self.ws, shared, self.roots, 1), range(2))
            )
        self.assertEqual(sum(map(len, work)), 1)
        waiting = next(j for j in self.ws.status(self.a)["jobs"] if j["state"] == "queued")
        self.assertEqual(waiting["schedule"]["disk_shortfall_mib"], 12 * G)
        self.assertEqual(waiting["note"], "disk_mib_budget")

    def test_release_requires_new_sample_even_after_restarting_hub(self):
        self.policy_update(disk_mib=48 * G)
        self.configure("first", amount=16)
        self.configure("second", amount=20, project=self.b)
        one = self.ws.submit(self.a, "first")
        stale = measured(self.policy, 30)
        runtime = Backend()
        ws.tick(self.ws, runtime, stale)
        self.ws.stop(self.a, one["id"])
        self.ws.submit(self.b, "second")
        ws.tick(self.ws, runtime, stale)
        self.assertEqual(len(runtime.started), 1)
        reopened = ws.Workspace(self.ws.directory.parent)
        self.assertEqual(ws.reserve_launches(reopened, stale, self.roots, 1), [])
        self.assertEqual(self.start(14), [])
        self.assertEqual(len(self.start(32)), 1)

    def test_policy_drop_finishes_impossible_pending_work(self):
        self.policy_update(disk_mib=30 * G)
        self.configure("large", amount=24)
        item = self.ws.submit(self.a, "large")
        self.policy_update(disk_mib=20 * G)
        self.assertFalse(self.start())
        result = self.ws.status(self.a, item["id"])
        self.assertEqual((result["state"], result["note"]), ("failed", "disk_limit_exceeded"))
        self.assertIsNone(result["started"])

    def test_project_budget_and_real_host_limit_are_independent(self):
        self.policy_update(project_disk_mib=8 * G)
        self.configure("first", "second", amount=6)
        self.configure("one", project=self.b, amount=6)
        self.ws.submit(self.a, "first")
        self.ws.submit(self.a, "second")
        self.ws.submit(self.b, "one")
        work = self.start()
        self.assertEqual({j["profile"] for j in work}, {"one", "two"})
        self.assertEqual(self.start(), [])

    def test_no_write_when_measurement_changes_before_creation(self):
        self.configure("first")
        self.ws.submit(self.a, "first")
        now = time.time()
        job = self.start(when=now - 3)[0]
        with patch.object(ws.workspace_disks, "probe", return_value=probe(40, when=now - 2)):
            ws.before_create(self.ws, job)
        for changed in (
            probe(11, when=now - 1),
            probe(device="replaced", when=now),
            probe(when=now + 20),
        ):
            with (
                patch.object(ws.workspace_disks, "probe", return_value=changed),
                self.assertRaises(AdmissionError),
            ):
                ws.before_create(self.ws, job)
        with (
            patch.object(ws.workspace_disks, "probe", side_effect=OSError),
            self.assertRaises(AdmissionError),
        ):
            ws.before_create(self.ws, job)
        with self.ws.db(write=False) as db:
            self.assertEqual(job["disk_proof"], self.ws.setting(db, "ddisk:" + job["id"]))

    def test_compose_verification_precedes_directory_creation(self):
        job = {"preset": {"backend": "compose", "components": {"db": {"data_scope": "project"}}}}
        with (
            patch("joongi_hub.workspace_runtime.checked_directory") as write,
            patch("joongi_hub.workspace_runtime.check_fixed_ports"),
            self.assertRaises(AdmissionError),
        ):
            Runtime(command=Mock(side_effect=AssertionError)).start(
                job, verify=Mock(side_effect=AdmissionError("stop"))
            )
        write.assert_not_called()

    def test_budget_review_is_scoped_immutable_and_never_implies_execution(self):
        params, identity = self.propose()
        with self.assertRaises(RpcError):
            self.ws.submit(self.a, **params)
        with self.assertRaises(RpcError):
            workspace_settings.request(self.ws, self.b, {"proposal_id": identity})
        result = self.decide(identity)
        self.assertEqual(result["status"], "accepted")
        self.assertFalse(self.ws.status(self.a)["jobs"])
        self.assertEqual(self.ws.status()["policy"]["disk_mib"], 20 * G)
        for change in (
            {"revision": "1" * 24},
            {"request_id": "another"},
            {"limits": {"memory_mib": 128}},
        ):
            with self.assertRaises(RpcError):
                self.ws.submit(self.a, **{**params, **change})
        with ThreadPoolExecutor(max_workers=2) as pool:
            jobs = list(pool.map(lambda _: self.ws.submit(self.a, **params), range(2)))
        self.assertEqual(jobs[0]["id"], jobs[1]["id"])
        status = workspace_settings.request(self.ws, self.a, {"proposal_id": identity})
        self.assertEqual(status["status"], "consumed")
        self.assertEqual(status["job_id"], jobs[0]["id"])
        self.assertEqual(self.start(32, when=time.time() - 1), [])
        running = self.start()
        self.assertEqual(len(running), 1)
        with patch.object(ws.workspace_disks, "probe", return_value=probe()):
            ws.before_create(self.ws, running[0])
        with self.assertRaises(RpcError):
            self.decide(identity)

    def test_rejected_withdrawn_stale_and_expired_requests_never_raise_limits(self):
        params, identity = self.propose()
        self.decide(identity, "reject")
        with self.assertRaises(RpcError):
            self.ws.submit(self.a, **params)

        def again():
            return workspace_settings.request(self.ws, self.a, {"disk_once": params})["proposal_id"]

        identity = again()
        with patch("time.time", return_value=time.time() + 930):
            with self.assertRaises(RpcError):
                self.decide(identity)
        # Observed expiry is terminal even if the wall clock later moves back.
        with self.assertRaises(RpcError):
            self.decide(identity)
        replacement = again()
        self.assertNotEqual(identity, replacement)
        identity = replacement
        self.decide(identity)
        answer = workspace_settings.request(self.ws, self.a, {"withdraw": identity})
        self.assertEqual(answer["status"], "withdrawn")
        with self.assertRaises(RpcError):
            self.ws.submit(self.a, **params)
        identity = again()
        self.policy_update(disk_reserve=8888)
        with self.assertRaises(RpcError):
            self.decide(identity)

    def test_grant_cannot_exempt_active_job_from_current_host_reserve(self):
        params, identity = self.propose()
        self.decide(identity)
        queued = self.ws.submit(self.a, **params)
        self.assertFalse(self.start(32))
        self.policy_update(disk_reserve=15 * G)
        self.assertFalse(self.start())
        job = self.ws.status(self.a, queued["id"])
        self.assertEqual(job["note"], "disk_approval_expired")

    def test_preview_matches_runtime_limits_and_strict_quota_blocks(self):
        self.configure("big", amount=24)
        with patch.object(ws.workspace_disks, "probe", return_value=probe()):
            reply = self.preview(preset="big")
            self.assertEqual(reply["shortfall_mib"], 4 * G)
            self.assertEqual(reply["proposal"]["disk_once"]["preset"], "big")
            strict = self.preview(preset="big", require_quota=True)
            self.assertTrue(strict["quota_check_only"])
            self.assertEqual(strict["boundary"], "disk_quota_unverified")
            self.assertEqual(strict["limit_shortfall_mib"], 4 * G)
            self.assertNotIn("proposal", strict)
            self.assertIn("대기로 해결되지 않습니다", strict["next"])
            self.assertFalse(self.ws.status(self.a)["policy"]["require_disk_quota"])
            self.policy_update(disk_mib=30 * G)
            with patch.object(ws.workspace_disks, "probe", return_value=probe(28)):
                reply = self.preview(preset="big")
                self.assertEqual(reply["shortfall_mib"], 6 * G)
                self.assertEqual(reply["state"], "waiting")
            self.assertEqual(
                self.preview(preset="big", require_quota=True)["boundary"], "disk_quota_unverified"
            )
        self.policy_update(require_disk_quota=True)
        with self.assertRaisesRegex(RpcError, "쓰기 상한"):
            self.ws.submit(self.a, "big")

    def test_hysteresis_and_host_capacity_after_guest_cleanup(self):
        self.policy_update(disk_resume_mib=4 * G)
        self.configure("small", amount=2)
        job = self.ws.submit(self.a, "small")
        for free, host in ((80, 9), (100, 11), (110, 13)):
            self.assertFalse(self.start(free, host=host))
            self.assertEqual(self.ws.status(self.a, job["id"])["note"], "disk_pressure")
        self.assertEqual(len(self.start(100, host=14)), 1)

    def test_synthetic_state_cap_does_not_disable_cancel(self):
        self.configure("first", "second")
        item = self.ws.submit(self.a, "first")
        self.policy_update(workspace_state_mib=10)
        for value in (None, {"workspace_bytes": 12 * 1024**2}):
            with patch.object(workspace_footprint, "inspect", return_value=value):
                self.assertFalse(self.start())
                with self.assertRaises(RpcError):
                    self.ws.submit(self.a, "second")
        self.ws.stop(self.a, item["id"])
        self.assertEqual(self.ws.status(self.a, item["id"])["state"], "cancelled")

    def add_preset(self, name, size):
        config = {
            "backend": "compose",
            "kind": "job",
            "disk_mib": size * G,
            "docker_socket": str(self.root / "no-socket"),
            "components": {"app": {"image": "demo:v1"}},
        }
        with self.ws.db() as db:
            self.ws.save_config(db, self.a, {"presets": {name: config}}, merge=True)
        return next(p["revision"] for p in self.ws.status(self.a)["presets"] if p["name"] == name)

    def test_different_limits_and_unknown_cache_are_not_spendable(self):
        self.configure("big", amount=24)
        with patch.object(ws.workspace_disks, "probe", return_value=probe(12)):
            report = self.preview(preset="big")
            self.assertEqual(report["limit_shortfall_mib"], 4 * G)
            self.assertEqual(report["physical_shortfall_mib"], 22 * G)
            self.assertEqual(report["shortfall_mib"], 22 * G)
            self.assertEqual(report["physical_boundary"], "filesystem")
            with self.ws.db() as db:
                self.ws.save(db, "cache_in_progress", {"run_id": "uncertain"})
            self.assertTrue(self.ws.status(self.a)["cache_in_progress"])
            held = self.preview(requested_mib=G)
            self.assertIsNone(held["available_mib"])
            self.assertEqual(held["boundary"], "cache_cleanup")
            self.assertNotIn("physical_available_mib", held)
            self.assertNotIn("physical_shortfall_mib", held)
            self.assertNotIn("proposal", held)

            for options, reason in (
                ({"preset": "big"}, "disk_limit_exceeded"),
                ({"requested_mib": G, "require_quota": True}, "disk_quota_unverified"),
            ):
                blocked = self.preview(**options)
                self.assertEqual((blocked["state"], blocked["boundary"]), ("blocked", reason))
                self.assertTrue(blocked["cache_in_progress"])
                self.assertNotIn("shortfall_mib", blocked)
                self.assertNotIn("physical_shortfall_mib", blocked)
                self.assertNotIn("physical_available_mib", blocked)
                self.assertNotIn("모자랍니다", blocked["next"])
                if "preset" in options:
                    self.assertEqual(blocked["limit_shortfall_mib"], 4 * G)
                self.assertIsNone(blocked["available_mib"])
                self.assertNotIn("proposal", blocked)

    def test_record_measurement_never_hides_a_definitive_refusal(self):
        self.policy_update(workspace_state_mib=1)
        reasons = [
            ({"requested_mib": 5 * G, "require_quota": True}, "disk_quota_unverified"),
            ({"requested_mib": 24 * G}, "disk_limit_exceeded"),
            ({"requested_mib": 5 * G}, None),
        ]
        for cleaning in (False, True):
            if cleaning:
                with self.ws.db() as db:
                    self.ws.save(db, "cache_in_progress", {"run_id": "uncertain"})
            for size, gate in ((None, "state_size_unknown"), (2**20, "state_size_limit")):
                state = None if size is None else {"workspace_bytes": size}
                for options, fixed in reasons:
                    with (
                        self.subTest(cleaning=cleaning, gate=gate, fixed=fixed),
                        patch.object(workspace_footprint, "inspect", return_value=state),
                        patch.object(ws.workspace_disks, "probe", return_value=probe(host=12)),
                    ):
                        view = self.preview(**options)
                        self.assertEqual(view["boundary"], fixed or gate)
                        self.assertEqual(view["workspace_state"]["boundary"], gate)
                        self.assertEqual(view["state"], "blocked" if fixed or size else "unknown")
                        self.assertIsNone(view["available_mib"])
                        self.assertIn("작업 기록", view["next"])
                        self.assertEqual(view.get("cache_in_progress", False), cleaning)
                        self.assertNotIn("physical_shortfall_mib", view)
                        self.assertNotIn("proposal", view)

    def test_wsl_missing_vhd_and_fixed_limit_remain_distinct(self):
        self.policy_update(wsl_vhd_limit_mib=80 * G)
        self.configure("big", amount=24)
        with patch.object(ws.workspace_disks, "probe", return_value=probe(host=100, vhd=None)):
            view = self.preview(preset="big")
        self.assertEqual(view["measurement_error"], "wsl_capacity_unknown")
        self.assertEqual(view["boundary"], "disk_limit_exceeded")
        self.assertEqual(view["limit_shortfall_mib"], 4 * G)
        self.assertIsNone(view["available_mib"])
        self.assertNotIn("shortfall_mib", view)
        self.assertNotIn("proposal", view)

    def test_wsl_fixed_limit_survives_a_missing_measurement(self):
        self.policy_update(wsl_limit_mib=9 * G)
        self.configure("big", amount=24)
        with (
            patch.object(ws.workspace_disks, "platform_name", return_value="wsl"),
            patch.object(
                ws.workspace_disks, "probe", side_effect=ws.workspace_disks.WindowsCapacityError
            ),
        ):
            blocked = self.preview(preset="big")
        self.assertEqual((blocked["state"], blocked["boundary"]), ("blocked", "wsl_limit_exceeded"))
        self.assertEqual(blocked["measurement_error"], "windows_capacity_unknown")
        self.assertIsNone(blocked["available_mib"])
        self.assertNotIn("proposal", blocked)

    def test_pending_job_cannot_outwait_the_wsl_ceiling_when_host_measurement_fails(self):
        self.configure("medium", amount=14)
        job = self.ws.submit(self.a, "medium")
        self.policy_update(wsl_limit_mib=9 * G)
        with patch.object(ws.workspace_disks, "platform_name", return_value="wsl"):
            self.assertFalse(
                ws.reserve_launches(
                    self.ws, sample(error="windows_capacity_unknown"), self.roots, 2
                )
            )
        blocked = self.ws.status(self.a, job["id"])
        self.assertEqual((blocked["state"], blocked["note"]), ("failed", "wsl_limit_exceeded"))

    def test_wsl_ceiling_never_applies_to_native_platforms(self):
        self.policy_update(wsl_limit_mib=9 * G, wsl_vhd_limit_mib=19 * G)
        self.configure("medium", amount=14)
        with patch.object(ws.workspace_disks, "platform_name", return_value="wsl"):
            with self.assertRaisesRegex(RpcError, "WSL"):
                self.ws.submit(self.a, "medium")
        with patch.object(ws.workspace_disks, "probe", return_value=probe(75, host=80)):
            r = self.preview(preset="medium")
            self.assertEqual(r["boundary"], "wsl_limit_exceeded")
            self.assertNotIn("proposal", r)
        for platform in ("linux", "macos", "windows"):
            with self.subTest(platform=platform):
                r = workspace_storage.disk_report(
                    self.policy, {**probe(75), "platform": platform}, [], [], requested=14 * G
                )
                self.assertEqual(r["state"], "available")

    def test_policy_change_cannot_restore_old_approval(self):
        params, proposal = self.propose()
        self.decide(proposal)
        self.policy_update(disk_reserve=8 * G)
        self.policy_update(disk_reserve=10 * G)
        self.assertEqual(
            workspace_settings.owner(self.ws, self.a)["disk_review"]["status"], "expired"
        )
        with self.assertRaises(RpcError):
            self.ws.submit(self.a, **params)
        other = workspace_settings.owner(
            self.ws, self.a, {"decision": "propose_storage", "disk_once": params}
        )
        self.decide(other["proposal_id"])
        job = self.ws.submit(self.a, **params)
        self.policy_update(disk_reserve=8 * G)
        self.policy_update(disk_reserve=10 * G)
        self.assertFalse(self.start())
        self.assertEqual(self.ws.status(self.a, job["id"])["note"], "disk_approval_expired")

    def test_new_proposal_and_rejection_do_not_preserve_an_older_grant(self):
        params, proposal = self.propose()
        self.decide(proposal)
        self.add_preset("another", 1)
        self.assertEqual(
            workspace_settings.owner(self.ws, self.a)["disk_review"]["status"], "expired"
        )
        new = workspace_settings.request(self.ws, self.a, {"disk_once": params})
        self.decide(new["proposal_id"], "reject")
        with self.assertRaises(RpcError):
            self.ws.submit(self.a, **params)

    def test_disk_grant_is_not_interchangeable_with_credentials_or_other_sessions(self):
        a = ws.workspace_sessions.Session(self.ws)
        b = ws.workspace_sessions.Session(self.ws)
        self.addCleanup(a.close)
        self.addCleanup(b.close)
        with (
            patch.object(ws.environment, "workspace_ref", return_value=["synthetic"]),
            patch.object(ws.environment, "eligible", return_value=True),
            patch.object(
                ws.workspace_access, "permission", return_value="credential-scope"
            ) as permission,
        ):
            self.add_preset("small", 1)
            self.add_preset("big", 24)
            with self.ws.db(write=False) as db:
                cfg = db.execute("SELECT config FROM presets WHERE name='big'").fetchone()[0]
            rev = ws.preset_revision(
                cfg, self.hub.projects.registration(self.a["id"])[1], ["synthetic"]
            )
            args = {"preset": "big", "revision": rev, "request_id": "same"}
            token = ws.workspace_sessions.current.set(a)
            try:
                request = workspace_settings.request(
                    self.ws, self.a, {"disk_once": args}, actor="agent"
                )
            finally:
                ws.workspace_sessions.current.reset(token)
            key = request["proposal_id"]
            self.assertEqual(request["origin"], "mcp")
            self.assertNotIn(a.id, json.dumps(workspace_settings.owner(self.ws, self.a)))
            self.decide(key)
            token = ws.workspace_sessions.current.set(b)
            try:
                with self.assertRaises(RpcError):
                    self.ws.submit(self.a, actor="agent", **args)
                with self.assertRaises(RpcError):
                    workspace_settings.request(self.ws, self.a, {"withdraw": key}, actor="agent")
            finally:
                ws.workspace_sessions.current.reset(token)
            with self.assertRaises(RpcError):
                self.ws.submit(self.a, "small", request_id="same")
            token = ws.workspace_sessions.current.set(a)
            try:
                permission.return_value = None
                self.assertEqual(
                    self.ws.submit(self.a, actor="agent", **args)["reason"], "credential_scope"
                )
                self.assertEqual(
                    workspace_settings.request(self.ws, self.a, {"proposal_id": key})["status"],
                    "accepted",
                )
                permission.return_value = "credential-scope"
                result = self.ws.submit(self.a, actor="agent", **args)
            finally:
                ws.workspace_sessions.current.reset(token)
            self.assertEqual(result["state"], "queued")
            with self.ws.db(write=False) as db:
                self.assertEqual(
                    json.loads(self.ws.find(db, self.a, result["id"])["config"])["_grant"],
                    "credential-scope",
                )
                self.assertEqual(self.ws.setting(db, "donce:" + result["id"])["proposal_id"], key)

    def check_backfill(self, grant):
        self.policy_update(
            scheduling="protected", aging_seconds=60, project_disk_mib=0 if grant else 10 * G
        )
        self.add_preset("first", 4)
        self.add_preset("small", 4)
        revision = self.add_preset("large", 24 if grant else 8)
        self.ws.submit(self.a, "first")
        self.assertEqual(len(self.start()), 1)
        large = {"preset": "large", "revision": revision, "request_id": "aged"}
        if grant:
            self.decide(
                workspace_settings.request(self.ws, self.a, {"disk_once": large})["proposal_id"]
            )
        old = self.ws.submit(self.a, **large)["id"]
        later = self.ws.submit(self.a, "small")["id"]
        with self.ws.db() as db:
            db.execute("UPDATE jobs SET created=created-200 WHERE id=?", (old,))
            self.ws.save(db, "queue:" + old, {"overtakes": 3})
        self.assertFalse(self.start())
        self.assertEqual(self.ws.status(self.a, later)["note"], "waiting_for_protected_job")
        if not grant:
            self.configure("different", amount=3, project=self.b)
            self.ws.submit(self.b, "different")
            self.assertEqual([j["name"] for j in self.start()], ["different"])

    def test_backfill_respects_project_ceiling(self):
        self.check_backfill(False)

    def test_backfill_respects_exception_being_drained(self):
        self.check_backfill(True)

    def test_preflight_pressure_requeues_without_new_identity_and_commits_hold(self):
        self.policy_update(disk_resume_mib=4 * G)
        self.configure("check", "later", amount=1)
        item = self.ws.submit(self.a, "check")
        pending = self.start(when=time.time() - 1)[0]
        cmd = Mock(side_effect=AssertionError)
        with patch.object(ws.workspace_disks, "probe", return_value=probe(9)):
            ws.launch(self.ws, Runtime(command=cmd), pending)
        cmd.assert_not_called()
        current = self.ws.status(self.a, item["id"])
        self.assertEqual((current["state"], current["note"]), ("queued", "disk_pressure"))
        with self.ws.db() as db:
            self.assertTrue(self.ws.setting(db, "disk_pressure"))
            self.assertIsNone(self.ws.setting(db, "ddisk:" + item["id"]))
            db.execute("DELETE FROM setting WHERE key=?", ("retry:" + item["id"],))
        self.ws.submit(self.a, "later")
        self.assertFalse(self.start(12))
        self.assertEqual({w["id"] for w in self.start(14)} & {item["id"]}, {item["id"]})

    def test_held_at_last_moment_and_release_invalidates_the_probe(self):
        self.policy_update(disk_resume_mib=4 * G)
        self.configure("first", amount=1)
        self.ws.submit(self.a, "first")
        job = self.start()[0]
        other = probe(30)
        self.assertFalse(self.start(9))
        with (
            patch.object(ws.workspace_disks, "probe", return_value=probe(12)),
            self.assertRaises(AdmissionError),
        ):
            ws.before_create(self.ws, job)
        with self.ws.db() as db:
            self.ws.save(db, "disk_released_at", time.time())
        with patch.object(ws.workspace_disks, "probe", return_value=other):
            ws.launch(self.ws, Runtime(command=Mock(side_effect=AssertionError)), job)
        state = self.ws.status(self.a, job["id"])
        self.assertEqual((state["state"], state["note"]), ("queued", "disk_measurement_pending"))

    def test_new_reuse_is_blocked_when_state_limit_is_hit(self):
        self.configure("service", kind="service")
        item = self.ws.submit(self.a, "service", request_id="started")
        with patch.object(workspace_footprint, "guard", return_value="state_size_limit"):
            with self.assertRaises(RpcError):
                self.ws.submit(self.a, "service", request_id="another")
            self.assertEqual(
                self.ws.submit(self.a, "service", request_id="started")["id"], item["id"]
            )
            self.ws.stop(self.a, item["id"])

    def test_remote_session_proposes_submits_and_alone_can_replay(self):
        self.policy_update(agent_sessions=True)
        revision = self.configure("big", amount=24)
        args = {"preset": "big", "revision": revision, "request_id": "unique"}
        runtime = self.hub.scoped(self.a["id"])

        def call(name, params, actor="one-session"):
            response = runtime.invoke("hub_workspace_" + name, params, actor=actor)
            return json.loads(response["content"][0]["text"])

        with patch.object(self.ws, "wake"), patch.object(runtime.workspace, "wake"):
            ticket = call("configure", {"disk_once": args})["proposal_id"]
            self.decide(ticket)
            self.assertEqual(call("configure", {"proposal_id": ticket})["status"], "accepted")
            other = self.root / "unrelated"
            other.mkdir()
            self.hub.projects.put({"id": "third", "root": str(other)})
            self.assertEqual(call("configure", {"proposal_id": ticket})["status"], "accepted")
            item = call("submit", args)
            self.assertEqual(item["state"], "queued")
            with self.assertRaises(RpcError):
                call("submit", args, actor="second-session")
            self.assertEqual(call("submit", args)["id"], item["id"])
            self.assertEqual(call("stop", {"id": item["id"]})["state"], "cancelled")

    def test_stdio_bridge_keeps_the_same_local_session_for_approval_and_submission(self):
        from joongi_hub.__main__ import _bridge_exchange, serve_stdio

        self.policy_update(agent_sessions=True)
        revision = self.configure("big", amount=24)
        request = {"preset": "big", "revision": revision, "request_id": "stdio-bridge"}
        bridge = Mock(version=test_hub.MODERN)
        runtime = self.hub.scoped("one")

        def dialog(scope, transport, profile, context):
            def call(name, arguments, nested=False):
                payload = {"name": "hub_workspace_" + name, "arguments": arguments}
                if nested:
                    payload = {"name": "hub_call", "arguments": payload}
                result = _bridge_exchange(
                    scope,
                    transport,
                    profile,
                    {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": payload},
                    context,
                )
                self.assertIn("result", result, result)
                return json.loads(result["result"]["content"][0]["text"])

            ticket = call("configure", {"disk_once": request}, nested=True)["proposal_id"]
            self.decide(ticket)
            self.assertEqual(call("configure", {"proposal_id": ticket})["status"], "accepted")
            self.assertEqual(call("submit", request)["state"], "queued")
            transport.exchange.assert_not_called()

        with (
            patch.object(ws.Workspace, "wake"),
            patch("joongi_hub.__main__._serve_stdio", side_effect=dialog),
        ):
            serve_stdio(runtime, bridge, "one")

    def test_overlapping_preflights_can_share_equal_fresh_evidence(self):
        self.configure("left", "right", amount=1)
        for name in ("left", "right"):
            self.ws.submit(self.a, name)
        left, right = self.start()
        calls = []

        def competing(*_):
            value = probe(60)
            calls.append(value["sampled_at"])
            if len(calls) == 1:
                ws.before_create(self.ws, right)
            return value

        with patch.object(ws.workspace_disks, "probe", side_effect=competing):
            ws.before_create(self.ws, left)
        self.assertEqual(len(calls), 2)
        with self.ws.db(write=False) as db:
            self.assertEqual(self.ws.setting(db, "pressure_checked_at"), calls[-1])

    def test_new_pressure_observation_wins_over_preview(self):
        self.policy_update(disk_resume_mib=4 * G)
        self.configure("first", amount=1)

        def racing(*_):
            earlier = probe(60, when=time.time() - 1)
            self.start(9)
            return earlier

        with patch.object(ws.workspace_disks, "probe", side_effect=racing):
            info = self.preview(preset="first")
        self.assertEqual(info["state"], "unknown")
        self.assertEqual(info["measurement_error"], "sample_changed")
        self.assertIsNone(info["available_mib"])

    def test_expired_acknowledgement_survives_worktree_return(self):
        params, ticket = self.propose()
        self.decide(ticket)

        def poll():
            return workspace_settings.request(self.ws, self.a, {"proposal_id": ticket})["status"]

        with patch.object(ws.worktrees, "identity", side_effect=OSError("missing volume")):
            self.assertEqual(poll(), "expired")
        self.assertEqual(poll(), "expired")
        with self.assertRaises(RpcError):
            self.ws.submit(self.a, **params)

    def test_roll_back_before_spending_a_credential_approval(self):
        approval: dict = {"jobs": [], "remaining": 1, "approval_seconds": 4}
        vault = ws.environment.workspace_vault(self.ws.directory.parent, self.a)

        def permission(*args, job=None):
            if approval["remaining"] <= 0:
                return None
            if job:
                approval["remaining"] -= 1
                approval["jobs"].append(job)
            return "scope"

        self.policy_update(observability=True)
        session = ws.workspace_sessions.Session(self.ws)
        self.addCleanup(session.close)
        token = ws.workspace_sessions.current.set(session)
        self.addCleanup(ws.workspace_sessions.current.reset, token)
        with (
            patch.object(ws.environment, "workspace_vault", return_value=vault),
            patch.object(vault, "state", return_value={"execution_grants": {"scope": approval}}),
            patch.object(ws.environment, "workspace_ref", return_value=["synthetic"]),
            patch.object(ws.environment, "eligible", return_value=True),
            patch.object(ws.workspace_access, "permission", side_effect=permission),
        ):
            self.add_preset("big", 24)
            with self.ws.db(write=False) as db:
                cfg = db.execute("SELECT config FROM presets WHERE name='big'").fetchone()[0]
            rev = ws.preset_revision(
                cfg, self.hub.projects.registration(self.a["id"])[1], ["synthetic"]
            )
            args = {"preset": "big", "revision": rev, "request_id": "only"}
            proposal = workspace_settings.request(
                self.ws, self.a, {"disk_once": args}, actor="agent"
            )
            self.decide(proposal["proposal_id"])
            with (
                patch.object(workspace_footprint, "guard", side_effect=[None, "state_size_limit"]),
                self.assertRaisesRegex(RpcError, "기록"),
            ):
                self.ws.submit(self.a, actor="agent", **args)
            self.assertEqual(approval["remaining"], 1)
            with self.ws.db(write=False) as db:
                self.assertEqual(db.execute("SELECT count(*) FROM jobs").fetchone()[0], 0)
            with (
                patch.object(
                    ws.workspace_queue,
                    "record",
                    side_effect=ws.sqlite3.OperationalError("disk full"),
                ),
                self.assertRaises(ws.sqlite3.OperationalError),
            ):
                self.ws.submit(self.a, actor="agent", **args)
            self.assertEqual(approval["remaining"], 1)
            admitted = self.ws.submit(self.a, actor="agent", **args)
            self.assertEqual(approval["jobs"], [admitted["id"]])
            self.assertEqual(approval["remaining"], 0)
            self.assertEqual(self.ws.submit(self.a, actor="agent", **args)["id"], admitted["id"])

    def test_preflight_ignores_late_old_probe_even_without_extra_margin(self):
        self.configure("first", "second", amount=4)
        for name in ("first", "second"):
            self.ws.submit(self.a, name)
        now = time.time()
        one, two = self.start(when=now - 2)
        with (
            patch.object(ws.workspace_disks, "probe", return_value=probe(12, when=now)),
            self.assertRaises(AdmissionError) as limited,
        ):
            ws.before_create(self.ws, one)
        self.assertEqual(limited.exception.reason, "disk_mib_budget")
        for when in (now - 1, now):
            with (
                self.subTest(when=when),
                patch.object(ws.workspace_disks, "probe", return_value=probe(60, when=when)),
                self.assertRaises(AdmissionError) as caught,
            ):
                ws.before_create(self.ws, two)
            self.assertEqual(caught.exception.reason, "disk_measurement_pending")

    def test_last_compose_check_requeues_without_issuing_a_command(self):
        self.configure("first", amount=4)
        job = self.ws.submit(self.a, "first")
        now = time.time()
        work = self.start(when=now - 3)[0]
        command = Mock(side_effect=AssertionError)
        with (
            patch.object(
                ws.workspace_disks,
                "probe",
                side_effect=[probe(60, when=now - 2), probe(60, when=now - 1), probe(11, when=now)],
            ),
            patch("joongi_hub.workspace_runtime.compose_objects.objects", return_value={}),
        ):
            ws.launch(self.ws, Runtime(command=command), work)
        command.assert_not_called()
        self.assertEqual(self.ws.status(self.a, job["id"])["state"], "queued")
        with self.ws.db() as db:
            self.ws.save(db, "retry:" + job["id"], time.time() - 100)
        self.assertEqual(self.start()[0]["id"], job["id"])
        with self.ws.db(write=False) as db:
            self.assertIsNone(self.ws.setting(db, "retry:" + job["id"]))

    def test_project_storage_only_charges_writers_on_measured_devices(self):
        rows = [{"config": json.dumps({"components": {"a": {}}}), "root": self.a["root"]}]
        with patch.object(ws.shutil, "disk_usage") as usage:
            usage.return_value.free = 16 * (1024**3)
            spare = ws.project_disk_available(
                self.a["root"], rows, [{"disk_mib": 4 * G}], 10 * G, measured=True
            )
            self.assertEqual(spare, 6 * G)
            rows[0]["config"] = json.dumps({"components": {"a": {"data_scope": "project"}}})
            self.assertEqual(
                ws.project_disk_available(
                    self.a["root"], rows, [{"disk_mib": 4 * G}], 10 * G, measured=True
                ),
                2 * G,
            )

            original = Path(self.a["root"]).stat().st_dev
            rows[0]["disk_proof"] = json.dumps({"root": original})
            rows[0]["root"] = self.b["root"]

            def stat(path):
                return Mock(st_dev=original if str(path) == self.a["root"] else original + 1)

            with patch.object(Path, "stat", autospec=True, side_effect=stat):
                self.assertEqual(
                    ws.project_disk_available(
                        self.a["root"], rows, [{"disk_mib": 4 * G}], 10 * G, measured=True
                    ),
                    2 * G,
                )
                self.assertEqual(
                    ws.project_disk_available(
                        self.b["root"], rows, [{"disk_mib": 4 * G}], 10 * G, measured=True
                    ),
                    6 * G,
                )

    def test_unknown_preset_volume_fails_closed(self):
        self.configure("small", amount=1)
        with patch.object(ws.workspace_disks, "probe", side_effect=OSError):
            r = self.preview(preset="small")
        self.assertEqual(r["state"], "unknown")
        self.assertIsNone(r["available_mib"])
        self.assertNotIn("proposal", r)

    @unittest.skipUnless(os.name == "posix", "Requires private POSIX directory descriptors")
    def test_rolled_back_private_inputs_are_cleaned_but_legacy_files_are_preserved(self):
        self.configure("first")
        loc = self.ws.directory / "inputs"
        with self.assertRaises(OSError):
            with self.ws.db() as db:
                ws.workspace_inputs.save(self.ws, db, "e" * 20, "pass")
                raise OSError("aborted")
        self.assertEqual(list(loc.iterdir()), [])
        old = loc / ("a" * 20)
        old.write_text("no receipt")
        self.assertTrue(self.ws.status(self.a)["input_cleanup_pending"])
        self.ws.submit(self.a, "first")
        self.assertEqual(old.read_text(), "no receipt")

    def configure_script(self):
        cfg = {
            "backend": "compose",
            "kind": "job",
            "script_language": "python",
            "disk_mib": G,
            "docker_socket": str(self.root / "missing.sock"),
            "components": {
                "app": {
                    "image": "demo@sha256:" + "e" * 64,
                    "cpu_millicores": 200,
                    "memory_mib": 128,
                }
            },
        }
        self.ws.configure(self.a, {"presets": {"check": cfg}})
        return self.ws.status(self.a)["presets"][0]["revision"]

    @unittest.skipIf(os.name == "posix", "Native non-POSIX admission")
    def test_unsupported_script_spool_leaves_no_file_or_queued_job(self):
        revision = self.configure_script()
        session = ws.workspace_sessions.Session(self.ws)
        self.addCleanup(session.close)
        self.addCleanup(
            ws.workspace_sessions.current.reset, ws.workspace_sessions.current.set(session)
        )
        with patch.object(self.ws, "wake") as wake, self.assertRaisesRegex(RpcError, "Linux"):
            self.ws.submit(
                self.a,
                "check",
                actor="agent",
                request_id="unsupported",
                revision=revision,
                script="pass",
            )
        wake.assert_not_called()
        self.assertFalse((self.ws.directory / "inputs").exists())
        with self.ws.db() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM jobs").fetchone()[0], 0)

    @unittest.skipUnless(os.name == "posix", "Requires private POSIX directory descriptors")
    def test_new_script_will_not_fill_state_and_prevent_existing_queue_from_draining(self):
        self.policy_update(workspace_state_mib=1)
        revision = self.configure_script()
        session = ws.workspace_sessions.Session(self.ws)
        token = ws.workspace_sessions.current.set(session)
        try:
            with patch.object(self.ws, "wake"):
                for i in range(36):
                    try:
                        self.ws.submit(
                            self.a,
                            "check",
                            actor="agent",
                            request_id=f"large-{i}",
                            revision=revision,
                            script="x" * 32768,
                        )
                    except RpcError as err:
                        self.assertIn("예산", str(err))
                        break
                else:
                    self.fail("State limit failed to stop growth")
            self.assertGreater(i, 0)
            self.assertEqual(len(list((self.ws.directory / "inputs").iterdir())), i)
            self.assertLess(workspace_footprint.inspect(self.ws)["workspace_bytes"], 1024**2)
            self.assertTrue(self.start())
        finally:
            ws.workspace_sessions.current.reset(token)
            session.close()

    @unittest.skipUnless(os.name == "posix", "Requires private POSIX directory descriptors")
    def test_input_sweep_only_removes_an_unchanged_owned_file(self):
        with self.ws.db() as db:
            for char in "123":
                ws.workspace_inputs.save(self.ws, db, char * 20, "temporary")
            folder = self.ws.directory / "inputs"
            untouched = folder / ("4" * 20)
            untouched.write_text("personal")
            replaced = folder / ("2" * 20)
            replaced.unlink()
            replaced.write_text("personal")
            linked = folder / ("3" * 20)
            linked.unlink()
            try:
                linked.symlink_to(untouched)
            except (OSError, NotImplementedError):
                self.skipTest("symlinks unavailable")
        self.assertFalse((folder / ("1" * 20)).exists())
        for original in (replaced, linked, untouched):
            self.assertEqual(original.read_text(), "personal")
        self.assertTrue(self.ws.status(self.a)["input_cleanup_pending"])

    def test_metadata_probe_refuses_links_and_never_traverses_them(self):
        self.configure("first")
        path = self.ws.directory / "inputs"
        location = self.root / "personal"
        location.mkdir()
        original = location / "document"
        original.write_text("unique")
        try:
            path.symlink_to(location, target_is_directory=True)
        except (OSError, NotImplementedError):
            self.skipTest("symlinks unavailable")
        self.assertIsNone(workspace_footprint.inspect(self.ws))
        self.assertEqual(original.read_text(), "unique")
