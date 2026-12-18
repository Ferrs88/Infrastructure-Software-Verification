import json
import os
import time
from datetime import datetime, timedelta, timezone

import requests
from sqlalchemy import func

from models import Job, JobRun, Runner, Session, Verifier, now

RUNNER_KEY = os.environ["RUNNER_KEY"]
SCHEDULER_INTERVAL = int(os.environ.get("SCHEDULER_INTERVAL_SECONDS", "2"))
HEARTBEAT_TIMEOUT = int(os.environ.get("RUNNER_HEARTBEAT_TIMEOUT_SECONDS", "20"))
BEST_FIT = os.environ.get("SCHEDULER_PLACEMENT") == "best_fit"
ACTIVE = ["ASSIGNED", "RUNNING", "CANCEL_REQUESTED"]
TERMINAL = [
    "SUCCEEDED",
    "VIOLATED",
    "FAILED",
    "CANCELLED",
    "TIMEOUT",
    "TOOL_ERROR",
    "INVALID_INPUT",
    "RESOURCE_EXHAUSTED",
    "RUNNER_LOST",
]


def runner_usage(session, runner_id):
    rows = (
        session.query(JobRun)
        .filter(JobRun.runner_id == runner_id, JobRun.status.in_(ACTIVE))
        .all()
    )
    return sum(x.assigned_cpu or 0 for x in rows), sum(
        x.assigned_memory_mb or 0 for x in rows
    )


def refresh_job(session, job_id):
    job = session.get(Job, job_id)
    statuses = [x.status for x in session.query(JobRun).filter_by(job_id=job_id).all()]
    if not statuses:
        return
    if any(x in ACTIVE for x in statuses):
        job.status = "RUNNING"
    elif "QUEUED" in statuses:
        job.status = "QUEUED"
    elif "VIOLATED" in statuses:
        job.status = "VIOLATED"
    elif all(x == "SUCCEEDED" for x in statuses):
        job.status = "SUCCEEDED"
    elif all(x == "CANCELLED" for x in statuses):
        job.status = "CANCELLED"
    else:
        job.status = "FAILED"
    if all(x in TERMINAL for x in statuses):
        job.finished_at = now()


def waiting_reason(session, verifier, job, run, cutoff):
    runners = session.query(Runner).all()
    if not runners:
        return "No runners are registered"

    online = session.query(Runner).filter(Runner.last_seen >= cutoff).all()
    if not online:
        return "All runners are offline (no recent heartbeat)"

    enabled = [runner for runner in online if not runner.drained]
    if not enabled:
        return "All online runners are drained"

    compatible = [runner for runner in enabled if runner.platform in verifier.platforms]
    if not compatible:
        return (
            "No online runner has a supported platform (needs "
            + ", ".join(verifier.platforms)
            + ")"
        )

    installed = [
        runner
        for runner in compatible
        if runner.images is None or verifier.image in runner.images
    ]
    if not installed:
        return "No compatible runner has image " + verifier.image + " installed"

    installed = [runner for runner in installed if not runner.updating]
    if not installed:
        return "Waiting for a runner to finish updating a verifier"

    for runner in installed:
        used_cpu, used_memory = runner_usage(session, runner.id)
        if (
            runner.cpu_total - used_cpu >= job.cpu_min
            and runner.memory_total_mb - used_memory >= run.memory_requested_mb
        ):
            return "Waiting for scheduler"

    capacity = max((r.memory_total_mb for r in installed), default=0)
    if capacity < run.memory_requested_mb:
        return (
            "No compatible runner has enough total RAM (needs "
            + str(run.memory_requested_mb)
            + " MB; largest runner has "
            + str(capacity)
            + " MB). Add a larger runner or reduce the requested limit."
        )
    return (
        "Waiting for free resources (needs "
        + str(job.cpu_min)
        + " CPU and "
        + str(run.memory_requested_mb)
        + " MB RAM)"
    )


def update_waiting_progress(session, run, message):
    progress = {"stage": "queue", "detail": message}
    if run.progress != progress:
        run.progress = progress
        session.commit()


