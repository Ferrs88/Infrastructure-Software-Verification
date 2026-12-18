import asyncio
import hashlib
import json
import os
import re
import secrets
import threading
import time
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import parse_qs

import requests
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy import inspect, text
from starlette.middleware.sessions import SessionMiddleware
from starlette.concurrency import run_in_threadpool
from starlette.templating import Jinja2Templates

from batches import expand_runs, safe_path
from config_review import inspect_configuration
from api_docs import setup_docs
from commands import validate_custom_args, flag_catalog, match_available_flags
from flag_sources import SOURCES, check_source, documentation
from reporting import (
    source_info,
    source_links,
    github_preview,
    retry_events,
    log_attempt,
)
from summaries import job_label, source_description, summarize_runs
from metrics import run_metrics, summarize_metrics
from models import (
    Base,
    Job,
    JobRun,
    Runner,
    Session,
    User,
    Verifier,
    VerifierPolicy,
    engine,
    now,
)
from versions import (
    INTERVAL,
    REPOS,
    github_release,
    policy_json,
    registered,
    save_policy,
    select_verifier,
    update_loop,
)
from scheduler import ACTIVE, TERMINAL, refresh_job, runner_usage, schedule_loop


@asynccontextmanager
async def lifespan(app):
    await asyncio.to_thread(setup_database)
    stop = threading.Event()
    threads = [
        threading.Thread(target=task, args=(stop,), daemon=True)
        for task in (schedule_loop, update_loop)
    ]
    for thread in threads:
        thread.start()
    try:
        yield
    finally:
        stop.set()
        await asyncio.gather(*(asyncio.to_thread(thread.join, 3) for thread in threads))


ROOT = Path(__file__).resolve().parent
app = FastAPI(title="Verification Platform", lifespan=lifespan)
app.mount("/static", StaticFiles(directory=ROOT / "static"), name="static")
templates = Jinja2Templates(directory=ROOT / "templates")
ADMIN_API_KEY = os.environ["ADMIN_API_KEY"]
RUNNER_KEY = os.environ["RUNNER_KEY"]
MAX_REQUEST_BYTES = int(os.environ.get("MAX_REQUEST_BYTES", "2097152"))
MAX_INLINE_SOURCE_BYTES = int(os.environ.get("MAX_INLINE_SOURCE_BYTES", "1048576"))
MAX_INLINE_FILES = int(os.environ.get("MAX_INLINE_FILES", "50"))
DEFAULT_TIMEOUT = int(os.environ.get("DEFAULT_JOB_TIMEOUT_SECONDS", "600"))
MAX_ATTEMPTS = int(os.environ.get("MAX_MEMORY_ATTEMPTS", "3"))
DISCOVERY_COOLDOWN = 60
last_discovery = {}
login_attempts = {}


def error(code, message):
    raise HTTPException(status_code=code, detail=message)


def hash_key(value):
    return hashlib.sha256(value.encode()).hexdigest()


def is_access_valid(user):
    if user is None or not user.active:
        return False
    if user.expires_at is None:
        return True
    expires = user.expires_at
    if expires.tzinfo is None:
        expires = expires.replace(tzinfo=timezone.utc)
    return expires > now()


def user_json(user):
    status = (
        "revoked"
        if not user.active
        else "expired" if not is_access_valid(user) else "active"
    )
    return {
        "id": user.id,
        "name": user.name,
        "role": user.role,
        "active": bool(user.active),
        "expires_at": serialize_time(user.expires_at),
        "access_valid": is_access_valid(user),
        "access_status": status,
    }


def access_expiry(data, old=None):
    if "duration_hours" in data and "expires_at" in data:
        error(400, "Specify either duration_hours or expires_at")
    if "duration_hours" in data:
        try:
            hours = int(data["duration_hours"])
        except (ValueError, TypeError):
            error(400, "Invalid duration_hours")
        if not 1 <= hours <= 87600:
            error(400, "Duration must be 1-87600 hours")
        return now() + timedelta(hours=hours)
    if "expires_at" not in data:
        return old
    if data["expires_at"] is None:
        return None
    try:
        expires = datetime.fromisoformat(data["expires_at"].replace("Z", "+00:00"))
    except (ValueError, TypeError, AttributeError):
        error(400, "expires_at must be an ISO 8601 timestamp with timezone")
    if expires.tzinfo is None or expires <= now():
        error(400, "Expiration must include timezone and be in the future")
    return expires.astimezone(timezone.utc)


def require_user(request, session):
    key = request.headers.get("X-API-Key", "")
    if key:
        user = session.query(User).filter_by(api_key_hash=hash_key(key)).first()
        if is_access_valid(user):
            return user
        error(401, "Invalid, revoked or expired API key")
    user_id = request.session.get("user_id")
    if user_id:
        user = session.get(User, user_id)
        if is_access_valid(user):
            return user
    error(401, "Authentication required or access expired")


def require_role(request, session, *roles):
    user = require_user(request, session)
    if user.role not in roles:
        error(403, "Permission denied")
    return user


def require_runner(request):
    if not secrets.compare_digest(request.headers.get("X-Runner-Key", ""), RUNNER_KEY):
        error(403, "Invalid runner key")


@app.middleware("http")
async def request_security(request: Request, call_next):
    if request.method not in ("GET", "HEAD", "OPTIONS"):
        if (
            request.url.path != "/login"
            and not request.url.path.startswith("/internal/")
            and request.session.get("user_id")
            and not (
                request.url.path.startswith("/api/v1/")
                and request.headers.get("X-API-Key")
            )
        ):
            token = request.headers.get("X-CSRF-Token", "")
            if request.url.path == "/logout":
                data = parse_qs((await request.body()).decode(errors="replace"))
                token = data.get("csrf_token", [""])[0]
            if not token or not secrets.compare_digest(
                token, request.session.get("csrf_token", "")
            ):
                return JSONResponse({"detail": "Invalid CSRF token"}, status_code=403)
    return await call_next(request)


async def read_json(request):
    if (
        request.headers.get("content-length")
        and int(request.headers["content-length"]) > MAX_REQUEST_BYTES
    ):
        error(413, "Request too large")
    raw = await request.body()
    if len(raw) > MAX_REQUEST_BYTES:
        error(413, "Request too large")
    try:
        value = json.loads(raw)
    except (ValueError, UnicodeDecodeError):
        error(400, "Expected JSON")
    if not isinstance(value, dict):
        error(400, "Expected an object")
    return value


def serialize_time(value):
    if value and value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.isoformat() if value else None


def run_json(run, detail=False):
    item = {
        "id": run.id,
        "job_id": run.job_id,
        "config": run.config,
        "entrypoint": run.entrypoint,
        "case_name": run.case_name,
        "parameters": run.parameters,
        "status": run.status,
        "attempt": run.attempt,
        "memory_requested_mb": run.memory_requested_mb,
        "assigned_cpu": run.assigned_cpu,
        "assigned_memory_mb": run.assigned_memory_mb,
        "runner_id": run.runner_id,
        "progress": run.progress,
        "created_at": serialize_time(run.created_at),
        "started_at": serialize_time(run.started_at),
        "finished_at": serialize_time(run.finished_at),
    }
    if run.status == "QUEUED" and run.created_at:
        queued = now()
        created = run.created_at
        if created.tzinfo is None:
            queued = queued.replace(tzinfo=None)
        item["queued_seconds"] = max(0, round((queued - created).total_seconds(), 1))
    if detail:
        item["result"] = run.result
        item["attempts"] = run.attempts
        item["performance"] = run_metrics(run)
        item["retry_events"] = retry_events(run)
    if run.started_at:
        end = run.finished_at or now()
        started = run.started_at
        if (end.tzinfo is None) != (started.tzinfo is None):
            end = (
                end.replace(tzinfo=None)
                if started.tzinfo is None
                else end.replace(tzinfo=timezone.utc)
            )
        item["elapsed_seconds"] = max(0, round((end - started).total_seconds(), 1))
    return item


