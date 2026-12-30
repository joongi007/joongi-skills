"""Short owner-approved grants for one project, image, key version and caller."""

import sqlite3
import time
from contextlib import suppress

from joongi_hub import execution
from joongi_hub.errors import RpcError
from joongi_hub.secret_use import require

BACKENDS = ("compose", "k3s")


def prune(state):
    grants = state.setdefault("execution_grants", {})
    for key, item in list(grants.items()):
        entry = state.get("environments", {}).get(item["name"])
        if (
            item["expires"] <= time.time()
            or not entry
            or entry["ref"] != item["ref"]
            or not entry.get("auto")
            or not state["enabled"]
            or item["epoch"] != state.get("env_epoch", 0)
        ):
            del grants[key]
    return grants


def bound(vault, state):
    grants = state.get("execution_grants", {})
    if not grants:
        return grants
    try:
        project = execution.binding(vault.hub)
    except (OSError, RpcError, ValueError):
        project = None
    invalid = [k for k, g in grants.items() if not project or g["project"] != project]
    if invalid:
        for key in invalid:
            del grants[key]
        vault.commit(state, "invalidate")
    return prune(state)


def supersede(state, name, owner):
    grants = prune(state)
    changed = False
    for permit, g in list(grants.items()):
        if g["name"] == name and g["actor"] == execution.session(owner) and not g.get("superseded"):
            # A proposal retires unused approvals. Running jobs keep their original deadline.
            if g["jobs"]:
                g.update(remaining=0, superseded=True)
            else:
                del grants[permit]
            changed = True
    return changed


def issue(vault, state, request, key, body, ref):
    mode = execution.allowed(vault.hub.state_dir)
    lifetime = body.get("lifetime", "once")
    durations = {"once": 600, "session": 28800, "hour": 3600}
    require(request["owner"] != "http-local")
    actor = execution.session(request["owner"])
    count = body.get("max_uses", 20)
    require(
        type(count) is int
        and 1 <= count <= 100
        and isinstance(lifetime, str)
        and lifetime in durations
    )
    require(lifetime == "once" or (actor and mode != "manual"))
    grants = prune(state)
    require(len(grants) < 128)
    grant = {
        "ref": ref,
        "actor": actor,
        "name": request["name"],
        "project": execution.binding(vault.hub),
        "expires": int(time.time()) + durations[lifetime],
        "remaining": 1 if lifetime == "once" else count,
        "lifetime": lifetime,
        "epoch": state.get("env_epoch", 0),
        "jobs": [],
    }
    # The first job can report review latency without retaining a receipt or identity.
    workspace = vault.hub.workspace
    if workspace.path.is_file() and "review_started" in request:
        with suppress(sqlite3.Error, OSError, ValueError), workspace.db(write=False) as db:
            if workspace.setting(db, "policy", {}).get("observability"):
                grant["approval_seconds"] = round(
                    max(0, time.monotonic() - request["review_started"]), 3
                )
    grants[key] = grant
    request.update(
        status="approved", workspace=True, ref=ref, deadline=time.monotonic() + durations[lifetime]
    )


def permission(vault, state, name, owner, ref, proof=None, *, job=None, existing=False):
    mode = execution.allowed(vault.hub.state_dir)
    actor = execution.session(owner)
    for key, grant in reversed(list(bound(vault, state).items())):
        if (
            grant["name"] != name
            or grant.get("superseded")
            or grant["ref"] != ref
            or grant["actor"] != actor
            or (not actor and not proof)
            or (proof and proof != key)
        ):
            continue
        if grant["project"] != execution.binding(vault.hub) or (
            mode == "manual" and grant["lifetime"] != "once"
        ):
            return None
        if job in grant["jobs"]:
            return key
        if existing or grant["remaining"] <= 0:
            return None
        if job:
            grant["remaining"] -= 1
            grant["jobs"].append(job)
            vault.commit(state, "reserve", name)
        return key
    return None


def valid(vault, state, work, *, starting=False):
    key = work["preset"].get("_grant")
    if key:
        grant = bound(vault, state).get(key)
        require(
            grant
            and not (starting and grant.get("superseded"))
            and (
                not starting
                or execution.allowed(vault.hub.state_dir) != "manual"
                or grant["lifetime"] == "once"
            )
            and grant["name"] == work["name"]
            and work["id"] in grant["jobs"]
            and grant["project"] == execution.binding(vault.hub)
            and grant["ref"] == work["preset"]["_env_ref"][0]
        )
