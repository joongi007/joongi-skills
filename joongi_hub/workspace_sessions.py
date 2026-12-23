"""Lease only work acquired by a local stdio process. The worker reaps crashed clients."""

import json
import sqlite3
import threading
import time
import uuid
from contextvars import ContextVar

current = ContextVar("workspace_session", default=None)
TTL = 120


class Session:
    def __init__(self, workspace):
        self.workspace = workspace
        self.id = uuid.uuid4().hex
        self.done = threading.Event()
        self.thread = None
        self.lock = threading.Lock()

    def activate(self):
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
                            if release or until <= now:
                                del holders[who]
                            else:
                                holders[who] = now + TTL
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


def holder(policy, project):
    session = current.get()
    if session and policy.get("agent_sessions"):
        return project["id"] + ":" + session.activate()
    return project["id"]


def attach(workspace, db, row, project, policy, new=False):
    from joongi_hub.workspace import fail

    key = "agent:" + row["id"]
    holders = workspace.setting(db, key)
    spec = json.loads(row["config"])
    if row["finished"] or spec.get("keep_running") or (holders is None and not new):
        return
    who = holder(policy, project)
    if ":" not in who:
        if holders is not None:
            fail("세션이 사용 중인 환경입니다. 세션 종료 후 다시 실행하세요.")
        return
    workspace.save(db, key, {**(holders or {}), who: time.time() + TTL})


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