def job_json(job, runs=None, include_runs=False):
    result = {
        "id": job.id,
        "owner_id": job.owner_id,
        "status": job.status,
        "name": job_label(job),
        "source": {
            **source_info(job.source),
            "description": source_description(job.source),
        },
        "verifier": {"name": job.verifier_name, "version": job.verifier_version},
        "resources": {
            "cpu_min": job.cpu_min,
            "cpu_max": job.cpu_max,
            "memory_min_mb": job.memory_min_mb,
            "memory_max_mb": job.memory_max_mb,
            "timeout_seconds": job.timeout_seconds,
        },
        "created_at": serialize_time(job.created_at),
        "started_at": serialize_time(job.started_at),
        "finished_at": serialize_time(job.finished_at),
        "check_plan": check_plan(job),
    }
    if runs is not None:
        result["summary"] = summarize_runs(runs)
        if job.status == "QUEUED":
            for run in runs:
                if (
                    run.status == "QUEUED"
                    and isinstance(run.progress, dict)
                    and run.progress.get("detail")
                ):
                    result["queue_reason"] = run.progress["detail"]
                    break
        if include_runs:
            result["runs"] = [
                {**run_json(run), "source_links": source_links(job.source, run)}
                for run in runs
            ]
    return result


def check_plan(job):
    verification = job.verification or {}
    if job.verifier_name == "apalache":
        settings = verification.get("apalache", {})
        mode = settings.get("mode", "bounded")
        names = []
        if settings.get("run_safety", True):
            names.append(
                {
                    "inductive": "Inductive invariant",
                    "bounded": "Safety",
                    "simulate": "Simulation",
                }[mode]
            )
        if settings.get("run_temporal"):
            names.append("Bounded temporal property")
        limited = mode != "inductive" or settings.get("run_temporal")
        return {
            "method": mode,
            "max_steps": settings.get("length", 10) if limited else None,
            "checks": names,
            "invariant": settings.get("invariant"),
            "property": settings.get("property"),
            "temporal": settings.get("temporal"),
            "max_runs": settings.get("max_run", 20) if mode == "simulate" else None,
        }
    if job.verifier_name == "tlc":
        settings = verification.get("tlc", {})
        mode = settings.get("mode", "modelcheck")
        return {
            "method": "simulation" if mode == "simulate" else "explicit_state",
            "max_steps": (
                settings.get("simulation_depth", 20) if mode == "simulate" else None
            ),
            "simulation_runs": (
                settings.get("simulation_runs", 100) if mode == "simulate" else None
            ),
            "coverage_interval_minutes": settings.get("coverage_interval", 0),
            "checks": ["Configured invariants and temporal properties"],
            "note": (
                "Simulation samples behaviors; it does not exhaustively check every reachable behavior"
                if mode == "simulate"
                else "TLC checks properties declared in the .cfg file"
            ),
        }
    if job.verifier_name == "quint":
        return {
            "method": verification.get("quint", {}).get("mode", "typecheck"),
            "checks": ["Quint"],
        }
    if job.verifier_name == "memory-experiment":
        return {
            "method": "resource_experiment",
            "checks": ["Memory allocation test (not formal verification)"],
        }
    if job.verifier_name == "tlaps":
        return {"method": "proof", "checks": ["TLAPS theorems"]}
    return {"method": "custom", "checks": []}


def get_job_authorized(request, session, job_id):
    user = require_user(request, session)
    job = session.get(Job, job_id)
    if job is None:
        error(404, "Job not found")
    if user.role not in ("admin", "operator") and job.owner_id != user.id:
        error(403, "Permission denied")
    return job


def validate_source(source):
    if not isinstance(source, dict):
        error(400, "Invalid source")
    kind = source.get("type")
    if kind == "builtin":
        if not re.fullmatch(
            r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}", source.get("name", "")
        ):
            error(400, "Invalid built-in test")
    elif kind == "github":
        repo = source.get("repository")
        if not isinstance(repo, str) or not re.fullmatch(
            r"https://github.com/[A-Za-z0-9][A-Za-z0-9-]*/[A-Za-z0-9_.-]+/?", repo
        ):
            error(400, "Use a public https://github.com/owner/repo URL")
        if repo.rstrip("/").split("/")[-1].removesuffix(".git") in ("", ".", ".."):
            error(400, "Invalid repository")
        if not isinstance(source.get("commit"), str) or not re.fullmatch(
            r"[0-9a-fA-F]{40}", source["commit"]
        ):
            error(400, "Use a full 40-character commit SHA")
        if "paths" in source:
            paths = source["paths"]
            if not isinstance(paths, list) or not 1 <= len(paths) <= MAX_INLINE_FILES:
                error(400, "Select a non-empty list of source files")
            for path in paths:
                try:
                    if safe_path(path) != path or not path.endswith(
                        (".tla", ".cfg", ".qnt", ".json")
                    ):
                        raise ValueError("Invalid source file")
                except ValueError as exc:
                    error(400, str(exc))
            if len(set(paths)) != len(paths):
                error(400, "Duplicate source file")
    elif kind == "inline":
        files = source.get("files")
        if not isinstance(files, dict) or not 1 <= len(files) <= MAX_INLINE_FILES:
            error(400, "Invalid file count")
        total = 0
        for name, content in files.items():
            try:
                safe_path(name)
            except ValueError as exc:
                error(400, str(exc))
            if not isinstance(content, str):
                error(400, "Uploaded files must be UTF-8 text")
            total += len(content.encode("utf-8"))
        if total > MAX_INLINE_SOURCE_BYTES:
            error(413, "Source too large")
    else:
        error(400, "Unknown source type")


def resources_for(body, verifier):
    if not isinstance(body, dict):
        error(400, "Invalid resources")
    try:
        cpu_min = int(body.get("cpu_min", 1))
        cpu_max = int(body.get("cpu_max", 2))
        memory_min = int(body.get("memory_min_mb", 512))
        memory_max = int(body.get("memory_max_mb", 4096))
        timeout = int(body.get("timeout_seconds", DEFAULT_TIMEOUT))
    except (TypeError, ValueError):
        error(400, "Invalid resource number")
    if not 1 <= cpu_min <= cpu_max <= verifier.max_cpu:
        error(400, "CPU range exceeds verifier limits")
    if not 256 <= memory_min <= memory_max <= verifier.max_memory_mb:
        error(400, "Memory range exceeds verifier limits")
    if not 1 <= timeout <= verifier.max_timeout_seconds:
        error(400, "Timeout exceeds verifier limits")
    return cpu_min, cpu_max, memory_min, memory_max, timeout


def update_runner_status(session, runner):
    cpu, memory = runner_usage(session, runner.id)
    seen = runner.last_seen
    if seen.tzinfo is None:
        seen = seen.replace(tzinfo=timezone.utc)
    healthy = seen >= now() - timedelta(
        seconds=int(os.environ.get("RUNNER_HEARTBEAT_TIMEOUT_SECONDS", "20"))
    )
    state = "available"
    if not healthy:
        state = "offline"
    elif runner.drained:
        state = "drained"
    elif runner.updating:
        state = "updating"
    elif cpu >= runner.cpu_total or memory + 256 > runner.memory_total_mb:
        state = "busy"
    return {
        "id": runner.id,
        "platform": runner.platform,
        "host_os": runner.host_os,
        "healthy": healthy,
        "drained": runner.drained,
        "state": state,
        "last_seen": serialize_time(runner.last_seen),
        "verifier_images": runner.images or [],
        "resources": {
            "cpu_total": runner.cpu_total,
            "cpu_used": cpu,
            "cpu_available": runner.cpu_total - cpu,
            "memory_total_mb": runner.memory_total_mb,
            "memory_used_mb": memory,
            "memory_available_mb": runner.memory_total_mb - memory,
        },
    }


def discover_tests(verifier, session):
    current = time.monotonic()
    key = verifier.id
    if current - last_discovery.get(key, -100000) < DISCOVERY_COOLDOWN:
        return verifier.tests or []
    last_discovery[key] = current
    limit = now() - timedelta(
        seconds=int(os.environ.get("RUNNER_HEARTBEAT_TIMEOUT_SECONDS", "20"))
    )
    runners = session.query(Runner).filter(Runner.last_seen >= limit).all()
    for runner in runners:
        if runner.platform not in verifier.platforms or (
            runner.images is not None and verifier.image not in runner.images
        ):
            continue
        try:
            response = requests.post(
                runner.url + "/internal/verifiers/tests",
                json={"image": verifier.image},
                headers={"X-Runner-Key": RUNNER_KEY},
                timeout=10,
            )
            if response.status_code == 200:
                tests = response.json().get("tests", [])
                verifier.tests = tests
                session.commit()
                return tests
        except (requests.RequestException, ValueError):
            pass
    return verifier.tests or []


