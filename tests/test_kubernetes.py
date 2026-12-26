"""Owner configuration, runtime policy, real resource units and data lifecycle invariants."""

import argparse
import copy
import json
import os
import subprocess
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from joongi_hub import (
    kube_guard,
    kube_metrics,
    kube_objects,
    kube_resources,
    kube_volumes,
    workspace_databases,
    workspace_metrics,
    workspace_settings,
)
from joongi_hub.errors import RpcError
from joongi_hub.kube_resources import AdmissionError
from joongi_hub.service import Hub
from joongi_hub.workspace import entry, get_preset, reconcile, register, tick
from joongi_hub.workspace_runtime import (
    KubeConfigChanged,
    Runtime,
    cluster_binding,
    kube_credentials,
    kubernetes_model,
)
from tests.test_workspace import sample
from tests.test_workspace_live import PY


def stamp():
    return datetime.now(timezone.utc).isoformat()


class KubernetesTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.hub = Hub(self.root / "skills", self.root / "state")
        self.addCleanup(self.hub.close)
        self.ws = self.hub.workspace
        folder = self.root / "app"
        folder.mkdir()
        self.project = self.hub.projects.put({"id": "app", "root": str(folder)})
        self.ns = "joongi-app"
        self.config = self.root / "test-config.json"
        self.config.write_text(
            json.dumps(
                {
                    "contexts": [
                        {
                            "name": "x",
                            "context": {"namespace": self.ns, "user": "app", "cluster": "here"},
                        }
                    ],
                    "clusters": [{"name": "here", "cluster": {"server": "https://127.0.0.1:6443"}}],
                    "users": [{"name": "app", "user": {"token": "test-only"}}],
                }
            )
        )
        self.config.chmod(0o600)
        self.unit = {
            "image": PY,
            "requests": {"cpu_millicores": 100, "memory_mib": 120, "disk_mib": 16},
            "limits": {"cpu_millicores": 900, "memory_mib": 512, "disk_mib": 256},
        }
        self.preset = {
            "backend": "k3s",
            "namespace": self.ns,
            "context": "x",
            "kubeconfig": str(self.config),
            "kind": "service",
            "components": {"demo": self.unit},
        }
        self.owner = workspace_settings.request(self.ws, self.project, {})["namespace_owner"]

    def case(self):
        self.ws.configure(self.project, {"presets": {"smoke": self.preset}})
        job = self.ws.submit(self.project, "smoke")
        with self.ws.db(write=False) as db:
            return entry(self.ws.find(db, self.project, job["id"]))

    def test_kube_token_rotation_only_authorizes_same_cluster_cleanup(self):
        job = self.case()
        runtime = Runtime()
        self.addCleanup(runtime.close)
        old = job["preset"]
        _, config = kube_credentials(self.config, "x", self.ns, old["kubeconfig_hash"])
        pin = {"cluster": cluster_binding(config), "namespace": "ns-1", "account": "sa-1"}
        job["resource_ids"] = {"cleanup": pin}
        account = {"uid": "sa-1", "username": "system:serviceaccount:" + self.ns + ":jh-operator"}
        meta = {"name": self.ns, "uid": "ns-1", "labels": {kube_guard.OWNER: self.owner}}
        fresh = json.loads(self.config.read_text())
        fresh["users"][0]["user"]["token"] = "rotated-test-only"
        self.config.write_text(json.dumps(fresh))
        calls = []

        def command(argv, payload):
            if "create" in argv:
                self.assertEqual(payload["kind"], "SelfSubjectReview")
                calls.append("who")
                return json.dumps({"status": {"userInfo": account}})
            if "ns" in argv:
                calls.append("ns")
                return json.dumps({"metadata": meta})
            self.assertIn("get", argv)
            self.assertIn("deployments", argv)
            calls.append("inspect")
            return ""

        with patch.object(runtime, "command", side_effect=command):
            runtime.stop(job)
            self.assertEqual(calls, ["who", "ns", "inspect"])
            self.assertIs(job["preset"], old)
            with self.assertRaises(KubeConfigChanged):
                runtime.kube(job, "get", "pods")
            for mapping, field in (
                (meta, "uid"),
                (account, "uid"),
                (account, "username"),
                (meta["labels"], kube_guard.OWNER),
            ):
                calls.clear()
                with (
                    self.subTest(field=field),
                    patch.dict(mapping, {field: "different"}),
                    self.assertRaises(KubeConfigChanged),
                ):
                    runtime.stop(job)
                self.assertNotIn("inspect", calls)

            calls.clear()
            fresh["clusters"][0]["cluster"]["server"] = "https://127.0.0.1:7443"
            self.config.write_text(json.dumps(fresh))
            with self.assertRaises(KubeConfigChanged):
                runtime.stop(job)
            self.assertFalse(calls)

    def test_policy_bundle_requires_exact_rules_and_binding(self):
        objs = kube_guard.resources(
            self.ns, self.owner, ["pv-app"], [("joongi-db", "db", 5432, "Egress")]
        )["items"]
        rules = [
            item for obj in objs if obj["kind"] in ("Role", "ClusterRole") for item in obj["rules"]
        ]
        kube_guard.verify_rules({"resourceRules": rules}, objs)
        trust = kube_guard.rule("certificates.k8s.io", "clustertrustbundles", "get list watch")
        kube_guard.verify_rules({"resourceRules": rules + [trust]}, objs)
        with self.assertRaisesRegex(AdmissionError, "rbac_excessive"):
            kube_guard.verify_rules(
                {"resourceRules": rules + [{**trust, "verbs": ["patch"]}]}, objs
            )
        for invalid in (
            [],
            rules[:-2],
            [{**r, "resourceNames": []} for r in rules],
            rules + [kube_guard.rule("", "pods/exec secrets", "get create")],
        ):
            with self.assertRaises(AdmissionError):
                kube_guard.verify_rules({"resourceRules": invalid}, objs)
        spec = objs[-1]["spec"]
        changed = copy.deepcopy(spec)
        changed["matchResources"]["namespaceSelector"]["matchExpressions"] = [
            {"key": "extra", "operator": "Exists"}
        ]
        self.assertFalse(kube_guard.policy_matches(changed, spec))
        policies = [obj for obj in objs if obj["kind"] == "NetworkPolicy"]
        kube_guard.check_network(
            policies, kube_guard.approved(objs[0]["metadata"], self.ns, self.owner)
        )
        with self.assertRaisesRegex(AdmissionError, "network_scope_mismatch"):
            kube_guard.check_network(policies[:1], objs)
        with self.assertRaisesRegex(AdmissionError, "rbac_excessive"):
            kube_guard.verify_rules(
                {
                    "resourceRules": rules
                    + [kube_guard.rule("", "persistentvolumes", "get", ["unrelated"])]
                },
                objs,
            )
        policies[-1]["spec"]["egress"][0]["ports"].append({"port": 443})
        with self.assertRaises(AdmissionError):
            kube_guard.check_network(policies)

    def test_replicas_requests_limits_and_quota(self):
        self.unit["replicas"] = 2
        work = self.case()
        cfg = work["preset"]
        self.assertEqual(kube_resources.totals(cfg, True)["cpu_millicores"], 200)
        self.assertEqual(kube_resources.totals(cfg)["memory_mib"], 1024)
        self.assertEqual(kube_resources.totals(cfg)["disk_mib"], 512)
        deployment = kubernetes_model(work)["items"][0]["spec"]
        self.assertEqual(deployment["replicas"], 2)
        pod = deployment["template"]["spec"]
        self.assertFalse(pod["automountServiceAccountToken"])
        resources = pod["containers"][0]["resources"]
        self.assertEqual(resources["limits"]["ephemeral-storage"], "256Mi")
        self.assertEqual(resources["requests"]["cpu"], "100m")
        node = {
            "metadata": {"name": "here"},
            "spec": {},
            "status": {
                "allocatable": {
                    "cpu": "3",
                    "memory": "2Gi",
                    "ephemeral-storage": "10Gi",
                    "pods": "8",
                },
                "conditions": [{"type": "Ready", "status": "True"}],
            },
        }
        hard = {
            "requests.cpu": "2",
            "limits.cpu": "3",
            "requests.memory": "2Gi",
            "limits.memory": "2Gi",
            "pods": "4",
        }
        quota = {
            "spec": {"hard": hard},
            "status": {"hard": dict(hard), "used": dict.fromkeys(hard, "0")},
        }
        observed = {
            "metadata": {"name": "here"},
            "timestamp": stamp(),
            "usage": {"cpu": "503m", "memory": "23Mi"},
        }

        def check():
            return kube_resources.check_budget(cfg, [quota], [node], [observed])

        self.assertEqual(check()["limits.cpu"], 1800)
        quota["status"]["used"]["limits.cpu"] = "1700m"
        with self.assertRaisesRegex(AdmissionError, "namespace_quota"):
            check()
        observed["usage"]["cpu"] = "2980m"
        with self.assertRaisesRegex(AdmissionError, "node_capacity"):
            check()
        observed["timestamp"] = "2019-01-01T00:00:00Z"
        with self.assertRaisesRegex(AdmissionError, "node_metrics_stale"):
            check()

    def test_runtime_distinguishes_pending_and_missing_replicas(self):
        work = self.case()
        deployment = kubernetes_model(work)["items"][0]
        deployment["metadata"].update(uid="accepted", generation=1)
        deployment["spec"]["replicas"] = 0
        deployment["status"] = {"readyReplicas": 0, "availableReplicas": 0, "observedGeneration": 1}
        runtime = Runtime()
        with patch.object(runtime, "kube", return_value=json.dumps({"items": [deployment]})):
            self.assertEqual(runtime.state(work), "starting")
        job = {"metadata": deployment["metadata"], "status": {"active": 1}}
        pod = {
            "metadata": {"ownerReferences": [{"uid": "accepted", "controller": True}]},
            "status": {"phase": "Pending"},
        }
        work["preset"]["kind"] = "job"
        for phase, want in (("Pending", "starting"), ("Running", "running")):
            pod["status"]["phase"] = phase
            with patch.object(
                runtime, "kube", side_effect=[json.dumps({"items": [obj]}) for obj in (job, pod)]
            ):
                self.assertEqual(runtime.state(work), want)

    def test_read_only_pvc_failure_does_not_reserve_resources_for_cleanup(self):
        root = self.root / "app"
        subprocess.run(["git", "-C", str(root), "init", "-q"], check=True)
        (root / ".gitignore").write_text(".local/\n")
        self.unit.update(
            data="/data", pvc_policy="temporary", pv="local-pv", claim="app", pvc_mib=256
        )
        job = self.case()
        runtime = Runtime()
        with patch.object(runtime, "kube", side_effect=OSError("missing kubeconfig")) as calls:
            tick(self.ws, runtime, sample())
            tick(self.ws, runtime, sample())
        self.assertEqual(calls.call_count, 1)
        self.assertEqual(calls.call_args.args[1], "get")
        state = self.ws.status(self.project, job["id"])
        self.assertEqual(state["state"], "failed")
        self.assertIsNotNone(state["finished"])

    def test_pvc_lost_reply_requires_the_original_intent_and_checks_uid(self):
        job = self.case()
        unit = {"pvc_policy": "temporary", "claim": "app", "pv": "local-pv"}
        seen = {
            "metadata": {
                "uid": "issued",
                "namespace": self.ns,
                "name": "app",
                "annotations": {"hub.joongi.io/intent": "same"},
                "labels": {
                    kube_guard.OWNER: self.owner,
                    kube_guard.LABEL: job["id"],
                    "hub.joongi.io/lifetime": "temporary",
                },
            },
            "spec": {"volumeName": "local-pv"},
        }
        runtime = Runtime()
        with patch.object(
            runtime, "kube", side_effect=[json.dumps(seen), json.dumps(seen), "", ""]
        ) as api:
            kube_volumes.remove(runtime, job, unit, {"intent": "wrong"})
            self.assertEqual(api.call_count, 1)
            kube_volumes.remove(runtime, job, unit, {"intent": "same"})
            self.assertEqual(
                api.call_args_list[2].kwargs["payload"]["preconditions"], {"uid": "issued"}
            )

    def test_database_target_verifies_controller_and_exact_service(self):
        work = self.case()
        work["preset"].update(
            database="postgres17",
            components={
                "db": {
                    "image": PY,
                    "port": 5432,
                    "memory_mib": 512,
                    "cpu_millicores": 500,
                    "data": "/data",
                    "claim": "original",
                }
            },
        )
        items = kubernetes_model(work, {"JH_ADMIN": "test"})["items"]
        dep = next(i for i in items if i["kind"] == "Deployment")
        svc = copy.deepcopy(next(i for i in items if i["kind"] == "Service"))
        for item in (dep, svc):
            item["metadata"]["uid"] = item["kind"]
        svc["spec"].update(type="ClusterIP", clusterIP="10.0.0.8")
        svc["spec"]["ports"][0]["protocol"] = "TCP"

        def run(controller, service):
            with patch.object(
                Runtime, "kube", side_effect=[json.dumps(controller), json.dumps(service)]
            ):
                return workspace_databases.cluster_target(Runtime(), work)

        self.assertEqual(run(dep, svc)[1], "10.0.0.8")
        for change in (
            {"selector": {"unknown": "target"}},
            {"ports": [{"port": 5432, "targetPort": 5555, "protocol": "TCP"}]},
        ):
            with self.assertRaises(ValueError):
                run(dep, {**svc, "spec": {**svc["spec"], **change}})
        for field, key in (("persistentVolumeClaim", "claimName"), ("secret", "secretName")):
            changed = copy.deepcopy(dep)
            volumes = changed["spec"]["template"]["spec"]["volumes"]
            next(v[field] for v in volumes if field in v)[key] = "unexpected"
            with self.assertRaises(ValueError):
                run(changed, svc)
        work["resource_ids"] = {"deployment": "Deployment", "svc": "different"}
        with patch.object(Runtime, "kube", side_effect=[json.dumps(dep), json.dumps(svc)]):
            with self.assertRaisesRegex(ValueError, "replaced"):
                workspace_databases.check_target(Runtime(), work)
        with patch.object(
            Runtime,
            "kube",
            side_effect=[json.dumps({"items": [dep]}), json.dumps(dep), json.dumps(svc)],
        ):
            self.assertEqual(Runtime().state(work), "failed")
        with patch.object(
            Runtime,
            "kube",
            side_effect=[json.dumps({"items": [dep]}), json.dumps(dep), TimeoutError()],
        ):
            with self.assertRaises(TimeoutError):
                Runtime().state(work)
        work["resource_ids"] = {"deployment": "different", "svc": "Service"}
        with patch.object(Runtime, "kube", return_value=json.dumps({"items": [dep]})):
            self.assertEqual(Runtime().state(work), "failed")
        dep["spec"]["template"]["spec"]["containers"][0]["image"] = "new"
        with self.assertRaises(ValueError):
            run(dep, svc)

    def test_cleanup_pins_each_recovered_uid_before_retry(self):
        job = self.case()
        runtime = Runtime()
        self.addCleanup(runtime.close)
        identity = job["id"]
        cfg = json.loads(job["config"])
        cfg["components"]["demo"].update(pvc_policy="temporary", claim="temp", pv="local-pv")
        name = "jh-" + identity + "-demo"
        key = "Deployment/" + name
        initial = {"intent": "original"}
        with self.ws.db() as db:
            db.execute(
                "UPDATE jobs SET config=?,state='cleaning',target='stopped' WHERE id=?",
                (json.dumps(cfg), identity),
            )
            self.ws.save(db, "kuids:" + identity, initial)
            self.ws.save(db, "claim:" + identity, {"temp": initial})
        controller = {
            "metadata": {
                "namespace": self.ns,
                "name": name,
                "uid": "first-controller",
                "labels": {kube_guard.LABEL: identity},
                "annotations": {kube_objects.MARK: "original"},
            }
        }
        claim = {
            "metadata": {
                "namespace": self.ns,
                "name": "temp",
                "uid": "first-claim",
                "annotations": {"hub.joongi.io/intent": "original"},
                "labels": {
                    kube_guard.LABEL: identity,
                    kube_guard.OWNER: self.owner,
                    "hub.joongi.io/lifetime": "temporary",
                },
            },
            "spec": {"volumeName": "local-pv"},
        }
        deleted = []

        def cluster(_job, method, *args, payload=None):
            if method == "delete":
                uid = payload["preconditions"]["uid"]
                with self.ws.db(write=False) as db:
                    prefix, which = (
                        ("kuids:", key) if uid == "first-controller" else ("claim:", "temp")
                    )
                    self.assertEqual(self.ws.setting(db, prefix + identity)[which], uid)
                deleted.append(uid)
                raise OSError("response lost")
            self.assertEqual(method, "get")
            if "deployments" in args:
                return json.dumps(controller) if controller else ""
            return json.dumps(claim)

        def retry():
            with self.ws.db(write=False) as db:
                row = self.ws.find(db, self.project, identity)
            reconcile(self.ws, runtime, row)
            return self.ws.status(self.project, identity)

        with patch.object(runtime, "kube", side_effect=cluster):
            self.assertEqual(retry()["state"], "cleaning")
            self.assertEqual(deleted, ["first-controller"])
            controller.clear()
            self.assertEqual(retry()["state"], "cleaning")
            self.assertEqual(deleted, ["first-controller", "first-claim"])
            claim["metadata"]["uid"] = "different"
            self.assertEqual(retry()["note"], "kubernetes_resource_changed")
            self.assertEqual(deleted, ["first-controller", "first-claim"])

    def test_delete_pinned_uid_and_preserve_replacement_after_lost_response(self):
        job = self.case()
        runtime = Runtime()
        payload = kubernetes_model(job, {"DEMO": "fixture"})["items"]
        secret, deployment = payload
        name = deployment["metadata"]["name"]
        saved = []
        job["record_objects"] = lambda ids: saved.append(dict(ids))
        with patch.object(runtime, "kube", side_effect=["original", "private"]):
            kube_objects.create(runtime, job, payload, None)
        self.assertEqual(secret["metadata"]["ownerReferences"][0]["uid"], "original")
        self.assertNotIn("private", str(saved))
        deployment["metadata"]["uid"] = "original"
        job["resource_ids"] = saved[0]
        with patch.object(runtime, "kube", side_effect=[json.dumps(deployment), "", ""]) as api:
            runtime.stop(job)
            options = api.call_args_list[1].kwargs["payload"]
            self.assertEqual(options["preconditions"], {"uid": "original"})
            self.assertIn("--raw", api.call_args_list[1].args)
        job["resource_ids"] = saved[-1]
        self.assertEqual(job["resource_ids"]["Deployment/" + name], "original")
        unlabelled = copy.deepcopy(deployment)
        unlabelled["metadata"].pop("labels")
        for resource in (unlabelled, deployment):
            if resource is deployment:
                job["resource_ids"] = {}
            with patch.object(runtime, "kube", return_value=json.dumps(resource)) as api:
                with self.assertRaises(kube_objects.UnconfirmedOwnership):
                    runtime.stop(job)
                self.assertEqual(api.call_count, 1)
                self.assertFalse(job.get("preserved"))
        job["resource_ids"] = saved[-1]
        deployment["metadata"]["uid"] = "new"
        with patch.object(runtime, "kube", return_value=json.dumps(deployment)) as api:
            runtime.stop(job)
            self.assertTrue(job["preserved"])
            self.assertEqual(api.call_count, 1)
            self.assertIn("get", api.call_args.args)

    def test_replaced_service_cannot_forward_and_does_not_pin_an_unrelated_pvc(self):
        self.unit.update(port=8080)
        job = self.case()
        svc, dep = kubernetes_model(job)["items"]
        svc = copy.deepcopy(svc)
        svc["metadata"].update(uid="s")
        svc["spec"]["type"] = "ClusterIP"
        dep["metadata"].update(uid="d", generation=1)
        dep["status"] = {
            "observedGeneration": 1,
            "readyReplicas": 1,
            "updatedReplicas": 1,
            "availableReplicas": 1,
        }
        name = dep["metadata"]["name"]
        job["resource_ids"] = {"Deployment/" + name: "d", "Service/" + name: "s"}
        runtime = Runtime()
        listed = json.dumps({"items": [dep]})
        for item, want in (
            (svc, "running"),
            ({**svc, "spec": {**svc["spec"], "selector": {}}}, "failed"),
        ):
            with patch.object(runtime, "kube", side_effect=[listed, json.dumps(item)]):
                self.assertEqual(runtime.state(job), want)
        with patch.object(runtime, "kube", side_effect=[listed, TimeoutError()]):
            with self.assertRaises(TimeoutError):
                runtime.state(job)
        self.assertFalse(runtime.forwards)
        svc["metadata"]["uid"] = "changed"
        with patch.object(runtime, "kube", side_effect=[listed, json.dumps(svc)]):
            self.assertEqual(runtime.state(job), "failed")
        job["preset"]["components"]["demo"].update(pvc_policy="temporary", claim="data")
        job["claim_ids"] = {"data": "original-claim"}
        with (
            patch.object(runtime, "kube", side_effect=[json.dumps(svc), ""]),
            patch.object(kube_volumes, "remove") as release,
        ):
            runtime.stop(job)
            release.assert_called_once()
            self.assertEqual(release.call_args.kwargs["expected_uid"], "original-claim")

    def test_nonowned_pvc_is_never_detached(self):
        work = self.case()
        runtime = Runtime()
        unit = work["preset"]["components"]["demo"]
        unit.update(pvc_policy="temporary", pv="local-app", claim="test-data")
        record = {"metadata": {"uid": "another"}}
        with patch.object(runtime, "kube", return_value="") as command:
            runtime.stop(work)
            self.assertEqual(command.call_count, 1)
        with patch.object(runtime, "kube", side_effect=["", json.dumps(record)]) as command:
            work["claim_ids"] = {"test-data": "our-uid"}
            runtime.stop(work)
            self.assertEqual(command.call_count, 2)
            self.assertIn("get", command.call_args.args)
            self.assertNotIn("delete", command.call_args.args)

    def test_resource_ranges_and_backend_contracts(self):
        for broken in (
            {"replicas": 0},
            {"requests": {"cpu_millicores": 930}},
            {"limits": {"memory_mib": 90}},
            {"data": "/data", "claim": "store"},
            {"replicas": 2, "data": "/data", "claim": "store", "pvc_mib": 256},
        ):
            with self.assertRaises(RpcError):
                get_preset(
                    {**self.preset, "components": {"demo": {**self.unit, **broken}}}, self.root
                )
        with self.assertRaises(RpcError):
            get_preset(
                {"backend": "compose", "kind": "job", "components": {"demo": self.unit}}, self.root
            )
        with self.assertRaises(RpcError):
            get_preset({**self.preset, "docker_socket": "/var/run/docker.sock"}, self.root)

    def test_dedicated_secret_and_revocation_during_admission(self):
        work = self.case()
        model = kubernetes_model(work, {"DEMO": "synthetic-only"})["items"]
        self.assertEqual([v["kind"] for v in model], ["Secret", "Deployment"])
        self.assertTrue(model[0]["immutable"])
        self.assertNotIn("synthetic-only", json.dumps(model[1]))
        self.assertNotIn("synthetic-only", json.dumps(self.ws.status(self.project)))

        def revoke(*args):
            self.ws.stop(self.project, work["id"])

        with (
            patch.object(kube_guard, "preflight", side_effect=revoke) as check,
            patch.object(Runtime, "kube") as kube,
        ):
            tick(self.ws, Runtime(), sample())
            check.assert_called_once()
            kube.assert_not_called()
        self.assertNotEqual(self.ws.status(self.project, work["id"])["state"], "running")

    def test_metrics_per_container_and_pressure_gate(self):
        work = self.case()
        meta = {
            "namespace": self.ns,
            "name": "only",
            "uid": "0" * 36,
            "labels": {kube_guard.LABEL: work["id"]},
        }
        info = {
            "name": "demo",
            "containerID": "containerd://" + "0" * 64,
            "restartCount": 1,
            "state": {"running": {"startedAt": "2020-01-01T12:00:00Z"}},
            "lastState": {"terminated": {"reason": "OOMKilled"}},
        }
        pods = {
            "items": [
                {"metadata": meta, "status": {"phase": "Running", "containerStatuses": [info]}}
            ]
        }
        measures = {
            "items": [
                {
                    "metadata": meta,
                    "timestamp": stamp(),
                    "containers": [
                        {"name": "demo", "usage": {"cpu": "212340000n", "memory": "102912Ki"}}
                    ],
                }
            ]
        }

        def query(job, verb, path, *args):
            return json.dumps(pods if path == "pods" else measures)

        with patch.object(Runtime, "kube", side_effect=query):
            point = kube_metrics.collect(Runtime(), work)
            self.assertEqual(point["cpu_millicores"], 213)
            self.assertEqual(point["memory_mib"], 101)
            measures["items"][0]["timestamp"] = "2019-01-01T00:00:00Z"
            with self.assertRaises(AdmissionError):
                kube_metrics.collect(Runtime(), work)
        history = workspace_metrics.record({}, point)
        self.assertEqual(len(workspace_metrics.record(history, point)["points"]), 1)
        self.assertIn("only", history["pods"])
        stats = workspace_metrics.summarize(
            [("running", history)], {"memory_mib": 512, "cpu_millicores": 900}
        )
        self.assertTrue({"oom_killed", "restarted", "throttling_unknown"}.issubset(stats["flags"]))
        self.assertIsNone(stats["recommended"])
        root = self.root / "cgroup"
        cpu = root / "kubepods" / "burstable" / ("pod" + meta["uid"]) / ("0" * 64) / "cpu.stat"
        cpu.parent.mkdir(parents=True)
        cpu.write_text("nr_throttled 14\n")
        self.assertEqual(
            kube_metrics.throttle(meta["uid"], info["containerID"], "Burstable", root), 14
        )

    def test_workspace_cli_preview_and_release(self):
        cli = argparse.ArgumentParser()
        register(cli.add_subparsers(), self.root)
        preview = cli.parse_args("workspace preview demo helm charts/values.yaml".split())
        self.assertEqual(
            (preview.project, preview.format, preview.path), ("demo", "helm", "charts/values.yaml")
        )
        guide = Path(__file__).resolve().parents[1] / "docs/operations/19-k3s.md"
        command = "workspace claim infra store db"
        self.assertIn(f"`joongi-hub {command}`", guide.read_text(encoding="utf-8"))
        inspect = cli.parse_args(command.split())
        self.assertEqual(
            (inspect.project, inspect.preset, inspect.component), ("infra", "store", "db")
        )
        self.assertIsNone(inspect.release_uid)
        release = cli.parse_args([*command.split(), "--release-uid", "abc", "--revision", "def"])
        self.assertEqual(
            (
                release.project,
                release.preset,
                release.component,
                release.release_uid,
                release.revision,
            ),
            ("infra", "store", "db", "abc", "def"),
        )

    def test_review_ignores_access_time_but_rechecks_open_file_identity(self):
        from joongi_hub.workspace_imports import documents

        target = Path(self.project["root"]) / "values.yml"
        target.write_bytes(b"replicaCount: 2\n")
        before = target.stat()
        fields = {
            k: getattr(before, k)
            for k in ("st_mode", "st_nlink", "st_dev", "st_ino", "st_size", "st_mtime_ns")
        }

        def review():
            return documents(target.parent, target.name, "helm")

        touched = SimpleNamespace(**fields, st_atime=before.st_atime + 1)
        with patch("joongi_hub.workspace_imports.os.fstat", return_value=touched):
            self.assertEqual(review(), [{"replicaCount": 2}])
        for field in ("st_ino", "st_size", "st_mtime_ns", "st_nlink"):
            changed = SimpleNamespace(**{**fields, field: fields[field] + 1})
            with (
                self.subTest(field=field),
                patch("joongi_hub.workspace_imports.os.fstat", side_effect=(before, changed)),
                self.assertRaises(ValueError),
            ):
                review()

    def test_yaml_review_never_executes_or_transfers_credentials(self):
        def preview(kind, path):
            return workspace_settings.request(
                self.ws, self.project, {"import_file": {"path": path, "format": kind}}
            )

        folder = Path(self.project["root"])
        project_file = folder / "compose.yaml"
        app = {
            "image": "app:dev",
            "mem_limit": "128M",
            "cpus": 0.25,
            "command": ["sensitive-arg"],
            "volumes": ["/private:/inside"],
            "environment": {"TOKEN": "sensitive-content"},
        }
        project_file.write_text(json.dumps({"services": {"api": app}}))
        result = preview("compose", "compose.yaml")
        self.assertFalse(result["executed"])
        self.assertFalse(result["saved"])
        self.assertNotIn("sensitive", json.dumps(result))
        self.assertEqual(result["excluded"], ["command", "environment", "volumes"])
        self.assertEqual(
            result["draft"]["presets"]["review-1"]["components"]["api"]["cpu_millicores"], 250
        )
        (folder / "deployment.yaml").write_text(
            json.dumps(
                {
                    "kind": "Deployment",
                    "spec": {
                        "replicas": 2,
                        "template": {
                            "spec": {
                                "volumes": [],
                                "containers": [
                                    {
                                        "image": "app:dev",
                                        "name": "web",
                                        "resources": {"limits": {"cpu": "100m"}},
                                    }
                                ],
                            }
                        },
                    },
                }
            )
        )
        (folder / "values.yml").write_text("image: {repository: app, tag: dev}\nreplicaCount: 2\n")
        for kind, path, name in (
            ("kubernetes", "deployment.yaml", "web"),
            ("helm", "values.yml", "app"),
        ):
            data = preview(kind, path)
            self.assertIn("kubeconfig", data["required"])
            self.assertEqual(
                data["draft"]["presets"]["review-1"]["components"][name]["replicas"], 2
            )
        for invalid in (
            "services: &a [*a]",
            "services: {}\nservices: {web: {image: app:dev}}",
            "a: !!str 2\nservices: {web: {image: app:dev}}",
            "x" * 70000,
        ):
            project_file.write_text(invalid)
            with self.assertRaises(RpcError):
                preview("compose", "compose.yaml")
        with self.assertRaises(RpcError):
            preview("compose", "../compose.yaml")
        if os.name == "posix":
            (folder / "docker-compose.yaml").symlink_to(project_file)
            with self.assertRaises(RpcError):
                preview("compose", "docker-compose.yaml")
        self.assertFalse(self.ws.status(self.project)["enabled"])
