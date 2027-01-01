"""A disposable GH-hosted cluster only. The Hub runs with a namespace service account."""

import json
import os
import re
import secrets
import subprocess
import time
from pathlib import Path

from joongi_hub import kube_guard, kube_probe
from joongi_hub.workspace_runtime import client_environment
from joongi_hub.workspace_volumes import volume_path

FIXTURE = "hub.joongi.io/ci-fixture"
CLUSTER_RESOURCES = {
    "Namespace": "namespaces",
    "ClusterRole": "clusterroles",
    "ClusterRoleBinding": "clusterrolebindings",
    "ValidatingAdmissionPolicy": "validatingadmissionpolicies",
    "ValidatingAdmissionPolicyBinding": "validatingadmissionpolicybindings",
    "PersistentVolume": "persistentvolumes",
}


class Cluster:
    def __init__(self, case):
        path = Path(os.getenv("KUBECONFIG", ""))
        runner = Path(os.getenv("RUNNER_TEMP", ""))
        if (
            os.getenv("RUNNER_ENVIRONMENT") != "github-hosted"
            or os.getenv("GITHUB_ACTIONS") != "true"
            or not runner.is_absolute()
            or path.name != "admin.yaml"
            or not re.fullmatch(r"jh-k3s-[a-zA-Z0-9_-]+", path.parent.name)
            or path.parent.parent.resolve() != runner.resolve()
            or path.parent.is_symlink()
            or path.is_symlink()
            or not path.is_file()
        ):
            raise RuntimeError("The k3s fixture requires the isolated CI cluster")
        self.config = path.resolve()

        # Colima can forward the API on a random local port. Never select a default context.
        def selected(field):
            return self.admin(
                "config",
                "view",
                "--minify",
                "--raw",
                "-o",
                "jsonpath={.clusters[0].cluster." + field + "}",
            )

        self.endpoint = {
            "server": selected("server"),
            "certificate-authority-data": selected("certificate-authority-data"),
        }
        if not re.fullmatch(r"https://127\.0\.0\.1:[0-9]{1,5}", self.endpoint["server"]):
            raise RuntimeError("Expected a loopback Kubernetes API")
        self.case = case
        self.prefix = secrets.token_hex(8)
        self.owned: dict[str, str] = {}
        self.uids: dict[str, str] = {}
        self.node = "jh-ci"
        if os.getenv("JOONGI_TEST_COLIMA") == "1":
            from joongi_hub import colima_probe

            # Check the VM's CA and port before making any API request as administrator.
            with case.ws.db(write=False) as db:
                vm = case.ws.setting(db, "policy")["_colima"]
            colima_probe.verify_cluster(vm, {"clusters": [{"cluster": self.endpoint}]})
            self.node = "jh-local"
        if self.admin("get", "nodes", "-o", "name") != "node/" + self.node:
            raise RuntimeError("Wrong cluster")

    def admin(self, *args, payload=None):
        return subprocess.run(
            ["kubectl", *args],
            input=json.dumps(payload) if payload else None,
            text=True,
            env={**client_environment(True), "KUBECONFIG": str(self.config)},
            capture_output=True,
            check=True,
            timeout=90,
        ).stdout.strip()

    def namespace(self, profile):
        return "joongi-" + profile + "-" + self.prefix

    def create(self, manifest):
        # A multi-object create can fail partway through. Only reclaim our own objects.
        expected = set()
        for obj in manifest.get("items", [manifest]):
            meta = obj["metadata"]
            if "namespace" in meta:
                continue
            meta.setdefault("labels", {})[FIXTURE] = self.prefix
            base = "/api/v1" if obj["apiVersion"] == "v1" else "/apis/" + obj["apiVersion"]
            target = CLUSTER_RESOURCES[obj["kind"]] + "/" + meta["name"]
            expected.add(target)
            self.owned[target] = base + "/" + target
        try:
            self.admin("create", "-f", "-", payload=manifest)
        finally:
            for obj in self.remaining():
                meta = obj["metadata"]
                key = CLUSTER_RESOURCES[obj["kind"]] + "/" + meta["name"]
                if key in expected and meta.get("labels", {}).get(FIXTURE) == self.prefix:
                    self.uids.setdefault(key, meta["uid"])
        if not expected <= self.uids.keys():
            raise AssertionError("Unconfirmed cluster fixture ownership")

    def context(self, profile):
        project, reg = self.case.hub.projects.registration(profile)
        owner = kube_guard.identity(project, reg)
        ns = self.namespace(profile)
        pv = "vol-" + ns
        allowed = [
            (self.namespace("one"), "store", port, "Ingress")
            if profile == "svc"
            else (self.namespace("svc"), "store", port, "Egress")
            for port in (5432, 6379)
        ]
        manifest = kube_guard.resources(ns, owner, [pv], allowed, steps=True)
        self.create(manifest)
        self.admin(
            "-n",
            ns,
            "create",
            "quota",
            "jh-budget",
            "--hard=requests.cpu=2,requests.memory=1Gi,limits.cpu=3,limits.memory=2Gi,pods=6,requests.storage=1Gi",
        )
        kube_probe.verify(ns, owner, self.admin)
        # The service account, never the runner's bootstrap identity, is passed to Hub.
        token = self.admin("-n", ns, "create", "token", kube_guard.ROLE, "--duration=20m")
        config = {
            "apiVersion": "v1",
            "kind": "Config",
            "contexts": [
                {"name": "test", "context": {"cluster": "test", "user": "user", "namespace": ns}}
            ],
            "clusters": [{"name": "test", "cluster": self.endpoint}],
            "users": [{"name": "user", "user": {"token": token}}],
        }
        path = self.case.private / (profile + "-kube.json")
        with os.fdopen(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "w") as file:
            json.dump(config, file)
        # The disposable cluster contains no user accounts. Report only RBAC verbs
        # and resource types, never credentials or responses from the API server.
        result = self.admin(
            "--kubeconfig",
            str(path),
            "--context",
            "test",
            "create",
            "--raw",
            "/apis/authorization.k8s.io/v1/selfsubjectrulesreviews",
            "-f",
            "-",
            payload={
                "apiVersion": "authorization.k8s.io/v1",
                "kind": "SelfSubjectRulesReview",
                "spec": {"namespace": ns},
            },
        )
        status = json.loads(result)["status"]
        try:
            kube_guard.verify_rules(status, manifest["items"])
        except ValueError:
            expected = set(
                kube_guard.tuples(
                    rule
                    for obj in manifest["items"]
                    if obj["kind"] in ("Role", "ClusterRole")
                    for rule in obj["rules"]
                )
            )
            actual = set(kube_guard.tuples(status["resourceRules"]))
            print("Additional role rules", [(g, r, v, len(n)) for g, r, v, n in actual - expected])
            print("Missing role rules", [(g, r, v, len(n)) for g, r, v, n in expected - actual])
            raise
        return {"backend": "k3s", "kubeconfig": str(path), "namespace": ns, "context": "test"}

    def claim(self, profile, preset, component, policy="retain"):
        project = self.case.projects[profile]
        path = volume_path(project["root"], profile, preset, component)
        path.mkdir(parents=True, mode=0o700)
        name = "vol-" + self.namespace(profile)
        self.create(
            {
                "apiVersion": "v1",
                "kind": "PersistentVolume",
                "metadata": {"name": name},
                "spec": {
                    "capacity": {"storage": "256Mi"},
                    "volumeMode": "Filesystem",
                    "accessModes": ["ReadWriteOnce"],
                    "persistentVolumeReclaimPolicy": "Retain",
                    "storageClassName": "",
                    "local": {"path": str(path)},
                    "nodeAffinity": {
                        "required": {
                            "nodeSelectorTerms": [
                                {
                                    "matchExpressions": [
                                        {
                                            "key": "kubernetes.io/hostname",
                                            "operator": "In",
                                            "values": [self.node],
                                        }
                                    ]
                                }
                            ]
                        }
                    },
                },
            },
        )
        self.admin(
            "wait", "pv/" + name, "--for=jsonpath={.status.phase}=Available", "--timeout=40s"
        )
        return {"claim": name, "pv": name, "pvc_policy": policy, "pvc_mib": 256}

    def remaining(self):
        if not self.owned:
            return []
        data = self.admin("get", *self.owned, "--ignore-not-found", "-o", "json")
        if not data:
            return []
        result = json.loads(data)
        return result.get("items", [result])

    def close(self):
        errors = 0
        for obj in self.remaining():
            meta = obj["metadata"]
            key = CLUSTER_RESOURCES[obj["kind"]] + "/" + meta["name"]
            if (
                meta.get("labels", {}).get(FIXTURE) != self.prefix
                or not meta.get("uid")
                or meta["uid"] != self.uids.get(key)
            ):
                errors += 1
                continue
            try:
                self.admin(
                    "delete",
                    "--raw",
                    self.owned[key],
                    "-f",
                    "-",
                    payload={
                        "apiVersion": "v1",
                        "kind": "DeleteOptions",
                        "preconditions": {"uid": meta["uid"]},
                    },
                )
            except subprocess.SubprocessError:
                errors += 1
        if errors:
            raise AssertionError(f"Unconfirmed fixture deletions: {errors}")
        if self.node == "jh-local":
            deadline = time.monotonic() + 40
            while remaining := self.remaining():
                if time.monotonic() >= deadline:
                    raise AssertionError(f"Remaining fixture objects: {len(remaining)}")
                time.sleep(1)
