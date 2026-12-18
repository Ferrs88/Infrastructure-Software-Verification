import json
import re
from urllib.parse import quote

import requests


def source_info(source):
    info = {"type": source.get("type")}
    if source.get("type") == "github":
        repo = source["repository"].rstrip("/").removesuffix(".git")
        info.update(
            repository=repo, commit=source["commit"], paths=source.get("paths", [])
        )
    return info


def source_links(source, run):
    if source.get("type") != "github" or not run.entrypoint:
        return {}
    info = source_info(source)
    repo = info["repository"]
    revision = info["commit"]
    file = quote(run.entrypoint)
    folder = file.rpartition("/")[0]
    links = {
        "model": f"{repo}/blob/{revision}/{file}",
        "folder": f"{repo}/tree/{revision}/{folder}",
    }
    if run.config:
        links["config"] = f"{repo}/blob/{revision}/" + quote(run.config)
    return links


def github_preview(source, paths):
    repo = source_info(source)["repository"].removeprefix("https://github.com/")
    if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repo):
        raise ValueError("Invalid GitHub repository")
    contents = {}
    for path in paths:
        url = f"https://raw.githubusercontent.com/{repo}/{source['commit']}/" + quote(
            path
        )
        with requests.get(
            url, timeout=8, allow_redirects=False, stream=True
        ) as response:
            if response.status_code != 200:
                raise ValueError(
                    f"GitHub returned HTTP {response.status_code} for {path}"
                )
            body = bytearray()
            for chunk in response.iter_content(8192):
                body.extend(chunk)
                if len(body) > 32768:
                    raise ValueError("Preview is limited to 32 KiB per file")
            contents[path] = body.decode("utf-8")
    return contents


def retry_events(run):
    attempts = run.attempts or []
    events = []
    for first, second in zip(attempts, attempts[1:]):
        if first.get("status") != "RESOURCE_EXHAUSTED":
            continue
        before = first.get("runner_id")
        after = second.get("runner_id")
        failure = first.get("failure") or {}
        events.append(
            {
                "event": "memory_retry",
                "batch_id": run.job_id,
                "run_id": run.id,
                "from_attempt": first.get("attempt"),
                "to_attempt": second.get("attempt"),
                "from_runner": before,
                "to_runner": after,
                "runner_changed": before != after if before and after else None,
                "from_capacity_MB": first.get("runner_capacity_MB"),
                "to_capacity_MB": second.get("runner_capacity_MB"),
                "from_limit_MB": first.get("memory_mb"),
                "to_limit_MB": second.get("memory_mb"),
                "cause": failure.get("kind"),
                "docker_oom_killed": failure.get("docker_oom_killed"),
                "failed_at": first.get("finished_at"),
                "restarted_at": second.get("started_at"),
                "finished_at": second.get("finished_at"),
                "outcome": second.get("status"),
            }
        )
    return events


def log_attempt(run):
    last = run.attempts[-1]
    if last["status"] == "RESOURCE_EXHAUSTED":
        print(
            json.dumps(
                {
                    "event": "memory_exhausted",
                    "batch_id": run.job_id,
                    "run_id": run.id,
                    "runner": last["runner_id"],
                    "limit_MB": last["memory_mb"],
                    "at": last["finished_at"],
                    "next_limit_MB": (
                        run.memory_requested_mb if run.status == "QUEUED" else None
                    ),
                }
            ),
            flush=True,
        )
    if len(run.attempts) > 1 and run.attempts[-2].get("status") == "RESOURCE_EXHAUSTED":
        print(json.dumps(retry_events(run)[-1]), flush=True)
