"""Virtual-clock projections and offline policy comparisons. No live runtime required."""

import copy
import json
import tempfile
import unittest
from unittest.mock import patch

from joongi_hub import workspace, workspace_scheduling
from joongi_hub import workspace_forecast as forecast
from scripts import benchmark_workspace as benchmark

NOW = 1_000_000
POLICY: dict = {
    **workspace.DEFAULTS,
    **workspace_scheduling.OPTIONS,
    "observability": True,
    "shadow": True,
}


def job(index=1, *, profile="private-project", level="quick", memory=512):
    row = benchmark.request(index, NOW, profile, level, 30, memory)
    row.update(state="queued", started=None, finished=None)
    return row


def completed(row, durations=(40, 50, 60), peak=320):
    return [
        dict(
            row,
            id=f"record-{row['id']}-{i}",
            created=NOW - 5000 + 200 * i,
            started=NOW - 5000 + 200 * i,
            finished=NOW - 5000 + 200 * i + duration,
            state="succeeded",
            peak_memory_mib=peak,
        )
        for i, duration in enumerate(durations)
    ]


class EstimateTests(unittest.TestCase):
    def test_scope_version_and_approved_defaults(self):
        original = job()
        rows = completed(original)
        learned = forecast.history(rows, NOW)
        for field, value in (
            ("profile", "other"),
            ("root", "another-checkout"),
            ("config", {**original["config"], "backend": "k3s"}),
            ("config", {**original["config"], "checkout_id": "replacement"}),
            ("config", {**original["config"], "_env_ref": "different-environment"}),
            ("config", {**original["config"], "level": "full"}),
        ):
            with self.subTest(field=field):
                different = forecast.task({**original, field: value})
                estimate = learned.estimate(different)
                self.assertEqual((estimate.seconds, estimate.memory_mib), (120, 512))
                self.assertIsNone(estimate.confidence)
        other_version = job(2, memory=768)
        work = forecast.task(other_version)
        fallback = learned.estimate(work)
        self.assertEqual((fallback.seconds, fallback.memory_mib), (50, 320))
        self.assertIsNone(fallback.confidence)
        prior = completed(original, [40] * 15, 200)
        one = forecast.history(prior + completed(other_version, [80], 620), NOW).estimate(work)
        many = forecast.history(prior + completed(other_version, [80] * 10, 620), NOW).estimate(
            work
        )
        self.assertLess(one.seconds, many.seconds)
        self.assertLess(one.memory_mib, many.memory_mib)
        self.assertEqual(many.confidence, "high")

    def test_short_success_is_retained_failures_and_censored_samples_are_not(self):
        target = job()
        work = forecast.task(target)
        rows = completed(target, [1, 1, 1, 2, 3, 4, 5])
        rows[0]["elapsed_seconds"] = 0.25
        rows[1]["state"] = "failed"
        rows[2]["state"] = "cancelled"
        rows[3]["oom"] = True
        rows[4].update(elapsed_seconds=None)
        rows[5]["finished"] = NOW + 1
        rows[6]["finished"] = NOW - forecast.HORIZON - 1
        learned = forecast.history(rows, NOW)
        self.assertEqual(
            [r.outcome for r in learned.runs[work.family]],
            ["succeeded", "early_failure", "cancelled", "oom", "succeeded"],
        )
        prediction = learned.estimate(work)
        self.assertEqual(prediction.seconds, 0.25)
        self.assertIsNone(prediction.confidence)
        learned.prune(NOW + forecast.HORIZON)
        self.assertEqual(learned.estimate(work).seconds, 120)

    def test_size_overrides_and_transient_fields(self):
        row = job()
        cfg = row["config"]
        cfg["_limits"] = {"memory_mib": 128}
        work = forecast.task(row)
        self.assertEqual(work.needs["memory_mib"], 128)
        self.assertEqual(cfg["components"]["main"]["memory_mib"], 512)
        cfg.update(_quick_slot=True, _ports={"main": 10000}, _grant="ephemeral")
        self.assertEqual(forecast.task(row).revision, work.revision)
        cfg["_limits"]["memory_mib"] = 256
        self.assertNotEqual(forecast.task(row).revision, work.revision)


