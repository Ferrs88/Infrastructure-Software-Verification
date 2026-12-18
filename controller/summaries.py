from pathlib import PurePosixPath

TERMINAL = {
    "SUCCEEDED",
    "VIOLATED",
    "FAILED",
    "CANCELLED",
    "TIMEOUT",
    "TOOL_ERROR",
    "INVALID_INPUT",
    "RESOURCE_EXHAUSTED",
    "RUNNER_LOST",
}


def source_description(source):
    kind = source.get("type", "")
    if kind == "github":
        repository = source.get("repository", "").rstrip("/")
        name = repository.rsplit("/", 1)[-1].removesuffix(".git")
        return name + " @ " + source.get("commit", "")[:8]
    if kind == "builtin":
        return "Built-in: " + source.get("name", "")
    if kind == "inline":
        return "Uploaded files (" + str(len(source.get("files", {}))) + ")"
    return "Unknown source"


def job_label(job):
    label = job.verification.get("name", "")
    if isinstance(label, str) and label.strip():
        return label.strip()[:100]
    if job.source.get("type") == "builtin":
        return job.source.get("name", "Built-in test")
    cases = job.verification.get("cases")
    if cases:
        return str(len(cases)) + " models - " + job.verifier_name
    entrypoint = job.verification.get("entrypoint", "")
    if entrypoint:
        return PurePosixPath(entrypoint).name
    return job.verifier_name + " verification"


def summarize_runs(runs):
    statuses = {}
    for run in runs:
        statuses[run.status] = statuses.get(run.status, 0) + 1
    total = len(runs)
    completed = sum(count for status, count in statuses.items() if status in TERMINAL)
    return {
        "total": total,
        "completed": completed,
        "percent": round(100 * completed / total) if total else 0,
        "queued": statuses.get("QUEUED", 0),
        "running": sum(
            statuses.get(status, 0)
            for status in ("ASSIGNED", "RUNNING", "CANCEL_REQUESTED")
        ),
        "succeeded": statuses.get("SUCCEEDED", 0),
        "violated": statuses.get("VIOLATED", 0),
        "failed": sum(
            count
            for status, count in statuses.items()
            if status in TERMINAL - {"SUCCEEDED", "VIOLATED", "CANCELLED"}
        ),
        "cancelled": statuses.get("CANCELLED", 0),
        "statuses": statuses,
    }
