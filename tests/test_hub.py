"""Behavior tests across real subprocess and HTTP protocol boundaries."""

import hashlib
import http.client
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from joongi_hub.errors import RpcError
from joongi_hub.server import HubServer
from joongi_hub.service import Hub
from joongi_hub.skills import Skills
from joongi_hub.storage import atomic_json
from joongi_hub.upstream import MODERN, VERSIONS, validate_server
from tests.fixtures.mcp_server import Fixture

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "tests/fixtures/mcp_server.py"


def review_fixture(case, *tools):
    """Model an owner approving only the test's expected calls, through the real policy."""
    policy = case.hub.tool_policy
    authorize = policy.authorize
    approvals = []

    def review(config, tool, *args, **kwargs):
        try:
            return authorize(config, tool, *args, **kwargs)
        except RpcError as exc:
            if not isinstance(exc.data, dict) or not exc.data.get("approval_id"):
                raise
            request = exc.data["approval_id"]
        case.assertIn(tool["name"], tools)
        case.assertIn(
            config["id"],
            {"fixture", *("server-" + v for v in VERSIONS), *("async-" + v for v in VERSIONS)},
        )
        case.assertEqual(policy.get(request)["status"], "pending")
        policy.decide(request, True, "once")
        kwargs["expected_approval"] = request
        result = authorize(config, tool, *args, **kwargs)
        approvals.append(tool["name"])
        return result

    listener = patch.object(policy, "authorize", side_effect=review)
    listener.start()
    case.addCleanup(listener.stop)
    case.addCleanup(case.assertTrue, approvals, "A fixture unexpectedly bypassed owner review")
    return approvals


class HubFixture(unittest.TestCase):
    def setUp(self):
        if os.name == "nt":
            from tests.fixtures.protocol_execution import ProtocolExecution

            executor = patch("joongi_hub.sandbox.Execution", ProtocolExecution)
            executor.start()
            self.addCleanup(executor.stop)

        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.directory = Path(self.temp.name)
        self.hub = Hub(ROOT / "skills", self.directory)
        self.addCleanup(self.hub.close)


