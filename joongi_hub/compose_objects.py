"""Track Docker identities across worker restarts. Never remove by project name alone."""

import re
import uuid

from joongi_hub.kube_objects import UnconfirmedOwnership

PROJECT = "com.docker.compose.project"
SERVICE = "com.docker.compose.service"
NETWORK = "com.docker.compose.network"
WORKLOAD = "io.joongi.workspace"
ATTEMPT = "io.joongi.create"


def labels(job):
    values = {WORKLOAD: job["id"]}
    if token := job.get("resource_ids", {}).get("intent"):
        values[ATTEMPT] = token
    return values


def docker(runtime, job, *args):
    return runtime.command(
        ["docker", "--host", "unix://" + job["preset"]["docker_socket"], *args], None
    )


def objects(runtime, job, network=False):
    resource = "network" if network else "container"
    key = NETWORK if network else SERVICE
    expected = {"default", "clients"} if network else set(job["preset"]["components"])
    fmt = "{{.ID}}|" + "|".join('{{.Label "' + field + '"}}' for field in (key, WORKLOAD, ATTEMPT))
    raw = docker(
        runtime,
        job,
        resource,
        "ls",
        *([] if network else ["--all"]),
        "--no-trunc",
        "--filter",
        "label=" + PROJECT + "=jh-" + job["id"],
        "--format",
        fmt,
    )
    registry = job.get("resource_ids", {})
    result = {}
    for line in raw.splitlines():
        fields = line.split("|")
        if len(fields) != 4 or not re.fullmatch("[0-9a-f]{64}", fields[0]):
            raise UnconfirmedOwnership()
        uid, name, owner, intent = fields
        pinned = registry.get(resource + "/" + name)
        if (registry.get("created") or registry.get("recovering")) and not pinned:
            raise UnconfirmedOwnership()
        if name not in expected or name in result:
            raise UnconfirmedOwnership()
        if pinned and pinned != uid:
            raise UnconfirmedOwnership()
        if registry.get("intent"):
            if owner != job["id"] or intent != registry["intent"]:
                raise UnconfirmedOwnership()
        elif not network and owner != job["id"]:
            raise UnconfirmedOwnership()
        elif network and not pinned:
            # A legacy network must still have its original generated name.
            actual = docker(runtime, job, "network", "inspect", uid, "--format", "{{.Name}}")
            if actual != f"jh-{job['id']}_{name}":
                raise UnconfirmedOwnership()
        result[name] = uid
    return result


def create(runtime, job, secrets, verify):
    registry: dict[str, str | bool] = {"intent": uuid.uuid4().hex}
    job["resource_ids"] = registry
    remember = job.get("record_objects", lambda _: None)
    remember(registry)
    if objects(runtime, job) or objects(runtime, job, True):
        raise UnconfirmedOwnership()
    if verify:
        verify()
    job["admitted"] = True
    steps = job["preset"].get("steps")
    args = ["create"] if steps else ["up", "--detach"]
    runtime.docker(job, *args, "--no-build", "--pull", "never", secrets=secrets)
    containers = objects(runtime, job)
    networks = objects(runtime, job, True)
    if containers.keys() != job["preset"]["components"].keys():
        raise UnconfirmedOwnership()
    registry.update({"container/" + k: v for k, v in containers.items()})
    registry.update({"network/" + k: v for k, v in networks.items()})
    registry["created"] = True
    remember(registry)
    if steps:
        if verify:
            verify()
        job["starting_step"] = steps[0]
        docker(runtime, job, "start", containers[steps[0]])
        del job["starting_step"]


def completed(job, finished, uid, code):
    job["finished_at"] = finished[uid]
    if code == "0":
        return "succeeded"
    if steps := job["preset"].get("steps"):
        job["failure"] = "step_failed:" + steps[-1]
    return "failed"


def stopped_after(end, check_end):
    # Docker reports UTC with a variable number of fractional digits.
    def timestamp(value):
        match = re.fullmatch(r"(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)(?:\.(\d{1,9}))?Z", value)
        if match and not value.startswith("0001-"):
            return match[1], (match[2] or "").ljust(9, "0")
        return None

    stopped, checked = timestamp(end), timestamp(check_end)
    return bool(stopped and checked and stopped >= checked)


