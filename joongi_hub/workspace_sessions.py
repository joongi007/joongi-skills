"""Track leases held by individual stdio and HTTP connections. The worker reaps crashed clients."""

import json
import sqlite3
import threading
import time
import uuid
from contextvars import ContextVar

current: ContextVar["Session | None"] = ContextVar("workspace_session", default=None)
TTL = 120


class Session:
    def __init__(self, workspace, *, pure_stdio=False, remote=False):
        self.remote = remote
        self.last_request = time.time()
        self.pure_stdio = pure_stdio
        self.workspace = workspace
        self.id = uuid.uuid4().hex
        self.done = threading.Event()
        self.thread = None
        self.lock = threading.Lock()

    def touch(self):
        self.last_request = time.time()
        # The worker can reap a lease between a ping and the next 30-second heartbeat.
        if self.remote and self.thread is not None and not self.done.is_set():
            self.refresh(False)

    def activate(self):
        # Called inside the transaction that assigns this lease.
        self.last_request = time.time()
        with self.lock:
            if self.done.is_set():
                from joongi_hub.workspace import fail

                fail("종료한 세션입니다.")
            if self.thread is None:
                self.thread = threading.Thread(target=self.run, daemon=True)
                self.thread.start()
        return self.id

    def run(self):
        while not self.done.wait(30):
            try:
                self.refresh(False)
            except (sqlite3.Error, OSError):
                continue

    def refresh(self, release):
        active = False
        with self.workspace.db() as db:
            now = time.time()
            for row in db.execute("SELECT * FROM jobs WHERE finished IS NULL").fetchall():
                for prefix in ("agent:", "lease:"):
                    key = prefix + row["id"]
                    holders = self.workspace.setting(db, key, {})
                    changed = False
                    for who, until in list(holders.items()):
                        if who.endswith(":" + self.id):
                            deadline = (self.last_request if self.remote else now) + TTL
                            if release or min(until, deadline) <= now:
                                del holders[who]
                            else:
                                holders[who] = expires(row, deadline)
                            changed = True
                            active = True
                    if changed:
                        self.workspace.save(db, key, holders)
                        if not holders:
                            from joongi_hub.workspace import finish_lease

                            finish_lease(db, row)
        if active:
            self.workspace.wake()

    def close(self):
        with self.lock:
            if self.done.is_set():
                return
            self.done.set()
        if self.thread:
            self.thread.join(timeout=2)
            self.refresh(True)


def expires(row, until):
    if row["started"] is not None:
        config = json.loads(row["config"])
        # Job completion is determined from engine timestamps, even between heartbeats.
        if config["kind"] == "service":
            return min(until, row["started"] + config["seconds"])
    return until


def identity(policy, project, holders=None):
    session = current.get()
    if session:
        name = project["id"] + ":" + session.id
        if policy.get("agent_sessions") or name in (holders or {}):
            return name
    return project["id"]


def holder(policy, project, holders=None, *, activate=True):
    who = identity(policy, project, holders)
    if activate and ":" in who and (session := current.get()):
        session.activate()
    return who


def attach(workspace, db, row, project, policy, new=False, task_id=None):
    from joongi_hub.workspace import fail

    key = "agent:" + row["id"]
    holders = workspace.setting(db, key)
    spec = json.loads(row["config"])
    if row["finished"]:
        return
    session = current.get()
    if new and session:
        workspace.save(db, "start:" + row["id"], session.id)
    who = project["id"]
    if not spec.get("keep_running") and (new or holders is not None):
        guarded = any(k in spec for k in ("_env_ref", "_script_digest", "database_client"))
        who = holder({**policy, "agent_sessions": True} if guarded else policy, project, holders)
    tasks_key = "owner:" + row["id"]
    if ":" not in who:
        if holders is not None:
            fail("세션이 사용 중인 환경입니다. 세션 종료 후 다시 실행하세요.")
        if new and task_id:
            workspace.save(db, tasks_key, {"@single": task_id})
        elif not new:
            db.execute("DELETE FROM setting WHERE key=?", (tasks_key,))
        return
    # A task can release only a holder it acquired, never another caller's lease.
    owners = {
        k: v
        for k, v in workspace.setting(db, tasks_key, {}).items()
        if k in (holders or {}) and k != who
    }
    if task_id and who not in (holders or {}):
        owners[who] = task_id
    workspace.save(db, tasks_key, owners)
    workspace.save(db, key, {**(holders or {}), who: expires(row, time.time() + TTL)})


def reap(workspace, db, row, projects):
    from joongi_hub.workspace import finish_lease

    key = "agent:" + row["id"]
    holders = workspace.setting(db, key)
    if holders is None:
        return
    live = {k: v for k, v in holders.items() if v > time.time()}
    if live != holders:
        workspace.save(db, key, live)
    if not live or projects.get(row["profile"]) != row["root"]:
        finish_lease(db, row)
