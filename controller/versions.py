import os
import re
import uuid
from datetime import timedelta, timezone

import requests
from fastapi import HTTPException

from models import Runner, Session, Verifier, VerifierPolicy, now
from scheduler import HEARTBEAT_TIMEOUT, RUNNER_KEY

REPOS = {
    "tlc": "tlaplus/tlaplus",
    "apalache": "apalache-mc/apalache",
    "tlaps": "tlaplus/tlapm",
    "quint": "quint-co/quint",
}
INTERVAL = max(900, int(os.getenv("VERIFIER_UPDATE_INTERVAL_SECONDS", "86400")))
RELEASE = r"[0-9]{1,6}\.[0-9]{1,6}\.[0-9]{1,6}"


def version_key(version):
    number = version.removeprefix("v")
    if re.fullmatch(r"[0-9]{1,6}(?:\.[0-9]{1,6}){1,2}", number):
        return tuple(int(part) for part in number.split("."))
    return ()


def registered(session, name=None):
    query = session.query(Verifier).filter_by(enabled=True)
    if name is not None:
        query = query.filter_by(name=name)
    rows = sorted(
        query.all(),
        key=lambda row: (version_key(row.version), row.version),
        reverse=True,
    )
    return sorted(rows, key=lambda row: row.name)


def select_verifier(session, choice):
    name = choice.get("name")
    version = choice.get("version", "default")
    if not isinstance(name, str) or not isinstance(version, str):
        raise HTTPException(400, "Invalid verifier name or version")
    versions = registered(session, name)
    if version == "default":
        policy = session.get(VerifierPolicy, name)
        if not policy:
            return versions[0] if versions else None
        version = policy.active_version
    elif version == "latest":
        stable = next((row for row in versions if version_key(row.version)), None)
        if not stable:
            raise HTTPException(
                400,
                "No registered stable version. Choose an exact version or use default.",
            )
        return stable
    return next((row for row in versions if row.version == version), None)


def policy_json(policy):
    return {
        "name": policy.name,
        "mode": policy.mode,
        "version": policy.version,
        "active_version": policy.active_version,
        "status": policy.status,
        "message": policy.message,
        "checked_at": policy.checked_at.isoformat() if policy.checked_at else None,
    }


def save_policy(session, name, data):
    mode = data.get("mode")
    version = data.get("version")
    install_requested = data.get("install", False)
    if mode not in ("pinned", "latest", "rolling") or set(data) - {
        "mode",
        "version",
        "install",
    }:
        raise HTTPException(400, "Select pinned, latest or rolling")
    if type(install_requested) is not bool or (
        mode != "pinned" and (version is not None or install_requested)
    ):
        raise HTTPException(
            400, "Only pinned mode accepts a version and an optional install flag"
        )
    if mode == "latest" and name not in ("tlc", "quint", "apalache"):
        raise HTTPException(
            400, "Stable updates are available for TLC, Apalache and Quint"
        )
    if mode == "rolling" and name != "tlaps":
        raise HTTPException(400, "Rolling builds are available only for TLAPS")
    versions = registered(session, name)
    if not versions or name == "memory-experiment":
        raise HTTPException(404, "Register a verifier before changing its default")
    existing = None
    if mode == "pinned":
        if not isinstance(version, str) or not version:
            raise HTTPException(400, "Choose a version to pin")
        existing = session.query(Verifier).filter_by(name=name, version=version).first()
        if existing and not existing.enabled:
            raise HTTPException(409, "This version is disabled")
        if (not existing or install_requested) and (
            name not in ("tlc", "quint", "apalache")
            or not re.fullmatch(RELEASE, version)
        ):
            raise HTTPException(
                400,
                "Select a registered version or a supported numeric release such as 1.2.3",
            )
    policy = session.get(VerifierPolicy, name, with_for_update=True)
    if not policy:
        policy = VerifierPolicy(name=name, active_version=versions[0].version)
        session.add(policy)
    policy.mode = mode
    policy.version = version
    policy.revision = uuid.uuid4().hex
    policy.checked_at = None
    if mode == "pinned" and existing and not install_requested:
        policy.active_version = version
        policy.status = "pinned"
        policy.message = "Using the registered version. Automatic checks are off."
    else:
        policy.status = "queued"
        policy.message = "Waiting for an update check."
    session.commit()
    return policy_json(policy)


def github_release(name, rolling=False):
    path = "/tags/1.6.0-pre" if rolling else "/latest"
    if name == "quint":
        path = ""
    response = requests.get(
        f"https://api.github.com/repos/{REPOS[name]}/releases{path}",
        headers={"Accept": "application/vnd.github+json"},
        timeout=10,
        allow_redirects=False,
    )
    response.raise_for_status()
    data = response.json()
    if name == "quint" and isinstance(data, list):
        data = next(
            (
                row
                for row in data
                if not row.get("draft")
                and not row.get("prerelease")
                and re.fullmatch("v" + RELEASE, row.get("tag_name", ""))
            ),
            None,
        )
    if response.status_code != 200 or not isinstance(data, dict) or data.get("draft"):
        raise ValueError("Release information unavailable")
    return data