class ObservationTests(unittest.TestCase):
    def test_project_status_uses_observed_sqlite_history_and_omits_stale_forecast(self):
        own = job(level="full", memory=3072)
        other = job(2, profile="another-tenant")
        other["config"]["components"]["main"]["command"] = ["unrelated-argument"]
        project = {"id": own["profile"], "root": own["root"]}
        with tempfile.TemporaryDirectory() as directory:
            ws = workspace.Workspace(directory)
            with patch.object(workspace.time, "time", return_value=NOW):
                with ws.db() as db:
                    ws.save(db, "policy", dict(POLICY, parallel=1))
                    ws.save(db, "worker_seen", NOW)
                    ws.save(
                        db,
                        "capacity",
                        dict(
                            sampled_at=NOW, cpu_millicores=12000, memory_mib=16000, disk_mib=64000
                        ),
                    )
                    for row in [
                        *completed(own, [100] * 3),
                        *completed(other, [15] * 3),
                        own,
                        other,
                    ]:
                        data = dict(row, config=json.dumps(row["config"]))
                        db.execute(
                            "INSERT INTO jobs(id,profile,root,name,config,state,note,created,"
                            "started,finished) VALUES(:id,:profile,:root,:name,:config,:state,"
                            "'',:created,:started,:finished)",
                            data,
                        )
                        if row["finished"]:
                            ws.save(db, "stats:" + row["id"], {"points": [{"memory_mib": 320}]})
                visible = ws.status(project, own["id"])
                prediction = visible["schedule"]["forecast"]
                self.assertEqual(prediction["estimated_memory_mib"], 320)
                self.assertEqual(prediction["shadow_wait_seconds"], 15)
                for private in ("another-tenant", other["id"], "unrelated-argument"):
                    self.assertNotIn(private, json.dumps(visible))
                for last in (0, NOW - 46, NOW + 1):
                    with ws.db() as db:
                        ws.save(db, "worker_seen", last)
                    schedule = ws.status(project, own["id"])["schedule"]
                    self.assertNotIn("forecast", schedule)
                    self.assertIn("작업 관리자", schedule["forecast_reason"])
                with ws.db() as db:
                    ws.save(db, "worker_seen", NOW + 46)
            with patch.object(workspace.time, "time", return_value=NOW + 46):
                self.assertNotIn("forecast", ws.status(project, own["id"])["schedule"])

    def test_shadow_changes_neither_fair_estimates_nor_inputs_and_exposes_no_raw_fields(self):
        full = job(level="full", memory=3072)
        quick = job(2, profile="another-tenant")
        full["config"]["components"]["main"]["command"] = ["private-argument"]
        full["config"]["components"]["main"]["env"] = {"DATA": "private-value"}
        full["config"] = json.dumps(full["config"])
        records = completed(full, [100] * 10) + completed(quick, [20] * 10)
        policy = dict(POLICY, parallel=1)
        inputs = [policy, policy, [full, quick], records]
        before = copy.deepcopy(inputs)
        result = forecast.observe(*inputs, now=NOW)
        self.assertEqual(before, inputs)
        own = result[full["id"]]
        self.assertEqual(own["earliest_seconds"], 0)
        self.assertEqual(own["latest_seconds"], forecast.POLL)
        self.assertEqual(own["confidence"], "high")
        self.assertFalse(own["shadow_next"])
        self.assertEqual(own["shadow_order"], "short")
        self.assertEqual(own["shadow_wait_seconds"], 20)
        self.assertTrue(result[quick["id"]]["shadow_next"])
        for private in ("private-", "another-tenant", quick["id"], "command", "components"):
            self.assertNotIn(private, json.dumps(own))

    def test_time_only_observations_never_label_the_memory_limit_as_a_peak(self):
        work = job()
        rows = completed(work, [1] * 10, peak=None)
        result = forecast.observe(POLICY, POLICY, [work], rows, now=NOW)[work["id"]]
        self.assertEqual(result["confidence"], "high")
        self.assertNotIn("estimated_memory_mib", result)

    def test_projection_does_not_offer_a_slot_blocked_by_the_project_disk_cap(self):
        running = dict(job(), state="running", created=NOW - 10, started=NOW - 10)
        waiting = job(2)
        records = completed(running) + completed(waiting)
        policy = dict(POLICY, project_disk_mib=400)
        result = forecast.observe(policy, policy, [running, waiting], records, now=NOW)
        self.assertGreater(result[waiting["id"]]["earliest_seconds"], 0)
        self.assertGreater(result[waiting["id"]]["shadow_wait_seconds"], 0)

    def test_running_reservation_waits_for_release_and_accounts_for_sleep(self):
        running = dict(job(memory=4096), state="running", created=NOW - 90, started=NOW - 90)
        waiting = job(2)
        records = completed(running) + completed(waiting)
        running["elapsed_seconds"] = 10
        capacity = dict(POLICY, memory_mib=0)
        result = forecast.observe(POLICY, capacity, [waiting, running], records, now=NOW)
        own = result[waiting["id"]]
        self.assertEqual(own["confidence"], "medium")
        self.assertEqual(own["earliest_seconds"], 26)
        self.assertEqual(own["latest_seconds"], 61)
        self.assertEqual(own["shadow_wait_seconds"], 40)
        running["elapsed_seconds"] = 90
        self.assertEqual(
            forecast.observe(POLICY, capacity, [waiting, running], records, now=NOW), {}
        )

    def test_service_has_no_end_and_short_check_uses_only_one_extra_slot(self):
        service = benchmark.request(3, NOW - 10, "p", "quick", 1, 512, service=True)
        quick = job(1, profile="p")
        another = job(2, profile="p")
        jobs = [service, quick, another]
        records = completed(quick)
        policy = dict(POLICY, parallel=1, per_project=1)
        result = forecast.observe(policy, policy, jobs, records, now=NOW)
        self.assertEqual(result[quick["id"]]["shadow_wait_seconds"], 0)
        self.assertEqual(result[another["id"]]["shadow_wait_seconds"], 50)
        policy["quick_slot"] = False
        self.assertEqual(forecast.observe(policy, policy, jobs, records, now=NOW), {})

    def test_disabled_stale_noisy_or_untrusted_inputs_are_silent(self):
        waiting = job()
        rows = completed(waiting)
        self.assertEqual(forecast.observe(POLICY, POLICY, [waiting], rows, now=NOW, deadline=0), {})
        for change in ({"shadow": False}, {"observability": False}, {"pause_new": True}):
            self.assertEqual(
                forecast.observe({**POLICY, **change}, POLICY, [waiting], rows, now=NOW), {}
            )
        for jobs, history, available in (
            ([waiting], rows[:2], POLICY),
            ([waiting], completed(waiting, [1, 1, 100]), POLICY),
            ([waiting], [*rows, dict(rows[-1], oom=True)], POLICY),
            ([waiting], rows, dict(POLICY, disk_mib=None)),
            ([waiting], rows, dict(POLICY, memory_mib=10)),
            ([waiting], rows * 200, POLICY),
            ([waiting] * (forecast.MAX_JOBS + 1), rows, POLICY),
            ([dict(waiting, note="memory_pressure")], rows, POLICY),
            ([dict(waiting, state="cleaning")], rows, POLICY),
            ([dict(waiting, config="{")], rows, POLICY),
            ([dict(waiting, created=NOW - POLICY["queue_seconds"])], rows, POLICY),
        ):
            self.assertEqual(forecast.observe(POLICY, available, jobs, history, now=NOW), {})
        with patch.object(forecast.time, "monotonic", side_effect=[0, 0, 1]):
            self.assertEqual(forecast.observe(POLICY, POLICY, [waiting], rows, now=NOW), {})
        with patch.object(workspace_scheduling, "priority", side_effect=RuntimeError("private")):
            self.assertEqual(forecast.observe(POLICY, POLICY, [waiting], rows, now=NOW), {})

    def test_backfill_uses_saved_draining_cohort_and_counts_all_new_reservations(self):
        policy = dict(POLICY, scheduling="protected", aging_seconds=60)
        queue = forecast.Queue(policy, policy)
        first = forecast.task(job(1, profile="p", memory=2048))
        later = forecast.task(job(2, profile="s", memory=512))
        guard = forecast.task(
            dict(job(3, profile="q", memory=3072), created=NOW - 90, overtakes=3, protected=True)
        )
        candidate = forecast.task(job(4, profile="s", memory=768))
        queue.active = [
            forecast.Reservation(first, NOW - 95, NOW + 10, False),
            forecast.Reservation(later, NOW - 1, NOW + 20, False),
        ]
        queue.waiting = [guard, candidate]
        queue.held = {"id": guard.identity, "draining": [first.identity]}
        self.assertIsNone(queue.choose(NOW, "fair", {}))
        queue.active.pop(0)
        self.assertEqual(queue.choose(NOW + 10, "fair", {}), (guard, False))

    def test_fixed_port_conflict_and_retry_preserve_existing_admission_rules(self):
        first = job()
        first["config"]["components"]["main"]["host_port"] = 3000
        second = copy.deepcopy(first)
        second["id"] = "second"
        queue = forecast.Queue(POLICY, POLICY)
        queue.waiting = [forecast.task(row) for row in [first, second, job(3)]]
        learned = forecast.History()
        predictions = {w.identity: learned.estimate(w) for w in queue.waiting}
        starts = forecast.project(queue, predictions, NOW, "fair")
        self.assertEqual(starts["second"], 120)
        self.assertEqual(starts[job(3)["id"]], 0)
        waiting = dict(job(), retry_at=NOW + 20)
        result = forecast.observe(POLICY, POLICY, [waiting], completed(waiting), now=NOW)
        self.assertEqual(result[waiting["id"]]["earliest_seconds"], 20)