def schedule_once(session):
    cutoff = now() - timedelta(seconds=HEARTBEAT_TIMEOUT)
    queued_job_ids = session.query(JobRun.job_id).filter(JobRun.status == "QUEUED")
    jobs = (
        session.query(Job)
        .filter(Job.id.in_(queued_job_ids))
        .order_by(Job.priority.desc(), Job.created_at)
        .all()
    )
    for job in jobs:
        verifier = (
            session.query(Verifier)
            .filter_by(
                name=job.verifier_name, version=job.verifier_version, enabled=True
            )
            .first()
        )
        if not verifier:
            for run in session.query(JobRun).filter_by(job_id=job.id, status="QUEUED"):
                run.status = "TOOL_ERROR"
                run.result = {
                    "status": "tool_error",
                    "failure": {
                        "stage": "scheduling",
                        "message": "Verifier unavailable",
                    },
                }
                run.finished_at = now()
            refresh_job(session, job.id)
            session.commit()
            continue
        for run in (
            session.query(JobRun).filter_by(job_id=job.id, status="QUEUED").all()
        ):
            candidates = (
                session.query(Runner)
                .filter(
                    Runner.drained.is_(False),
                    Runner.updating.is_(False),
                    Runner.last_seen >= cutoff,
                )
                .all()
            )
            candidates = [
                r
                for r in candidates
                if r.platform in verifier.platforms
                and (r.images is None or verifier.image in r.images)
            ]
            chosen = None
            history = run.attempts or []
            failed_runner = next(
                (
                    item.get("runner_id")
                    for item in reversed(history)
                    if item.get("status") == "RESOURCE_EXHAUSTED"
                    and item.get("runner_id")
                ),
                None,
            )
            for runner in candidates:
                used_cpu, used_memory = runner_usage(session, runner.id)
                available_cpu = runner.cpu_total - used_cpu
                available_memory = runner.memory_total_mb - used_memory
                if (
                    available_cpu >= job.cpu_min
                    and available_memory >= run.memory_requested_mb
                ):
                    alternate = runner.id != failed_runner
                    rank = (
                        alternate,
                        -available_memory if BEST_FIT else available_memory,
                    )
                    if chosen is None or rank > chosen[3]:
                        chosen = (runner, available_cpu, available_memory, rank)
            if chosen is None:
                update_waiting_progress(
                    session, run, waiting_reason(session, verifier, job, run, cutoff)
                )
                continue
            runner, available_cpu, available_memory, rank = chosen
            alternate = runner.id != failed_runner
            run.assigned_cpu = min(job.cpu_max, available_cpu)
            run.assigned_memory_mb = run.memory_requested_mb
            run.runner_id = runner.id
            run.status = "ASSIGNED"
            run.attempt += 1
            run.started_at = now()
            run.finished_at = None
            run.progress = {
                "stage": "dispatch",
                "started_at": time.time(),
                "detail": (
                    "Retry on a different runner"
                    if failed_runner and alternate
                    else "Starting on runner"
                ),
            }
            if job.started_at is None:
                job.started_at = now()
            job.status = "RUNNING"
            session.commit()
            payload = {
                "run_id": run.id,
                "job_id": job.id,
                "attempt": run.attempt,
                "source": job.source,
                "verification": {
                    "entrypoint": run.entrypoint,
                    "language": job.verification.get("language", "tla"),
                    "config": run.config,
                    "parameters": run.parameters,
                    "parameter_file": job.verification.get("parameter_file"),
                    "apalache": job.verification.get("apalache", {}),
                    "tlc": job.verification.get("tlc", {}),
                    "quint": job.verification.get("quint", {}),
                    "custom_args": job.verification.get("custom_args", []),
                },
                "verifier": {"image": verifier.image},
                "resources": {
                    "cpu": run.assigned_cpu,
                    "memory_mb": run.assigned_memory_mb,
                    "timeout_seconds": job.timeout_seconds,
                },
            }
            try:
                response = requests.post(
                    runner.url + "/internal/executions",
                    json=payload,
                    headers={"X-Runner-Key": RUNNER_KEY},
                    timeout=5,
                )
                response.raise_for_status()
                if response.status_code != 202:
                    raise ValueError("Runner rejected job")
                if failed_runner:
                    print(
                        json.dumps(
                            {
                                "event": "retry_accepted",
                                "batch_id": job.id,
                                "run_id": run.id,
                                "from_runner": failed_runner,
                                "to_runner": runner.id,
                                "from_limit_MB": history[-1].get("memory_mb"),
                                "to_limit_MB": run.assigned_memory_mb,
                                "at": run.started_at.isoformat(),
                            }
                        ),
                        flush=True,
                    )
                session.refresh(run)
                if run.status == "ASSIGNED":
                    run.status = "RUNNING"
                session.commit()
            except (requests.RequestException, ValueError) as error:
                print("Runner dispatch error:", error, flush=True)
                session.refresh(run)
                if run.status == "ASSIGNED":
                    run.status = "QUEUED"
                    run.runner_id = None
                    run.assigned_cpu = None
                    run.assigned_memory_mb = None
                    run.attempt -= 1
                    run.progress = {
                        "stage": "queue",
                        "detail": "Runner did not accept the job; check controller and runner logs",
                    }
                    refresh_job(session, job.id)
                    session.commit()


def schedule_loop(stop):
    while not stop.is_set():
        try:
            session = Session()
            try:
                schedule_once(session)
            finally:
                session.close()
        except Exception as error:
            print("Scheduler error:", error, flush=True)
        stop.wait(SCHEDULER_INTERVAL)
