"""Owner-installed local namespace guard and a fail-closed admission check."""

import argparse
import hashlib
import json
import re
import time

from joongi_hub.kube_resources import AdmissionError, check_budget, require

OWNER = "hub.joongi.io/owner"
TARGET = "hub.joongi.io/workload"
ROLE = "jh-operator"
RUNNER = "jh-workload"
VERIFIED = "hub.joongi.io/verified-at"
BOUNDARY = "hub.joongi.io/approved-resources"
LABEL = "io.joongi.workspace"


def identity(project, registration):
    return hashlib.sha256(
        json.dumps([project["id"], project["root"], registration]).encode()
    ).hexdigest()[:24]


def rule(group, names, verbs, only=None):
    result = {"apiGroups": [group], "resources": names.split(), "verbs": verbs.split()}
    if only:
        result["resourceNames"] = only
    return result


def resources(namespace, owner, volumes=(), connections=(), *, steps=False):
    """Render for a separate administrator. The Hub never applies its own RBAC."""
    require(
        re.fullmatch("joongi-[a-z][a-z0-9-]{0,39}", namespace)
        and re.fullmatch("[0-9a-f]{24}", owner)
    )
    require(
        isinstance(volumes, (list, tuple))
        and isinstance(connections, (list, tuple))
        and len(volumes) <= 48
        and len(connections) <= 64
        and all(
            isinstance(v, str) and re.fullmatch(r"[a-z0-9][a-z0-9.-]{0,252}", v) for v in volumes
        )
        and len(set(volumes)) == len(volumes)
        and len(set(map(tuple, connections))) == len(connections),
        "invalid_namespace_scope",
    )
    name = "guard-" + namespace
    result = []

    def add(kind, key, api="v1", cluster=False, **body):
        meta = {"name": key}
        if not cluster:
            meta["namespace"] = namespace
        obj = dict(apiVersion=api, kind=kind, metadata=meta, **body)
        result.append(obj)
        return obj

    ns = add("Namespace", namespace, cluster=True)
    ns["metadata"]["labels"] = {OWNER: owner, "pod-security.kubernetes.io/enforce": "restricted"}
    ns["metadata"]["annotations"] = {
        BOUNDARY: json.dumps(
            {
                "pvs": sorted(volumes),
                "links": sorted(connections),
                **({"steps": True} if steps else {}),
            },
            separators=(",", ":"),
        )
    }
    for account in (ROLE, RUNNER):
        add("ServiceAccount", account, automountServiceAccountToken=False)
    net = "networking.k8s.io/v1"
    add(
        "NetworkPolicy",
        "jh-isolate",
        net,
        spec={"podSelector": {}, "policyTypes": ["Ingress", "Egress"]},
    )
    for peer, selector, port, direction in connections:
        add(
            "NetworkPolicy",
            network_name(peer, selector, port, direction),
            net,
            spec=network(peer, selector, port, direction),
        )
    rbac = "rbac.authorization.k8s.io/v1"
    subject = [{"kind": "ServiceAccount", "name": ROLE, "namespace": namespace}]
    for cluster in (False, True):
        if cluster:
            rules = [
                rule("", "namespaces", "get", [namespace]),
                rule("", "nodes", "list"),
                rule("metrics.k8s.io", "nodes", "list"),
                rule(
                    "admissionregistration.k8s.io",
                    "validatingadmissionpolicies validatingadmissionpolicybindings",
                    "get",
                    [name],
                ),
            ]
            if volumes:
                rules.append(rule("", "persistentvolumes", "get", list(volumes)))
        else:
            rules = [
                rule("apps", "deployments", "get list create delete"),
                rule("batch", "jobs", "get list create delete"),
                rule("", "services persistentvolumeclaims", "get list create delete"),
                rule("", "secrets", "create"),
                rule("", "pods resourcequotas", "get list"),
                rule("", "pods/log", "get"),
                rule("", "pods services", "watch"),
                rule("apps", "deployments", "watch"),
                rule("batch", "jobs", "watch"),
                rule("", "pods/portforward", "create get"),
                rule("", "serviceaccounts", "get", [RUNNER]),
                rule("metrics.k8s.io", "pods", "get list"),
                rule("networking.k8s.io", "networkpolicies", "list"),
            ]
        role = "ClusterRole" if cluster else "Role"
        add(role, name, rbac, cluster, rules=rules)
        add(
            role + "Binding",
            name,
            rbac,
            cluster,
            subjects=subject,
            roleRef={"kind": role, "apiGroup": "rbac.authorization.k8s.io", "name": name},
        )
    # The controller may only create these templates in its own namespace.
    api = "admissionregistration.k8s.io/v1"
    var = "variables.pod"
    guards = [
        "request.userInfo.username == 'system:serviceaccount:" + namespace + ":" + ROLE + "'",
        "object.metadata.name.matches('^jh-[0-9a-f]{20}-[a-z][a-z0-9-]{0,15}$')",
        var
        + ".serviceAccountName == 'jh-workload' && "
        + var
        + ".automountServiceAccountToken == false",
        "size("
        + var
        + ".containers) == 1 && !has("
        + var
        + ".initContainers) && !has("
        + var
        + ".imagePullSecrets)",
        var + ".containers.all(c, !has(c.envFrom) && (!has(c.env) || c.env.all(e,"
        "!has(e.valueFrom))) && c.securityContext.readOnlyRootFilesystem == true)",
        var + ".volumes.all(v,has(v.emptyDir) || has(v.persistentVolumeClaim) || (has(v."
        "secret) && v.secret.secretName == object.metadata.name + '-input'))",
        "!"
        + var
        + ".volumes.exists(v,has(v.secret)) || "
        + var
        + ".containers[0].image.matches('^.+@sha256:[a-f0-9]{64}$')",
    ]
    if steps:
        # Only isolated, digest-pinned Jobs may use native sidecars. No secrets or PVCs.
        guards[3] = (
            "size(variables.pod.containers) == 1 && !has(variables.pod.imagePullSecrets) && "
            "(!has(variables.pod.initContainers) || (request.resource.resource == 'jobs' && "
            "variables.pod.restartPolicy == 'Never' && size(variables.pod.initContainers) <= 7 && "
            "variables.pod.volumes.all(v, has(v.emptyDir)) && "
            "variables.pod.containers[0].image.matches('^.+@sha256:[a-f0-9]{64}$') && "
            "variables.pod.initContainers.all(c, c.restartPolicy == 'Always' && "
            "c.imagePullPolicy == 'Never' && c.image.matches('^.+@sha256:[a-f0-9]{64}$') && "
            "c.securityContext.readOnlyRootFilesystem == true && "
            "c.securityContext.allowPrivilegeEscalation == false && "
            "c.securityContext.runAsNonRoot == true && !has(c.lifecycle) && "
            "has(c.startupProbe) && has(c.startupProbe.exec) && "
            "!has(c.envFrom) && (!has(c.env) || c.env.all(e, !has(e.valueFrom))))))"
        )
    policy = add(
        "ValidatingAdmissionPolicy",
        name,
        api,
        True,
        spec={
            "failurePolicy": "Fail",
            "matchConstraints": {
                "resourceRules": [
                    {
                        "apiGroups": ["apps", "batch"],
                        "apiVersions": ["v1"],
                        "operations": ["CREATE"],
                        "resources": ["jobs", "deployments"],
                    }
                ]
            },
            "variables": [{"name": "pod", "expression": "object.spec.template.spec"}],
            "validations": [{"expression": expr} for expr in guards],
        },
    )
    policy["metadata"]["labels"] = {OWNER: owner}
    add(
        "ValidatingAdmissionPolicyBinding",
        name,
        api,
        True,
        spec={
            "policyName": name,
            "validationActions": ["Deny"],
            "matchResources": {
                "namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": namespace}}
            },
        },
    )
    return {"apiVersion": "v1", "kind": "List", "items": result}


