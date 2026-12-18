import asyncio
import io
import json
import os
import platform
import re
import subprocess
import tarfile
import tempfile
import threading
import time
from contextlib import asynccontextmanager
from pathlib import PurePosixPath

import docker
import requests
from fastapi import FastAPI, HTTPException, Request
from github_files import download_files
from resource_metrics import ResourceMetrics
from updates import install_image, sample_job


@asynccontextmanager
async def lifespan(app):
    stop = threading.Event()
    heartbeat = threading.Thread(target=heartbeat_loop, args=(stop,), daemon=True)
    heartbeat.start()
    try:
        yield
    finally:
        stop.set()
        await asyncio.to_thread(heartbeat.join, 6)


app = FastAPI(title="Verification Runner", lifespan=lifespan)
controller = os.environ["CONTROLLER_URL"]
runner_url = os.environ["RUNNER_URL"]
runner_id = os.environ["RUNNER_NAME"]
runner_cpu = int(os.environ["RUNNER_CPU"])
runner_memory = int(os.environ["RUNNER_MEMORY_MB"])
runner_key = os.environ["RUNNER_KEY"]
heartbeat_interval = int(os.environ.get("HEARTBEAT_INTERVAL_SECONDS", "5"))
docker_client = docker.from_env()
executions = {}
cancelled = set()
lock = threading.Lock()
update_lock = threading.Lock()


def headers():
    return {"X-Runner-Key": runner_key}


def require_runner(request):
    if request.headers.get("X-Runner-Key") != runner_key:
        raise HTTPException(status_code=403, detail="Invalid runner key")


def get_platform():
    configured = os.environ.get("RUNNER_PLATFORM", "").strip()
    if configured:
        if configured not in ("linux/amd64", "linux/arm64"):
            raise ValueError("RUNNER_PLATFORM must be linux/amd64 or linux/arm64")
        return configured
    machine = str(
        docker_client.info().get("Architecture", "") or platform.machine()
    ).lower()
    if machine in ("arm64", "aarch64"):
        return "linux/arm64"
    if machine in ("x86_64", "amd64"):
        return "linux/amd64"
    raise ValueError("Unsupported Docker Engine architecture: " + machine)


def safe_path(name):
    if not isinstance(name, str) or not name or "\\" in name or "\x00" in name:
        raise ValueError("Invalid file path")
    path = PurePosixPath(name)
    if path.is_absolute() or ".." in path.parts or not path.name:
        raise ValueError("Invalid file path")
    return path


def directory_archive(path):
    data = io.BytesIO()
    with tarfile.open(fileobj=data, mode="w") as tar:
        for root, dirs, files in os.walk(path, followlinks=False):
            dirs[:] = [
                name
                for name in dirs
                if name != ".git" and not os.path.islink(os.path.join(root, name))
            ]
            for name in files:
                file = os.path.join(root, name)
                if os.path.islink(file):
                    continue
                tar.add(file, arcname=os.path.relpath(file, path), recursive=False)
    return data.getvalue()


def file_archive(name, content):
    data = io.BytesIO()
    encoded = content.encode()
    with tarfile.open(fileobj=data, mode="w") as tar:
        info = tarfile.TarInfo(name)
        info.size = len(encoded)
        tar.addfile(info, io.BytesIO(encoded))
    return data.getvalue()


def read_container_file(container, path, max_size=100000):
    stream, stat = container.get_archive(path)
    data = io.BytesIO()
    size = 0
    for chunk in stream:
        size += len(chunk)
        if size > max_size + 20000:
            raise ValueError("Container result too large")
        data.write(chunk)
    data.seek(0)
    with tarfile.open(fileobj=data, mode="r:") as tar:
        member = tar.getmembers()[0]
        if member.size > max_size:
            raise ValueError("Container result too large")
        file = tar.extractfile(member)
        if file is None:
            raise ValueError("Container file not found")
        return file.read().decode(errors="replace")


