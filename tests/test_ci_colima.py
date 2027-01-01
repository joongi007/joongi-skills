"""Exercise the CI decision and cleanup paths without a runner, VM or real credentials."""

import base64
import io
import json
import os
import subprocess
import tempfile
import unittest
from contextlib import ExitStack, redirect_stdout
from pathlib import Path
from unittest.mock import Mock, call, patch

from joongi_hub import colima_probe, workspace_colima
from joongi_hub._vendor import yaml
from scripts import ci_colima as ci
from scripts.ci_colima_install import RELEASES
from tests import test_colima_live

SHA = "a" * 40
OTHER = "b" * 40
PRIVATE = "/private/path?token=not-a-credential"


class Scheduling(unittest.TestCase):
    def test_pr_uses_merge_base_and_tracks_renames_without_publishing_paths(self):
        for change, expected in (
            (b"joongi_hub/workspace_colima.py\0", "true"),
            (b"tests/fixtures/k3s.py\0docs/renamed.md\0", "true"),
            (b".github/workflows/colima.yml\0", "true"),
            (b"docs/fix.md\0skills/other/SKILL.md\0", "false"),
            (b"docs/name\njoongi_hub/workspace.py\0", "false"),
        ):
            with (
                self.subTest(change=change),
                patch.dict(os.environ, {"PR_BASE": SHA, "PR_HEAD": OTHER}),
                patch.object(ci.subprocess, "check_output", return_value=change) as git,
                redirect_stdout(io.StringIO()) as output,
            ):
                ci.scope()
                self.assertEqual(output.getvalue(), f"colima={expected}\n")
                command = git.call_args.args[0]
                self.assertIn("--no-renames", command)
                self.assertEqual(command[-2:], [SHA + "..." + OTHER, "--"])
        with (
            patch.dict(os.environ, {"PR_BASE": "--output=unsupported", "PR_HEAD": OTHER}),
            patch.object(ci.subprocess, "check_output") as git,
            self.assertRaises(ValueError),
        ):
            ci.scope()
        git.assert_not_called()

    def test_release_candidate_is_opt_in_and_mac_depends_on_linux(self):
        def workflow(name):
            return yaml.safe_load((ci.ROOT / ".github/workflows" / name).read_bytes())

        pages = workflow("pages.yml")["jobs"]["checks"]
        self.assertIn("workflow_dispatch", pages["with"]["verify_colima"])
        self.assertIn("inputs.verify_colima", pages["with"]["verify_colima"])
        check = workflow("check.yml")["jobs"]
        linux = check["colima-linux"]
        self.assertIn("needs.publication.outputs.colima == 'true'", linux["if"])
        self.assertIn("|| inputs.verify_colima", linux["if"])
        self.assertIs(linux["with"]["mac"], False)
        self.assertIs(check["colima-intel"]["with"]["mac"], True)
        self.assertIn("colima-linux", check["colima-intel"]["needs"])
        vm = workflow("colima.yml")["jobs"]["vm"]
        self.assertIn("macos-26-intel", vm["runs-on"])
        self.assertIn("ubuntu-24.04", vm["runs-on"])
        self.assertEqual(vm["timeout-minutes"], 60)
        self.assertEqual(vm["steps"][-1]["if"], "always()")
        self.assertEqual(
            vm["steps"][-1]["with"]["path"].split("/")[-1], "joongi-colima-report.json"
        )

    def test_only_confirmed_unassigned_jobs_on_the_same_sha_are_retry_candidates(self):
        job: dict[str, object] = {
            "head_sha": SHA,
            "status": "completed",
            "conclusion": "failure",
            "steps": [],
            "runner_id": None,
            "runner_name": "",
            "started_at": None,
        }
        for attempt in (1, 2):
            decision = ci.runner_evidence(job, SHA, github_unassigned=True, attempt=attempt)
            self.assertEqual(decision["assignment"], "unassigned")
            self.assertTrue(decision["retry_eligible"])
            self.assertEqual(decision["retry_after_seconds"], 30 * attempt)
        self.assertFalse(ci.runner_evidence(job, SHA)["retry_eligible"])
        for changes, sha, attempt in (
            ({}, OTHER, 1),
            ({}, SHA, 3),
            ({"runner_id": 4}, SHA, 1),
            ({"steps": [{"conclusion": "failure"}]}, SHA, 1),
            ({"conclusion": "cancelled"}, SHA, 1),
            ({"status": "queued"}, SHA, 1),
            ({"started_at": "2027-01-01T09:00:00Z"}, SHA, 1),
        ):
            with self.subTest(changes=changes, sha=sha, attempt=attempt):
                result = ci.runner_evidence(
                    {**job, **changes}, sha, github_unassigned=True, attempt=attempt
                )
                self.assertFalse(result["retry_eligible"])

    def test_wait_excludes_execution_time_and_missing_api_data_is_unknown(self):
        job: dict[str, object] = {
            "runner_name": "test",
            "status": "in_progress",
            "created_at": "2027-01-01T09:00:00Z",
            "started_at": "2027-01-01T09:00:04Z",
            "completed_at": "2027-01-01T09:10:04Z",
        }
        env = {
            "GITHUB_REPOSITORY": "example/repo",
            "GITHUB_RUN_ID": "10",
            "GITHUB_RUN_ATTEMPT": "1",
            "RUNNER_NAME": "test",
            "GITHUB_SHA": SHA,
        }
        with (
            patch.dict(os.environ, env, clear=True),
            patch.object(ci.subprocess, "check_output") as api,
        ):
            api.return_value = json.dumps({"jobs": [job]})
            result = ci.allocation()
            self.assertEqual(result["runner_wait_seconds"], 4)
            self.assertEqual(result["assignment"], "assigned")
            api.side_effect = subprocess.TimeoutExpired(["gh"], 12)
            self.assertEqual(ci.allocation(), {"assignment": "unknown", "retry_eligible": False})