def release_target(policy):
    if policy.mode == "pinned":
        return policy.version, None
    data = github_release(policy.name, policy.mode == "rolling")
    tag = data.get("tag_name")
    if policy.mode == "rolling":
        for asset in data.get("assets", []):
            if (
                tag == "1.6.0-pre"
                and asset.get("name") == "tlapm-1.6.0-pre-x86_64-linux-gnu.tar.gz"
            ):
                digest = asset.get("digest") or ""
                if re.fullmatch("sha256:[a-f0-9]{64}", digest):
                    return tag + "-" + digest[7:19], digest[7:]
        raise ValueError("The TLAPS Linux archive or its SHA-256 checksum is missing")
    if (
        data.get("prerelease")
        or not isinstance(tag, str)
        or not re.fullmatch("v" + RELEASE, tag)
    ):
        raise ValueError("No supported stable release found")
    version = tag[1:]
    if version_key(version) < version_key(policy.active_version):
        raise ValueError("The upstream version is older than the current default")
    return version, None


def install(runner, name, version, digest):
    response = requests.post(
        runner.url + "/internal/verifiers/install",
        json={"name": name, "version": version, "sha256": digest},
        headers={"X-Runner-Key": RUNNER_KEY},
        timeout=(5, 1100),
        allow_redirects=False,
    )
    if response.status_code == 404:
        raise ValueError("Rebuild the runner to enable updates")
    if response.status_code != 200:
        raise ValueError(
            str(response.json().get("detail", "Runner rejected the update"))[:240]
        )
    if response.json().get("image") != f"verification/{name}:{version}":
        raise ValueError("Runner did not confirm the tested image")


def check_update(policy):
    version, digest = release_target(policy)
    name = policy.name
    image = f"verification/{name}:{version}"
    with Session() as session:
        previous = (
            session.query(Verifier)
            .filter_by(name=name, version=policy.active_version, enabled=True)
            .first()
        )
        if not previous:
            raise ValueError("Pin an enabled version before updating")
        target = session.query(Verifier).filter_by(name=name, version=version).first()
        if target and (not target.enabled or target.image != image):
            raise ValueError(
                "The release is disabled or already registered with another image"
            )
        platforms = target.platforms if target else previous.platforms
        cutoff = now() - timedelta(seconds=HEARTBEAT_TIMEOUT)
        runners = (
            session.query(Runner)
            .filter(
                Runner.last_seen >= cutoff,
                Runner.drained.is_(False),
                Runner.platform.in_(platforms),
            )
            .all()
        )
    if not runners:
        raise ValueError("No compatible runner is online and enabled")
    ready = []
    errors = []
    for runner in runners:
        with Session() as session:
            if session.get(VerifierPolicy, name).revision != policy.revision:
                return
        if (
            target
            and version == policy.active_version
            and image in (runner.images or [])
        ):
            ready.append(runner.id)
            continue
        try:
            install(runner, name, version, digest)
            ready.append(runner.id)
        except (requests.RequestException, ValueError) as exc:
            errors.append(f"{runner.id} - {exc}")
    if not ready:
        raise ValueError(" ".join(errors))
    with Session() as session:
        current = session.get(VerifierPolicy, name, with_for_update=True)
        if current.revision != policy.revision:
            return
        target = session.query(Verifier).filter_by(name=name, version=version).first()
        if target and (not target.enabled or target.image != image):
            raise ValueError("Registration changed during the update")
        if not target:
            source = (previous.flags_cache or {}).get("doc_url")
            session.add(
                Verifier(
                    id=str(uuid.uuid4()),
                    name=name,
                    version=version,
                    image=image,
                    platforms=previous.platforms,
                    max_cpu=previous.max_cpu,
                    max_memory_mb=previous.max_memory_mb,
                    max_timeout_seconds=previous.max_timeout_seconds,
                    enabled=True,
                    tests=[],
                    flags_cache={"doc_url": source} if source else None,
                )
            )
        for runner_id in ready:
            runner = session.get(Runner, runner_id, with_for_update=True)
            if runner and image not in (runner.images or []):
                runner.images = [image, *(runner.images or [])][:200]
        current.active_version = version
        current.status = (
            "partial" if errors else "pinned" if policy.mode == "pinned" else "current"
        )
        current.message = (
            f"{version} ready on " + ", ".join(ready) + ". " + " ".join(errors)
        ).strip()
        current.checked_at = now()
        session.commit()


def update_once():
    with Session() as session:
        pending = (
            session.query(VerifierPolicy)
            .filter(VerifierPolicy.status != "pinned")
            .all()
        )
    for policy in pending:
        interval = INTERVAL if policy.status == "current" else 300
        with Session() as session:
            current = (
                session.query(VerifierPolicy)
                .filter_by(name=policy.name, revision=policy.revision)
                .with_for_update()
                .first()
            )
            if not current or current.status == "pinned":
                continue
            checked = current.checked_at
            if checked and checked.tzinfo is None:
                checked = checked.replace(tzinfo=timezone.utc)
            if checked and checked > now() - timedelta(seconds=interval):
                continue
            current.status = "updating"
            current.message = (
                "Checking the release and testing it on compatible runners."
            )
            session.commit()
        try:
            check_update(policy)
        except Exception as exc:
            with Session() as session:
                session.query(VerifierPolicy).filter_by(
                    name=policy.name, revision=policy.revision
                ).update(
                    {"status": "failed", "message": str(exc)[:600], "checked_at": now()}
                )
                session.commit()


def update_loop(stop):
    while not stop.is_set():
        try:
            update_once()
        except Exception as exc:
            print("Verifier update error:", exc, flush=True)
        stop.wait(15)