class HubTest(HubFixture):
    def register(self, version=MODERN, server_id="fixture"):
        self.hub.register(
            {
                "id": server_id,
                "transport": "stdio",
                "command": sys.executable,
                "args": [str(FIXTURE), "--version", version],
            }
        )
        return self.hub.probe(server_id)

    def call(self, method, params=None, version=MODERN, context=None, extensions=None):
        params = dict(params or {})
        context = (
            context if context is not None else {"version": version, "ready": True, "owner": "test"}
        )
        if version == MODERN:
            params["_meta"] = {
                "io.modelcontextprotocol/protocolVersion": MODERN,
                "io.modelcontextprotocol/clientCapabilities": {"extensions": extensions or {}},
            }
        response = self.hub.rpc(
            {"jsonrpc": "2.0", "id": 1, "method": method, "params": params}, context
        )
        if "error" in response:
            raise AssertionError(response)
        return response["result"]

    def wait_task(self, task_id):
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            task = self.hub.tasks.get(task_id)
            if task["status"] not in {"working", "input_required"}:
                return task
            time.sleep(0.01)
        self.fail("Task never completed")

    def test_nine_client_upstream_version_combinations(self):
        review_fixture(self, "echo")
        for upstream_version in VERSIONS:
            server_id = "server-" + upstream_version
            probe = self.register(upstream_version, server_id)
            self.assertEqual(probe["protocol_version"], upstream_version)
            for client_version in VERSIONS:
                with self.subTest(client=client_version, upstream=upstream_version):
                    result = self.call(
                        "tools/call",
                        {
                            "name": "hub_call",
                            "arguments": {
                                "name": server_id + "__echo",
                                "arguments": {"message": "안녕"},
                            },
                        },
                        version=client_version,
                    )
                    self.assertEqual(json.loads(result["content"][0]["text"]), {"message": "안녕"})
                    self.assertEqual("resultType" in result, client_version == MODERN)

    def test_search_does_not_execute_unregistered_commands(self):
        self.hub.register({"id": "pending", "transport": "stdio", "command": "/missing"})
        self.assertTrue(self.hub.search("engineering"))
        self.assertNotIn("pending", self.hub.clients)

    def test_native_skills_manifest_and_on_demand_read(self):
        entries = self.call("skills/list", extensions={"io.modelcontextprotocol/skills": {}})[
            "skills"
        ]
        self.assertGreaterEqual(len(entries), 2)
        for entry in entries:
            self.assertTrue(entry["frontmatter"]["description"])
            file = entry["resources"][0]
            read = self.call("resources/read", {"uri": file["uri"]})["contents"][0]["text"].encode()
            self.assertEqual(file["size"], len(read))
            self.assertEqual(file["digest"], "sha256:" + hashlib.sha256(read).hexdigest())

    def test_skill_path_confinement(self):
        for path in [
            "../../README.md",
            "/etc/passwd",
            "references/../../../README.md",
            "..\\README.md",
        ]:
            with self.subTest(path=path), self.assertRaises(RpcError):
                self.hub.skills.read("engineering-playbook", path)

    def test_symlink_escape_blocked(self):
        directory = self.directory / "skills"
        folder = directory / "demo"
        folder.mkdir(parents=True)
        (folder / "SKILL.md").write_text("---\nname: demo\ndescription: Test\n---\n")
        try:
            (folder / "outside.md").symlink_to(ROOT / "README.md")
        except OSError:
            self.skipTest("Symlink creation is not permitted on this platform")
        with self.assertRaises(RpcError):
            Skills(directory).read("demo", "outside.md")

    def test_legacy_handshake_and_unknown_version(self):
        context = {"owner": "test"}
        init = self.hub.rpc(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {"protocolVersion": "2025-06-18", "capabilities": {}},
            },
            context,
        )
        self.assertEqual(init["result"]["protocolVersion"], "2025-06-18")
        not_ready = self.hub.rpc({"jsonrpc": "2.0", "id": 2, "method": "tools/list"}, context)
        self.assertIn("error", not_ready)
        self.hub.rpc({"jsonrpc": "2.0", "method": "notifications/initialized"}, context)
        self.assertIn(
            "result", self.hub.rpc({"jsonrpc": "2.0", "id": 3, "method": "tools/list"}, context)
        )
        unknown = self.hub.rpc(
            {
                "jsonrpc": "2.0",
                "id": 4,
                "method": "ping",
                "params": {"_meta": {"io.modelcontextprotocol/protocolVersion": "1900-01-01"}},
            },
            context,
        )
        self.assertEqual(unknown["error"]["code"], -32022)

    def test_apps_metadata_namespaced_and_host_gated(self):
        self.register()
        plain = self.call("tools/list")["tools"]
        app = next(tool for tool in plain if tool["name"] == "fixture__app")
        self.assertNotIn("ui", app.get("_meta", {}))
        tools = self.call("tools/list", extensions={"io.modelcontextprotocol/ui": {}})["tools"]
        app = next(tool for tool in tools if tool["name"] == "fixture__app")
        uri = app["_meta"]["ui"]["resourceUri"]
        self.assertTrue(uri.startswith("ui://hub/fixture/"))
        content = self.call("resources/read", {"uri": uri})
        self.assertEqual(content["contents"][0]["uri"], uri)

    def test_upstream_skills_are_searchable_with_verified_resources(self):
        self.register()
        search = self.hub.search("remote-review")
        entry = next(item for item in search if item["kind"] == "skill")
        self.assertEqual(entry["name"], "fixture__remote-review")
        result = self.hub.read_resource(entry["uri"])
        self.assertIn("Review carefully", result["contents"][0]["text"])
        client = self.hub.client("fixture")
        client.skill_entries[0]["resources"][0]["digest"] = "sha256:invalid"
        with self.assertRaises(RpcError):
            self.hub.read_resource(entry["uri"])

    def test_saved_remote_skill_uri_cannot_restart_a_disconnected_server(self):
        self.register()
        entry = self.hub.search("remote-review", kind="skill")[0]
        self.hub.configure_catalog({"disabled": {"skill": [entry["name"]]}})
        self.hub.disconnect("fixture")
        with self.assertRaises(RpcError):
            self.hub.read_resource(entry["uri"])
        self.assertNotIn("fixture", self.hub.clients)
        self.hub.probe("fixture")
        with self.assertRaises(RpcError):
            self.hub.read_resource(entry["uri"])

    def test_malformed_upstream_do_not_break_local_tools_or_skills(self):
        for patch_value in (
            {"_meta": None},
            {"_meta": {"ui": None}},
            {"_meta": {"ui": {"visibility": None}}},
            {"execution": None},
        ):
            with self.subTest(patch_value=patch_value):
                self.register()
                client = self.hub.client("fixture")
                with patch.object(
                    client, "_send", return_value={"tools": [{"name": "broken", **patch_value}]}
                ):
                    with self.assertRaises(RpcError):
                        self.hub.probe("fixture")
                self.assertTrue(self.hub.tools())
                self.assertTrue(self.hub.search("notes", kind="local_skill"))

    def test_bad_skill_discovery_does_not_break_local_search(self):
        self.register()
        client = self.hub.client("fixture")
        with patch.object(
            client, "_send", side_effect=[{"tools": []}, {"skills": [{"frontmatter": None}]}]
        ):
            with self.assertRaises(RpcError):
                self.hub.probe("fixture")
        self.assertFalse(client.skill_entries)
        self.assertEqual(
            self.hub.search("notes", kind="local_skill")[0]["name"], "development-workflows"
        )

    def test_manifest_get_refreshes_cached_digest(self):
        self.register()
        client = self.hub.client("fixture")
        client.skill_entries[0]["resources"][0]["digest"] = "sha256:old"
        uri = self.hub.search("remote-review")[0]["uri"]
        self.call("skills/get", {"uri": uri}, extensions={"io.modelcontextprotocol/skills": {}})
        self.assertIn("Review carefully", self.hub.read_resource(uri)["contents"][0]["text"])

    def test_apps_original_tool_alias_and_ambiguity(self):
        self.register()
        result = self.hub.invoke("echo", {"app": "original name"})
        self.assertEqual(json.loads(result["content"][0]["text"])["app"], "original name")
        tools = self.call("tools/list", extensions={"io.modelcontextprotocol/ui": {}})["tools"]
        alias = next(tool for tool in tools if tool["name"] == "echo")
        self.assertEqual(alias["_meta"]["ui"]["visibility"], ["app"])
        self.register(server_id="other")
        with self.assertRaises(RpcError):
            self.hub.invoke("echo", {})
        self.assertIn("content", self.hub.invoke("fixture__echo", {}))

    def test_task_only_legacy_tool_receives_task_augmentation(self):
        self.register("2025-11-25")
        client = self.hub.client("fixture")
        next(tool for tool in client.tools if tool["name"] == "echo")["execution"] = {
            "taskSupport": "required"
        }
        original = client.request

        def strict_request(method, params=None):
            if method == "tools/call":
                self.assertIn("task", params)
            return original(method, params)

        with patch.object(client, "request", side_effect=strict_request):
            self.hub.invoke("fixture__echo", {})

    def test_modern_task_result_and_legacy_task_result(self):
        review_fixture(self, "echo")
        self.register()
        for version in [MODERN, "2025-11-25"]:
            with self.subTest(version=version):
                params = {
                    "name": "hub_call",
                    "arguments": {"name": "fixture__echo", "arguments": {"a": 1}},
                }
                if version != MODERN:
                    params["task"] = {}
                result = self.call(
                    "tools/call",
                    params,
                    version=version,
                    extensions={"io.modelcontextprotocol/tasks": {}},
                )
                task = result if version == MODERN else result["task"]
                self.assertNotIn("owner", task)
                stored = self.wait_task(task["taskId"])
                self.assertEqual(stored["status"], "completed")
                method = "tasks/get" if version == MODERN else "tasks/result"
                completed = self.call(
                    method,
                    {"taskId": task["taskId"]},
                    version=version,
                    extensions={"io.modelcontextprotocol/tasks": {}},
                )
                self.assertIn("result" if version == MODERN else "content", completed)

    def test_upstream_tasks_both_eras(self):
        review_fixture(self, "async")
        for version in [MODERN, "2025-11-25"]:
            self.register(version, "async-" + version)
            task = self.hub.start_task("async-" + version + "__async", {}, "test")
            stored = self.wait_task(task["taskId"])
            self.assertEqual(stored["status"], "completed")
            self.assertIn("Async complete", stored["result"]["content"][0]["text"])

    def test_domain_error_completes_task(self):
        review_fixture(self, "error")
        self.register()
        task = self.hub.start_task("fixture__error", {}, "test")
        result = self.wait_task(task["taskId"])
        self.assertEqual(result["status"], "completed")
        self.assertTrue(result["result"]["isError"])

    def test_cancel_never_resurrects_and_owner_scopes(self):
        self.register()
        task = self.hub.start_task("fixture__delay", {"seconds": 0.15}, "test")
        with self.assertRaises(RpcError):
            self.hub.tasks.get(task["taskId"], "other-owner")
        self.hub.cancel_task(task["taskId"], "test")
        time.sleep(0.25)
        self.assertEqual(self.hub.tasks.get(task["taskId"])["status"], "cancelled")

    def test_persistence_and_interrupted_task_recovery(self):
        task = self.hub.tasks.create("pending", "test")
        with self.hub.tasks.connection() as db:
            task["executorPid"] = 2147483647
            db.execute("UPDATE tasks SET body = ? WHERE id = ?", (json.dumps(task), task["taskId"]))
        replacement = Hub(ROOT / "skills", self.directory)
        self.addCleanup(replacement.close)
        self.assertEqual(replacement.tasks.get(task["taskId"])["status"], "failed")

    def test_second_process_does_not_fail_live_tasks(self):
        task = self.hub.tasks.create("live", "test")
        replacement = Hub(ROOT / "skills", self.directory)
        self.addCleanup(replacement.close)
        self.assertEqual(replacement.tasks.get(task["taskId"])["status"], "working")

    def test_registry_validation(self):
        for bad in [
            [],
            {"id": "../a", "transport": "stdio", "command": "x"},
            {"id": "a", "transport": "stdio", "command": "x", "args": "shell command"},
            {"id": "a", "transport": "http", "url": "http://169.254.169.254/latest"},
            {
                "id": "a",
                "transport": "stdio",
                "command": "x",
                "env": {"KEY": "literal secret value"},
            },
        ]:
            with self.subTest(bad=bad), self.assertRaises(RpcError):
                validate_server(bad)

    def test_real_stdio_hub(self):
        messages = [
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {"protocolVersion": "2025-11-25"},
            },
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/call",
                "params": {"name": "hub_search", "arguments": {"query": "engineering"}},
            },
        ]
        process = subprocess.run(
            [
                sys.executable,
                "-m",
                "joongi_hub",
                "stdio",
                "--state-dir",
                str(self.directory / "stdio"),
            ],
            input="\n".join(json.dumps(m) for m in messages) + "\n",
            text=True,
            encoding="utf-8",
            capture_output=True,
            timeout=10,
            cwd=ROOT,
        )
        self.assertEqual(process.returncode, 0, process.stderr)
        responses = [json.loads(line) for line in process.stdout.splitlines()]
        self.assertEqual(len(responses), 2)
        self.assertIn("engineering-playbook", responses[-1]["result"]["content"][0]["text"])