def network_name(peer, selector, port, direction):
    return (
        "jh-"
        + hashlib.sha256(json.dumps([peer, selector, port, direction]).encode()).hexdigest()[:20]
    )


def network(peer, selector, port, direction):
    require(
        direction in ("Ingress", "Egress")
        and re.fullmatch(r"joongi-[a-z][a-z0-9-]{0,39}", peer)
        and re.fullmatch("[a-z][a-z0-9-]{0,23}", selector)
        and port in (5432, 6379)
    )
    incoming = direction == "Ingress"
    return {
        "podSelector": {"matchLabels": {TARGET: selector}},
        "policyTypes": [direction],
        direction.lower(): [
            {
                "ports": [{"protocol": "TCP", "port": port}],
                "from" if incoming else "to": [
                    {
                        "namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": peer}},
                        "podSelector": {"matchLabels": {TARGET: selector}},
                    }
                ],
            }
        ],
    }


def approved(metadata, namespace, owner):
    # The cluster administrator declares the exact scope. The Hub cannot update namespaces.
    bounds = json.loads(metadata.get("annotations", {}).get(BOUNDARY, "null"))
    require(
        isinstance(bounds, dict)
        and (
            set(bounds) == {"pvs", "links"}
            or set(bounds) == {"pvs", "links", "steps"}
            and bounds["steps"] is True
        ),
        "missing_namespace_scope",
    )
    return resources(
        namespace, owner, bounds["pvs"], bounds["links"], steps=bounds.get("steps", False)
    )["items"]