def send_update(run_id, attempt, endpoint, value):
    data = {"attempt": attempt, "runner_id": runner_id, endpoint: value}
    for tries in range(3):
        try:
            response = requests.post(
                controller
                + "/internal/runs/"
                + run_id
                + "/"
                + ("progress" if endpoint == "progress" else "result"),
                json=data,
                headers=headers(),
                timeout=10,
            )
            if response.status_code in (200, 204, 409):
                return
        except requests.RequestException:
            pass
        time.sleep(1 + tries)


def report_progress(run_id, attempt, stage, detail, started=None):
    started = started or time.time()
    progress = {
        "stage": stage,
        "detail": detail[:300],
        "started_at": started,
        "elapsed_seconds": round(time.time() - started, 1),
    }
    send_update(run_id, attempt, "progress", progress)


def materialize_source(source, destination):
    os.makedirs(destination, exist_ok=True)
    if source["type"] == "builtin":
        return
    if source["type"] == "github":
        if "paths" in source:
            return download_files(source, destination)
        env = dict(os.environ, GIT_TERMINAL_PROMPT="0")
        subprocess.run(
            ["git", "clone", "--no-checkout", source["repository"], destination],
            check=True,
            timeout=90,
            env=env,
            capture_output=True,
        )
        subprocess.run(
            ["git", "-C", destination, "checkout", "--detach", source["commit"]],
            check=True,
            timeout=90,
            env=env,
            capture_output=True,
        )
        return
    if source["type"] == "inline":
        for name, content in source["files"].items():
            path = safe_path(name)
            target = os.path.join(destination, *path.parts)
            os.makedirs(os.path.dirname(target), exist_ok=True)
            with open(target, "w", encoding="utf-8") as file:
                file.write(content)
        return
    raise ValueError("Unknown source type")


