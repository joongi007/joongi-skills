"""Bounded, read-only queue projections. No database, runtime or admission side effects."""

import hashlib
import json
import math
import statistics
import time
from collections import Counter, defaultdict, deque
from dataclasses import dataclass, replace

from joongi_hub import kube_resources, workspace_scheduling, workspace_slots

MAX_JOBS = 25
MAX_HISTORY = 512
HORIZON = 7 * 86400
TIME_BUDGET = 0.025
POLL = 5
ORDERS = ("fair", "fifo", "short", "area", "long")
KEYS = ("cpu_millicores", "memory_mib", "disk_mib", "gpu_slots")


def _check(deadline):
    if deadline is not None and time.monotonic() >= deadline:
        raise TimeoutError


def _digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).digest()


@dataclass(frozen=True, slots=True)
class Task:
    identity: str
    profile: str
    project: bytes
    family: bytes
    revision: bytes
    created: float
    preset: dict
    needs: dict
    locks: frozenset
    retry: float
    overtakes: int
    protected: bool

    @property
    def service(self):
        return self.preset["kind"] == "service"

    @property
    def arrival(self):
        return self.created, self.identity


def task(row):
    """Keep only scheduling inputs. Family and version keys never leave this process."""
    config = row["config"]
    if isinstance(config, str):
        if len(config) > 131072:
            raise ValueError("oversized preset")
        config = json.loads(config)
    if not row["root"] or not row["profile"]:
        raise ValueError("unregistered project")
    if not math.isfinite(row["created"]) or not math.isfinite(row.get("retry_at") or 0):
        raise ValueError("invalid timestamp")
    if (
        config["backend"] not in ("compose", "k3s")
        or config["kind"] not in ("service", "job")
        or config["level"] not in ("quick", "affected", "full")
    ):
        raise ValueError("unknown task family")
    environment = (
        "backend",
        "docker_socket",
        "context",
        "namespace",
        "kubeconfig_hash",
        "checkout_id",
        "_env_ref",
        "kind",
        "level",
    )
    project = [row["profile"], row["root"]]
    family = _digest([project, [config.get(k) for k in environment]])
    version = {k: v for k, v in config.items() if not k.startswith("_")}
    revision = _digest([row["name"], version, config.get("_limits"), config.get("_script_digest")])
    units = config["components"]
    if "_limits" in config:
        (name,) = units
        units = {name: {**units[name], **config["_limits"]}}
    needs = kube_resources.totals({**config, "components": units})
    if not units or any(type(v) is not int or v < 0 for v in needs.values()):
        raise ValueError("invalid reservation")
    locks = set()
    components: dict[int, dict] = {}
    for name, unit in units.items():
        component = {}
        port = unit.get("host_port")
        if port == "auto":
            port = config.get("_ports", {}).get(name)
            if not port and row["state"] == "running":
                raise ValueError("unknown port")
            if not port:
                component["host_port"] = "auto"
        if port:
            component["host_port"] = port
            locks.add(("port", port))
        if "hostname" in unit:
            component["hostname"] = _digest(unit["hostname"])
            locks.add(("hostname", component["hostname"]))
        components[len(components)] = component
        if unit.get("data_scope") == "project":
            locks.add(("volume", _digest([row["profile"], row["root"], row["name"], name])))
    preset = {k: config[k] for k in ("kind", "level", "seconds")}
    preset.update(components=components, _quick_slot=config.get("_quick_slot", False))
    return Task(
        row["id"],
        row["profile"],
        _digest(project),
        family,
        revision,
        row["created"],
        preset,
        needs,
        frozenset(locks),
        row.get("retry_at") or 0,
        row.get("overtakes", 0),
        bool(row.get("protected")),
    )


@dataclass(frozen=True, slots=True)
class Sample:
    revision: bytes
    outcome: str
    seconds: float | None
    memory_mib: float | None


def sample(row, work):
    """Separate censored or failed runs from successful checks, however short."""
    started, finished = row.get("started"), row.get("finished")
    seconds = None
    if started is not None and finished is not None and work.created <= started < finished:
        seconds = row.get("elapsed_seconds", finished - started)
        if seconds is not None and not (0 < seconds <= finished - started + 1):
            seconds = None
    peak = row.get("peak_memory_mib")
    if peak is not None and not (0 < peak and math.isfinite(peak)):
        peak = None
    outcome = row["state"]
    if outcome not in ("succeeded", "failed", "cancelled", "stopped", "running"):
        outcome = "other"
    if row.get("oom"):
        outcome = "oom"
    elif outcome == "failed" and seconds and seconds < min(30, work.preset["seconds"] / 10):
        outcome = "early_failure"
    return Sample(work.revision, outcome, seconds, peak)