def check_network(policies, expected=None):
    if expected is not None:
        declared = {obj["metadata"]["name"] for obj in expected if obj["kind"] == "NetworkPolicy"}
        require(declared == {obj["metadata"]["name"] for obj in policies}, "network_scope_mismatch")
    base = False
    for rule_obj in policies:
        name = rule_obj["metadata"]["name"]
        require(not rule_obj["metadata"].get("deletionTimestamp"), "network_unverified")
        spec = rule_obj["spec"]
        if name == "jh-isolate":
            require(
                spec.get("podSelector") == {}
                and set(spec.get("policyTypes", [])) == {"Ingress", "Egress"}
                and not spec.get("ingress")
                and not spec.get("egress"),
                "network_unverified",
            )
            base = True
        else:
            direction = spec["policyTypes"][0]
            row = spec[direction.lower()][0]
            peer = row["from" if direction == "Ingress" else "to"][0]["namespaceSelector"][
                "matchLabels"
            ]["kubernetes.io/metadata.name"]
            selector = spec["podSelector"]["matchLabels"][TARGET]
            port = row["ports"][0]["port"]
            require(
                name == network_name(peer, selector, port, direction)
                and spec == network(peer, selector, port, direction),
                "network_unverified",
            )
    require(base, "network_unverified")


def tuples(entries):
    for item in entries:
        scope = tuple(sorted(item.get("resourceNames") or ()))
        for group in item["apiGroups"]:
            for resource in item["resources"]:
                for verb in item["verbs"]:
                    yield group, resource, verb, scope


def verify_rules(rules, expected):
    require(not rules.get("incomplete") and not rules.get("evaluationError"), "rbac_unknown")
    approved = set(
        tuples(
            r for role in expected if role["kind"] in ("Role", "ClusterRole") for r in role["rules"]
        )
    )
    present = set()
    for group, resource, verb, names in tuples(rules["resourceRules"]):
        if (group, resource) in {
            ("authorization.k8s.io", "selfsubjectaccessreviews"),
            ("authorization.k8s.io", "selfsubjectrulesreviews"),
            ("authentication.k8s.io", "selfsubjectreviews"),
        } and verb == "create":
            continue
        # A default read-only role for public trust anchors on newer clusters.
        if (
            group == "certificates.k8s.io"
            and resource == "clustertrustbundles"
            and verb in {"get", "list", "watch"}
        ):
            continue
        item = group, resource, verb, names
        require(item in approved, "rbac_excessive")
        present.add(item)
    require(present == approved, "rbac_missing")


def policy_matches(actual, expected):
    # Drop only known API defaults. Extra match expressions can disable the protection.
    actual = json.loads(json.dumps(actual))
    for key in ("matchResources", "matchConstraints"):
        if key not in actual:
            continue
        rules = actual[key]
        if rules.get("matchPolicy") == "Equivalent":
            del rules["matchPolicy"]
        for selector in ("namespaceSelector", "objectSelector"):
            if rules.get(selector) == {}:
                del rules[selector]
        for rule in rules.get("resourceRules", []):
            if rule.get("scope") == "*":
                del rule["scope"]
    return actual == expected


def check_namespace(metadata, ns, owner):
    labels = metadata["labels"]
    require(
        not metadata.get("deletionTimestamp")
        and labels.get(OWNER) == owner
        and labels.get("pod-security.kubernetes.io/enforce") == "restricted",
        "namespace_mismatch",
    )
    expected = approved(metadata, ns, owner)
    age = time.time() - float(metadata.get("annotations", {}).get(VERIFIED, 0))
    require(0 <= age <= 30 * 86400, "network_probe_required")
    return expected