def phase(runtime, job):
    """Inspect by immutable ID, never restart an exited check."""
    steps = job["preset"].get("steps")
    owned = objects(runtime, job)
    if not owned:
        return "missing"
    if set(owned) != set(job["preset"]["components"]):
        return "failed"
    if job.get("resource_ids", {}).get("intent") and not job["resource_ids"].get("created"):
        return "failed"
    fmt = (
        "{{.Id}}|{{.State.Status}}|{{.State.ExitCode}}|"
        '{{with (index .State "Health")}}{{.Status}}{{end}}|'
        "{{.State.StartedAt}}|{{.State.FinishedAt}}{{if .State.OOMKilled}}|oom{{end}}"
    )
    rows = docker(runtime, job, "container", "inspect", "--format", fmt, *owned.values())
    states, finished = {}, {}
    oom = False
    for line in rows.splitlines():
        uid, status, code, health, started, end, *flags = line.split("|")
        if flags and flags != ["oom"]:
            raise ValueError("Invalid container state")
        oom |= bool(flags)
        finished[uid] = end
        states[uid] = status, code, health, started
    if set(states) != set(owned.values()):
        raise UnconfirmedOwnership()
    if oom:
        job["observed_oom"] = True
    if not steps:
        if job["preset"]["kind"] == "job":
            status, code, _, _ = next(iter(states.values()))
            if status == "exited":
                return completed(job, finished, next(iter(states)), code)
        if any(s in {"dead", "exited"} or h == "unhealthy" for s, _, h, _ in states.values()):
            return "failed"
        if all(s == "running" and h in {"", "healthy"} for s, _, h, _ in states.values()):
            return "running"
        return "starting"
    check = owned[steps[-1]]
    if states[check][0] == "exited":
        # A service may have shut down after the completed test but before the next poll.
        for name in steps[:-1]:
            uid = owned[name]
            if states[uid][0] != "running" and not stopped_after(finished[uid], finished[check]):
                job["failure"] = "step_exited:" + name
                return "failed"
        return completed(job, finished, check, states[check][1])
    for name in steps:
        uid = owned[name]
        status, code, health, started = states[uid]
        if status == "created":
            if job.get("observe_only"):
                return "starting"
            if job["state"] != "starting" or not started.startswith("0001-"):
                return "failed"
            if not job["before_step"](name):
                job["failure"] = "step_start_failed:" + name
                return "failed"
            docker(runtime, job, "start", uid)
            return "starting"
        if name == steps[-1]:
            return "running" if status == "running" else "failed"
        if status != "running" or health == "unhealthy":
            reason = "readiness_failed" if health == "unhealthy" else "step_exited"
            job["failure"] = reason + ":" + name
            return "failed"
        if health != "healthy":
            return "starting"
    return "failed"


def stop(runtime, job):
    containers = objects(runtime, job)
    networks = objects(runtime, job, True)
    registry = job.setdefault("resource_ids", {})
    if (containers or networks) and not (registry.get("created") or registry.get("recovering")):
        recovered = {"container/" + name: uid for name, uid in containers.items()}
        recovered.update({"network/" + name: uid for name, uid in networks.items()})
        if not job.get("pin_uid"):
            raise UnconfirmedOwnership()
        # Pin the whole recovered set in one transaction before the first mutation.
        job["pin_uid"]("kuids:", registry, "recovering", True, recovered)
        registry.update(recovered, recovering=True)
    if containers:
        ids = list(containers.values())
        docker(runtime, job, "stop", "--timeout", "5", *ids)
        # -v removes anonymous container volumes only. Host binds and named data stay.
        docker(runtime, job, "rm", "--volumes", *ids)
    if networks:
        docker(runtime, job, "network", "rm", *networks.values())
    if objects(runtime, job) or objects(runtime, job, True):
        raise UnconfirmedOwnership()
