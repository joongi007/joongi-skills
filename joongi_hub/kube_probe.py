"""Owner-operated NetworkPolicy check with two disposable, unprivileged probe pods."""

import ipaddress
import json
import secrets
import subprocess
import time
from contextlib import ExitStack

from joongi_hub.kube_guard import OWNER, VERIFIED, approved, check_network
from joongi_hub.kube_resources import require

IMAGE = "python:3.13-alpine@sha256:2dafa4c95926379dcc636436837cce19e084c7c42cf65f141e011529febca06e"
TAG = "hub.joongi.io/probe"


def pod(name, group, server):
    return {
        "apiVersion": "v1",
        "kind": "Pod",
        "metadata": {"name": name, "labels": {TAG: group}},
        "spec": {
            "automountServiceAccountToken": False,
            "enableServiceLinks": False,
            "activeDeadlineSeconds": 240,
            "restartPolicy": "Never",
            "terminationGracePeriodSeconds": 1,
            "securityContext": {"seccompProfile": {"type": "RuntimeDefault"}},
            "containers": [
                {
                    "image": IMAGE,
                    "imagePullPolicy": "Never",
                    "name": "probe",
                    "securityContext": {
                        "runAsNonRoot": True,
                        "runAsUser": 65534,
                        "allowPrivilegeEscalation": False,
                        "readOnlyRootFilesystem": True,
                        "capabilities": {"drop": ["ALL"]},
                    },
                    "resources": {
                        "requests": {"cpu": "50m", "memory": "32Mi", "ephemeral-storage": "8Mi"},
                        "limits": {"cpu": "200m", "memory": "64Mi", "ephemeral-storage": "16Mi"},
                    },
                    "command": [
                        "python3",
                        "-I",
                        "-B",
                        "-c",
                        (
                            "import socket; s=socket.socket(); s."
                            "bind(('0.0.0.0',8787)); s.listen(); "
                            "\nwhile True: s.accept()[0].close()"
                            if server
                            else "import time; time.sleep(235)"
                        ),
                    ],
                }
            ],
        },
    }


def verify(namespace, owner, admin):
    def query(*args, payload=None):
        return admin("-n", namespace, *args, payload=payload)

    def metadata():
        ns = json.loads(query("get", "ns", namespace, "-o", "json"))["metadata"]
        require(ns["labels"].get(OWNER) == owner, "namespace_mismatch")
        check_network(
            json.loads(query("get", "networkpolicy", "-o", "json"))["items"],
            approved(ns, namespace, owner),
        )
        return ns

    ns = metadata()
    if VERIFIED in ns.get("annotations", {}):
        query("annotate", "namespace", namespace, VERIFIED + "-")
    uid = ns["uid"]
    group = "jh-probe-" + secrets.token_hex(8)
    server = group + "-server"
    client = group + "-client"
    with ExitStack() as cleanup:

        def create(kind, obj):
            name = obj["metadata"]["name"]
            query("create", "-f", "-", payload=obj)
            cleanup.callback(query, "delete", kind, name, "--ignore-not-found", "--wait=false")

        for name in (server, client):
            create("pod", pod(name, group, name == server))
        query("wait", "pod/" + server, "pod/" + client, "--for=condition=Ready", "--timeout=60s")
        address = ipaddress.ip_address(
            query("get", "pod", server, "-o", "jsonpath={.status.podIP}")
        )
        require(
            address.version == 4 and not address.is_loopback and not address.is_link_local,
            "invalid_probe",
        )
        selector = {"matchLabels": {TAG: group}}

        def expect(allowed):
            deadline = time.monotonic() + 23
            matched = 0
            while time.monotonic() < deadline:
                result = query(
                    "exec",
                    client,
                    "--",
                    "python3",
                    "-I",
                    "-B",
                    "-c",
                    "import socket,sys; s=socket.socket(); s."
                    "settimeout(1); print(s.connect_ex((sys.argv[1],8787)))",
                    str(address),
                )
                require(result.isdigit(), "invalid_probe")
                matched = matched + 1 if (result == "0") == allowed else 0
                if matched >= 2:
                    return
                time.sleep(0.5)
            require(False, "network_probe_failed")

        def allow(direction):
            create(
                "networkpolicy",
                {
                    "apiVersion": "networking.k8s.io/v1",
                    "kind": "NetworkPolicy",
                    "metadata": {"name": group + "-" + direction.lower()},
                    "spec": {
                        "podSelector": selector,
                        "policyTypes": [direction],
                        direction.lower(): [
                            {
                                "from" if direction == "Ingress" else "to": [
                                    {"podSelector": selector}
                                ],
                                "ports": [{"protocol": "TCP", "port": 8787}],
                            }
                        ],
                    },
                },
            )

        # A failed connection alone does not establish that the policy is enforced.
        allow("Ingress")
        allow("Egress")
        expect(True)
        query("delete", "networkpolicy", group + "-ingress")
        expect(False)
        allow("Ingress")
        expect(True)
        query("delete", "networkpolicy", group + "-egress")
        expect(False)
        allow("Egress")
        expect(True)
    require(uid == metadata()["uid"], "namespace_mismatch")
    query("annotate", "namespace", namespace, VERIFIED + "=" + str(int(time.time())), "--overwrite")


def run(args):
    def admin(*items, payload=None):
        return subprocess.run(
            ["kubectl", "--context", args.context, "--kubeconfig", args.kubeconfig, *items],
            input=json.dumps(payload) if payload else None,
            text=True,
            stdout=subprocess.PIPE,
            timeout=80,
            check=True,
        ).stdout.strip()

    verify(args.namespace, args.owner, admin)
