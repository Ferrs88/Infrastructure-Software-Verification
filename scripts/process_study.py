import argparse
import hashlib
import json
import os
import platform
import secrets
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urlparse
from urllib.request import urlopen

from fastapi.testclient import TestClient
from report_suite import ROOT, HASHES, IMAGES, download_files, run_suite
from client import result_file

JAR_DIGEST = "936a262061c914694dfd669a543be24573c45d5aa0ff20a8b96b23d01e050e88"
JAR_URL = "https://github.com/tlaplus/tlaplus/releases/download/v1.7.4/tla2tools.jar"
MEMORY_PROGRAM = """
from pathlib import Path
import resource, runpy, sys
limit = int(sys.argv[1]) * 1048576
resource.setrlimit(resource.RLIMIT_AS, (limit, limit))
runpy.run_path(sys.argv[2])["allocate"](Path.cwd())
"""


def child(command, directory):
    start = time.monotonic()
    file = directory / "output.log"
    with file.open("wb") as stream:
        process = subprocess.Popen(
            command, cwd=directory, stdout=stream, stderr=subprocess.STDOUT
        )
        _, status, usage = os.wait4(process.pid, 0)
        process.returncode = os.waitstatus_to_exitcode(status)
    wall = round(time.monotonic() - start, 4)
    measured = {
        "observed_cpu_seconds": round(usage.ru_utime + usage.ru_stime, 5),
        "peak_rss_MB": round(usage.ru_maxrss / 1024, 3),
    }
    return process.returncode, file.read_text(), wall, measured


def execute(job, jar, directory):
    import run as tlc

    if job["verifier"]["image"] == IMAGES["tlc"]:
        source = job["source"]
        if source["type"] == "github":
            download_files(source, directory)
        else:
            for name, data in source["files"].items():
                (directory / name).write_text(data, encoding="utf-8")
        model = job["verification"]
        entry = directory / model["entrypoint"]
        for path in entry.parent.iterdir():
            if (
                path.name in HASHES
                and hashlib.sha256(path.read_bytes()).hexdigest() != HASHES[path.name]
            ):
                raise RuntimeError("Unexpected upstream file " + path.name)
        tlc.WORKSPACE = directory
        tlc.apply_parameters(model["parameters"])
        code, log, wall, usage = child(
            [
                "java",
                "-XX:ActiveProcessorCount=2",
                "-XX:+UseParallelGC",
                "-Xmx512m",
                "-jar",
                str(jar),
                "-workers",
                "1",
                "-config",
                Path(model["config"]).name,
                entry.name,
            ],
            entry.parent,
        )
        result = tlc.parse_result(log, code)
    else:
        limit = job["resources"]["memory_mb"]
        program = ROOT / "verifiers/memory-experiment/run.py"
        code, log, wall, usage = child(
            [sys.executable, "-I", "-c", MEMORY_PROGRAM, str(limit), str(program)],
            directory,
        )
        if code and "MemoryError" in log:
            progress = json.loads((directory / "progress.json").read_text())
            result = {
                "status": "resource_exhausted",
                "failure": {
                    "kind": "out_of_memory",
                    "mechanism": "RLIMIT_AS",
                    "message": "MemoryError in allocation process",
                    "exit_code": code,
                    "last_progress_MB": progress["allocated_MB"],
                    "error": log.strip().splitlines()[-1],
                },
            }
        elif code:
            raise RuntimeError(log)
        else:
            result = json.loads((directory / "result.json").read_text())
    result.update(runtime={"duration_seconds": wall}, resource_usage=usage)
    return result