@dataclass(frozen=True, slots=True)
class Estimate:
    seconds: float
    memory_mib: float
    lower: float
    upper: float
    confidence: str | None
    median_seconds: float
    median_memory_mib: float
    measured_memory: bool = False


def _shrink(runs, work, field, default):
    """Combine a version median with three prior observations from its own family."""
    values = [getattr(r, field) for r in runs if getattr(r, field) is not None]
    exact = [
        getattr(r, field)
        for r in runs
        if r.revision == work.revision and getattr(r, field) is not None
    ]
    baseline = statistics.median(values) if values else default
    n = len(exact)
    value = (n * statistics.median(exact) + 3 * baseline) / (n + 3) if n else baseline
    return value, baseline, n, exact if n >= 5 else values


class History:
    """Project, checkout, backend, environment and task kind bound every fallback."""

    def __init__(self):
        self.runs = defaultdict(list)
        self.releases: deque[tuple[float, bytes]] = deque()

    def add(self, work, observation, finished):
        if not work.service:
            self.runs[work.family].append(observation)
            self.releases.append((finished, work.family))
            self.prune(finished)

    def prune(self, now):
        while self.releases and (
            len(self.releases) > MAX_HISTORY or self.releases[0][0] < now - HORIZON
        ):
            _, family = self.releases.popleft()
            self.runs[family].pop(0)

    def estimate(self, work):
        family = self.runs[work.family]
        runs = [r for r in family if r.outcome == "succeeded" and r.seconds is not None]
        seconds, median, n, values = _shrink(runs, work, "seconds", work.preset["seconds"])
        peak, median_peak, matched, _ = _shrink(runs, work, "memory_mib", work.needs["memory_mib"])
        confidence = None
        low = high = seconds
        if n and len(values) >= 3:
            values.sort()
            low = min(seconds, values[math.ceil(len(values) * 0.1) - 1])
            high = max(seconds, values[math.ceil(len(values) * 0.9) - 1])
            recent = [r for r in family if r.revision == work.revision][-5:]
            if high <= 4 * low and all(r.outcome == "succeeded" and r.seconds for r in recent):
                confidence = "high" if n >= 10 and high <= 1.5 * low else "medium"
        return Estimate(
            seconds, peak, low * 0.9, high * 1.1, confidence, median, median_peak, matched > 0
        )


def history(rows, now, deadline=None):
    result = History()
    recent = [r for r in rows if now - HORIZON <= r["finished"] <= now and r["root"]]
    for row in sorted(recent, key=lambda r: (r["finished"], r["id"]))[-MAX_HISTORY:]:
        _check(deadline)
        work = task(row)
        result.add(work, sample(row, work), row["finished"])
    return result


@dataclass(frozen=True, slots=True)
class Reservation:
    work: Task
    start: float
    end: float
    quick: bool


