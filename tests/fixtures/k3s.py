"""A disposable GH-hosted cluster only. The Hub runs with a namespace service account."""

import json
import os
import secrets
import subprocess

from joongi_hub import kube_guard, kube_probe
from joongi_hub.workspace_volumes import volume_path


class Cluster:
    def __init__(self, case):
        if (
            os.getenv("RUNNER_ENVIRONMENT") != "github-hosted"
            or not os.getenv("GITHUB_ACTIONS")
            or not os.getenv("KUBECONFIG", "").startswith(os.environ["RUNNER_TEMP"] + "/jh-k3s-")
        ):
            raise RuntimeError("The k3s fixture requires the isolated CI cluster")
        self.case = case
        self.prefix = secrets.token_hex(4)
        self.names = []
        self.volumes = []
        self.node = self.admin("get", "node", "jh-ci", "-o", "name")
        if self.node != "node/jh-ci":
            raise RuntimeError("Wrong cluster")

    def admin(self, *args, payload=None):
        return subprocess.run(
            ["kubectl", *args],
            input=json.dumps(payload) if payload else None,
            text=True,
            stdout=subprocess.PIPE,
            check=True,
            timeout=90,
        ).stdout.strip()

    def namespace(self, profile):
        return "joongi-" + profile + "-" + self.prefix

    def context(self, profile):
        project, reg = self.case.hub.projects.registration(profile)
        owner = kube_guard.identity(project, reg)
        ns = self.namespace(profile)
        self.names.append(ns)
        pv = "vol-" + ns
        allowed = [
            (self.namespace("one"), "store", port, "Ingress")
            if profile == "svc"
            else (self.namespace("svc"), "store", port, "Egress")
            for port in (5432, 6379)
        ]
        manifest = kube_guard.resources(ns, owner, [pv], allowed, steps=True)
        self.admin("create", "-f", "-", payload=manifest)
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
        ca = self.admin(
            "config",
            "view",
            "--minify",
            "--raw",
            "-o",
            "jsonpath={.clusters[0].cluster.certificate-authority-data}",
        )
        config = {
            "apiVersion": "v1",
            "kind": "Config",
            "contexts": [
                {"name": "test", "context": {"cluster": "test", "user": "user", "namespace": ns}}
            ],
            "clusters": [
                {
                    "name": "test",
                    "cluster": {
                        "server": "https://127.0.0.1:6443",
                        "certificate-authority-data": ca,
                    },
                }
            ],
            "users": [{"name": "user", "user": {"token": token}}],
        }
        path = self.case.root / (profile + "-kube.json")
        path.write_text(json.dumps(config))
        path.chmod(0o600)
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
        self.volumes.append(name)
        self.admin(
            "create",
            "-f",
            "-",
            payload={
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
                                            "values": ["jh-ci"],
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

    def close(self):
        for ns in self.names:
            self.admin("delete", "namespace", ns, "--ignore-not-found", "--wait=false")
            self.admin(
                "delete",
                "clusterrole,clusterrolebinding,validatingadmissionpolicy,validatingadmissionpolicybinding",
                "guard-" + ns,
                "--ignore-not-found",
                "--wait=false",
            )
        for pv in self.volumes:
            self.admin("delete", "pv", pv, "--ignore-not-found", "--wait=false")