def execute_job(job):
    run_id = job["run_id"]
    attempt = job["attempt"]
    container = None
    image_id = None
    started = time.time()
    stages = []
    stage_start = time.time()
    stage = "source_preparation"
    result = None
    resources = job["resources"]
    usage = ResourceMetrics(resources["cpu"], resources["memory_mb"])
    try:
        report_progress(run_id, attempt, stage, "Preparing files", stage_start)
        with tempfile.TemporaryDirectory() as temp:
            source_dir = os.path.join(temp, "source")
            materialize_source(job["source"], source_dir)
            stages.append(
                {"name": stage, "duration_seconds": round(time.time() - stage_start, 2)}
            )
            with lock:
                if run_id in cancelled:
                    result = {"status": "cancelled"}
            if result is None:
                stage = "image_setup"
                stage_start = time.time()
                report_progress(
                    run_id, attempt, stage, "Loading verifier image", stage_start
                )
                image = job["verifier"]["image"]
                try:
                    image_id = docker_client.images.get(image).id
                except docker.errors.ImageNotFound:
                    if image.startswith("verification/"):
                        raise ValueError(
                            "Verifier image is not installed on this runner: " + image
                        )
                    image_id = docker_client.images.pull(image).id
                stages.append(
                    {
                        "name": stage,
                        "duration_seconds": round(time.time() - stage_start, 2),
                    }
                )

                stage = "container_setup"
                stage_start = time.time()
                report_progress(
                    run_id, attempt, stage, "Creating isolated container", stage_start
                )
                resources = job["resources"]
                container = docker_client.containers.create(
                    image_id,
                    detach=True,
                    network_disabled=True,
                    mem_limit=str(resources["memory_mb"]) + "m",
                    memswap_limit=str(resources["memory_mb"]) + "m",
                    nano_cpus=int(resources["cpu"] * 1000000000),
                    pids_limit=512,
                    security_opt=["no-new-privileges:true"],
                    cap_drop=["ALL"],
                    labels={"verification.run_id": run_id},
                )
                if job["source"]["type"] != "builtin":
                    archive = directory_archive(source_dir)
                    if archive:
                        container.put_archive("/workspace", archive)
                verifier_job = {
                    "source": job["source"],
                    "verification": job["verification"],
                    "memory_mb": resources["memory_mb"],
                }
                container.put_archive(
                    "/job", file_archive("job.json", json.dumps(verifier_job))
                )
                stages.append(
                    {
                        "name": stage,
                        "duration_seconds": round(time.time() - stage_start, 2),
                    }
                )
                with lock:
                    executions[run_id]["container_id"] = container.id
                container.start()
                usage.started = time.monotonic()
                stage = "verification"
                stage_start = time.time()
                report_progress(run_id, attempt, stage, "Verifier started", stage_start)
                last_progress = None
                last_check = 0
                timed_out = False
                was_cancelled = False
                while True:
                    container.reload()
                    if container.status == "exited":
                        break
                    with lock:
                        was_cancelled = run_id in cancelled
                    if was_cancelled:
                        container.kill()
                        break
                    if time.time() - started > resources["timeout_seconds"]:
                        timed_out = True
                        container.kill()
                        break
                    if time.time() - last_check >= 2:
                        last_check = time.time()
                        try:
                            usage.record(container.stats(stream=False, one_shot=True))
                        except Exception:
                            pass
                        try:
                            progress = json.loads(
                                read_container_file(
                                    container, "/job/progress.json", 20000
                                )
                            )
                            if not isinstance(progress, dict):
                                raise ValueError("Invalid progress")
                            progress["elapsed_seconds"] = round(
                                time.time() - progress.get("started_at", time.time()), 1
                            )
                        except (
                            docker.errors.NotFound,
                            ValueError,
                            json.JSONDecodeError,
                        ):
                            progress = {
                                "stage": "verification",
                                "detail": "Waiting for verifier output",
                                "elapsed_seconds": round(time.time() - stage_start, 1),
                            }
                        progress["resource_usage"] = usage.snapshot()
                        if progress != last_progress:
                            send_update(run_id, attempt, "progress", progress)
                            last_progress = progress
                    time.sleep(1)
                container.reload()
                state = container.attrs.get("State", {})
                is_oom = bool(state.get("OOMKilled"))
                exit_code = state.get("ExitCode")
                stages.append(
                    {
                        "name": stage,
                        "duration_seconds": round(time.time() - stage_start, 2),
                    }
                )
                if was_cancelled:
                    result = {"status": "cancelled"}
                elif timed_out:
                    result = {
                        "status": "timeout",
                        "failure": {
                            "stage": "verification",
                            "kind": "timeout",
                            "message": "Verification exceeded the timeout",
                        },
                    }
                elif is_oom:
                    result = {
                        "status": "resource_exhausted",
                        "failure": {
                            "stage": "verification",
                            "kind": "out_of_memory",
                            "message": "Verifier exceeded its memory limit",
                            "docker_oom_killed": True,
                        },
                    }
                else:
                    try:
                        result = json.loads(
                            read_container_file(container, "/job/result.json", 100000)
                        )
                    except Exception:
                        result = {
                            "status": "tool_error",
                            "failure": {
                                "stage": "verification",
                                "kind": "missing_result",
                                "message": "Verifier did not produce result.json",
                            },
                        }
                try:
                    logs = container.logs(stdout=True, stderr=True).decode(
                        errors="replace"
                    )
                    if logs:
                        result["log_tail"] = logs[-10000:]
                except Exception:
                    pass
    except (
        subprocess.CalledProcessError,
        subprocess.TimeoutExpired,
        ValueError,
    ) as exc:
        result = {
            "status": "invalid_input",
            "failure": {
                "stage": stage,
                "kind": "source_error",
                "message": str(exc)[:500],
            },
        }
    except docker.errors.ImageNotFound:
        result = {
            "status": "tool_error",
            "failure": {
                "stage": stage,
                "kind": "image_error",
                "message": "Image not found",
            },
        }
    except Exception as exc:
        result = {
            "status": "tool_error",
            "failure": {
                "stage": stage,
                "kind": "runner_error",
                "message": str(exc)[:500],
            },
        }
    finally:
        if container:
            try:
                container.remove(force=True)
            except Exception:
                pass
        with lock:
            executions.pop(run_id, None)
            cancelled.discard(run_id)
        if result is None:
            result = {"status": "tool_error", "message": "Unexpected runner error"}
        result["image_id"] = image_id
        result["resource_usage"] = usage.snapshot(include_samples=True)
        result["runner_stages"] = stages
        result["runtime"] = {"duration_seconds": round(time.time() - started, 2)}
        send_update(run_id, attempt, "result", result)


