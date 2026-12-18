import argparse
import hashlib
import json
import os
import secrets
import subprocess
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

from fastapi.testclient import TestClient
from client import result_file, save_results

ROOT = Path(__file__).resolve().parents[1]
VERSIONS = {
    "tlc": "1.7.4",
    "quint": "0.32.0",
    "apalache": "0.58.3",
    "tlaps": "1.6.0-pre",
}
IMAGES = {name: f"verification/{name}:{version}" for name, version in VERSIONS.items()}


class Receiver(BaseHTTPRequestHandler):
    def do_POST(self):
        if self.headers.get("X-Runner-Key") != os.environ["RUNNER_KEY"]:
            return self.send_error(403)
        if self.path not in ("/a/internal/executions", "/b/internal/executions"):
            return self.send_error(404)
        job = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.server.jobs.append((self.path.split("/")[1], job))
        self.send_response(202)
        self.end_headers()


def sample(tool, bound=None):
    test = {"tlaps": "proof-counter", "apalache": "counter-violation"}.get(
        tool, "counter-safe"
    )
    if tool == "apalache" and bound is None:
        test = "counter-safe"
    folder = ROOT / "verifiers" / tool / "tests" / test
    files = {
        f.name: f.read_text()
        for f in folder.iterdir()
        if f.suffix in (".cfg", ".tla", ".qnt")
    }
    settings = {
        "entrypoint": next(name for name in files if name.endswith((".tla", ".qnt")))
    }
    if tool in ("tlc", "apalache"):
        settings["config"] = next(name for name in files if name.endswith(".cfg"))
    if tool == "quint":
        settings["quint"] = {"mode": "typecheck"}
    if tool == "apalache":
        if bound is None:
            settings["apalache"] = {
                "mode": "inductive",
                "invariant": "CounterInv",
                "property": "WithinBound",
            }
        else:
            settings["apalache"] = {
                "mode": "bounded",
                "length": bound,
                "invariant": "NeverOne",
            }
    return {
        "source": {"type": "inline", "files": files},
        "verifier": {"name": tool, "version": VERSIONS[tool]},
        "verification": settings,
        "resources": {
            "cpu_min": 1,
            "cpu_max": 1,
            "memory_min_mb": 2048,
            "memory_max_mb": 2048,
            "timeout_seconds": 120,
        },
    }


def execute(tool, job, tools):
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp) / "workspace"
        work.mkdir()
        data = Path(tmp) / "job"
        data.mkdir()
        paths = {
            "/workspace": work,
            "/job": data,
            "/opt/tla/tla2tools.jar": tools / "tla2tools.jar",
            "/opt/apalache/bin/apalache-mc": tools / "apalache/bin/apalache-mc",
        }
        for file in (ROOT / "verifiers" / tool).glob("*.py"):
            source = file.read_text()
            for old, new in paths.items():
                source = source.replace(json.dumps(old), json.dumps(str(new)))
            (Path(tmp) / file.name).write_text(source)
        for name, body in job["source"]["files"].items():
            (work / name).write_text(body)
        save_results(
            data / "job.json",
            {
                "source": job["source"],
                "verification": job["verification"],
                "memory_mb": job["resources"]["memory_mb"],
            },
        )
        env = dict(os.environ)
        env["PATH"] = os.pathsep.join(
            [str(tools / "tlapm/bin"), str(tools / "node_modules/.bin"), env["PATH"]]
        )
        env.pop("ADMIN_API_KEY", None)
        env.pop("RUNNER_KEY", None)
        env.pop("FLASK_SECRET_KEY", None)
        subprocess.run(
            [sys.executable, "run.py"], cwd=tmp, check=True, env=env, timeout=120
        )
        result = json.loads((data / "result.json").read_text())
        return json.loads(
            json.dumps(result).replace(tmp, "<work>").replace(str(tools), "<tools>")
        )