class ProcessStudy:
    def __init__(self, jar):
        import app
        import scheduler

        self.jar = jar
        self.pending = []
        app.setup_database()
        self.api = TestClient(app.app)
        self.header = {"X-Runner-Key": app.RUNNER_KEY}
        self.admin = {"X-API-Key": app.ADMIN_API_KEY}
        scheduler.requests = SimpleNamespace(
            post=self.dispatch, RequestException=RuntimeError
        )
        for name, capacity in [("runner-small", 256), ("runner-large", 2048)]:
            data = {
                "id": name,
                "url": "http://" + name,
                "memory_total_mb": capacity,
                "cpu_total": 1,
                "images": list(IMAGES.values()),
                "platform": (
                    "linux/amd64" if platform.machine() == "x86_64" else "linux/arm64"
                ),
            }
            self.api.post(
                "/internal/runners/register", headers=self.header, json=data
            ).raise_for_status()

    def dispatch(self, url, json, headers, timeout):
        self.pending.append((urlparse(url).hostname, json))
        return SimpleNamespace(status_code=202, raise_for_status=lambda: None)

    def request(self, path, data=None):
        response = self.api.request(
            "POST" if data else "GET", path, headers=self.admin, json=data
        )
        if response.status_code >= 400:
            raise RuntimeError(response.text)
        return response.json()

    def submit(self, payload):
        return self.request("/api/v1/jobs", payload)

    def wait(self, batch, timeout, interval):
        import app
        import scheduler

        for _ in range(3):
            with app.Session() as db:
                scheduler.schedule_once(db)
            if len(self.pending) != 1:
                raise RuntimeError("Expected one dispatch")
            runner, job = self.pending.pop()
            with tempfile.TemporaryDirectory() as d:
                result = execute(job, self.jar, Path(d))
            callback = {
                "runner_id": runner,
                "attempt": job["attempt"],
                "result": result,
            }
            path = "/internal/runs/" + job["run_id"] + "/result"
            self.api.post(path, headers=self.header, json=callback).raise_for_status()
            report = self.request("/api/v1/jobs/" + batch + "/report")
            if report["complete"]:
                return report
        raise TimeoutError(batch)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--output")
    parser.add_argument("--jar", type=Path)
    parser.add_argument("--repeat", type=int, choices=range(1, 11), default=3)
    args = parser.parse_args()
    if sys.platform != "linux":
        parser.error(
            "The process study uses Linux resource accounting. Run scripts/report.py for the Docker experiment."
        )
    sys.path[:0] = [str(ROOT / "controller"), str(ROOT / "verifiers/tlc")]
    with tempfile.TemporaryDirectory() as d:
        os.environ.update(
            DATABASE_URL="sqlite:///" + d + "/study.db",
            ADMIN_API_KEY=secrets.token_hex(),
            RUNNER_KEY=secrets.token_hex(),
            FLASK_SECRET_KEY=secrets.token_hex(),
            SCHEDULER_PLACEMENT="best_fit",
            RUNNER_HEARTBEAT_TIMEOUT_SECONDS="3600",
            MAX_MEMORY_ATTEMPTS="2",
        )
        jar = args.jar.resolve() if args.jar else Path(d) / "tla2tools.jar"
        if not args.jar:
            with urlopen(JAR_URL, timeout=60) as response:
                jar.write_bytes(response.read())
        if hashlib.sha256(jar.read_bytes()).hexdigest() != JAR_DIGEST:
            raise RuntimeError("Expected the v1.7.4 jar")
        output = result_file("process", args.output)
        environment = {
            "platform": platform.platform(),
            "python": platform.python_version(),
            "java": subprocess.check_output(
                ["java", "-version"], stderr=subprocess.STDOUT, text=True
            ),
            "jar": JAR_URL,
            "sha256": JAR_DIGEST,
            "dispatch": "FastAPI TestClient and synchronous scheduler ticks",
            "memory_control": "Linux RLIMIT_AS, Python allocation workload only",
            "tlc_heap_MB": 512,
        }
        run_suite(
            ProcessStudy(jar),
            output,
            args.repeat,
            docker=False,
            environment=environment,
        )


if __name__ == "__main__":
    main()
