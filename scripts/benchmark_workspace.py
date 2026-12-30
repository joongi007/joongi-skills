#!/usr/bin/env python3
"""Replay synthetic workloads offline. The CLI never connects to a Hub or opens a job DB."""

import argparse
import json
import math
import random
import statistics
import sys
from collections import Counter, defaultdict, deque
from dataclasses import dataclass, replace
from pathlib import Path

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from joongi_hub import workspace, workspace_metrics
from joongi_hub import workspace_forecast as forecast


@dataclass(frozen=True)
class Request:
    work: forecast.Task
    observation: forecast.Sample
    finished: float | None
    warm_mib: int | None


def _requests(rows):
    records = []
    excluded: Counter[str] = Counter()
    for row in rows:
        if not row.get("root"):
            excluded["unregistered"] += 1
            continue
        # The original run's final queue position cannot be known on arrival.
        work = replace(forecast.task(row), overtakes=0, protected=False, retry=0)
        observed = forecast.sample(row, work)
        resident = work.service and row["state"] == "running" and row.get("started") is not None
        if not resident and observed.seconds is None:
            reason = "expired" if row.get("note") == "queue_expired" else observed.outcome
            excluded[reason] += 1
            continue
        records.append(Request(work, observed, row.get("finished"), row.get("warm_memory_mib")))
    return sorted(records, key=lambda r: r.work.arrival), dict(excluded)


def _errors(records, prior):
    """Predict at submission using only observations already released at that instant."""
    finished = deque(
        sorted(
            (r for r in records if not r.work.service),
            key=lambda r: r.finished,
        )
    )
    errors = defaultdict(list)
    for record in records:
        while finished and finished[0].finished <= record.work.created:
            done = finished.popleft()
            prior.add(done.work, done.observation, done.finished)
        prior.prune(record.work.created)
        actual = record.observation
        if record.work.service or actual.outcome != "succeeded":
            continue
        prediction = prior.estimate(record.work)
        for measure in ("seconds", "memory_mib"):
            value = getattr(actual, measure)
            if value is not None:
                for method, prefix in (("median", "median_"), ("hierarchical", "")):
                    errors[method, measure].append(
                        abs(value - getattr(prediction, prefix + measure))
                    )
    return {
        method: {
            measure: {
                "count": len(values),
                "mae": round(statistics.mean(values), 2) if values else None,
                "p95": workspace_metrics.distribution(values)["p95"] if values else None,
            }
            for measure in ("seconds", "memory_mib")
            for values in [errors[method, measure]]
        }
        for method in ("median", "hierarchical")
    }


def _unsafe_loan(queue, work, records):
    """Count late peaks that would break the budget if we lent warm-up headroom."""
    limit = queue.capacity["memory_mib"]
    reserved = sum(r.work.needs["memory_mib"] for r in queue.active)
    if work.needs["memory_mib"] + reserved <= limit:
        return False
    warm = sum(
        records[r.work.identity].warm_mib or r.work.needs["memory_mib"] for r in queue.active
    )
    peak = sum(records[r.work.identity].observation.memory_mib or 0 for r in queue.active)
    return (
        warm + work.needs["memory_mib"]
        <= limit
        < (peak + (records[work.identity].observation.memory_mib or 0))
    )