@app.get("/")
def dashboard(request: Request):
    session = Session()
    try:
        user_id = request.session.get("user_id")
        user = session.get(User, user_id) if user_id else None
        if not is_access_valid(user):
            return RedirectResponse("/login", 303)
        return templates.TemplateResponse(
            request,
            "dashboard.html",
            {"user": user, "csrf_token": request.session.get("csrf_token", "")},
        )
    finally:
        session.close()


@app.get("/login")
def login_page(request: Request):
    return templates.TemplateResponse(request, "login.html", {"error": None})


@app.post("/login")
async def login(request: Request):
    ip = request.client.host if request.client else "unknown"
    attempts = [t for t in login_attempts.get(ip, []) if time.time() - t < 60]
    if len(attempts) >= 10:
        error(429, "Try again later")
    data = parse_qs((await request.body()).decode(errors="replace"))
    key = data.get("api_key", [""])[0]
    session = Session()
    try:
        user = session.query(User).filter_by(api_key_hash=hash_key(key)).first()
        if not is_access_valid(user):
            attempts.append(time.time())
            login_attempts[ip] = attempts
            return templates.TemplateResponse(
                request,
                "login.html",
                {"error": "Invalid, expired or revoked API key"},
                status_code=401,
            )
        login_attempts.pop(ip, None)
        request.session.clear()
        request.session["user_id"] = user.id
        request.session["csrf_token"] = secrets.token_urlsafe(32)
        return RedirectResponse("/", 303)
    finally:
        session.close()


@app.post("/logout")
def logout(request: Request):
    request.session.clear()
    return RedirectResponse("/login", 303)


@app.get("/api/v1/verifiers")
def verifiers(request: Request):
    session = Session()
    try:
        user = require_user(request, session)
        result = []
        defaults = {
            row.name: row.active_version for row in session.query(VerifierPolicy)
        }
        for verifier in registered(session):
            if verifier.name == "memory-experiment" and user.role != "admin":
                continue
            tests = discover_tests(verifier, session)
            active = defaults.setdefault(verifier.name, verifier.version)
            result.append(
                {
                    "is_default": active == verifier.version,
                    "id": verifier.id,
                    "name": verifier.name,
                    "version": verifier.version,
                    "platforms": list(dict.fromkeys(verifier.platforms)),
                    "max_cpu": verifier.max_cpu,
                    "max_memory_mb": verifier.max_memory_mb,
                    "max_timeout_seconds": verifier.max_timeout_seconds,
                    "tests": tests,
                }
            )
        return result
    finally:
        session.close()


def live_flags(verifier, session, force=False):
    catalog = flag_catalog().get(verifier.name, {"flags": []})
    cache = dict(verifier.flags_cache or {})
    if cache.get("image") != verifier.image:
        cache = {
            "image": verifier.image,
            "version": verifier.version,
            "doc_url": cache.get("doc_url"),
            "docs": cache.get("docs"),
            "docs_checked_at": cache.get("docs_checked_at"),
            "docs_good_at": cache.get("docs_good_at"),
        }
    else:
        cache["version"] = verifier.version
    url = cache.get("doc_url") or SOURCES.get(verifier.name) or catalog.get("url")
    result = {
        "url": url,
        "flags": [],
        "documented_flags": [],
        "source": "none",
        "docs_source": "bundled",
        "version": verifier.version,
    }
    if verifier.name not in flag_catalog():
        return result

    doc_checked = cache.get("docs_checked_at")
    try:
        doc_recent = (
            datetime.fromisoformat(doc_checked) > now() - timedelta(hours=24)
            if doc_checked
            else False
        )
    except ValueError:
        doc_recent = False
    if url and (force or not doc_recent):
        try:
            cache["docs"] = documentation(verifier.name, url, catalog["flags"])
            cache["docs_good_at"] = now().isoformat()
        except (requests.RequestException, ValueError, OSError) as exc:
            result["docs_warning"] = (
                "Documentation refresh unavailable; using saved descriptions: "
                + str(exc)[:140]
            )
        cache["docs_checked_at"] = now().isoformat()
        verifier.flags_cache = dict(cache)
        session.commit()
    docs = cache.get("docs") if isinstance(cache.get("docs"), dict) else {}
    if docs:
        result["docs_source"] = "official_docs_cache"
    result["documented_flags"] = [
        {**flag, "description": docs.get(flag["name"], flag["description"])}
        for flag in catalog["flags"]
    ]
    checked = verifier.flags_checked_at
    if checked and checked.tzinfo is None:
        checked = checked.replace(tzinfo=timezone.utc)
    recent = checked and checked > now() - timedelta(hours=24)
    cached = bool(cache.get("flags")) and cache.get("image") == verifier.image

    def present(raw, source):
        verified = match_available_flags(verifier.name, raw)
        result.update(
            flags=[
                {**flag, "description": docs.get(flag["name"], flag["description"])}
                for flag in verified
            ],
            source=source,
            checked_at=serialize_time(checked),
        )

    if not force and cached and recent:
        present(cache["flags"], "verified_cache")
        return result
    healthy_since = now() - timedelta(
        seconds=int(os.environ.get("RUNNER_HEARTBEAT_TIMEOUT_SECONDS", "20"))
    )
    runners = (
        session.query(Runner)
        .filter(Runner.last_seen >= healthy_since, Runner.drained == False)
        .all()
    )
    error_message = "No online runner with the verifier image"
    for runner in runners:
        if runner.images is not None and verifier.image not in runner.images:
            continue
        try:
            response = requests.post(
                runner.url + "/internal/verifiers/flags",
                json={"image": verifier.image, "name": verifier.name},
                headers={"X-Runner-Key": RUNNER_KEY},
                timeout=70,
            )
            if response.status_code == 200 and isinstance(
                response.json().get("flags"), dict
            ):
                found = response.json()["flags"]
                cache["flags"] = found
                verifier.flags_cache = dict(cache)
                verifier.flags_checked_at = now()
                checked = verifier.flags_checked_at
                session.commit()
                present(found, "installed_cli")
                return result
            error_message = response.text[:100]
        except (requests.RequestException, ValueError) as exc:
            error_message = str(exc)[:100]
    if cached:
        present(cache["flags"], "offline_cache")
    result["warning"] = "Could not refresh installed CLI: " + error_message
    return result