def discover_tests(image):
    try:
        docker_client.images.get(image)
    except docker.errors.ImageNotFound:
        if image.startswith("verification/"):
            raise ValueError("Verifier image is not installed on this runner: " + image)
        docker_client.images.pull(image)
    container = docker_client.containers.create(image, network_disabled=True)
    try:
        stream, stat = container.get_archive("/opt/verifier-tests")
        buffer = io.BytesIO()
        size = 0
        for chunk in stream:
            size += len(chunk)
            if size > 10 * 1024 * 1024:
                raise ValueError("Test archive too large")
            buffer.write(chunk)
        buffer.seek(0)
        tests = {}
        with tarfile.open(fileobj=buffer, mode="r:") as tar:
            for member in tar.getmembers():
                if not member.isfile():
                    continue
                parts = PurePosixPath(member.name).parts
                if "verifier-tests" not in parts:
                    continue
                relative = parts[parts.index("verifier-tests") + 1 :]
                if len(relative) != 2:
                    continue
                if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}", relative[0]):
                    tests.setdefault(relative[0], set()).add(relative[1])
        found = []
        for name, files in sorted(tests.items()):
            entries = sorted(
                f for f in files if f.endswith(".tla") or f.endswith(".qnt")
            )
            if not entries:
                continue
            entry = entries[0]
            language = "quint" if entry.endswith(".qnt") else "tla"
            config = entry[:-4] + ".cfg" if language == "tla" else None
            configs = (
                sorted(f for f in files if f.endswith(".cfg"))
                if language == "tla"
                else []
            )
            found.append(
                {
                    "name": name,
                    "label": name.replace("-", " ").title(),
                    "language": language,
                    "entrypoint": entry,
                    "config": (
                        config if config in files else (configs[0] if configs else None)
                    ),
                    "configs": configs,
                }
            )
        return found
    finally:
        container.remove(force=True)


def preview_builtin_files(image, test, paths):
    if not isinstance(image, str) or not re.fullmatch(
        r"verification/[a-z0-9][a-z0-9._/-]{0,80}:[A-Za-z0-9._-]{1,40}", image
    ):
        raise ValueError("Invalid image")
    if not isinstance(test, str) or not re.fullmatch(
        r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}", test
    ):
        raise ValueError("Invalid built-in test")
    if not isinstance(paths, list) or not 1 <= len(paths) <= 2:
        raise ValueError("Invalid preview files")
    for name in paths:
        if not isinstance(name, str) or not re.fullmatch(
            r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}\.(?:tla|cfg|qnt)", name
        ):
            raise ValueError("Only top-level model and config files may be previewed")
    docker_client.images.get(image)
    container = docker_client.containers.create(
        image,
        network_disabled=True,
        cap_drop=["ALL"],
        security_opt=["no-new-privileges:true"],
    )
    try:
        result = {}
        for name in paths:
            try:
                result[name] = read_container_file(
                    container, "/opt/verifier-tests/" + test + "/" + name, 32768
                )
            except docker.errors.NotFound:
                raise ValueError("Built-in file not found: " + name)
        return result
    finally:
        container.remove(force=True)


@app.post("/internal/verifiers/preview")
async def verifier_preview(request: Request):
    require_runner(request)
    data = await request.json()
    try:
        return {
            "files": preview_builtin_files(
                data.get("image"), data.get("test"), data.get("paths")
            )
        }
    except Exception as exc:
        raise HTTPException(400, str(exc)[:300])


