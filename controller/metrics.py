from collections import Counter
from datetime import timezone
from math import ceil


def seconds_between(start, end):
    if not start or not end:
        return None
    if start.tzinfo is None:
        start = start.replace(tzinfo=timezone.utc)
    if end.tzinfo is None:
        end = end.replace(tzinfo=timezone.utc)
    return round(max(0, (end - start).total_seconds()), 3)


def percentile(values, p):
    if not values:
        return None
    values = sorted(values)
    return round(values[max(0, ceil(len(values) * p) - 1)], 3)


def run_metrics(run):
    attempts = run.attempts or []
    measurements = [a.get("resource_usage") or {} for a in attempts]
    cpu = [
        a["observed_cpu_seconds"]
        for a in measurements
        if a.get("observed_cpu_seconds") is not None
    ]
    peaks = [
        a["sampled_peak_memory_MB"]
        for a in measurements
        if a.get("sampled_peak_memory_MB") is not None
    ]
    runtime = [
        a["duration_seconds"] for a in attempts if a.get("duration_seconds") is not None
    ]
    first_start = run.started_at if len(attempts) <= 1 else None
    if attempts and attempts[0].get("started_at"):
        from datetime import datetime

        first_start = datetime.fromisoformat(attempts[0]["started_at"])
    return {
        "queue_seconds": seconds_between(run.created_at, first_start),
        "turnaround_seconds": seconds_between(run.created_at, run.finished_at),
        "attempt_runtime_seconds": round(sum(runtime), 3) if runtime else None,
        "attempts": len(attempts),
        "oom_attempts": sum(a.get("status") == "RESOURCE_EXHAUSTED" for a in attempts),
        "observed_cpu_seconds": round(sum(cpu), 6) if cpu else None,
        "sampled_peak_memory_MB": max(peaks) if peaks else None,
        "measured_attempts": sum(bool(a.get("sample_count")) for a in measurements),
    }


def summarize_metrics(runs):
    rows = [run_metrics(run) for run in runs]
    turnaround = [
        r["turnaround_seconds"] for r in rows if r["turnaround_seconds"] is not None
    ]
    queue = [r["queue_seconds"] for r in rows if r["queue_seconds"] is not None]
    cpu = [
        r["observed_cpu_seconds"] for r in rows if r["observed_cpu_seconds"] is not None
    ]
    peak = [
        r["sampled_peak_memory_MB"]
        for r in rows
        if r["sampled_peak_memory_MB"] is not None
    ]
    runtime = [
        r["attempt_runtime_seconds"]
        for r in rows
        if r["attempt_runtime_seconds"] is not None
    ]
    return {
        "runs": len(runs),
        "statuses": dict(Counter(run.status for run in runs)),
        "completed_runs": len(turnaround),
        "attempts": sum(r["attempts"] for r in rows),
        "oom_attempts": sum(r["oom_attempts"] for r in rows),
        "retried_runs": sum(r["attempts"] > 1 for r in rows),
        "recovered_oom_runs": sum(
            r["oom_attempts"] > 0 and run.status == "SUCCEEDED"
            for run, r in zip(runs, rows)
        ),
        "total_attempt_runtime_seconds": round(sum(runtime), 3) if runtime else None,
        "measured_attempts": sum(r["measured_attempts"] for r in rows),
        "p50_queue_seconds": percentile(queue, 0.5),
        "p95_queue_seconds": percentile(queue, 0.95),
        "p50_turnaround_seconds": percentile(turnaround, 0.5),
        "p95_turnaround_seconds": percentile(turnaround, 0.95),
        "observed_cpu_seconds": round(sum(cpu), 6) if cpu else None,
        "largest_sampled_peak_memory_MB": max(peak) if peak else None,
    }