@app.post("/api/v1/config/inspect")
async def inspect_config(request: Request):
    session = Session()
    try:
        require_user(request, session)
        data = await read_json(request)
        source = data.get("source", {})
        validate_source(source)
        chosen = data.get("verifier", {})
        if not isinstance(chosen, dict):
            error(400, "Invalid verifier")
        verifier = select_verifier(session, chosen)
        if verifier is None or verifier.name not in ("tlc", "apalache"):
            error(400, "Configuration inspection supports TLC and Apalache")
        verification = data.get("verification", {})
        if not isinstance(verification, dict):
            error(400, "Invalid verification")
        entry = verification.get("entrypoint")
        config = verification.get("config")
        try:
            entry = safe_path(entry)
            config = safe_path(config) if config else None
        except ValueError as exc:
            error(400, str(exc))
        if config and not config.endswith(".cfg"):
            error(400, "Expected a .cfg file")
        if not entry.endswith(".tla"):
            error(400, "Expected a .tla file")
        if source["type"] == "github":
            if "paths" in source and (
                entry not in source["paths"]
                or (config and config not in source["paths"])
            ):
                error(400, "Include the model and config in the GitHub files to fetch")
            try:
                contents = await run_in_threadpool(
                    github_preview, source, [entry] + ([config] if config else [])
                )
            except (requests.RequestException, ValueError) as exc:
                error(400, "GitHub preview failed. " + str(exc)[:240])
        elif source["type"] == "inline":
            files = source["files"]
            if entry not in files or (config and config not in files):
                error(
                    400, "Selected model or config is missing from the uploaded files"
                )
            contents = {
                entry: files[entry],
                **({config: files[config]} if config else {}),
            }
        else:
            test = source["name"]
            tests = discover_tests(verifier, session)
            selected = next((item for item in tests if item.get("name") == test), None)
            if not selected:
                error(400, "Unknown built-in test")
            if entry != selected.get("entrypoint") or (
                config and config not in selected.get("configs", [])
            ):
                error(400, "Selected file does not belong to the built-in test")
            candidates = (
                session.query(Runner)
                .filter(Runner.last_seen >= now() - timedelta(seconds=20))
                .all()
            )
            contents = None
            for runner in candidates:
                if verifier.image not in (runner.images or []):
                    continue
                try:
                    answer = requests.post(
                        runner.url + "/internal/verifiers/preview",
                        json={
                            "image": verifier.image,
                            "test": test,
                            "paths": [entry] + ([config] if config else []),
                        },
                        headers={"X-Runner-Key": RUNNER_KEY},
                        timeout=8,
                    )
                    if answer.status_code == 200:
                        contents = answer.json()["files"]
                        break
                except (requests.RequestException, ValueError, KeyError):
                    pass
            if contents is None:
                error(
                    503, "No online runner can preview this verifier's built-in files"
                )
        if len(contents[entry]) > 32768 or (config and len(contents[config]) > 32768):
            error(413, "Config preview is limited to 32 KiB per file")
        return inspect_configuration(
            config,
            contents.get(config) if config else "",
            entry,
            contents[entry],
            verifier.name,
            (verification.get("tlc") or {}).get("mode") == "simulate",
        )
    finally:
        session.close()


@app.get("/api/v1/verifier-options")
def verifier_options(request: Request):
    session = Session()
    try:
        require_user(request, session)
        name = request.query_params.get("name")
        version = request.query_params.get("version")
        if not name:
            return flag_catalog()
        verifier = select_verifier(
            session, {"name": name, "version": version or "default"}
        )
        if not verifier:
            error(404, "Verifier not found")
        return live_flags(verifier, session)
    finally:
        session.close()


@app.post("/api/v1/admin/verifiers/{verifier_id}/refresh-flags")
def refresh_verifier_flags(verifier_id, request: Request):
    session = Session()
    try:
        require_role(request, session, "admin")
        verifier = session.get(Verifier, verifier_id)
        if verifier is None:
            error(404, "Verifier not found")
        return live_flags(verifier, session, force=True)
    finally:
        session.close()


@app.put("/api/v1/admin/verifiers/{verifier_id}/flag-source")
async def change_flag_source(verifier_id, request: Request):
    session = Session()
    try:
        require_role(request, session, "admin")
        verifier = session.get(Verifier, verifier_id)
        if verifier is None:
            error(404, "Verifier not found")
        data = await read_json(request)
        try:
            url = check_source(data.get("url"))
        except ValueError as exc:
            error(400, str(exc))
        cache = dict(verifier.flags_cache or {})
        cache["doc_url"] = url
        cache.pop("docs_checked_at", None)
        cache.pop("docs", None)
        verifier.flags_cache = cache
        session.commit()
        return {
            "id": verifier.id,
            "url": url,
            "message": "Documentation source updated; refresh flags to read it",
        }
    finally:
        session.close()


@app.post("/api/v1/admin/verifiers")
async def register_verifier(request: Request):
    session = Session()
    try:
        require_role(request, session, "admin")
        data = await read_json(request)
        for key, pattern in (
            ("name", r"[a-z][a-z0-9_-]{0,39}"),
            ("version", r"[A-Za-z0-9][A-Za-z0-9._-]{0,39}"),
            ("image", r"verification/[a-z0-9][a-z0-9._/-]{0,80}:[A-Za-z0-9._-]{1,40}"),
        ):
            if not isinstance(data.get(key), str) or not re.fullmatch(
                pattern, data[key]
            ):
                error(
                    400,
                    "Invalid " + key + "; register a locally built verification/ image",
                )
        platforms = data.get("platforms", ["linux/amd64", "linux/arm64"])
        if (
            not isinstance(platforms, list)
            or not platforms
            or any(p not in ("linux/amd64", "linux/arm64") for p in platforms)
        ):
            error(400, "Invalid platforms")
        try:
            limits = (
                int(data.get("max_cpu", 8)),
                int(data.get("max_memory_mb", 16384)),
                int(data.get("max_timeout_seconds", 3600)),
            )
        except (TypeError, ValueError):
            error(400, "Invalid verifier limits")
        if not (
            1 <= limits[0] <= 128
            and 256 <= limits[1] <= 262144
            and 1 <= limits[2] <= 86400
        ):
            error(400, "Verifier limits out of range")
        if data["version"] in ("latest", "default"):
            error(
                400,
                "Use a concrete version. latest and default are reserved for job selection.",
            )
        policy = session.get(VerifierPolicy, data["name"])
        if (
            policy
            and policy.active_version == data["version"]
            and not data.get("enabled", True)
        ):
            error(409, "Pin another default before disabling this version")
        verifier = (
            session.query(Verifier)
            .filter_by(name=data["name"], version=data["version"])
            .first()
        )
        if verifier is None:
            verifier = Verifier(
                id=str(uuid.uuid4()), name=data["name"], version=data["version"]
            )
            session.add(verifier)
        elif (
            verifier.image != data["image"]
            and session.query(Job)
            .filter_by(verifier_name=verifier.name, verifier_version=verifier.version)
            .first()
        ):
            error(
                409,
                "This version has job history. Register a different version for the new image.",
            )
        verifier.image = data["image"]
        verifier.platforms = list(dict.fromkeys(platforms))
        verifier.max_cpu, verifier.max_memory_mb, verifier.max_timeout_seconds = limits
        if verifier.flags_cache and (
            verifier.flags_cache.get("image") != verifier.image
            or verifier.flags_cache.get("version") != verifier.version
        ):
            verifier.flags_cache = None
            verifier.flags_checked_at = None
        if "documentation_url" in data:
            try:
                url = check_source(data["documentation_url"])
            except ValueError as exc:
                error(400, str(exc))
            cache = dict(verifier.flags_cache or {})
            cache.update(doc_url=url)
            cache.pop("docs_checked_at", None)
            cache.pop("docs", None)
            verifier.flags_cache = cache
        verifier.enabled = bool(data.get("enabled", True))
        if verifier.tests is None:
            verifier.tests = []
        session.commit()
        last_discovery.pop(verifier.id, None)
        return {
            "id": verifier.id,
            "name": verifier.name,
            "version": verifier.version,
            "image": verifier.image,
            "enabled": verifier.enabled,
        }
    finally:
        session.close()


@app.get("/api/v1/admin/verifier-updates")
def verifier_updates(request: Request):
    with Session() as session:
        require_role(request, session, "admin")
        return {
            "interval_seconds": INTERVAL,
            "policies": [
                policy_json(row)
                for row in session.query(VerifierPolicy).order_by(VerifierPolicy.name)
            ],
        }


@app.put("/api/v1/admin/verifier-updates/{name}")
async def change_verifier_updates(name, request: Request):
    with Session() as session:
        require_role(request, session, "admin")
        try:
            return save_policy(session, name, await read_json(request))
        except IntegrityError:
            error(
                409,
                "Another administrator changed the settings. Reload the page and try again.",
            )


release_cache = {}


@app.get("/api/v1/admin/verifiers/{verifier_id}/latest-release")
def verifier_latest_release(verifier_id, request: Request):
    session = Session()
    try:
        require_role(request, session, "admin")
        verifier = session.get(Verifier, verifier_id)
        if verifier is None:
            error(404, "Verifier not found")
        repo = REPOS.get(verifier.name)
        if not repo:
            error(400, "No official repository configured for this verifier")
        saved = release_cache.get(repo)
        if saved and time.time() - saved[0] < 3600:
            return {**saved[1], "registered_version": verifier.version}
        try:
            data = github_release(verifier.name)
            release = {
                "verifier": verifier.name,
                "registered_version": verifier.version,
                "upstream_tag": data.get("tag_name"),
                "released_at": data.get("published_at"),
                "url": data.get("html_url"),
                "repository": repo,
                "note": "This lookup is informational. Configure automatic updates separately.",
            }
            release_cache[repo] = (time.time(), release)
            return release
        except (requests.RequestException, ValueError) as exc:
            if saved:
                return {
                    **saved[1],
                    "registered_version": verifier.version,
                    "warning": "Using cached release information: " + str(exc)[:150],
                }
            error(503, "Release lookup unavailable: " + str(exc)[:150])
    finally:
        session.close()