def _replay(policy, records, capacity, prior, order, *, priority=(), exclusive=()):
    queue = forecast.Queue(policy, capacity)
    by_id = {r.work.identity: r for r in records}
    pending = deque(records)
    first = now = records[0].work.created
    last = now
    previous = None
    delays = {}
    expired = set()
    unsafe: set[str] = set()
    peak_reserved = 0
    chosen: Counter[str] = Counter()

    def preference(work):
        if order == "priority":
            return int(work.identity not in priority)
        if order == "consecutive":
            return int(work.preset["level"] != previous)
        return 0

    while pending or queue.waiting:
        for reservation in sorted(queue.active, key=lambda r: r.end):
            if reservation.end <= now:
                prior.add(
                    reservation.work, by_id[reservation.work.identity].observation, reservation.end
                )
        prior.prune(now)
        queue.active = [r for r in queue.active if r.end > now]
        while pending and pending[0].work.created <= now:
            work = pending.popleft().work
            if order == "exclusive" and work.identity in exclusive:
                # Consume all CPU places in this experiment. Never shrink the actual request.
                cpu = max(capacity["cpu_millicores"], work.needs["cpu_millicores"])
                work = replace(work, needs=dict(work.needs, cpu_millicores=cpu))
            queue.waiting.append(work)
        for work in queue.expired(now):
            queue.waiting.remove(work)
            expired.add(work.identity)
            delays[work.identity] = policy["queue_seconds"]
            last = max(last, now)
        estimates = {
            w.identity: prior.estimate(w) for w in [*queue.waiting, *(r.work for r in queue.active)]
        }
        selected = order if order in forecast.ORDERS else "fair"
        if (
            order == "dynP"
            and 1 < len(queue.waiting) <= forecast.MAX_JOBS
            and queue.choose(now, "fair", estimates)
        ):
            selected, _ = forecast.alternatives(queue, estimates, now)
        for _ in range(2):
            choice = queue.choose(
                now,
                selected,
                estimates,
                preference=preference if order in ("priority", "consecutive") else None,
            )
            if not choice:
                break
            work, quick = choice
            chosen[selected] += 1
            previous = work.preset["level"]
            seconds = by_id[work.identity].observation.seconds
            # The historical release is only revealed to the replay clock. Shadow
            # ordering must continue to assume an unbounded service lifetime.
            end = math.inf if seconds is None else now + seconds
            delays[work.identity] = now - work.created
            last = max(last, now if math.isinf(end) else end)
            queue.reserve(work, now, end, quick)
            reserved = sum(r.work.needs["memory_mib"] for r in queue.active)
            peak_reserved = max(peak_reserved, reserved)
            if any(sum(r.work.needs[k] for r in queue.active) > capacity[k] for k in forecast.KEYS):
                raise AssertionError("reservation exceeds budget")
        unsafe.update(w.identity for w in queue.waiting if _unsafe_loan(queue, w, by_id))
        arrival = pending[0].work.created if pending else math.inf
        now = min(arrival, queue.wake(now, bool(choice)))

    waits = defaultdict(list)
    projects = defaultdict(list)
    for record in records:
        w = record.work
        projects[w.project].append(delays[w.identity])
        if not w.service:
            waits[w.preset["level"]].append(delays[w.identity])
    return {
        "wait_seconds": workspace_metrics.distribution(list(delays.values())),
        "p95_seconds": {
            level: workspace_metrics.distribution(values)["p95"] for level, values in waits.items()
        },
        "project_max_seconds": [max(values) for values in projects.values()],
        "makespan_seconds": round(last - first, 3),
        "expired": len(expired),
        "oom": sum(
            r.observation.outcome == "oom" and r.work.identity not in expired for r in records
        ),
        "overtakes": sum(queue.bypasses.values()),
        "peak_reserved_mib": peak_reserved,
        "unsafe_loans_avoided": len(unsafe),
        "dispatches": dict(chosen),
    }


def _regressions(current, other):
    result = [k for k in ("expired", "oom", "makespan_seconds") if other[k] > current[k]]
    if other["p95_seconds"].get("full", 0) > current["p95_seconds"].get("full", 0):
        result.append("full_p95")
    if any(
        b > a
        for a, b in zip(current["project_max_seconds"], other["project_max_seconds"], strict=True)
    ):
        result.append("project_max")
    return result