class Queue:
    """Discrete events shared by offline replays and shadow projections."""

    def __init__(self, policy, capacity):
        self.policy = policy
        self.capacity = capacity
        self.delay = workspace_scheduling.protection_delay(policy)
        self.waiting = []
        self.active = []
        self.bypasses: Counter[str] = Counter()
        self.held: dict = {}

    def copy(self):
        result = Queue(self.policy, self.capacity)
        result.waiting = self.waiting.copy()
        result.active = self.active.copy()
        result.bypasses = self.bypasses.copy()
        result.held = self.held.copy()
        return result

    def _protected(self, work, now):
        if not self.delay or work.retry:
            return False
        count = work.overtakes + self.bypasses[work.identity]
        return work.protected or workspace_scheduling.aged(self.policy, now - work.created, count)

    def _ordered(self, now, order, predictions, preference, active):
        if order == "fair" and not preference:
            rows = [
                {"id": w.identity, "profile": w.profile, "created": w.created, "work": w}
                for w in sorted(self.waiting, key=lambda item: item.arrival)
            ]
            retries = {w.identity: w.retry for w in self.waiting if w.retry}
            progress = {
                w.identity: {"overtakes": w.overtakes + self.bypasses[w.identity]}
                for w in self.waiting
            }
            ranked = workspace_scheduling.priority(
                rows, active, self.policy, retries, progress, now
            )
            return [row["work"] for row in ranked]
        counts = Counter(r.work.profile for r in self.active)

        def rank(w):
            if self._protected(w, now):
                return (-1, w.arrival)
            if w.retry:
                return (2 if w.retry > now - 30 else 0, w.retry, w.arrival)
            estimate = predictions[w.identity]
            score = {
                "fair": 0,
                "fifo": 0,
                "short": estimate.seconds,
                "area": estimate.seconds * estimate.memory_mib,
                "long": -estimate.seconds,
            }[order]
            return (
                1,
                preference(w) if preference else 0,
                0 if order == "fifo" else counts[w.profile],
                score,
                w.arrival,
            )

        return sorted(self.waiting, key=rank)

    def choose(self, now, order, predictions, *, preference=None):
        """Use the worker's slot and backfill rules with full effective reservations."""
        if not self.waiting or self.policy["pause_new"]:
            return None
        active = [
            {"profile": r.work.profile, "id": r.work.identity, "state": "running", "target": None}
            for r in self.active
        ]
        presets = [dict(r.work.preset, _quick_slot=r.quick) for r in self.active]
        totals = [r.work.needs for r in self.active]
        left = {k: self.capacity[k] - sum(t[k] for t in totals) for k in KEYS}
        guard = choice = None

        def healthy(_):
            # The live observer rejects unhealthy or transitional rows before simulating.
            return True

        for work in self._ordered(now, order, predictions, preference, active):
            if work.retry > now or any(r.work.locks & work.locks for r in self.active):
                continue
            row = {"id": work.identity, "profile": work.profile}
            kind = workspace_slots.choose(
                self.policy, work.profile, work.preset, work.needs, active, presets, healthy=healthy
            )
            reason = (
                "concurrency_limit"
                if not kind
                else next(
                    (
                        "gpu_budget" if k == "gpu_slots" else f"{k}_budget"
                        for k in KEYS
                        if work.needs[k] > left[k]
                    ),
                    None,
                )
            )
            if not reason and (limit := self.policy.get("project_disk_mib")):
                held = sum(
                    r.work.needs["disk_mib"] for r in self.active if r.work.profile == work.profile
                )
                if held + work.needs["disk_mib"] > limit:
                    reason = "disk_mib_budget"
            if reason:
                if not guard and self._protected(work, now):
                    guard = workspace_scheduling.protect(
                        row,
                        work.preset,
                        work.needs,
                        reason,
                        self.policy,
                        self.held,
                        active,
                        presets,
                        totals,
                        left,
                        healthy,
                    )
                continue
            if guard and not guard.fits(row, work.preset, work.needs, kind):
                continue
            choice = work, kind == "quick"
            break
        self.held = {"id": guard.identity, "draining": guard.draining} if guard else {}
        return choice

    def reserve(self, work, now, end, quick):
        self.waiting.remove(work)
        if not work.retry:
            self.bypasses.update(w.identity for w in self.waiting if w.created < work.created)
        self.active.append(Reservation(work, now, end, quick))

    def wake(self, now, batch_full):
        """Wait for a release, retry or expiration. Never invent a service end."""
        times = [r.end for r in self.active]
        times.extend(w.retry for w in self.waiting if w.retry > now)
        times.extend(
            math.nextafter(w.created + self.policy["queue_seconds"], math.inf) for w in self.waiting
        )
        if batch_full:
            times.append(now + POLL)
        return min(times, default=math.inf)

    def expired(self, now):
        return [w for w in self.waiting if now > w.created + self.policy["queue_seconds"]]


def project(queue, predictions, now, order, *, bound="seconds", deadline=None):
    """Use only predictions available now. Active reservations are right-censored."""
    model = queue.copy()
    model.active = [
        replace(
            r,
            end=math.inf
            if r.work.service
            else max(now + 1, r.start + getattr(predictions[r.work.identity], bound)),
        )
        for r in queue.active
    ]
    starts = {}
    stamp = now
    while model.waiting:
        _check(deadline)
        model.active = [r for r in model.active if r.end > stamp]
        for expired in model.expired(stamp):
            model.waiting.remove(expired)
        for _ in range(2):
            choice = model.choose(stamp, order, predictions)
            if not choice:
                break
            work, quick = choice
            starts[work.identity] = stamp - now
            duration = getattr(predictions[work.identity], bound)
            model.reserve(work, stamp, math.inf if work.service else stamp + duration, quick)
        stamp = model.wake(stamp, bool(choice))
    return starts