@app.post("/api/v1/admin/verifiers/{verifier_id}/upgrade", status_code=201)
async def upgrade_verifier(verifier_id, request: Request):
    session = Session()
    try:
        require_role(request, session, "admin")
        previous = session.get(Verifier, verifier_id)
        if previous is None:
            error(404, "Verifier not found")
        data = await read_json(request)
        version = data.get("version")
        image = data.get("image")
        if not isinstance(version, str) or not re.fullmatch(
            r"[A-Za-z0-9][A-Za-z0-9._-]{0,39}", version
        ):
            error(400, "Invalid version")
        if not isinstance(image, str) or not re.fullmatch(
            r"verification/[a-z0-9][a-z0-9._/-]{0,80}:[A-Za-z0-9._-]{1,40}", image
        ):
            error(400, "Use a previously built verification/ image")
        if version in ("latest", "default"):
            error(400, "Register a concrete version")
        if (
            session.query(Verifier)
            .filter_by(name=previous.name, version=version)
            .first()
        ):
            error(
                409,
                "This verifier version is already registered; existing job history remains pinned to it",
            )
        ready = (
            session.query(Runner)
            .filter(Runner.last_seen >= now() - timedelta(seconds=20))
            .all()
        )
        if not any(
            r.platform in (previous.platforms or [])
            and r.images is not None
            and image in r.images
            for r in ready
        ):
            error(
                409,
                "Install the image on a compatible runner first, then retry registration",
            )
        new_verifier = Verifier(
            id=str(uuid.uuid4()),
            name=previous.name,
            version=version,
            image=image,
            platforms=previous.platforms,
            max_cpu=previous.max_cpu,
            max_memory_mb=previous.max_memory_mb,
            max_timeout_seconds=previous.max_timeout_seconds,
            enabled=True,
            tests=[],
            flags_cache=None,
        )
        session.add(new_verifier)
        session.commit()
        return {
            "id": new_verifier.id,
            "name": new_verifier.name,
            "version": version,
            "image": image,
            "note": "Registered new version. Existing batches remain pinned to their original verifier version.",
        }
    finally:
        session.close()


@app.post("/api/v1/admin/users", status_code=201)
async def create_user(request: Request):
    session = Session()
    try:
        require_role(request, session, "admin")
        data = await read_json(request)
        if data.get("role", "user") not in ("user", "operator", "admin"):
            error(400, "Invalid role")
        if not isinstance(data.get("name"), str) or not re.fullmatch(
            r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}", data["name"]
        ):
            error(400, "User name must be 1-64 simple characters")
        key = secrets.token_urlsafe(32)
        user = User(
            id=str(uuid.uuid4()),
            name=data["name"],
            role=data.get("role", "user"),
            active=True,
            expires_at=access_expiry(data),
            api_key_hash=hash_key(key),
        )
        session.add(user)
        try:
            session.commit()
        except IntegrityError:
            session.rollback()
            error(409, "User already exists")
        return {**user_json(user), "api_key": key}
    finally:
        session.close()


@app.get("/api/v1/me")
def current_user(request: Request):
    session = Session()
    try:
        return user_json(require_user(request, session))
    finally:
        session.close()


@app.get("/api/v1/admin/users")
def list_users(request: Request):
    session = Session()
    try:
        require_role(request, session, "admin")
        return [
            user_json(user) for user in session.query(User).order_by(User.name).all()
        ]
    finally:
        session.close()


@app.patch("/api/v1/admin/users/{user_id}")
async def modify_user(user_id, request: Request):
    session = Session()
    try:
        admin = require_role(request, session, "admin")
        user = session.get(User, user_id)
        if user is None:
            error(404, "User not found")
        data = await read_json(request)
        if user.name == "admin":
            error(
                400,
                "Bootstrap admin is managed through ADMIN_API_KEY in controller.env",
            )
        if set(data) - {"role", "active", "expires_at", "duration_hours"}:
            error(400, "Unknown access field")
        role = data.get("role", user.role)
        if role not in ("user", "operator", "admin"):
            error(400, "Invalid role")
        active = data.get("active", user.active)
        if not isinstance(active, bool):
            error(400, "active must be a boolean")
        if admin.id == user.id and (not active or role != "admin"):
            error(400, "Cannot deactivate or demote your own admin account")
        user.role = role
        user.active = active
        user.expires_at = access_expiry(data, user.expires_at)
        session.commit()
        return user_json(user)
    finally:
        session.close()


@app.post("/api/v1/admin/users/{user_id}/revoke")
def revoke_user(user_id, request: Request):
    session = Session()
    try:
        admin = require_role(request, session, "admin")
        user = session.get(User, user_id)
        if user is None:
            error(404, "User not found")
        if user.id == admin.id or user.name == "admin":
            error(400, "Cannot revoke the bootstrap or your own admin account")
        user.active = False
        user.api_key_hash = hash_key(secrets.token_urlsafe(48))
        session.commit()
        return user_json(user)
    finally:
        session.close()


@app.post("/api/v1/admin/users/{user_id}/rotate-key")
def rotate_user_key(user_id, request: Request):
    session = Session()
    try:
        require_role(request, session, "admin")
        user = session.get(User, user_id)
        if user is None:
            error(404, "User not found")
        if user.name == "admin":
            error(400, "Change the bootstrap admin key using ADMIN_API_KEY")
        if not is_access_valid(user):
            error(400, "Activate and set a future expiry before rotating key")
        key = secrets.token_urlsafe(32)
        user.api_key_hash = hash_key(key)
        session.commit()
        return {**user_json(user), "api_key": key}
    finally:
        session.close()


@app.get("/api/v1/jobs")
def list_jobs(request: Request):
    session = Session()
    try:
        user = require_user(request, session)
        query = session.query(Job)
        if user.role == "user":
            query = query.filter_by(owner_id=user.id)
        jobs = query.order_by(Job.created_at.desc()).limit(100).all()
        if not jobs:
            return []
        grouped = {job.id: [] for job in jobs}
        for run in session.query(JobRun).filter(JobRun.job_id.in_(grouped)).all():
            grouped[run.job_id].append(run)
        return [job_json(job, grouped[job.id]) for job in jobs]
    finally:
        session.close()