class ReplayTests(unittest.TestCase):
    def test_replay_respects_measured_service_release_and_excludes_missing_durations(self):
        service = benchmark.request(1, 0, "a", "quick", 1, 512, service=True)
        service.update(state="stopped", finished=10)
        full = benchmark.request(2, 1, "b", "full", 30, 4096)
        cancelled = dict(service, id="skipped", started=None, state="cancelled")
        expired = dict(full, id="expired", started=None, note="queue_expired", state="failed")
        report = benchmark.compare(POLICY, [service, full, cancelled, expired])
        self.assertEqual(report["excluded_by_reason"], {"cancelled": 1, "expired": 1})
        self.assertEqual(report["policies"]["fair"]["p95_seconds"]["full"], 9)
        self.assertEqual(report["policies"]["dynP"]["makespan_seconds"], 40)

    def test_replay_cannot_see_future_overtakes_or_hidden_flags(self):
        policy = dict(POLICY, scheduling="protected", parallel=1)
        rows = benchmark.workload(11, 12, 20)
        changed = [
            dict(r, overtakes=200, protected=True, retry_at=5000, priority=True) for r in rows
        ]
        self.assertEqual(benchmark.compare(policy, rows), benchmark.compare(policy, changed))

    def test_real_candidate_matches_projection_for_simultaneous_requests(self):
        policy = dict(POLICY, shadow=False, observability=False)
        rows = [
            job(i, profile=f"p{i % 3}", level=level, memory=mem)
            for i, (level, mem) in enumerate(
                (
                    ("quick", 512),
                    ("quick", 512),
                    ("full", 3072),
                    ("quick", 512),
                    ("affected", 1024),
                    ("full", 3072),
                    ("quick", 512),
                )
            )
        ]
        queue = forecast.Queue(policy, policy)
        queue.waiting = [forecast.task(r) for r in rows]
        predictions = {w.identity: forecast.History().estimate(w) for w in queue.waiting}
        expected = forecast.project(queue, predictions, NOW, "fair")
        observed = {}
        active: dict[str, float] = {}
        projects = {r["profile"]: r["root"] for r in rows}
        with tempfile.TemporaryDirectory() as directory, workspace.Workspace(directory).db() as db:
            for row in rows:
                config = json.dumps(row["config"])
                db.execute(
                    "INSERT OR REPLACE INTO presets VALUES(?,?,?,?)",
                    (row["profile"], row["root"], row["name"], config),
                )
                db.execute(
                    "INSERT INTO jobs(id,profile,root,name,config,state,note,created) "
                    "VALUES(?,?,?,?,?,'queued','',?)",
                    (row["id"], row["profile"], row["root"], row["name"], config, NOW),
                )
            for stamp in range(NOW, NOW + 5000, forecast.POLL):
                for identity, end in list(active.items()):
                    if end <= stamp:
                        db.execute(
                            "UPDATE jobs SET state='succeeded',finished=? WHERE id=?",
                            (stamp, identity),
                        )
                        del active[identity]
                capacity = dict(
                    sampled_at=stamp, cpu_millicores=12000, memory_mib=16000, disk_mib=64000
                )
                with patch.object(workspace.time, "time", return_value=stamp):
                    for _ in range(2):
                        actual = workspace.candidate(db, policy, capacity, projects)
                        if not actual:
                            break
                        identity = actual["id"]
                        observed[identity] = stamp - NOW
                        active[identity] = stamp + predictions[identity].seconds
                if len(observed) == len(rows):
                    break
        self.assertEqual(observed, expected)

    def test_separate_inputs_reproduce_starvation_and_catch_tail_regressions(self):
        report = dict(benchmark.experiments(POLICY, 41, 60))
        fair = report["stream_fair"]["policies"]["fair"]
        protected = report["stream_protected"]["policies"]["fair"]
        self.assertEqual(fair["p95_seconds"]["full"], 3715)
        self.assertEqual(fair["overtakes"], 60)
        self.assertLess(protected["p95_seconds"]["full"], fair["p95_seconds"]["full"])
        self.assertEqual(report["permanent_service"]["policies"]["fair"]["expired"], 1)
        self.assertIn("exclusive", report["owner_choices"]["policies"])
        self.assertIn("priority", report["owner_choices"]["policies"])
        self.assertEqual(report["backfill"]["policies"]["fair"]["p95_seconds"]["quick"], 0)
        for result in report["late_peaks"]["policies"].values():
            self.assertLessEqual(result["peak_reserved_mib"], POLICY["memory_mib"])
            self.assertGreater(result["unsafe_loans_avoided"], 0)
        burst = report["burst"]["policies"]
        self.assertLess(
            burst["dynP"]["wait_seconds"]["mean"], burst["fair"]["wait_seconds"]["mean"]
        )
        self.assertIn("full_p95", burst["dynP"]["regressions"])
        self.assertFalse(report["holdout"]["change_default"])
        versions = report["preset_versions"]["prediction_errors"]
        for measure in ("seconds", "memory_mib"):
            self.assertLess(
                versions["hierarchical"][measure]["mae"], versions["median"][measure]["mae"]
            )

    def test_no_future_knowledge_aggregate_output_and_owner_budget(self):
        rows = [benchmark.request(i, 0, "private-project", "quick", 40, 512) for i in range(3)]
        rows[1]["config"]["components"]["main"]["command"] = ["private-argument"]
        rows[2].update(state="failed", oom=True)
        untouched = copy.deepcopy(rows)
        result = benchmark.compare(POLICY, rows, available=dict(POLICY, memory_mib=512))
        self.assertEqual(rows, untouched)
        self.assertNotIn("private-", json.dumps(result))
        for methods in result["prediction_errors"].values():
            self.assertEqual(methods["seconds"]["count"], 2)
            self.assertEqual(methods["seconds"]["mae"], 80)
        for metrics in result["policies"].values():
            self.assertEqual(metrics["oom"], 1)
            self.assertEqual(metrics["peak_reserved_mib"], 512)
            self.assertEqual(metrics["makespan_seconds"], 120)
