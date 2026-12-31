"""Bounded metadata-only accounting for the Hub's own state. Never follow links."""

import os
import stat
import time

MIB = 1024**2
SIDES = ("", "-wal", "-shm", "-journal")


def count(directory, names):
    total = 0
    files = 0
    for name in names:
        try:
            entry = (directory / name).lstat()
        except FileNotFoundError:
            continue
        except OSError:
            return None
        if not stat.S_ISREG(entry.st_mode) or entry.st_nlink != 1:
            return None
        files += 1
        total += entry.st_size
    return {"logical_bytes": total, "files": files}


def inspect(workspace, *, global_view=False):
    directory = workspace.directory
    try:
        if directory.is_symlink() or directory.parent.is_symlink():
            return None
        state = count(directory, ["jobs.sqlite3" + suffix for suffix in SIDES])
        if state is None:
            return None
        if global_view:
            hub = count(directory.parent, ["servers.json", *("tasks.sqlite3" + s for s in SIDES)])
        spool = directory / "inputs"
        try:
            kind = spool.lstat().st_mode
        except FileNotFoundError:
            scripts = {"logical_bytes": 0, "files": 0}
        else:
            if not stat.S_ISDIR(kind):
                return None
            deadline = time.monotonic() + 0.1
            names: list[str] = []
            # Only direct children of the private, bounded input queue.
            with os.scandir(spool) as entries:
                for entry in entries:
                    if len(names) >= 256 or time.monotonic() > deadline:
                        return None
                    names.append(entry.name)
            scripts = count(spool, names)
    except OSError:
        return None
    if scripts is None:
        return None
    result = {
        "measured_at": time.time(),
        "owner": "hub",
        "protected": True,
        "regenerable": False,
        "last_used": None,
        "expires": None,
        "workspace_bytes": state["logical_bytes"] + scripts["logical_bytes"],
        "includes": ["jobs_db_and_journal", "private_inputs"],
    }
    if global_view:
        result.update(jobs=state, inputs=scripts, registry_and_tasks=hub)
    return result


def guard(workspace, policy, *, db=None):
    cap = policy.get("workspace_state_mib")
    if not cap:
        return None
    measured = inspect(workspace)
    if measured is None:
        return "state_size_unknown"
    size = measured["workspace_bytes"]
    if db is not None:
        # The rollback journal is transient, but uncommitted pages can still grow the DB.
        try:
            pages = db.execute("PRAGMA page_count").fetchone()[0]
            per_page = db.execute("PRAGMA page_size").fetchone()[0]
            size += max(0, pages * per_page - workspace.path.stat().st_size)
        except OSError:
            return "state_size_unknown"
    if size >= cap * MIB:
        return "state_size_limit"
    return None