@app.post("/api/v1/jobs", status_code=201)
async def create_job(request: Request):
    session = Session()
    try:
        user = require_user(request, session)
        data = await read_json(request)
        source = data.get("source", {})
        validate_source(source)
        verification = data.get("verification", {})
        if not isinstance(verification, dict):
            error(400, "Invalid verification")
        name = verification.get("name", "")
        if (
            not isinstance(name, str)
            or len(name) > 100
            or any(ord(c) < 32 for c in name)
        ):
            error(400, "Invalid batch name")
        chosen = data.get("verifier", {})
        if not isinstance(chosen, dict):
            error(400, "Invalid verifier")
        verifier = select_verifier(session, chosen)
        if verifier is None:
            error(400, "Unknown verifier")
        if (
            "expected_version" in chosen
            and verifier.version != chosen["expected_version"]
        ):
            error(
                409,
                "The default version changed. Refresh the verifier list and review your settings.",
            )
        if verifier.name == "memory-experiment" and user.role != "admin":
            error(403, "Only administrators can run the memory experiment")
        extension = ".qnt" if verifier.name == "quint" else ".tla"
        quint = verification.get("quint", {})
        if not isinstance(quint, dict):
            error(400, "Invalid Quint settings")
        if verifier.name == "apalache":
            apalache = verification.get("apalache", {})
            if not isinstance(apalache, dict):
                error(400, "Invalid Apalache settings")
            if apalache.get("mode", "bounded") not in (
                "bounded",
                "simulate",
                "inductive",
            ):
                error(400, "Invalid Apalache mode")
            if apalache.get("run_temporal") and not apalache.get("temporal"):
                error(400, "A temporal property operator is required")
            if apalache.get("mode") == "inductive" and not apalache.get(
                "run_safety", True
            ):
                error(400, "Inductive checking requires the safety check")
            if apalache.get("mode") == "inductive" and not apalache.get("invariant"):
                error(400, "Inductive checking requires an invariant")
            if not apalache.get("run_safety", True) and not apalache.get(
                "run_temporal"
            ):
                error(400, "Select at least one check")
        if verifier.name == "tlc":
            settings = verification.get("tlc", {})
            if not isinstance(settings, dict) or settings.get(
                "mode", "modelcheck"
            ) not in ("modelcheck", "simulate"):
                error(400, "Invalid TLC execution mode")
            if (
                type(settings.get("coverage_interval", 0)) is not int
                or not 0 <= settings.get("coverage_interval", 0) <= 120
            ):
                error(400, "Coverage interval must be 0-120 minutes")
            if (
                type(settings.get("simulation_depth", 20)) is not int
                or not 1 <= settings.get("simulation_depth", 20) <= 100000
            ):
                error(400, "Simulation depth must be 1-100000")
            if (
                type(settings.get("simulation_runs", 100)) is not int
                or not 1 <= settings.get("simulation_runs", 100) <= 10000
            ):
                error(400, "Simulation runs must be 1-10000")
            if settings.get("seed") is not None and (
                type(settings["seed"]) is not int
                or not 0 <= settings["seed"] <= 9223372036854775807
            ):
                error(400, "Seed must be a nonnegative 64-bit integer")
            if (
                settings.get("mode", "modelcheck") != "simulate"
                and settings.get("seed") is not None
            ):
                error(400, "Random seed is only available for simulation")
            if settings.get("mode", "modelcheck") != "simulate" and settings.get(
                "simulation_runs"
            ) not in (None, 100):
                error(400, "Simulation runs only apply to simulation mode")
            if settings.get("mode", "modelcheck") != "simulate" and settings.get(
                "simulation_depth"
            ) not in (None, 20):
                error(400, "Simulation depth only applies to simulation mode")
            if (
                any(
                    isinstance(arg, str)
                    and arg.split("=", 1)[0]
                    in ("-simulate", "-coverage", "-depth", "-seed")
                    for arg in verification.get("custom_args", [])
                )
                and settings
            ):
                error(
                    400,
                    "Use TLC execution settings instead of duplicate optional flags",
                )
        if verifier.name == "quint":
            if quint.get("mode", "typecheck") not in (
                "parse",
                "typecheck",
                "test",
                "run",
                "verify",
            ):
                error(400, "Invalid Quint mode")
            if quint.get("mode") == "verify" and quint.get("backend", "tlc") != "tlc":
                error(400, "This Quint image supports the TLC backend for verification")
        try:
            runs = expand_runs(verification, extension)
            args = validate_custom_args(
                verifier.name,
                verification.get("custom_args", []),
                quint.get("mode", "typecheck"),
            )
            cache = verifier.flags_cache or {}
            if args and cache.get("image") != verifier.image:
                raise ValueError(
                    "Verify available CLI flags against an online runner before submitting custom arguments"
                )
            if verifier.name == "tlc" and any(
                arg.startswith("-workers=")
                and int(arg.split("=", 1)[1])
                > int(data.get("resources", {}).get("cpu_max", 1))
                for arg in args
            ):
                raise ValueError("TLC -workers cannot exceed requested maximum CPU")
            if args:
                permitted = {
                    entry["name"]: entry["modes"]
                    for entry in match_available_flags(
                        verifier.name, cache.get("flags")
                    )
                }
                selected_mode = (
                    (verification.get("apalache") or {}).get("mode", "bounded")
                    if verifier.name == "apalache"
                    else (
                        quint.get("mode", "typecheck")
                        if verifier.name == "quint"
                        else "modelcheck" if verifier.name == "tlc" else "proof"
                    )
                )
                for arg in args:
                    flag_name = arg.split("=", 1)[0]
                    if selected_mode not in permitted.get(flag_name, []):
                        raise ValueError(
                            "Flag not supported by installed "
                            + verifier.name
                            + " in "
                            + selected_mode
                            + " mode: "
                            + flag_name
                        )
        except ValueError as exc:
            error(400, str(exc))
        if verifier.name in ("quint", "tlaps") and verification.get("fault_scenarios"):
            error(
                400,
                "Fault scenarios require a TLA+ model with a fault-control operator",
            )
        if verifier.name in ("quint", "tlaps") and any(r["config"] for r in runs):
            error(400, verifier.name + " does not use TLC .cfg files")
        if verifier.name == "quint" and any(r["parameters"] for r in runs):
            error(
                400,
                "Quint parameter rewriting is not yet supported; use separate Quint source files",
            )
        parameter_file = verification.get("parameter_file")
        if parameter_file:
            try:
                safe_path(parameter_file)
            except ValueError as exc:
                error(400, str(exc))
        if source["type"] == "inline" or (
            source["type"] == "github" and "paths" in source
        ):
            selected_files = (
                source["files"] if source["type"] == "inline" else source["paths"]
            )
            needed = [r["entrypoint"] for r in runs] + [
                r["config"] for r in runs if r["config"]
            ]
            if parameter_file:
                needed.append(parameter_file)
            for path in needed:
                if path not in selected_files:
                    error(400, "Missing source file: " + path)
        cpu_min, cpu_max, memory_min, memory_max, timeout = resources_for(
            data.get("resources", {}), verifier
        )
        if verifier.name == "memory-experiment" and (
            len(runs) != 1
            or source.get("type") != "builtin"
            or source.get("name") != "memory-retry"
            or memory_max > 1024
            or cpu_max > 1
        ):
            error(
                400,
                "Use the fixed memory experiment with one run, one CPU and at most 1024 MB",
            )
        job = Job(
            id=str(uuid.uuid4()),
            owner_id=user.id,
            status="QUEUED",
            priority=0,
            source=source,
            verification=verification,
            verifier_name=verifier.name,
            verifier_version=verifier.version,
            cpu_min=cpu_min,
            cpu_max=cpu_max,
            memory_min_mb=memory_min,
            memory_max_mb=memory_max,
            timeout_seconds=timeout,
        )
        session.add(job)
        run_models = []
        for item in runs:
            run = JobRun(
                id=str(uuid.uuid4()),
                job_id=job.id,
                config=item["config"],
                entrypoint=item["entrypoint"],
                case_name=item["case_name"],
                parameters=item["parameters"],
                status="QUEUED",
                memory_requested_mb=memory_min,
                attempt=0,
                attempts=[],
            )
            session.add(run)
            run_models.append(run)
        session.commit()
        return job_json(job, run_models, include_runs=True)
    finally:
        session.close()


@app.get("/api/v1/jobs/{job_id}/report")
def job_report(job_id, request: Request):
    session = Session()
    try:
        job = get_job_authorized(request, session, job_id)
        runs = (
            session.query(JobRun)
            .filter_by(job_id=job.id)
            .order_by(JobRun.created_at, JobRun.id)
            .all()
        )
        complete = all(run.status in TERMINAL for run in runs) and bool(runs)
        if not complete:
            conclusion = "pending"
        elif any(run.status == "VIOLATED" for run in runs):
            conclusion = "violation"
        elif all(run.status == "SUCCEEDED" for run in runs):
            conclusion = "success"
        elif all(run.status == "CANCELLED" for run in runs):
            conclusion = "cancelled"
        else:
            conclusion = "error"
        return {
            "batch_id": job.id,
            "job_id": job.id,
            "status": job.status,
            "source": source_info(job.source),
            "verifier": {"name": job.verifier_name, "version": job.verifier_version},
            "complete": complete,
            "conclusion": conclusion,
            "summary": summarize_runs(runs),
            "performance": summarize_metrics(runs),
            "check_plan": check_plan(job),
            "created_at": serialize_time(job.created_at),
            "finished_at": serialize_time(job.finished_at),
            "runs": [
                {
                    **run_json(run, True),
                    "source_links": source_links(job.source, run),
                    "failure": (run.result or {}).get("failure"),
                    "metrics": (run.result or {}).get("metrics", {}),
                    "violation": (run.result or {}).get("violation"),
                    "trace": (run.result or {}).get("trace"),
                }
                for run in runs
            ],
        }
    finally:
        session.close()


