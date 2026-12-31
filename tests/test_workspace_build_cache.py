"""In-memory BuildKit fixtures. No Docker command or real socket access."""

import json
import stat
import subprocess
import unittest
from contextlib import ExitStack
from types import SimpleNamespace
from unittest.mock import Mock, patch

from joongi_hub import workspace_build_cache as cache

MIB = 1024**2
NOW = 1767225600  # 2026-01-01 UTC
KEY = "a" * 25
OTHER = "b" * 25
DAEMON = "1a234567-1234-1234-1234-123456789abc"
SOCKET = "/fixture/docker.sock"
BUILDER = "joongi-test"
WORKER = "buildx_buildkit_joongi-test0"
REPORT = f"{'w' * 25} oci overlayfs github.com/moby/buildkit v0.31.0"
SOCK_ADDR = "unix:///run/buildkit/buildkitd.sock"


def record(key=KEY, **changes):
    return {
        "id": key,
        "size": 64 * MIB,
        "usageCount": 2,
        "createdAt": "2025-11-30T13:09:00Z",
        "lastUsedAt": "2025-12-01T09:00:00+09:00",
        "mutable": False,
        "shared": False,
        "inUse": False,
        "recordType": "regular",
        "parents": None,
        "description": "private build details",
        **changes,
    }


class Engine:
    """Only accept an explicit local socket and exec in the inspected container."""

    def __init__(self):
        self.daemon = DAEMON
        self.uid = "c" * 64
        self.report = REPORT
        self.state = "running|true"
        self.volume = WORKER + "_state"
        self.volume_attrs = "local|local|"
        self.created = "2025-12-01T12:33:00Z"
        self.mount = "/fixture/volumes/builder"
        self.image_id = "d" * 64
        self.image = "moby/buildkit:buildx-stable-1"
        self.holders = ""
        self.calls = []
        self.rows = [record(), record(OTHER, inUse=True, size=512 * MIB)]
        self.behavior = "normal"

    def command(self, args, *, limit=None, timeout=None):
        if args[:3] != ["docker", "--host", "unix://" + SOCKET]:
            raise AssertionError(args)
        cmd = args[3:]
        self.calls.append(cmd)
        if cmd == ["info", "--format", "{{.ID}}"]:
            return self.daemon
        if cmd[:2] == ["container", "inspect"] and cmd[-1] == WORKER:
            return (
                f"{self.uid}|/{WORKER}|{self.state}|2025-12-01T12:34:56.123456789Z|"
                f"sha256:{self.image_id}|{self.image}|/usr/bin/buildkitd|"
                f"volume:local:{self.volume}:true|{self.mount}"
            )
        if cmd[:2] == ["volume", "inspect"] and cmd[-1] == self.volume:
            return f"{self.volume}|{self.volume_attrs}|{self.created}|{self.mount}"
        if cmd[:2] == ["container", "ls"] and "volume=" + WORKER + "_state" in cmd:
            return self.uid + self.holders
        if cmd[:5] != ["exec", self.uid, "/usr/bin/buildctl", "--addr", SOCK_ADDR]:
            raise AssertionError(cmd)
        operation = cmd[5:]
        if operation[:3] == ["debug", "workers", "--format"]:
            return self.report
        if operation[:3] == ["du", "--format", "{{json .}}"] and limit:
            rows = self.rows
            if self.behavior == "duplicate_field":
                return '[{"shared":true,' + json.dumps(rows[0])[1:] + "]"
            if self.behavior == "buildx":
                return '{"Size":"67.11MB","LastUsedAt":"2 weeks ago","ID":"a"}'
            if "--filter" in operation and self.behavior != "ignore_filter":
                selector = operation[operation.index("--filter") + 1]
                if selector == "id==none":
                    return "null"
                if self.behavior == "reused_during_scan":
                    return json.dumps([record(usageCount=4)])
                rows = [row for row in rows if selector == "id==" + row["id"]]
            return json.dumps(rows)
        if operation[:3] == ["prune", "--format", "{{json .}}"] and timeout:
            if self.behavior == "timeout":
                raise subprocess.TimeoutExpired("fixture", 45)
            if (
                operation.count("--filter") != 1
                or operation[operation.index("--filter") + 1] != "id==" + KEY
            ):
                raise AssertionError(operation)
            removed = {**self.rows[0], "recordType": ""}
            if self.behavior == "reused":
                self.rows[0]["inUse"] = True
            else:
                self.rows = self.rows[1:]
            if self.behavior == "changed_worker":
                self.uid = "e" * 64
            if self.behavior == "other_disappeared":
                self.rows = []
            if self.behavior == "no_report":
                return ""
            if self.behavior == "wrong_id":
                removed["id"] = OTHER
            if self.behavior == "wrong_size":
                removed["size"] += 1
            if self.behavior == "wrong_uses":
                removed["usageCount"] += 1
            if self.behavior == "new_parent":
                removed["parents"] = [OTHER]
            if self.behavior == "other_changed":
                self.rows[0]["usageCount"] += 1
            if self.behavior == "multiple":
                return json.dumps(removed) + "\n" + json.dumps(record(OTHER))
            return json.dumps(removed)
        raise AssertionError(cmd)

    def mutations(self):
        return [args for args in self.calls if "prune" in args]