def study(server, tools, output):
    import app
    import scheduler

    app.setup_database()
    api = TestClient(app.app, headers={"X-API-Key": app.ADMIN_API_KEY})
    internal = {"X-Runner-Key": app.RUNNER_KEY}
    events = []
    results = {"events": events, "runs": []}

    def post(path, body):
        response = api.post(
            path, json=body, headers=internal if path.startswith("/internal/") else {}
        )
        response.raise_for_status()
        return response.json() if response.content else None

    def register(tool):
        post(
            "/api/v1/admin/verifiers",
            {"name": tool, "version": VERSIONS[tool], "image": IMAGES[tool]},
        )
        events.append({"registered": tool, "version": VERSIONS[tool]})

    def announce(runner, names, heartbeat=False):
        images = [IMAGES[name] for name in names]
        if heartbeat:
            post(f"/internal/runners/{runner}/heartbeat", {"images": images})
        else:
            post(
                "/internal/runners/register",
                {
                    "id": runner,
                    "platform": "linux/amd64",
                    "cpu_total": 1,
                    "memory_total_mb": 4096,
                    "url": f"http://127.0.0.1:{server.server_port}/{runner}",
                    "images": images,
                },
            )
        events.append({"runner": runner, "images": images, "heartbeat": heartbeat})

    def tick():
        with app.Session() as session:
            scheduler.schedule_once(session)

    def finish(batch, tool, expected_runner, expected_status, label):
        tick()
        if len(server.jobs) != 1:
            raise RuntimeError(f"Expected one dispatch for {label}")
        runner, job = server.jobs.pop()
        if (
            runner != expected_runner
            or job["job_id"] != batch["id"]
            or job["verifier"]["image"] != IMAGES[tool]
        ):
            raise RuntimeError("Unexpected assignment")
        result = execute(tool, job, tools)
        post(
            "/internal/runs/" + job["run_id"] + "/result",
            {"runner_id": runner, "attempt": job["attempt"], "result": result},
        )
        report = api.get("/api/v1/jobs/" + batch["id"] + "/report").json()
        run = report["runs"][0]
        passed = run["status"] == expected_status and run["id"] == job["run_id"]
        results["runs"].append(
            {
                "case": label,
                "passed": passed,
                "batch_id": batch["id"],
                "run_id": run["id"],
                "runner_id": runner,
                "verifier": report["verifier"],
                "status": run["status"],
                "result": result,
            }
        )
        events.append(
            {
                "case": label,
                "runner": runner,
                "run_id": run["id"],
                "status": run["status"],
            }
        )
        save_results(output, results)
        if not passed:
            raise RuntimeError(f"Unexpected result in {label}")
        print(label, runner, run["status"], run["id"], flush=True)

    register("tlc")
    announce("a", ["tlc"])
    finish(post("/api/v1/jobs", sample("tlc")), "tlc", "a", "SUCCEEDED", "tlc")
    rejected = api.post("/api/v1/jobs", json=sample("quint"))
    if rejected.status_code != 400 or rejected.json()["detail"] != "Unknown verifier":
        raise RuntimeError("Expected rejection before registration")
    events.append(
        {
            "before_registration": rejected.json()["detail"],
            "http_status": rejected.status_code,
        }
    )
    register("quint")
    batch = post("/api/v1/jobs", sample("quint"))
    tick()
    waiting = api.get("/api/v1/jobs/" + batch["id"] + "/report").json()
    row = waiting["runs"][0]
    results["queued"] = {
        "batch_id": batch["id"],
        "run_id": row["id"],
        "status": row["status"],
        "attempts": row["attempts"],
        "progress": row["progress"],
    }
    save_results(output, results)
    if (
        server.jobs
        or row["status"] != "QUEUED"
        or IMAGES["quint"] not in row["progress"]["detail"]
    ):
        raise RuntimeError("Expected a queued job without its required image")
    events.append(
        {
            "run_id": row["id"],
            "status": row["status"],
            "reason": row["progress"]["detail"],
        }
    )
    announce("b", ["quint"])
    finish(batch, "quint", "b", "SUCCEEDED", "quint")
    register("tlaps")
    register("apalache")
    announce("a", ["tlc", "apalache"], True)
    announce("b", ["quint", "tlaps"], True)
    finish(post("/api/v1/jobs", sample("tlaps")), "tlaps", "b", "SUCCEEDED", "tlaps")
    for bound, status in [(0, "SUCCEEDED"), (1, "VIOLATED")]:
        finish(
            post("/api/v1/jobs", sample("apalache", bound)),
            "apalache",
            "a",
            status,
            f"apalache-{bound}",
        )
    finish(
        post("/api/v1/jobs", sample("apalache")),
        "apalache",
        "a",
        "SUCCEEDED",
        "apalache-inductive",
    )
    api.close()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--tools", required=True, type=Path)
    parser.add_argument("--output")
    args = parser.parse_args()
    tools = args.tools.resolve()
    jar = tools / "tla2tools.jar"
    if (
        hashlib.sha256(jar.read_bytes()).hexdigest()
        != "936a262061c914694dfd669a543be24573c45d5aa0ff20a8b96b23d01e050e88"
    ):
        parser.error("Expected the v1.7.4 TLA+ tools jar")
    for file in (
        "node_modules/.bin/quint",
        "tlapm/bin/tlapm",
        "apalache/bin/apalache-mc",
    ):
        if not os.access(tools / file, os.X_OK):
            parser.error("Missing executable " + file)
    output = result_file("adapters", args.output)
    sys.path.insert(0, str(ROOT / "controller"))
    with tempfile.TemporaryDirectory() as tmp, HTTPServer(
        ("127.0.0.1", 0), Receiver
    ) as server:
        os.environ.update(
            DATABASE_URL="sqlite:///" + tmp + "/study.db",
            ADMIN_API_KEY=secrets.token_hex(),
            RUNNER_KEY=secrets.token_hex(),
            FLASK_SECRET_KEY=secrets.token_hex(),
            no_proxy="127.0.0.1",
            RUNNER_HEARTBEAT_TIMEOUT_SECONDS="300",
        )
        server.jobs = []
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            study(server, tools, output)
        finally:
            server.shutdown()
            worker.join()


if __name__ == "__main__":
    main()