def subject_review(runtime, job, group, kind, spec):
    return json.loads(
        runtime.kube(
            job,
            "create",
            "--raw",
            f"/apis/{group}.k8s.io/v1/{kind.lower()}s",
            "-f",
            "-",
            payload={
                "apiVersion": group + ".k8s.io/v1",
                "kind": kind,
                **({"spec": spec} if spec else {}),
            },
        )
    )["status"]


def preflight(runtime, job, claims=(), secret=False):
    cfg = job["preset"]
    ns = cfg["namespace"]
    owner = cfg.get("namespace_owner")
    require(owner, "kube_registration_required")

    def get(*parts):
        return json.loads(runtime.kube(job, "get", *parts, "-o", "json"))

    stage = "identity"
    try:
        account = subject_review(runtime, job, "authentication", "SelfSubjectReview", {})[
            "userInfo"
        ]
        require(
            account["username"] == "system:serviceaccount:" + ns + ":" + ROLE,
            "wrong_service_account",
        )
        stage = "namespace"
        metadata = get("ns", ns)["metadata"]
        expected = check_namespace(metadata, ns, owner)
        if cfg.get("steps"):
            require(
                json.loads(metadata["annotations"][BOUNDARY]).get("steps"), "steps_guard_required"
            )
        if metadata.get("uid") and account.get("uid"):
            job["cleanup_identity"] = {"namespace": metadata["uid"], "account": account["uid"]}
        stage = "workload_account"
        account = get("sa", RUNNER)
        require(
            account.get("automountServiceAccountToken") is False
            and not account.get("imagePullSecrets"),
            "workload_identity",
        )
        stage = "rbac"
        verify_rules(
            subject_review(
                runtime, job, "authorization", "SelfSubjectRulesReview", {"namespace": ns}
            ),
            expected,
        )
        stage = "network"
        check_network(get("networkpolicy")["items"], expected)
        for obj in expected[-2:]:
            stage = "admission_binding" if obj["kind"].endswith("Binding") else "admission"
            live = get(obj["kind"].lower(), obj["metadata"]["name"])
            require(
                not live["metadata"].get("deletionTimestamp")
                and policy_matches(live["spec"], obj["spec"]),
                "admission_unverified",
            )
        stage = "node_metrics"
        metrics = json.loads(
            runtime.kube(job, "get", "--raw", "/apis/metrics.k8s.io/v1beta1/nodes")
        )["items"]
        stage = "quota"
        quotas = get("resourcequota")["items"]
        stage = "node"
        nodes = get("nodes")["items"]
        if cfg.get("steps"):
            version = re.match(r"v(\d+)\.(\d+)", nodes[0]["status"]["nodeInfo"]["kubeletVersion"])
            require(
                version and tuple(map(int, version.groups())) >= (1, 33), "steps_version_required"
            )
        stage = "budget"
        return check_budget(
            cfg,
            quotas,
            nodes,
            metrics,
            claims=claims,
            secret=secret,
        )
    except AdmissionError:
        raise
    except Exception:
        raise AdmissionError("kube_" + stage + "_unverified") from None


def main():
    parser = argparse.ArgumentParser(
        description="Print the namespace guard for separate owner review."
    )
    parser.add_argument("--namespace", required=True)
    parser.add_argument("--owner", required=True)
    parser.add_argument(
        "--steps", action="store_true", help="Allow digest-pinned, temporary Job sidecars"
    )
    parser.add_argument("--pv", action="append", default=[])
    parser.add_argument(
        "--connect", action="append", default=[], metavar="PEER:NICKNAME:PORT:Ingress|Egress"
    )
    parser.add_argument(
        "--verify-network",
        action="store_true",
        help="Run owner-only allow/deny controls in the prepared namespace.",
    )
    parser.add_argument("--kubeconfig")
    parser.add_argument("--context")
    args = parser.parse_args()
    if args.verify_network:
        from joongi_hub.kube_probe import run

        if not args.kubeconfig or not args.context:
            parser.error(
                "--verify-network requires explicit administrator --kubeconfig and --context"
            )
        resources(args.namespace, args.owner)
        run(args)
        return
    connections = []
    for raw in args.connect:
        peer, selector, port, direction = raw.split(":")
        connections.append((peer, selector, int(port), direction))
    print(
        json.dumps(
            resources(args.namespace, args.owner, args.pv, connections, steps=args.steps), indent=2
        )
    )


if __name__ == "__main__":
    main()