class HttpHubFixture(HubFixture):
    def setUp(self):
        HubFixture.setUp(self)
        self.server = HubServer(("127.0.0.1", 0), self.hub)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def request(self, method="GET", path="/api/v1/state", body=None, headers=None):
        connection = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=5)
        data = json.dumps(body).encode() if body is not None else None
        from joongi_hub.local_auth import local_token

        auth = (
            {"Authorization": "Bearer " + local_token(self.hub.state_dir)}
            if path == "/mcp"
            else ({"X-Hub-Token": self.server.token} if method == "GET" else {})
        )
        connection.request(
            method,
            path,
            body=data,
            headers={"Content-Type": "application/json", **auth, **(headers or {})},
        )
        response = connection.getresponse()
        raw = response.read()
        result = (response.status, dict(response.getheaders()), raw)
        connection.close()
        return result


class HttpHubTest(HttpHubFixture):
    def test_connection_transfer_is_local_scoped_inactive_and_excludes_credentials(self):
        endpoint = "https://portable.example.invalid/mcp"
        original = {
            "id": "portable",
            "name": "Portable",
            "transport": "http",
            "url": endpoint,
            "auth": {"type": "bearer", "token_env": "PORTABLE_TOKEN"},
            "headers": {"X-Marker": "PRIVATE_HEADER"},
            "policy": {"allowed_tools": ["*"]},
        }
        self.hub.registry.put(original)
        self.hub.registry.put({**original, "id": "query", "url": endpoint + "?access_token=SECRET"})
        self.hub.registry.put({"id": "command", "transport": "stdio", "command": "secret-path"})
        status, _, raw = self.request(path="/api/v1/servers/export")
        self.assertEqual(status, 200)
        export = json.loads(raw)
        self.assertEqual(export["omitted"], 2)
        self.assertEqual(
            export["file"]["servers"],
            [
                {
                    "id": "portable",
                    "name": "Portable",
                    "url": endpoint,
                    "auth": "bearer",
                    "protocol_version": "auto",
                }
            ],
        )
        self.assertNotIn(b"SECRET", raw)
        base = "/api/v1/servers/import"
        payload = export["file"]
        self.assertEqual(self.request("POST", base, payload)[0], 403)
        headers = {"X-Hub-Token": self.server.token}
        self.assertEqual(self.request("POST", base + "/preview", payload, headers)[0], 200)
        self.assertEqual(
            json.loads(self.request("POST", base, payload, headers)[2]),
            {
                "added": [],
                "skipped": ["portable"],
            },
        )
        self.assertEqual(self.hub.registry.list()[0], original)

        row = payload["servers"][0]
        new = {"schema": 1, "servers": [{**row, "id": "restored"}]}
        for change in ({"url": endpoint + "?token=secret"}, {"command": "not-allowed"}):
            invalid = {"schema": 1, "servers": [new["servers"][0], {**row, **change}]}
            self.assertEqual(self.request("POST", base, invalid, headers)[0], 400)
            self.assertNotIn("restored", {item["id"] for item in self.hub.registry.list()})
        self.assertEqual(
            json.loads(self.request("POST", base, new, headers)[2]),
            {
                "added": ["restored"],
                "skipped": [],
            },
        )
        fresh = next(item for item in self.hub.registry.list() if item["id"] == "restored")
        self.assertEqual(fresh["auth"], {"type": "bearer"})
        self.assertEqual(fresh["policy"], {})
        self.assertFalse(fresh["enabled"])
        self.assertNotIn("restored", self.hub.clients)
        self.hub.projects.put(
            {"id": "portable-project", "root": str(self.directory), "common_servers": ["portable"]}
        )
        project_headers = {
            **headers,
            "X-Hub-Profile": "portable-project",
            "X-Hub-Registration": self.hub.scoped("portable-project").registration,
        }
        self.assertEqual(
            json.loads(self.request(path="/api/v1/servers/export", headers=project_headers)[2]),
            {"file": {"schema": 1, "servers": []}, "omitted": 1},
        )
        self.assertEqual(
            json.loads(
                self.request(
                    "POST",
                    base,
                    {"schema": 1, "servers": [row, {**row, "id": "project-only"}]},
                    project_headers,
                )[2]
            ),
            {"added": ["project-only"], "skipped": ["portable"]},
        )
        self.assertNotIn("project-only", {entry["id"] for entry in self.hub.registry.list()})
        target = next(s for s in self.hub.state()["servers"] if s["id"] == "restored")
        self.assertEqual(
            self.request("POST", "/api/v1/servers/restored/enable", {}, headers)[0], 400
        )
        current = {**headers, "X-Hub-Revision": target["connection_revision"]}
        self.assertEqual(
            self.request("POST", "/api/v1/servers/restored/enable", {}, current)[0], 200
        )
        self.assertEqual(self.request("DELETE", "/api/v1/servers/restored", None, current)[0], 400)
        self.assertTrue(
            next(item for item in self.hub.registry.list() if item["id"] == "restored")["enabled"]
        )
        self.assertNotIn("restored", self.hub.clients)

    def test_admin_mutations_are_bound_to_the_reviewed_project(self):
        headers = {"X-Hub-Token": self.server.token}
        path = "/api/v1/projects"
        project = {"id": "changed", "root": str(self.directory)}
        self.assertEqual(self.request("POST", path, project, headers)[0], 200)
        first = json.loads(self.request(path=path, headers=headers)[2])["projects"][0]
        updated = dict(project, name="Changed")
        self.assertEqual(self.request("POST", path, updated, headers)[0], 400)
        edit = {**headers, "X-Hub-Project-Revision": first["revision"]}
        self.assertEqual(self.request("POST", path, updated, edit)[0], 200)
        self.assertEqual(self.request("DELETE", path + "/changed", None, edit)[0], 400)
        self.assertEqual(self.request("POST", path, project, edit)[0], 400)
        project_headers = {**headers, "X-Hub-Profile": "changed"}
        url = "/api/v1/secrets"
        body = {"profile": "changed", "action": "enable"}
        self.assertEqual(self.request("POST", url, body, project_headers)[0], 400)
        project_headers["X-Hub-Registration"] = first["registration"]
        self.assertEqual(self.request("POST", url, body, project_headers)[0], 200)
        self.hub.projects.delete("changed")
        self.hub.projects.put(project)
        self.assertEqual(self.request("POST", url, body, project_headers)[0], 400)
        self.assertEqual(self.request(path=url, headers=project_headers)[0], 400)
        self.assertFalse(self.hub.scoped("changed").secret_manager.state()["enabled"])

    def test_search_filters_and_invalid_limits_return_json_errors(self):
        self.hub.register({"id": "unstarted", "transport": "stdio", "command": sys.executable})
        status, _, body = self.request(
            path="/api/v1/search?q=unstarted&kind=server&detail=summary&limit=5"
        )
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)[0]["kind"], "server")
        self.assertNotIn("unstarted", self.hub.clients)
        for query in ("limit=nope", "limit=1000", "limit=0", "kind=file", "detail=secret"):
            status, _, body = self.request(path="/api/v1/search?" + query)
            self.assertEqual(status, 400)
            self.assertEqual(json.loads(body)["code"], -32602)

    def test_http_panel_and_security_boundaries(self):
        status, headers, body = self.request(path="/")
        self.assertEqual(status, 200)
        self.assertIn(b"<!doctype html", body.lower())
        self.assertIn("frame-ancestors 'none'", headers["Content-Security-Policy"])
        self.assertEqual(self.request(headers={"Host": "evil.example"})[0], 403)
        self.assertEqual(self.request(headers={"Origin": "https://evil.example"})[0], 403)
        self.assertEqual(self.request(headers={"Sec-Fetch-Site": "cross-site"})[0], 403)
        self.assertEqual(self.request("POST", "/api/v1/servers", {})[0], 403)
        session = json.loads(self.request(path="/api/v1/session")[2])
        status, _, _ = self.request(
            "POST",
            "/api/v1/servers",
            {"id": "test", "transport": "stdio", "command": "missing"},
            {"X-Hub-Token": session["token"]},
        )
        self.assertEqual(status, 200)
        self.assertEqual(self.request(path="/static/../../README.md")[0], 404)

    def test_http_modern_and_legacy_sessions(self):
        request = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "server/discover",
            "params": {"_meta": {"io.modelcontextprotocol/protocolVersion": MODERN}},
        }
        status, _, body = self.request("POST", "/mcp", request)
        self.assertEqual(status, 200)
        self.assertIn(MODERN, json.loads(body)["result"]["supportedVersions"])
        init = {
            "jsonrpc": "2.0",
            "id": 2,
            "method": "initialize",
            "params": {"protocolVersion": "2025-11-25"},
        }
        _, headers, _ = self.request("POST", "/mcp", init)
        session = {"Mcp-Session-Id": headers["Mcp-Session-Id"]}
        self.assertEqual(
            self.request(
                "POST", "/mcp", {"jsonrpc": "2.0", "method": "notifications/initialized"}, session
            )[0],
            202,
        )
        _, _, body = self.request(
            "POST", "/mcp", {"jsonrpc": "2.0", "id": 3, "method": "tools/list"}, session
        )
        self.assertIn("tools", json.loads(body)["result"])
        self.assertEqual(self.request("DELETE", "/mcp", headers=session)[0], 204)

    def test_stdio_bridge_uses_running_panel(self):
        atomic_json(
            self.directory / "endpoint.json",
            {"pid": os.getpid(), "url": f"http://127.0.0.1:{self.server.server_port}"},
        )
        task = self.hub.tasks.create("marker", "test")
        # Connection discovery performed in the panel must be visible through stdio.
        self.hub.register(
            {
                "id": "shared",
                "transport": "stdio",
                "command": sys.executable,
                "args": [str(FIXTURE)],
            }
        )
        self.hub.probe("shared")
        request = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {
                "name": "hub_search",
                "arguments": {"query": "remote-review"},
                "_meta": {"io.modelcontextprotocol/protocolVersion": MODERN},
            },
        }
        result = subprocess.run(
            [
                sys.executable,
                "-m",
                "joongi_hub",
                "stdio",
                "--mode",
                "hybrid",
                "--state-dir",
                str(self.directory),
            ],
            input=json.dumps(request) + "\n",
            text=True,
            encoding="utf-8",
            capture_output=True,
            cwd=ROOT,
            timeout=10,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("shared__remote-review", result.stdout)
        self.assertEqual(self.hub.tasks.get(task["taskId"])["status"], "working")
        invalid = subprocess.run(
            [
                sys.executable,
                "-m",
                "joongi_hub",
                "stdio",
                "--mode",
                "hybrid",
                "--state-dir",
                str(self.directory),
            ],
            input="[]\n",
            text=True,
            encoding="utf-8",
            capture_output=True,
            cwd=ROOT,
            timeout=10,
        )
        self.assertEqual(invalid.returncode, 0, invalid.stderr)
        self.assertEqual(json.loads(invalid.stdout)["error"]["code"], -32600)

    def test_http_upstream_actual_transport_both_eras(self):
        for version in [MODERN, "2025-11-25"]:
            fixture = Fixture(version)

            class FixtureHandler(BaseHTTPRequestHandler):
                def log_message(self, *args):
                    pass

                def do_POST(self):
                    body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                    result = self.server.fixture.handle(body)
                    encoded = json.dumps(result).encode()
                    self.send_response(200 if result else 202)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(encoded)))
                    self.end_headers()
                    self.wfile.write(encoded)

            server = ThreadingHTTPServer(("127.0.0.1", 0), FixtureHandler)
            server.fixture = fixture
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                server_id = "http-" + version
                self.hub.register(
                    {
                        "id": server_id,
                        "transport": "http",
                        "url": f"http://127.0.0.1:{server.server_port}/mcp",
                    }
                )
                self.hub.probe(server_id)
                with self.assertRaises(RpcError) as consent:
                    self.hub.invoke(server_id + "__echo", {"transport": "http"})
                self.hub.tool_policy.decide(consent.exception.data["approval_id"], True)
                result = self.hub.invoke(server_id + "__echo", {"transport": "http"})
                self.assertEqual(json.loads(result["content"][0]["text"]), {"transport": "http"})
            finally:
                server.shutdown()
                server.server_close()


if __name__ == "__main__":
    unittest.main()