@app.post("/internal/executions", status_code=202)
async def create_execution(request: Request):
    require_runner(request)
    job = await request.json()
    run_id = job.get("run_id")
    resources = job.get("resources", {})
    cpu = int(resources.get("cpu", 0))
    memory = int(resources.get("memory_mb", 0))
    if not run_id or cpu < 1 or memory < 256:
        raise HTTPException(400, "Invalid execution")
    with lock:
        if update_lock.locked():
            raise HTTPException(409, "Runner is updating a verifier")
        if run_id in executions:
            raise HTTPException(409, "Run already active")
        used_cpu = sum(x["cpu"] for x in executions.values())
        used_memory = sum(x["memory"] for x in executions.values())
        if used_cpu + cpu > runner_cpu or used_memory + memory > runner_memory:
            raise HTTPException(409, "Not enough runner resources")
        executions[run_id] = {"cpu": cpu, "memory": memory, "container_id": None}
    threading.Thread(target=execute_job, args=(job,), daemon=True).start()
    return {"accepted": True}


@app.post("/internal/executions/{run_id}/cancel")
def cancel_execution(run_id, request: Request):
    require_runner(request)
    with lock:
        cancelled.add(run_id)
        execution = executions.get(run_id)
    if execution and execution["container_id"]:
        try:
            docker_client.containers.get(execution["container_id"]).kill()
        except Exception:
            pass
    return {"cancel_requested": True}


@app.post("/internal/reset")
def reset_runner(request: Request):
    require_runner(request)
    with lock:
        run_ids = list(executions)
    for run_id in run_ids:
        cancel_execution(run_id, request)
    return {"reset": True, "jobs_stopped": len(run_ids)}


@app.get("/internal/health")
def health(request: Request):
    require_runner(request)
    return {"status": "ok"}


def installed_cli_flags(image, name):
    commands = {
        "apalache": [
            ("check", ["check", "--help"]),
            ("simulate", ["simulate", "--help"]),
        ],
        "tlc": [("modelcheck", ["-jar", "/opt/tla/tla2tools.jar", "-help"])],
        "quint": [
            (mode, [mode, "--help"])
            for mode in ("parse", "typecheck", "test", "run", "verify")
        ],
        "tlaps": [("proof", ["--help"])],
    }
    binaries = {
        "apalache": "/opt/apalache/bin/apalache-mc",
        "tlc": "java",
        "quint": "quint",
        "tlaps": "/opt/tlapm/bin/tlapm",
    }
    if (
        name not in commands
        or not isinstance(image, str)
        or not re.fullmatch(
            r"verification/[a-z0-9][a-z0-9._/-]{0,80}:[A-Za-z0-9._-]{1,40}", image
        )
    ):
        raise ValueError("Unsupported verifier image for CLI inspection")
    docker_client.images.get(image)
    discovered = {}
    for mode, args in commands[name]:
        container = docker_client.containers.create(
            image,
            entrypoint=[binaries[name]],
            command=args,
            network_disabled=True,
            cap_drop=["ALL"],
            security_opt=["no-new-privileges:true"],
            pids_limit=128,
            mem_limit="1536m",
            environment={"JVM_ARGS": "-Xmx768m"},
        )
        try:
            container.start()
            try:
                container.wait(timeout=20)
            except Exception:
                container.kill()
                raise ValueError("CLI inspection timed out")
            output = container.logs(stdout=True, stderr=True).decode(errors="replace")[
                :100000
            ]
            discovered[mode] = sorted(
                set(
                    re.findall(
                        r"(?<![\w-])--[a-z][a-z0-9-]*|(?<![\w-])-[a-zA-Z][a-zA-Z-]*",
                        output,
                    )
                )
            )
        finally:
            container.remove(force=True)
    return discovered