def alternatives(queue, predictions, now, deadline=None):
    """dynP adaptation. Prefer fewer expirations, then the smallest projected wait sum."""
    plans = {order: project(queue, predictions, now, order, deadline=deadline) for order in ORDERS}
    best = min(ORDERS, key=lambda k: (-len(plans[k]), sum(plans[k].values())))
    return best, plans


def _observe(policy, available, jobs, records, now, deadline):
    if (
        policy.get("observability") is not True
        or policy.get("shadow") is not True
        or policy["pause_new"]
        or not math.isfinite(now)
        or available.get("error")
        or (policy.get("pressure_guard") and available.get("pressure_reason"))
        or not 0 < len(jobs) <= MAX_JOBS
        or not 0 < len(records) <= MAX_HISTORY
        or not any(r["state"] == "queued" for r in jobs)
    ):
        return {}
    learned = history(records, now, deadline)
    queue = Queue(policy, {})
    estimates = {}
    confidence = "high"
    for row in jobs:
        _check(deadline)
        work = task(row)
        if (
            row.get("target")
            or row["state"] not in ("running", "queued")
            or work.created > now
            or work.identity in estimates
            or row.get("note")
            not in (
                None,
                "",
                "awaiting_worker",
                "awaiting_dispatch",
                "concurrency_limit",
                "waiting_for_protected_job",
                "cpu_millicores_budget",
                "memory_mib_budget",
                "disk_mib_budget",
            )
        ):
            return {}
        estimate = learned.estimate(work)
        estimates[work.identity] = estimate
        if not work.service:
            if not estimate.confidence:
                return {}
            if estimate.confidence != "high":
                confidence = "medium"
        if row["state"] == "queued":
            if work.service or row.get("started") is not None:
                return {}
            if work.protected and row.get("draining") is not None:
                queue.held = {"id": work.identity, "draining": row["draining"]}
            queue.waiting.append(work)
        else:
            elapsed = row.get("elapsed_seconds", now - row["started"])
            if not 0 <= elapsed <= now - row["started"] + 1 or (
                not work.service and elapsed >= estimate.upper
            ):
                return {}
            queue.active.append(
                Reservation(work, now - elapsed, math.inf, work.preset["_quick_slot"])
            )
    for key in KEYS:
        free = available.get(key, 0 if key == "gpu_slots" else None)
        if type(free) not in (int, float) or not math.isfinite(free) or free < 0:
            return {}
        reserved = sum(r.work.needs[key] for r in queue.active)
        queue.capacity[key] = min(policy[key], free + reserved)
    best, plans = alternatives(queue, estimates, now, deadline)
    shadow = plans[best]
    scenarios = [plans["fair"]] + [
        project(queue, estimates, now, "fair", bound=bound, deadline=deadline)
        for bound in ("lower", "upper")
    ]
    _check(deadline)
    result = {}
    for work in queue.waiting:
        key = work.identity
        if key not in shadow or any(key not in s for s in scenarios):
            continue
        waits = [s[key] for s in scenarios]
        latest = math.ceil(max(waits) + POLL)
        if now + latest > work.created + policy["queue_seconds"]:
            continue
        result[key] = {
            "earliest_seconds": math.floor(min(waits)),
            "latest_seconds": latest,
            "confidence": confidence,
            "shadow_next": key == next(iter(shadow)),
            "shadow_wait_seconds": math.ceil(shadow[key]),
            "shadow_order": best,
            "estimated_seconds": math.ceil(estimates[key].seconds),
            **(
                {"estimated_memory_mib": math.ceil(estimates[key].memory_mib)}
                if estimates[key].measured_memory
                else {}
            ),
        }
    return result


def observe(policy, available, jobs, history, *, now, deadline=None):
    """Return per-job estimates for authorized callers to attach by ID only."""
    try:
        limit = time.monotonic() + TIME_BUDGET
        if deadline is not None:
            limit = min(limit, deadline)
        _check(limit)
        result = _observe(policy, available, jobs, history, now, limit)
        _check(limit)
        return result
    except (
        ArithmeticError,
        AttributeError,
        LookupError,
        RuntimeError,
        TimeoutError,
        TypeError,
        ValueError,
    ):
        return {}