def compare(policy, rows, *, history=(), available=None, priority=(), exclusive=()):
    """Compare isolated, in-memory records. Only aggregate metrics leave this function.

    Use capacity after owner reserves, before the replayed jobs. Observed durations and
    OOM outcomes are fixed across orders. A permanent service has no synthetic end.
    """
    if not 0 < len(rows) <= forecast.MAX_HISTORY or len(history) > forecast.MAX_HISTORY:
        raise ValueError("expected a bounded replay window")
    records, excluded = _requests(rows)
    if not records or len({r.work.identity for r in records}) != len(records):
        raise ValueError("expected unique observations with measured runtimes")
    source = policy if available is None else available
    if any(not math.isfinite(source[k]) or source[k] < 0 for k in forecast.KEYS):
        raise ValueError("invalid capacity")
    capacity = {k: min(policy[k], source[k]) for k in forecast.KEYS}
    first = records[0].work.created
    orders = [*forecast.ORDERS, "dynP", "consecutive"]
    if priority:
        orders.append("priority")
    if exclusive:
        orders.append("exclusive")
    results: dict[str, dict] = {}
    for order in orders:
        metrics = _replay(
            policy,
            records,
            capacity,
            forecast.history(history, first),
            order,
            priority=priority,
            exclusive=exclusive,
        )
        if results:
            metrics["regressions"] = _regressions(results["fair"], metrics)
        results[order] = metrics
    return {
        "budget": {
            **capacity,
            **{
                k: policy[k]
                for k in ("parallel", "per_project", "quick_slot", "queue_seconds", "pause_new")
            },
        },
        "scheduling": policy.get("scheduling", "fair"),
        "excluded": len(rows) - len(records),
        "excluded_by_reason": excluded,
        "prediction_errors": _errors(records, forecast.history(history, first)),
        "outcomes": dict(Counter(r.observation.outcome for r in records)),
        "policies": results,
        "change_default": False,
    }


def request(index, created, project, level, seconds, memory_mib, *, service=False, warm_mib=None):
    """A synthetic job with an approved timeout independent of its measured duration."""
    config = {
        "backend": "compose",
        "kind": "service" if service else "job",
        "level": level,
        "seconds": {"quick": 120, "affected": 300, "full": 900}[level],
        "components": {
            "main": {
                "memory_mib": memory_mib,
                "disk_mib": 256,
                "cpu_millicores": {"quick": 500, "affected": 1000, "full": 1500}[level],
            }
        },
        "disk_mib": 256,
        "keep_running": service,
    }
    return {
        "id": f"{index:020d}",
        "profile": project,
        "root": project,
        "name": level,
        "state": "running" if service else "succeeded",
        "config": config,
        "created": created,
        "started": created,
        "finished": None if service else created + seconds,
        "peak_memory_mib": round(memory_mib * 0.95),
        "warm_memory_mib": warm_mib,
    }


def workload(seed, size, interval):
    rng = random.Random(seed)
    rows = []
    stamp = 0
    for i in range(size):
        level = rng.choices(("quick", "affected", "full"), (55, 30, 15))[0]
        project = rng.choice(("a", "b", "c", "d"))
        mem, duration = {"quick": (512, 45), "affected": (1024, 135), "full": (3072, 390)}[level]
        seconds = 5 * round(duration * rng.uniform(0.6, 1.4) / 5)
        rows.append(request(i, stamp, project, level, seconds, mem))
        stamp += 5 * round(rng.expovariate(1 / interval) / 5)
    return rows