@app.get("/api/v1/jobs/{job_id}")
def get_job(job_id, request: Request):
    session = Session()
    try:
        job = get_job_authorized(request, session, job_id)
        runs = (
            session.query(JobRun)
            .filter_by(job_id=job.id)
            .order_by(JobRun.created_at, JobRun.id)
            .all()
        )
        return job_json(job, runs, include_runs=True)
    finally:
        session.close()


@app.get("/api/v1/jobs/{job_id}/runs/{run_id}")
def get_run(job_id, run_id, request: Request):
    session = Session()
    try:
        job = get_job_authorized(request, session, job_id)
        run = session.get(JobRun, run_id)
        if run is None or run.job_id != job_id:
            error(404, "Run not found")
        return {
            **run_json(run, True),
            "source_links": source_links(job.source, run),
            "verifier": {"name": job.verifier_name, "version": job.verifier_version},
        }
    finally:
        session.close()


@app.post("/api/v1/jobs/{job_id}/cancel")
def cancel_job(job_id, request: Request):
    session = Session()
    try:
        job = get_job_authorized(request, session, job_id)
        runs = session.query(JobRun).filter_by(job_id=job.id).all()
        for run in runs:
            if run.status == "QUEUED":
                run.status = "CANCELLED"
                run.finished_at = now()
            elif run.status in ACTIVE:
                run.status = "CANCEL_REQUESTED"
                runner = session.get(Runner, run.runner_id)
                if runner:
                    try:
                        requests.post(
                            runner.url + "/internal/executions/" + run.id + "/cancel",
                            headers={"X-Runner-Key": RUNNER_KEY},
                            timeout=3,
                        )
                    except requests.RequestException:
                        pass
        refresh_job(session, job.id)
        session.commit()
        return job_json(job, runs, include_runs=True)
    finally:
        session.close()


@app.get("/api/v1/runners")
def list_runners(request: Request):
    session = Session()
    try:
        require_user(request, session)
        return [
            update_runner_status(session, runner)
            for runner in session.query(Runner).order_by(Runner.id)
        ]
    finally:
        session.close()


@app.get("/api/v1/metrics")
def metrics_overview(request: Request):
    session = Session()
    try:
        user = require_user(request, session)
        try:
            hours = int(request.query_params.get("hours", "24"))
        except ValueError:
            error(400, "Hours must be an integer")
        if not 1 <= hours <= 168:
            error(400, "Hours must be between 1 and 168")
        query = session.query(JobRun).join(Job, JobRun.job_id == Job.id)
        if user.role not in ("admin", "operator"):
            query = query.filter(Job.owner_id == user.id)
        recent = query.filter(JobRun.created_at >= now() - timedelta(hours=hours))
        runs = recent.all()
        owners = recent.with_entities(Job.owner_id).distinct().all()
        runners = [
            update_runner_status(session, runner) for runner in session.query(Runner)
        ]
        online = [runner for runner in runners if runner["healthy"]]
        capacity = {
            key: sum(runner["resources"][key] for runner in online)
            for key in ("cpu_total", "cpu_used", "memory_total_mb", "memory_used_mb")
        }
        active = query.filter(JobRun.status.in_(ACTIVE)).all()
        live = [(run.progress or {}).get("resource_usage") or {} for run in active]
        memory = [(item.get("latest") or {}).get("memory_MB") for item in live]
        cpu = [(item.get("latest") or {}).get("cpu_cores") for item in live]
        return {
            "window_hours": hours,
            "scope": "platform" if user.role in ("admin", "operator") else "own_jobs",
            "generated_at": serialize_time(now()),
            "online_runners": len(online),
            "capacity": capacity,
            "summary": {
                **summarize_metrics(runs),
                "batches": len({run.job_id for run in runs}),
                "submitting_accounts": len(owners),
            },
            "live": {
                "active_runs": len(active),
                "memory_sampled_runs": sum(v is not None for v in memory),
                "cpu_sampled_runs": sum(v is not None for v in cpu),
                "sampled_memory_MB": (
                    round(sum(v for v in memory if v is not None), 3)
                    if any(v is not None for v in memory)
                    else None
                ),
                "sampled_cpu_cores": (
                    round(sum(v for v in cpu if v is not None), 3)
                    if any(v is not None for v in cpu)
                    else None
                ),
            },
        }
    finally:
        session.close()


@app.get("/api/v1/admin/stats")
def platform_stats(request: Request):
    session = Session()
    try:
        require_role(request, session, "admin", "operator")
        counts = {}
        for run in session.query(JobRun).all():
            counts[run.status] = counts.get(run.status, 0) + 1
        runners = [
            update_runner_status(session, runner) for runner in session.query(Runner)
        ]
        return {"runs": counts, "runners": runners}
    finally:
        session.close()


@app.get("/api/v1/admin/runners")
def admin_runners(request: Request):
    session = Session()
    try:
        require_role(request, session, "admin", "operator")
        return [
            {**update_runner_status(session, runner), "url": runner.url}
            for runner in session.query(Runner)
        ]
    finally:
        session.close()


@app.get("/api/v1/admin/runners/{runner_id}")
def runner_detail(runner_id, request: Request):
    session = Session()
    try:
        require_role(request, session, "admin", "operator")
        runner = session.get(Runner, runner_id)
        if runner is None:
            error(404, "Runner not found")
        runs = session.query(JobRun).filter_by(runner_id=runner_id).all()
        counts = {}
        durations = []
        for run in runs:
            counts[run.status] = counts.get(run.status, 0) + 1
            if run.started_at and run.finished_at:
                durations.append((run.finished_at - run.started_at).total_seconds())
        return {
            **update_runner_status(session, runner),
            "url": runner.url,
            "stats": {
                "total_runs": len(runs),
                "active_runs": sum(run.status in ACTIVE for run in runs),
                "by_status": counts,
                "total_runtime_seconds": round(sum(durations), 2),
                "average_runtime_seconds": (
                    round(sum(durations) / len(durations), 2) if durations else 0
                ),
            },
            "active": [run_json(run) for run in runs if run.status in ACTIVE],
        }
    finally:
        session.close()


@app.get("/api/v1/admin/runners/{runner_id}/stats")
def runner_stats(runner_id, request: Request):
    return runner_detail(runner_id, request)


@app.post("/api/v1/admin/runners/{runner_id}/{action}")
def runner_action(runner_id, action, request: Request):
    session = Session()
    try:
        if action in ("drain", "resume", "ping", "cancel-all"):
            require_role(request, session, "admin", "operator")
        else:
            require_role(request, session, "admin")
        runner = session.get(Runner, runner_id)
        if runner is None:
            error(404, "Runner not found")
        if action in ("drain", "resume"):
            runner.drained = action == "drain"
            session.commit()
            return {"id": runner.id, "drained": runner.drained}
        if action == "ping":
            try:
                response = requests.get(
                    runner.url + "/internal/health",
                    headers={"X-Runner-Key": RUNNER_KEY},
                    timeout=3,
                )
                return {"reachable": response.status_code == 200}
            except requests.RequestException:
                return {"reachable": False}
        if action in ("reset", "cancel-all"):
            endpoint = "/internal/reset" if action == "reset" else None
            if endpoint:
                try:
                    response = requests.post(
                        runner.url + endpoint,
                        headers={"X-Runner-Key": RUNNER_KEY},
                        timeout=5,
                    )
                    if response.status_code != 200:
                        error(502, "Runner rejected reset")
                    return response.json()
                except requests.RequestException:
                    error(502, "Runner unreachable")
            runs = (
                session.query(JobRun)
                .filter(JobRun.runner_id == runner_id, JobRun.status.in_(ACTIVE))
                .all()
            )
            for run in runs:
                try:
                    requests.post(
                        runner.url + "/internal/executions/" + run.id + "/cancel",
                        headers={"X-Runner-Key": RUNNER_KEY},
                        timeout=3,
                    )
                    run.status = "CANCEL_REQUESTED"
                except requests.RequestException:
                    pass
            session.commit()
            return {"cancelled": [run.id for run in runs]}
        error(404, "Unknown action")
    finally:
        session.close()