class BuildCache(unittest.TestCase):
    def setUp(self):
        self.runtime = Engine()
        self.config = {"docker_socket": SOCKET, "builder": BUILDER, "cache_mib": 512}
        self.socket = SimpleNamespace(
            st_mode=stat.S_IFSOCK, st_ino=7, st_dev=3, st_uid=123, st_ctime_ns=556677
        )
        stack = ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(patch.object(cache.Path, "lstat", return_value=self.socket))
        stack.enter_context(patch.object(cache, "time", SimpleNamespace(time=lambda: NOW)))
        self.allow = Mock(return_value=True)

    def preview(self):
        return cache.scan(self.runtime, self.config, now=NOW)

    def remove(self, preview):
        return cache.remove(
            self.runtime,
            self.config,
            preview["identity"],
            preview["entries"][0],
            authorize=self.allow,
        )

    def test_preview_excludes_shared_mutable_unknown_and_related_records(self):
        self.runtime.rows += [
            record("c" * 25, shared=True),
            record("d" * 25, mutable=True),
            record("e" * 25, shared=None),
            record("f" * 25, recordType="exec.cachemount"),
            record("g" * 25, lastUsedAt=None),
            record("h" * 25, lastUsedAt="2025-12-25T00:00:00Z"),
            record("i" * 25),
            record("j" * 25, parents=["i" * 25]),
            record("k" * 25, lastUsedAt="2 weeks ago", size="12MB"),
        ]
        result = self.preview()
        (candidate,) = result["entries"]
        self.assertEqual(candidate["id"], KEY)
        self.assertEqual(candidate["last_used"], 1764547200)
        self.assertEqual(candidate["size_bytes"], 64 * MIB)
        self.assertEqual(candidate["uses"], 2)
        self.assertEqual(result["used_bytes"], (512 + 7 * 64) * MIB)
        self.assertEqual(
            result["excluded"],
            {
                "shared": 1,
                "in_use": 1,
                "mutable_or_other": 2,
                "unknown": 3,
                "linked": 2,
                "recent": 1,
            },
        )
        self.assertEqual(self.runtime.mutations(), [])
        for private in (SOCKET, BUILDER, DAEMON, self.runtime.uid, "private build details"):
            self.assertNotIn(private, json.dumps(result))

    def test_untrusted_config_and_non_socket_fail_before_runtime(self):
        for changes in (
            {"builder": "default"},
            {"builder": "joongi-test\nprune"},
            {"docker_socket": "tcp://remote"},
            {"docker_socket": "/a/../b"},
            {"cache_days": 0},
            {"cache_days": True},
            {"cache_mib": -1},
        ):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                cache.scan(self.runtime, {**self.config, **changes})
        self.socket.st_mode = stat.S_IFLNK
        with self.assertRaises(ValueError):
            self.preview()
        self.assertEqual(self.runtime.calls, [])

    def test_inactive_ambiguous_or_shared_worker_cannot_be_scanned(self):
        for field, replacement in (
            ("report", REPORT.replace("oci", "containerd")),
            ("report", REPORT.replace("overlayfs", "stargz")),
            ("report", REPORT.replace("github.com", "unknown")),
            ("report", REPORT + "\n" + REPORT),
            ("image", "another/buildkit:latest"),
            ("volume_attrs", "local|local|custom"),
            ("volume_attrs", "plugin|global|"),
            ("report", REPORT + "Error: unavailable\n"),
            ("daemon", ""),
            ("state", "paused|true"),
            ("volume", "another"),
            ("holders", "\n" + "f" * 64),
        ):
            self.runtime = Engine()
            setattr(self.runtime, field, replacement)
            with self.subTest(field=field), self.assertRaises(ValueError):
                self.preview()
            self.assertFalse(any("du" in cmd for cmd in self.runtime.calls))
            self.assertEqual(self.runtime.mutations(), [])

    def test_ambiguous_graph_or_identifier_aborts_instead_of_guessing(self):
        for invalid in (
            record(),
            record("match.*"),
            record("c" * 25, parents=["bad.*"]),
            record("c" * 25, parents=["q" * 25]),
            record("too_short"),
            {k: v for k, v in record("l" * 25).items() if k != "parents"},
        ):
            self.runtime.rows = [record(), invalid]
            with self.assertRaises(ValueError):
                self.preview()
        self.runtime.behavior = "duplicate_field"
        with self.assertRaises(ValueError):
            self.preview()
        self.assertEqual(self.runtime.mutations(), [])

    def test_reuse_new_reference_change_or_stale_approval_never_prunes(self):
        preview = self.preview()
        for changes in (
            {"usageCount": 3},
            {"usageCount": True},
            {"lastUsedAt": "2025-12-10T00:00:01Z"},
            {"mutable": True},
            {"inUse": True},
            {"shared": True},
            {"recordType": "frontend"},
            {"size": "4567"},
            {"description": "changed"},
            {"parents": [OTHER]},
        ):
            self.runtime.rows[0] = record(**changes)
            with self.subTest(changes=changes):
                self.assertFalse(self.remove(preview))
        self.runtime.rows[0] = record()
        self.runtime.rows[1]["parents"] = [KEY]
        self.assertFalse(self.remove(preview))
        self.runtime.rows[1]["parents"] = []
        self.config["cache_days"] = 8
        self.assertFalse(self.remove(preview))
        self.config["cache_days"] = 7
        self.runtime.rows[1]["size"] = 512 * MIB - 1
        self.assertFalse(self.remove(preview))
        self.allow.assert_not_called()
        self.assertEqual(self.runtime.mutations(), [])

    def test_replaced_socket_daemon_or_container_invalidates_preview(self):
        preview = self.preview()
        self.runtime.calls.clear()
        self.socket.st_ino += 1
        self.assertFalse(self.remove(preview))
        self.socket.st_ino -= 1
        self.runtime.daemon = DAEMON.replace("1a", "2a")
        self.assertFalse(self.remove(preview))
        self.runtime.daemon = DAEMON
        self.runtime.uid = "e" * 64
        self.assertFalse(self.remove(preview))
        self.allow.assert_not_called()
        self.assertFalse(any("exec" in cmd for cmd in self.runtime.calls))
        self.assertEqual(self.runtime.mutations(), [])

    def test_replaced_target_never_executes_even_buildctl_debug(self):
        preview = self.preview()
        for key, value in (
            ("daemon", DAEMON.replace("1a", "2a")),
            ("uid", "e" * 64),
            ("image", "moby/buildkit:v0.31.0"),
            ("image_id", "a" * 64),
            ("created", "2025-12-01T12:33:01Z"),
            ("mount", "/fixture/volume-copy"),
        ):
            self.runtime = Engine()
            setattr(self.runtime, key, value)
            with self.subTest(change=key):
                self.assertFalse(self.remove(preview))
                self.assertFalse(any(cmd[0] == "exec" for cmd in self.runtime.calls))
        self.allow.assert_not_called()

    def test_changed_oci_worker_rejected_before_cache_query(self):
        preview = self.preview()
        self.runtime.calls.clear()
        self.runtime.report = REPORT.replace("w" * 25, "z" * 25)
        self.assertFalse(self.remove(preview))
        self.assertFalse(any("du" in cmd for cmd in self.runtime.calls))
        self.assertFalse(self.runtime.mutations())

    def test_only_read_only_wsl_library_bind_is_optional(self):
        self.preview()
        template = next(c[-2] for c in self.runtime.calls if c[:2] == ["container", "inspect"])
        for condition in (
            'eq .Type "bind"',
            'eq .Source "/usr/lib/wsl"',
            'eq .Destination "/usr/lib/wsl"',
            "eq .RW false",
        ):
            self.assertIn(condition, template)

    def test_authorization_must_explicitly_accept_latest_scan(self):
        preview = self.preview()
        self.runtime.rows[1]["size"] = 513 * MIB
        for result in (False, None, 1, "yes"):
            self.allow.return_value = result
            self.assertFalse(self.remove(preview))
            current, item = self.allow.call_args.args
            self.assertEqual(current["used_bytes"], 577 * MIB)
            self.assertEqual(item, preview["entries"][0])
        self.assertEqual(self.runtime.mutations(), [])

    def test_socket_replacement_while_authorizing_never_prunes(self):
        def replace_socket(current, selected):
            self.socket.st_ino += 1
            return True

        self.allow.side_effect = replace_socket
        self.assertFalse(self.remove(self.preview()))
        self.allow.assert_called_once()
        self.assertEqual(self.runtime.mutations(), [])

    def test_unsupported_filters_and_changed_filtered_record_are_not_pruned(self):
        preview = self.preview()
        self.runtime.behavior = "ignore_filter"
        with self.assertRaises(ValueError):
            self.remove(preview)
        self.runtime.behavior = "reused_during_scan"
        self.assertFalse(self.remove(preview))
        self.allow.assert_not_called()
        self.assertEqual(self.runtime.mutations(), [])

    def test_only_verified_exact_id_is_requested_and_confirmed_once(self):
        preview = self.preview()
        self.assertTrue(self.remove(preview))
        self.assertFalse(self.remove(preview))
        self.allow.assert_called_once()
        (mutation,) = self.runtime.mutations()
        self.assertEqual(
            mutation,
            [
                "exec",
                "c" * 64,
                "/usr/bin/buildctl",
                "--addr",
                SOCK_ADDR,
                "prune",
                "--format",
                "{{json .}}",
                "--filter",
                f"id=={KEY}",
                "--keep-duration",
                "168h",
                "--keep-storage-min",
                "603.979776",
            ],
        )
        self.assertEqual([r["id"] for r in self.runtime.rows], [OTHER])
        self.assertFalse(any("buildx" in op for op in self.runtime.calls))

    def test_decimal_storage_threshold_never_truncates_into_reserved_bytes(self):
        # 1024.000024 MB truncates to one byte less if passed as an unadjusted float.
        self.runtime.rows[0]["size"] = 487129112
        self.assertTrue(self.remove(self.preview()))
        (mutation,) = self.runtime.mutations()
        self.assertGreaterEqual(int(float(mutation[-1]) * 1e6), 1024000024)

    def test_empty_or_ambiguous_buildctl_response_cannot_authorize_changes(self):
        self.runtime.behavior = "buildx"
        with self.assertRaises(ValueError):
            self.preview()
        self.runtime.behavior = "normal"
        self.runtime.rows = []
        self.assertFalse(self.preview()["entries"])
        self.assertFalse(self.runtime.mutations())

    def test_relative_time_rounded_invalid_or_inconsistent_metadata_is_excluded(self):
        for changes in (
            {"size": "2.56MB"},
            {"size": str(64 * MIB)},
            {"size": 64.5},
            {"size": True},
            {"size": 2**63},
            {"lastUsedAt": "3 years ago"},
            {"lastUsedAt": "2024-01-01"},
            {"lastUsedAt": "2025-12-12T12:00:00+01:86"},
            {"usageCount": True},
            {"createdAt": "2025-12-14T12:00:00Z"},
            {"inUse": None},
            {"shared": 0},
        ):
            self.runtime.rows[0] = record(**changes)
            with self.subTest(changes=changes):
                self.assertFalse(self.preview()["entries"])
        self.assertFalse(self.runtime.mutations())

    def test_missing_confirmation_or_command_timeout_is_never_success_or_retried(self):
        for behavior in (
            "reused",
            "other_disappeared",
            "changed_worker",
            "no_report",
            "wrong_id",
            "wrong_size",
            "wrong_uses",
            "new_parent",
            "other_changed",
            "multiple",
            "timeout",
        ):
            self.runtime = Engine()
            self.runtime.behavior = behavior
            error = subprocess.TimeoutExpired if behavior == "timeout" else ValueError
            with self.subTest(behavior=behavior), self.assertRaises(error):
                self.remove(self.preview())
            self.assertEqual(len(self.runtime.mutations()), 1)