def experiments(policy, seed, size):
    for name, interval in (("light", 85), ("burst", 30), ("holdout", 30)):
        rows = workload(seed + (100 if name == "holdout" else 0), size, interval)
        yield name, compare(policy, rows)
    versions = []
    for i in range(24):
        newer = i % 3 == 0
        row = request(i, 90 * i, "a", "quick", 70 if newer else 20, 768 if newer else 256)
        if i in (7, 17):
            row.update(state="failed", oom=i == 17, elapsed_seconds=1)
        if i == 12:
            row.update(state="cancelled", elapsed_seconds=2)
        versions.append(row)
    yield "preset_versions", compare(policy, versions)
    stream = [
        request(0, 0, "a", "quick", 120, 512),
        request(1, 5, "b", "full", 300, 4096),
        *(request(i + 1, i * 60, "a", "quick", 120, 512) for i in range(1, 61)),
    ]
    for mode in ("fair", "protected"):
        yield "stream_" + mode, compare(dict(policy, scheduling=mode), stream)
    mixed = [
        request(0, 0, "a", "quick", 1, 512, service=True),
        request(1, 0, "a", "quick", 30, 512),
        request(2, 5, "b", "full", 120, 4096),
        request(3, 5, "c", "affected", 45, 1024),
    ]
    yield "permanent_service", compare(policy, mixed)
    spikes = [
        request(i, 0, component, "affected", 90, 1280, warm_mib=128)
        for i, component in enumerate(("jvm", "link", "browser"))
    ]
    spikes.append(request(3, 10, "d", "quick", 30, 1024))
    yield "late_peaks", compare(policy, spikes)
    choices = [
        request(0, 0, "a", "full", 120, 2048),
        request(1, 0, "b", "affected", 80, 1024),
        request(2, 0, "c", "full", 90, 2048),
        request(3, 0, "d", "quick", 40, 512),
    ]
    yield (
        "owner_choices",
        compare(policy, choices, priority=(choices[3]["id"],), exclusive=(choices[0]["id"],)),
    )
    backfill = [
        request(0, 0, "a", "full", 300, 2048),
        request(1, 10, "b", "full", 120, 3072),
        *(request(i, i * 25, "c", "quick", 25, 512) for i in range(2, 10)),
    ]
    yield "backfill", compare(dict(policy, scheduling="protected", aging_seconds=60), backfill)


def repeated_bursts(policy, seed, size, trials):
    """Report paired regressions instead of hiding a poor run in the overall mean."""
    runs = [compare(policy, workload(i, size, 30))["policies"] for i in range(seed, seed + trials)]
    results = {}
    for order in runs[0]:
        means = [r[order]["wait_seconds"]["mean"] for r in runs]
        results[order] = {
            "mean_wait_seconds": round(statistics.mean(means), 2),
            "lower_mean_trials": sum(
                value < r["fair"]["wait_seconds"]["mean"]
                for value, r in zip(means, runs, strict=True)
            ),
            "regression_trials": dict(
                Counter(k for r in runs for k in r[order].get("regressions", ()))
            ),
        }
    return {"first_seed": seed, "trials": trials, "jobs_per_trial": size, "policies": results}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seed", type=int, default=41)
    parser.add_argument("--jobs", type=int, default=60)
    parser.add_argument("--trials", type=int, default=1, help="repeat the two burst series")
    for key in (*forecast.KEYS, "parallel", "per_project", "queue_seconds", "aging_seconds"):
        parser.add_argument("--" + key.replace("_", "-"), type=int, default=workspace.DEFAULTS[key])
    parser.add_argument("--scheduling", choices=("fair", "protected"), default="fair")
    parser.add_argument("--quick-slot", action=argparse.BooleanOptionalAction, default=True)
    args = vars(parser.parse_args())
    size, seed = args.pop("jobs"), args.pop("seed")
    trials = args.pop("trials")
    if not 1 <= size <= forecast.MAX_HISTORY:
        parser.error("jobs must be between 1 and 512")
    if not 1 <= trials <= 100:
        parser.error("trials must be between 1 and 100 for independent seed ranges")
    policy = workspace.get_policy(args)
    result = dict(experiments(policy, seed, size))
    if trials > 1:
        result["burst_trials"] = repeated_bursts(policy, seed, size, trials)
        result["holdout_trials"] = repeated_bursts(policy, seed + 100, size, trials)
    print(json.dumps(result, sort_keys=True, indent=2))


if __name__ == "__main__":
    main()