@app.delete("/api/v1/admin/runners/{runner_id}")
def remove_runner(runner_id, request: Request):
    session = Session()
    try:
        require_role(request, session, "admin")
        runner = session.get(Runner, runner_id)
        if runner is None:
            error(404, "Runner not found")
        if (
            session.query(JobRun).filter_by(runner_id=runner_id).first()
            or session.query(Job).filter_by(runner_id=runner_id).first()
        ):
            error(409, "Runner has job history; drain it instead")
        session.delete(runner)
        session.commit()
        return Response(status_code=204)
    finally:
        session.close()


@app.post("/internal/runners/register")
async def register_runner(request: Request):
    require_runner(request)
    data = await read_json(request)
    session = Session()
    try:
        runner = session.get(Runner, data["id"])
        if not runner:
            runner = Runner(id=data["id"], drained=False)
            session.add(runner)
        runner.url = data["url"]
        runner.platform = data["platform"]
        host_os = data.get("host_os", "linux")
        if host_os not in ("linux", "macos", "windows"):
            error(400, "Invalid runner host OS")
        runner.host_os = host_os
        runner.updating = data.get("updating") is True
        tags = data.get("images")
        if isinstance(tags, list):
            runner.images = [
                tag
                for tag in tags[:200]
                if isinstance(tag, str)
                and re.fullmatch(
                    r"verification/[a-z0-9][a-z0-9._/-]{0,80}:[A-Za-z0-9._-]{1,40}", tag
                )
            ]
        runner.cpu_total = int(data["cpu_total"])
        runner.memory_total_mb = int(data["memory_total_mb"])
        runner.last_seen = now()
        session.commit()
        return Response(status_code=204)
    finally:
        session.close()


@app.post("/internal/runners/{runner_id}/heartbeat")
async def heartbeat(runner_id, request: Request):
    require_runner(request)
    session = Session()
    try:
        runner = session.get(Runner, runner_id)
        if runner is None:
            error(404, "Unknown runner")
        if request.headers.get("content-length", "0") != "0":
            data = await read_json(request)
            runner.updating = data.get("updating") is True
            tags = data.get("images")
            if isinstance(tags, list):
                runner.images = [
                    tag
                    for tag in tags[:200]
                    if isinstance(tag, str)
                    and re.fullmatch(
                        r"verification/[a-z0-9][a-z0-9._/-]{0,80}:[A-Za-z0-9._-]{1,40}",
                        tag,
                    )
                ]
        runner.last_seen = now()
        session.commit()
        return Response(status_code=204)
    finally:
        session.close()


@app.post("/internal/runs/{run_id}/progress")
async def run_progress(run_id, request: Request):
    require_runner(request)
    data = await read_json(request)
    session = Session()
    try:
        run = session.get(JobRun, run_id)
        if run is None:
            error(404, "Run not found")
        if (
            run.attempt != data.get("attempt")
            or run.status not in ACTIVE
            or run.runner_id != data.get("runner_id")
        ):
            error(409, "Stale progress")
        progress = data.get("progress", {})
        if not isinstance(progress, dict):
            error(400, "Invalid progress")
        run.progress = progress
        session.commit()
        return Response(status_code=204)
    finally:
        session.close()


@app.post("/internal/runs/{run_id}/result")
async def run_result(run_id, request: Request):
    require_runner(request)
    data = await read_json(request)
    session = Session()
    try:
        run = session.get(JobRun, run_id)
        if run is None:
            error(404, "Run not found")
        if (
            run.attempt != data.get("attempt")
            or run.runner_id != data.get("runner_id")
            or run.status not in ACTIVE
        ):
            error(409, "Stale or duplicate result")
        result = data.get("result", {})
        if not isinstance(result, dict):
            error(400, "Invalid result")
        mapping = {
            "succeeded": "SUCCEEDED",
            "violated": "VIOLATED",
            "failed": "FAILED",
            "cancelled": "CANCELLED",
            "timeout": "TIMEOUT",
            "tool_error": "TOOL_ERROR",
            "invalid_input": "INVALID_INPUT",
            "resource_exhausted": "RESOURCE_EXHAUSTED",
        }
        status = mapping.get(result.get("status"), "TOOL_ERROR")
        if run.status == "CANCEL_REQUESTED":
            status = "CANCELLED"
        runner = session.get(Runner, run.runner_id)
        run.attempts = (run.attempts or []) + [
            {
                "attempt": run.attempt,
                "memory_mb": run.assigned_memory_mb,
                "runner_id": run.runner_id,
                "status": status,
                "failure": result.get("failure"),
                "image_id": result.get("image_id"),
                "runner_capacity_MB": runner.memory_total_mb if runner else None,
                "duration_seconds": result.get("runtime", {}).get("duration_seconds"),
                "started_at": serialize_time(run.started_at),
                "finished_at": serialize_time(now()),
                "resource_usage": result.get("resource_usage"),
            }
        ]
        run.result = result
        run.finished_at = now()
        job = session.get(Job, run.job_id)
        if status == "RESOURCE_EXHAUSTED" and run.attempt < MAX_ATTEMPTS:
            new_memory = min(
                job.memory_max_mb,
                max(run.assigned_memory_mb * 2, run.assigned_memory_mb + 256),
            )
            if new_memory > run.assigned_memory_mb:
                run.status = "QUEUED"
                run.result = None
                run.memory_requested_mb = new_memory
                run.runner_id = None
                run.assigned_cpu = None
                run.assigned_memory_mb = None
                run.progress = {
                    "stage": "retrying",
                    "detail": "Out of memory on "
                    + str((run.attempts or [])[-1].get("runner_id"))
                    + "; increasing request to "
                    + str(new_memory)
                    + " MB and selecting a suitable runner",
                }
                run.finished_at = None
            else:
                run.status = status
        else:
            run.status = status
            run.progress = {"stage": "finished", "detail": status}
        refresh_job(session, run.job_id)
        session.commit()
        log_attempt(run)
        return Response(status_code=204)
    finally:
        session.close()


def migrate_columns():
    additions = {
        "user": {
            "active": "BOOLEAN NOT NULL DEFAULT TRUE",
            "expires_at": "TIMESTAMP WITH TIME ZONE",
        },
        "verifier": {
            "flags_cache": "JSON",
            "flags_checked_at": "TIMESTAMP WITH TIME ZONE",
        },
        "runner": {
            "host_os": "VARCHAR NOT NULL DEFAULT 'linux'",
            "images": "JSON",
            "updating": "BOOLEAN NOT NULL DEFAULT FALSE",
        },
    }
    with engine.begin() as connection:
        for table, columns in additions.items():
            present = {item["name"] for item in inspect(connection).get_columns(table)}
            for name, sql_type in columns.items():
                if name not in present:
                    connection.execute(
                        text(f'ALTER TABLE "{table}" ADD COLUMN {name} {sql_type}')
                    )


def setup_database():
    for attempt in range(30):
        try:
            Base.metadata.create_all(engine)
            break
        except OperationalError:
            if attempt == 29:
                raise
            time.sleep(2)
    migrate_columns()
    session = Session()
    try:
        admin = session.query(User).filter_by(name="admin").first()
        if not admin:
            admin = User(
                id=str(uuid.uuid4()),
                name="admin",
                api_key_hash=hash_key(ADMIN_API_KEY),
                role="admin",
            )
            session.add(admin)
        else:
            admin.api_key_hash = hash_key(ADMIN_API_KEY)
            admin.active = True
            admin.expires_at = None
        session.commit()
    finally:
        session.close()


app.add_middleware(
    SessionMiddleware,
    secret_key=os.environ["FLASK_SECRET_KEY"],
    same_site="lax",
    https_only=os.environ.get("COOKIE_SECURE", "false").lower() == "true",
)


setup_docs(app)