@app.post("/internal/verifiers/flags")
async def verifier_flags(request: Request):
    require_runner(request)
    data = await request.json()
    try:
        return {"flags": installed_cli_flags(data.get("image"), data.get("name"))}
    except Exception as exc:
        raise HTTPException(400, str(exc)[:300])


@app.post("/internal/verifiers/tests")
async def verifier_tests(request: Request):
    require_runner(request)
    data = await request.json()
    image = data.get("image")
    if not isinstance(image, str) or not image:
        raise HTTPException(400, "Image required")
    try:
        return {"tests": discover_tests(image)}
    except Exception as exc:
        raise HTTPException(400, str(exc)[:300])


def smoke_test(name, image):
    job = sample_job(name)
    job["memory_mb"] = min(job["memory_mb"], runner_memory)
    limit = str(job["memory_mb"]) + "m"
    container = docker_client.containers.create(
        image,
        network_disabled=True,
        cap_drop=["ALL"],
        security_opt=["no-new-privileges:true"],
        mem_limit=limit,
        memswap_limit=limit,
        nano_cpus=1000000000,
        pids_limit=512,
    )
    try:
        container.put_archive("/job", file_archive("job.json", json.dumps(job)))
        container.start()
        result = container.wait(timeout=120)
        if result.get("StatusCode") != 0:
            raise ValueError("The built-in test container failed")
        report = json.loads(read_container_file(container, "/job/result.json"))
        if report.get("status") != "succeeded":
            reason = report.get("failure", {}).get("message", report.get("status"))
            raise ValueError(f"Built-in test failed for {name} - {reason}")
    finally:
        container.remove(force=True)


@app.post("/internal/verifiers/install")
def install_verifier(data: dict, request: Request):
    require_runner(request)
    if os.getenv("RUNNER_ALLOW_VERIFIER_UPDATES", "true").lower() != "true":
        raise HTTPException(403, "Verifier updates are disabled on this runner")
    if not update_lock.acquire(blocking=False):
        raise HTTPException(409, "An update is already running")
    try:
        with lock:
            if executions:
                raise HTTPException(409, "Runner is busy. Waiting for an idle runner.")
        image = install_image(docker_client, data, get_platform(), smoke_test)
        return {"image": image}
    except ValueError as exc:
        raise HTTPException(400, str(exc)[:240])
    except (
        OSError,
        subprocess.SubprocessError,
        docker.errors.DockerException,
        requests.RequestException,
    ) as exc:
        print("Verifier update failed:", exc, flush=True)
        raise HTTPException(502, "Build or test failed. Check the runner logs.")
    finally:
        update_lock.release()


def installed_verifier_images():
    try:
        tags = set()
        for image in docker_client.images.list():
            for tag in image.tags:
                if tag.startswith("verification/"):
                    tags.add(tag)
        return sorted(tags)[:200]
    except docker.errors.DockerException:
        return []


def register(stop):
    payload = {
        "id": runner_id,
        "url": runner_url,
        "platform": get_platform(),
        "host_os": os.environ.get("RUNNER_HOST_OS", "linux").lower(),
        "cpu_total": runner_cpu,
        "memory_total_mb": runner_memory,
        "images": installed_verifier_images(),
    }
    while not stop.is_set():
        try:
            response = requests.post(
                controller + "/internal/runners/register",
                json=payload,
                headers=headers(),
                timeout=5,
            )
            if response.status_code == 204:
                return
        except requests.RequestException:
            pass
        stop.wait(2)


def heartbeat_loop(stop):
    register(stop)
    last_inventory = 0
    while not stop.wait(heartbeat_interval):
        try:
            data = {"updating": update_lock.locked()}
            if time.time() - last_inventory > 60:
                data["images"] = installed_verifier_images()
                last_inventory = time.time()
            response = requests.post(
                controller + "/internal/runners/" + runner_id + "/heartbeat",
                json=data,
                headers=headers(),
                timeout=5,
            )
            if response.status_code == 404:
                register(stop)
        except requests.RequestException:
            pass