class Harness(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        enter = self.stack.enter_context
        self.root = Path(enter(tempfile.TemporaryDirectory())).resolve()
        self.home = self.root / "home"
        self.home.mkdir()
        self.summary = self.root / "summary.md"
        env = {
            "HOME": str(self.home),
            "GITHUB_ACTIONS": "true",
            "RUNNER_ENVIRONMENT": "github-hosted",
            "RUNNER_ARCH": "X64",
            "RUNNER_OS": "Linux",
            "RUNNER_TEMP": str(self.root),
            "GITHUB_STEP_SUMMARY": str(self.summary),
            "DOCKER_HOST": PRIVATE,
            "KUBECONFIG": PRIVATE,
            "GH_TOKEN": PRIVATE,
        }
        enter(patch.dict(os.environ, env, clear=True))
        enter(patch.object(Path, "home", return_value=self.home))
        enter(patch.object(ci.sys, "platform", "linux"))
        enter(patch.object(ci.platform, "machine", return_value="x86_64"))
        self.output = enter(redirect_stdout(io.StringIO()))
        self.command = enter(patch.object(colima_probe, "command"))
        self.process_run = enter(patch.object(ci.subprocess, "run"))
        enter(patch.object(workspace_colima.workspace_disks, "platform_name", return_value="linux"))
        self.log = ci.Log(self.root / "joongi-colima-report.json")
        self.box = ci.Sandbox(self.root)

    def fake(self):
        box = Mock(before=ci.context_hashes())
        box.test.return_value = {"errors": 0, "skipped": 0, "failures": 0}
        box.remaining.return_value = {"remaining": 0}
        box.cleanup.return_value = {"remaining": 0}
        return box

    def simulate_vm(self, interruption=None):
        # Retain the real setup transaction and its inode proofs. No client is invoked.
        def boot(vm, policy):
            self.profile = Path(vm["base"]) / vm["name"]
            self.instance = Path(vm["instance"])
            self.disk = self.instance.parent / "_disks" / self.instance.name
            self.disk.mkdir(parents=True)
            (self.disk / "datadisk").touch()
            if interruption:
                raise interruption
            self.profile.mkdir()
            (self.profile / "colima.yaml").write_bytes(b"runtime: docker")
            self.instance.mkdir()

        def inspect(vm):
            return {"paths": colima_probe.identity(vm)}, "first-boot"

        self.stack.enter_context(patch.object(workspace_colima, "_boot", side_effect=boot))
        self.stack.enter_context(patch.object(workspace_colima, "_verify_share"))
        self.stack.enter_context(patch.object(colima_probe, "inspect", side_effect=inspect))

    def delete(self, vm, *args, timeout):
        self.assertEqual(args, ("colima", "delete", "--profile", vm["name"], "--force", "--data"))
        self.assertEqual(timeout, 160)
        self.assertEqual(Path(vm["instance"]), self.instance)
        for item in (self.profile, self.instance, self.disk):
            if item.exists():
                item.rename(self.box.private / ("deleted-" + item.parent.name))

    def test_private_profile_sizes_match_the_disposable_runner(self):
        for system, platform in (("Linux", "linux"), ("macOS", "darwin")):
            with (
                self.subTest(system=system),
                patch.object(ci.sys, "platform", platform),
                patch.dict(os.environ, RUNNER_OS=system),
            ):
                self.box = ci.Sandbox(self.root)
                self.simulate_vm()
                self.box.boot()
                vm = self.box.vm
                self.assertEqual(vm["cpus"], 3 if system == "macOS" else 2)
                self.assertEqual((vm["memory"], vm["disk"]), (4, 20))
                self.assertTrue(vm["managed"] and vm["kubernetes"])
                self.assertEqual(self.box.env["COLIMA_HOME"], vm["base"])
                self.assertEqual(self.box.env["JOONGI_COLIMA_PROFILE"], vm["name"])
                roots = (self.box.private, self.box.share, Path(vm["home"]))
                Path(self.box.env["KUBECONFIG"]).write_text(PRIVATE)
                (roots[2] / ".docker").mkdir()
                self.command.side_effect = self.delete
                self.assertEqual(self.box.cleanup(), {"remaining": 0})
                self.assertFalse(any(root.exists() for root in roots))
                self.command.assert_called_once()
                self.command.reset_mock()

    def test_unexpected_lifecycle_state_only_reports_stable_reasons(self):
        exc = ci.LifecycleError(
            {"state": "stopped", "markers": ["vm_start", PRIVATE], "reason": "colima_boot_vm"},
            {"note": PRIVATE},
        )
        evidence = ci.safe_row(ci.failure(exc))
        self.assertEqual(evidence["vm_state"], "stopped")
        self.assertEqual(evidence["markers"], ["vm_start"])
        self.assertEqual(evidence["reason"], "colima_boot_vm")
        self.assertNotIn(PRIVATE, str(exc) + json.dumps(evidence))
        unknown = ci.LifecycleError({"state": PRIVATE}, {"note": PRIVATE})
        self.assertNotIn(PRIVATE, json.dumps(ci.safe_row(ci.failure(unknown))))

    def test_driver_log_retains_only_categories_and_skips_command_lines(self):
        log = self.root / "ha.stderr.log"
        events = [
            {"msg": "qCmd.Args: -drive private.datadisk,netdev=private " + PRIVATE},
            {"msg": "qemu[stderr]: Failed to get write lock on " + PRIVATE},
            {"msg": "qemu[stderr]: Could not access KVM kernel module: Permission denied"},
            {"msg": PRIVATE, "level": "error", "error": "Cannot allocate memory"},
        ]
        log.write_text(PRIVATE + "\n" + "\n".join(json.dumps(row) for row in events))
        self.assertEqual(
            ci.driver_errors(self.root),
            ["kvm", "kvm_open", "locked", "memory", "permissions", "qemu"],
        )
        self.assertEqual(ci.safe_row({"driver": [PRIVATE, "locked"]}), {"driver": ["locked"]})
        log.unlink()
        self.assertEqual(ci.driver_errors(self.root), [])

    def test_disposable_boot_probe_preserves_only_known_checkpoints(self):
        raw = f"guest_ready\n{PRIVATE}\ndocker_ready"
        with patch.object(colima_probe, "ssh", side_effect=[raw, OSError(PRIVATE)]):
            self.assertEqual(ci.boot_progress({}), ["guest_ready", "docker_ready"])
            self.assertEqual(ci.boot_progress({}), [])
        self.assertEqual(
            ci.safe_row({"progress": [PRIVATE, "api_ready"]}), {"progress": ["api_ready"]}
        )

    def test_partial_boot_with_only_a_disk_still_uses_confirmed_ownership(self):
        self.simulate_vm(colima_probe.Unavailable("colima_boot_download"))
        self.command.side_effect = self.delete
        self.assertEqual(ci.sequence(self.log, self.box), 1)
        self.assertEqual(self.log.data["boot"]["reason"], "colima_boot_download")
        self.assertEqual(self.log.data["cleanup"]["state"], "passed")
        self.assertEqual(self.log.data["cleanup"]["remaining"], 0)
        self.command.assert_called_once()

    @unittest.skipUnless(os.name == "posix", "POSIX queue and Unix sockets")
    def test_worker_wakes_only_for_real_demand_and_retires_after_both_jobs(self):
        from joongi_hub import workspace, workspace_runtime
        from tests.test_workspace import Backend
        from tests.test_workspace_colima import snapshot

        self.simulate_vm()
        self.box.boot()
        runtime = Backend()
        pulses = []

        def verify(vm):
            if workspace_colima._binding(self.box.workspace)[1]["state"] == "stopped":
                raise colima_probe.Unavailable()

        def invoke(*args, timeout=20):
            if args[:2] == ("git", "init"):
                marker = Path(args[-1]) / ".git"
                marker.mkdir()
                (marker / "HEAD").touch()
                return
            self.assertEqual(args[-2:], ("worker", "--once"))
            self.assertEqual(args[-3], str(self.box.workspace.directory.parent))
            pulses.append(timeout)
            self.assertLess(len(pulses), 10)
            workspace._dispatch(self.box.workspace, runtime, True, False, None)
            for key in runtime.states:
                runtime.states[key] = "succeeded"

        with (
            patch.object(self.box, "cmd", side_effect=invoke),
            patch.object(self.box, "measure") as measure,
            patch.object(ci.time, "sleep"),
            patch.object(colima_probe, "verify", side_effect=verify),
            patch.object(workspace_colima, "_running", return_value=False),
            patch.object(workspace_colima, "_dedicated", return_value=True),
            patch.object(workspace_colima, "_boot") as reboot,
            patch.object(workspace, "host_sample", side_effect=lambda d, p: snapshot(p)),
            patch.object(workspace_runtime, "host_sample", return_value={"error": "offline"}),
        ):
            self.box.idle()
            reboot.assert_not_called()
            self.box.resume()
            reboot.assert_called_once()
            self.assertEqual(measure.call_count, 2)
        self.assertEqual(len(runtime.started), 2)
        self.assertNotEqual(*runtime.started)
        self.assertFalse(runtime.states)
        self.assertEqual(
            [c.args[1:3] for c in self.command.call_args_list],
            [("colima", "stop"), ("colima", "stop")],
        )

    def test_cancelled_boot_also_recovers_the_stored_setup_identity(self):
        self.simulate_vm(KeyboardInterrupt())
        self.command.side_effect = self.delete
        with self.assertRaises(KeyboardInterrupt):
            ci.sequence(self.log, self.box)
        self.assertEqual(self.log.data["boot"]["state"], "cancelled")
        self.assertEqual(self.log.data["cleanup"]["state"], "passed")
        self.command.assert_called_once()

    def test_unknown_or_replaced_setup_is_never_deleted(self):
        self.assertEqual(self.box.cleanup()["reason"], "ownership_unconfirmed")
        self.simulate_vm(KeyboardInterrupt())
        with self.assertRaises(KeyboardInterrupt):
            self.box.boot()
        self.box.share.rename(self.root / "displaced")
        self.box.share.mkdir()
        self.assertFalse(self.log.stage("cleanup", self.box.cleanup))
        self.command.assert_not_called()

    def test_replaced_admin_directory_during_teardown_is_preserved(self):
        self.simulate_vm()
        self.box.boot()

        def replaced(*args, **kwargs):
            self.delete(*args, **kwargs)
            self.box.private.rename(self.root / "displaced")
            self.box.private.mkdir()
            Path(self.box.env["KUBECONFIG"]).write_text(PRIVATE)

        self.command.side_effect = replaced
        self.assertEqual(self.box.cleanup()["reason"], "ownership_unconfirmed")
        self.assertEqual(Path(self.box.env["KUBECONFIG"]).read_text(), PRIVATE)
        self.assertTrue(self.box.share.is_dir())

    def test_unmanaged_replaced_or_foreign_disk_is_never_deleted(self):
        self.simulate_vm()
        self.box.boot()
        self.box.vm["managed"] = False
        self.assertFalse(self.log.stage("cleanup", self.box.cleanup))
        self.box.vm["managed"] = True
        (self.disk / "in_use_by").write_text(PRIVATE)
        self.assertFalse(self.log.stage("cleanup", self.box.cleanup))
        (self.disk / "in_use_by").unlink()
        self.instance.rename(self.root / "displaced")
        self.instance.mkdir()
        self.assertFalse(self.log.stage("cleanup", self.box.cleanup))
        self.command.assert_not_called()
        self.assertNotIn(PRIVATE, self.output.getvalue())

    def test_delete_success_does_not_hide_a_leftover_disk_or_sweep_other_disks(self):
        self.simulate_vm()
        self.box.boot()
        other = self.disk.parent / "other-disk"
        other.mkdir()

        def incomplete(*args, **kwargs):
            self.instance.rename(self.root / "gone-instance")
            self.profile.rename(self.root / "gone-profile")

        self.command.side_effect = incomplete
        self.assertFalse(self.log.stage("cleanup", self.box.cleanup))
        self.assertEqual(self.log.data["cleanup"]["remaining"], 2)
        self.command.assert_called_once()
        self.assertTrue(other.is_dir())

    def test_delete_error_keeps_its_nonzero_exit_without_printing_any_command_output(self):
        self.simulate_vm()
        self.box.boot()
        self.command.side_effect = subprocess.CalledProcessError(
            9, ["colima", PRIVATE], output=PRIVATE, stderr=PRIVATE
        )
        self.assertFalse(self.log.stage("cleanup", self.box.cleanup))
        result = self.log.data["cleanup"]
        self.assertEqual(result["exit"], 9)
        self.assertEqual(result["remaining"], 3)
        self.assertNotIn(PRIVATE, self.output.getvalue() + self.log.path.read_text())

    def test_runner_gate_and_case_environment_are_explicit(self):
        self.assertEqual(ci.hosted(), self.root)
        for key, value in (
            ("RUNNER_ARCH", "ARM64"),
            ("RUNNER_OS", "macOS"),
            ("GITHUB_ACTIONS", "false"),
            ("RUNNER_ENVIRONMENT", "self-hosted"),
        ):
            with patch.dict(os.environ, {key: value}), self.assertRaises(RuntimeError):
                ci.hosted()
        with patch.object(ci.sys, "platform", "darwin"), patch.dict(os.environ, RUNNER_OS="macOS"):
            self.assertEqual(ci.hosted(), self.root)
            with (
                patch.object(ci.platform, "machine", return_value="arm64"),
                self.assertRaises(RuntimeError),
            ):
                ci.hosted()
        self.assertNotIn(PRIVATE, json.dumps(self.box.env))
        self.assertEqual(self.box.env["JOONGI_TEST_COLIMA"], "1")
        self.assertTrue(self.box.share.name.startswith("jh-share-"))
        self.assertEqual(self.box.env["KUBECONFIG"], str(self.box.private / "admin.yaml"))
        self.assertEqual(
            set(ci.CASES),
            {
                key.removeprefix("test_")
                for key in vars(test_colima_live.ColimaLive)
                if key.startswith("test_")
            },
        )
        with self.assertRaises(ValueError):
            self.box.test("../wrong")
        self.process_run.assert_not_called()

    def test_cluster_uses_only_private_admin_copy_and_the_colima_node(self):
        self.simulate_vm()
        self.box.boot()
        config = Path(colima_probe.environment(self.box.vm)["KUBECONFIG"])
        config.parent.mkdir()
        config.write_text(PRIVATE)
        admin = Path(self.box.env["KUBECONFIG"])
        server = "https://127.0.0.1:10984"
        ca = base64.b64encode(b"-----BEGIN CERTIFICATE-----test").decode()
        self.box.vm["cluster"] = colima_probe.cluster(server, ca)
        clusters = json.dumps([{"cluster": {"server": server, "certificate-authority-data": ca}}])
        with patch.object(
            self.box, "cmd", side_effect=["", clusters, "ok", "", "", "ok"]
        ) as kubectl:
            self.box.cluster()
            self.assertEqual(admin.read_text(), PRIVATE)
            if os.name == "posix":
                self.assertEqual(admin.stat().st_mode & 0o777, 0o600)
            self.assertEqual(config.read_text(), PRIVATE)
            self.assertFalse(admin.is_relative_to(self.box.share))
            self.assertEqual(
                kubectl.call_args_list[0].args,
                ("kubectl", "config", "use-context", "colima-" + self.box.vm["name"]),
            )
            for row in kubectl.call_args_list[3:]:
                self.assertIn("jh-local", " ".join(row.args))
            with self.assertRaises(FileExistsError):
                self.box.cluster()
        admin.unlink()
        with (
            patch.object(
                self.box, "cmd", side_effect=["", clusters.replace("10984", "10985")]
            ) as kubectl,
            self.assertRaises(colima_probe.Unavailable),
        ):
            self.box.cluster()
        self.assertEqual(kubectl.call_count, 2)
        self.assertNotIn(PRIVATE, self.output.getvalue())

    def test_inventory_counts_both_runtimes_and_marks_missing_kubernetes_evidence(self):
        with (
            patch.object(self.box, "docker", side_effect=["one\ntwo", "net", "vol", "", "", ""]),
            patch.object(self.box, "cmd", return_value="persistentvolume/vol-joongi-a") as kube,
        ):
            with patch.object(ci.time, "monotonic", side_effect=[0, 25]):
                remaining = self.box.remaining()
            self.assertEqual(remaining["remaining"], 5)
            self.assertEqual(remaining["state"], "failed")
            self.assertEqual(remaining["containers_seen"], 2)
            self.assertEqual(remaining["kube_seen"], 1)
            self.assertEqual(
                self.box.remaining(cluster=False), {"docker_remaining": 0, "state": "failed"}
            )
            kube.assert_called_once()
            self.assertIn("persistentvolumes", kube.call_args.args[2])
            self.assertIn("hub.joongi.io/ci-fixture", kube.call_args.args)

    def test_finalizer_waits_for_released_resources_but_never_deletes_them(self):
        with (
            patch.object(self.box, "docker", return_value="") as docker,
            patch.object(self.box, "cmd", side_effect=["pv/example", ""]) as kube,
            patch.object(ci.time, "sleep") as pause,
        ):
            row = self.box.remaining()
            self.assertEqual((row["state"], row["remaining"], row["attempts"]), ("passed", 0, 2))
            self.assertEqual(row["kube_seen"], 1)
            pause.assert_called_once_with(1)
            self.assertTrue(
                all(item.args[:2] == ("kubectl", "get") for item in kube.call_args_list)
            )
            self.assertTrue(all(item.args[1] in ("ls", "-a") for item in docker.call_args_list))

    def test_only_exited_fixture_pods_receive_a_bounded_kubelet_gc_window(self):
        labels = "|d854a70c-a857-4ddf-9275-cba6cb161cc2|joongi-two-0123456789abcdef|"
        for evidence, when, expected in (
            ("exited" + labels, 45, "passed"),
            ("exited" + labels, 90, "failed"),
            ("running" + labels, 21, "failed"),
            ("exited" + labels + "jh-other", 21, "failed"),
            ("exited|unknown||", 21, "failed"),
        ):
            with (
                self.subTest(evidence=evidence, when=when),
                patch.object(self.box, "docker", side_effect=[evidence, "", "", "", "", ""]),
                patch.object(self.box, "cmd", return_value=""),
                patch.object(ci.time, "monotonic", side_effect=[0, when, when + 1]),
                patch.object(ci.time, "sleep"),
            ):
                row = self.box.remaining()
                self.assertEqual(row["state"], expected)
                self.assertEqual(row["remaining"], int(expected == "failed"))
                self.assertEqual(row["running_seen"], int(evidence.startswith("running")))
                self.assertNotIn("d854a70c", json.dumps(row))

    def test_independent_failures_still_collect_diagnostics_and_cleanup(self):
        box = self.fake()
        box.test.side_effect = lambda name: {"exit": int(name == "compose")}
        self.assertEqual(ci.sequence(self.log, box), 1)
        self.assertEqual(box.test.call_args_list, [call(k) for k in ci.CASES])
        self.assertEqual(self.log.data["compose"]["state"], "failed")
        for key in ("k3s", "mixed", "control", "remaining", "cleanup", "contexts"):
            self.assertEqual(self.log.data[key]["state"], "passed")
        box.cleanup.assert_called_once()

    def test_boot_report_does_not_assign_vm_failures_to_the_announced_runtime(self):
        tail = (
            b"runtime: docker+k3s\ncloud-init\nlevel=fatal msg=error starting vm: "
            + PRIVATE.encode()
        )
        exc = workspace_colima.BootFailure(tail, 23)
        self.assertEqual(exc.reason, "colima_boot_vm")
        exc.markers.extend([PRIVATE, "vm_start"])
        data = ci.safe_row(ci.failure(exc))
        self.assertEqual(data["markers"], ["vm_start", "cloud_init"])
        self.assertEqual(data["exit"], 23)
        self.assertNotIn(PRIVATE, str(exc) + json.dumps(data))
        self.assertEqual(
            workspace_colima.boot_reason(b"runtime: docker+k3s"), "colima_boot_unknown"
        )

    def test_mac_cold_start_reserves_cleanup_and_reports_timeout_without_raw_logs(self):
        box = self.fake()
        # Enough for a normal start, too little for a new Mac k3s VM.
        # The time left must cover both the image import and the API readiness window.
        self.log.data["began"] = int(ci.time.time()) - 32 * 60
        with patch.object(ci.sys, "platform", "darwin"):
            self.assertEqual(ci.sequence(self.log, box), 1)
        box.boot.assert_not_called()
        self.assertEqual(self.log.data["boot"]["reason"], "cleanup_budget")
        exc = workspace_colima.BootFailure(b"loading oci images " + PRIVATE.encode(), None)
        row = ci.safe_row(ci.failure(exc))
        self.assertEqual(row["reason"], "colima_boot_timeout")
        self.assertTrue(row["timeout"])
        self.assertEqual(row["markers"], ["image_load"])
        self.assertNotIn(PRIVATE, json.dumps(row))

    def test_boot_failure_skips_dependents_and_allowlists_only_the_boot_reason(self):
        box = self.fake()
        box.boot.side_effect = colima_probe.Unavailable("colima_boot_virtualization")
        self.assertEqual(ci.sequence(self.log, box), 1)
        self.assertEqual(self.log.data["boot"]["reason"], "colima_boot_virtualization")
        for stage in ("image", "cluster", "compose", "k3s", "remaining", "idle", "resume"):
            self.assertEqual(self.log.data[stage]["state"], "not_run")
        box.cleanup.assert_called_once()
        self.assertEqual(self.log.data["contexts"]["state"], "passed")

    def test_image_and_cluster_failure_only_block_their_dependents(self):
        for failed, expected in (("image", []), ("cluster", ["compose", "control"])):
            with self.subTest(failed=failed):
                box = self.fake()
                getattr(box, failed).side_effect = ValueError(PRIVATE)
                self.assertEqual(ci.sequence(self.log, box), 1)
                self.assertEqual(box.test.call_args_list, [call(k) for k in expected])
                box.remaining.assert_called_once_with(cluster=failed != "cluster")
                box.cleanup.assert_called_once()

    def test_cancellation_stops_dispatch_and_preserves_cleanup_failure(self):
        box = self.fake()
        box.test.side_effect = KeyboardInterrupt
        box.cleanup.side_effect = subprocess.TimeoutExpired([PRIVATE], 160)
        with self.assertRaises(KeyboardInterrupt):
            ci.sequence(self.log, box)
        box.test.assert_called_once_with("compose")
        data = json.loads(self.log.path.read_text())
        self.assertEqual(data["compose"]["state"], "cancelled")
        self.assertEqual(data["mixed"]["state"], "not_run")
        self.assertEqual(data["cleanup"]["state"], "failed")
        self.assertTrue(data["cleanup"]["timeout"])
        self.assertEqual(data["contexts"]["state"], "passed")
        self.assertNotIn(PRIVATE, self.output.getvalue())

    def test_long_installation_preserves_teardown_time(self):
        box = self.fake()
        self.log.data["began"] = int(ci.time.time()) - 51 * 60
        self.assertEqual(ci.sequence(self.log, box), 1)
        self.assertEqual(self.log.data["boot"]["reason"], "cleanup_budget")
        box.boot.assert_not_called()
        box.cleanup.assert_not_called()

    def test_case_reports_use_simultaneous_host_and_guest_cpu_before_reservations(self):
        self.assertEqual(ci.cpu_ranges([]), {"cpu_samples": 0})
        sample = ci.cpu_ranges(
            [(350, 42), (29, 338), (599, 190), (None, 51), (False, 30), (178, PRIVATE)]
        )
        self.assertEqual(
            sample,
            {
                "cpu_samples": 3,
                "cpu_host_min_m": 29,
                "cpu_host_max_m": 599,
                "cpu_vm_min_m": 42,
                "cpu_vm_max_m": 338,
                "cpu_joint_max_m": 190,
            },
        )
        self.assertEqual(ci.safe_row(sample), sample)

    def test_real_preflight_observer_preserves_the_result_and_distinguishes_cpu_waits(self):
        case = test_colima_live.ColimaLive("test_compose")
        case.cpu_samples, case.rechecks = [], []
        ready = {"cpu_host_millicores": 3000, "cpu_vm_millicores": 500}
        busy = {**ready, "cpu_vm_millicores": 0}
        with patch.object(test_colima_live, "host_sample", side_effect=[ready, busy]) as real:
            self.assertIs(test_colima_live.measured(case.cpu_samples, "fixture", {}), ready)
            self.assertIs(
                test_colima_live.measured(case.rechecks, "fixture", {}, memory_bindings={}), busy
            )
        self.assertEqual(real.call_count, 2)
        real.assert_called_with("fixture", {}, memory_bindings={})
        report = ci.safe_row(ci.case_cpu(case))
        self.assertEqual(report["cpu_vm_min_m"], 500)
        self.assertEqual(report["recheck_cpu_vm_min_m"], 0)
        self.assertEqual(report["recheck_cpu_samples"], 1)
        for name in ("cpu_millicores_budget", "colima_cpu_millicores_budget"):
            self.assertEqual(ci.case_hints(f"Timed out: queued {name}"), {"Timed out", name})

    def test_case_does_not_trust_a_zero_exit_without_an_unambiguous_test_result(self):
        record = {
            "errors": 0,
            "skipped": 0,
            "failures": 0,
            "lines": [1, PRIVATE, False],
            "cpu_samples": 3,
            "cpu_host_min_m": PRIVATE,
            "hints": [PRIVATE, "colima_port_pending", "colima_port_pending"],
            "secret": PRIVATE,
        }
        ok = "JH_CASE " + json.dumps(record)
        for content in (
            "",
            ok + "\n" + ok,
            "JH_CASE {}",
            "JH_CASE " + json.dumps({**record, "skipped": 1}),
        ):
            self.process_run.return_value = subprocess.CompletedProcess([], 0, content, PRIVATE)
            self.assertEqual(self.box.test("control")["state"], "failed")
        self.process_run.return_value = subprocess.CompletedProcess(
            [], 0, PRIVATE + "\n" + ok, PRIVATE
        )
        result = self.box.test("control")
        self.assertEqual(result["state"], "passed")
        self.assertEqual(result["lines"], [1])
        self.assertEqual(result["hints"], ["colima_port_pending"])
        self.assertEqual(result["cpu_samples"], 3)
        self.assertNotIn("cpu_host_min_m", result)
        self.assertNotIn(PRIVATE, json.dumps(result))

    def test_saved_report_and_workflow_output_strip_untrusted_strings(self):
        box = self.fake()
        box.measure.return_value = {
            "memory_host_mib": 2048,
            "token": PRIVATE,
            "disk_vm_mib": PRIVATE,
        }
        self.assertEqual(ci.sequence(self.log, box), 0)
        self.assertNotIn(PRIVATE, self.output.getvalue() + self.log.path.read_text())
        forged = json.loads(self.log.path.read_text())
        forged.update(profile=PRIVATE, runner_wait_seconds=PRIVATE)
        forged["boot"].update(lines=[PRIVATE, 77], reason=PRIVATE, exit=PRIVATE, arbitrary=PRIVATE)
        self.log.path.write_text(json.dumps(forged))
        clean = ci.Log(self.log.path)
        clean.read()
        with patch.dict(os.environ, JOONGI_CLIENTS="success", JOONGI_JOB_STATUS="cancelled"):
            self.assertEqual(ci.report(clean), 1)
        data = json.loads(self.log.path.read_text())
        self.assertEqual(data["versions"], {r.name: r.version for r in RELEASES})
        self.assertEqual(data["boot"]["lines"], [77])
        self.assertNotIn(
            PRIVATE, self.summary.read_text(encoding="utf-8") + self.log.path.read_text()
        )

    def test_step_failures_and_installation_evidence_are_kept_separate(self):
        self.assertEqual(ci.sequence(self.log, self.fake()), 0)
        for installed in ("success", "failure", "skipped", "cancelled"):
            with patch.dict(
                os.environ,
                JOONGI_VIRTUALIZATION="success",
                JOONGI_CLIENTS=installed,
                JOONGI_JOB_STATUS="success",
                ImageOS="ubuntu24",
                ImageVersion="20261230.1.0",
            ):
                fresh = ci.Log(self.log.path)
                fresh.read()
                self.assertEqual(ci.report(fresh), int(installed != "success"))
                self.assertEqual(fresh.data["clients"], installed)
                self.assertEqual(fresh.data["image_version"], "20261230.1.0")
                self.assertEqual("versions" in fresh.data, installed == "success")

    def test_report_cannot_pass_with_missing_or_contradictory_completion_evidence(self):
        self.assertEqual(ci.sequence(self.log, self.fake()), 0)
        for key, field in (
            ("remaining", "remaining"),
            ("cleanup", "remaining"),
            ("mixed", "errors"),
        ):
            with self.subTest(key=key), patch.dict(self.log.data[key]):
                self.log.data[key].pop(field)
                self.assertFalse(self.log.passed())
                self.log.data[key][field] = 1
                self.assertFalse(self.log.passed())

    def test_only_pinned_image_transfer_retries(self):
        timeout = subprocess.CalledProcessError(1, ["docker"], stderr="503 Service Unavailable")
        with (
            patch.object(self.box, "docker", side_effect=[timeout, timeout, "", "id"]) as docker,
            patch.object(ci.time, "sleep") as sleep,
        ):
            self.assertEqual(self.box.image(), {"attempts": 3})
            self.assertEqual(sleep.call_args_list, [call(1), call(2)])
            self.assertEqual([c.args[0] for c in docker.call_args_list], ["pull"] * 3 + ["image"])
        failure = subprocess.CalledProcessError(1, ["docker"], stderr="permission denied")
        with (
            patch.object(self.box, "docker", side_effect=failure) as docker,
            self.assertRaises(subprocess.CalledProcessError),
        ):
            self.box.image()
        docker.assert_called_once()
        with (
            patch.object(test_colima_live.test_workspace_live, "PY", "python:latest"),
            self.assertRaises(ValueError),
        ):
            self.box.image()
        self.command.assert_not_called()
