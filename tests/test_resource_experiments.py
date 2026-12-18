import importlib
import importlib.util
import json
import sys
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace

from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "controller"))


def test_resource_samples_are_measured_and_bounded():
    spec = importlib.util.spec_from_file_location(
        "runner_resource_metrics", ROOT / "runner/resource_metrics.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    usage = module.ResourceMetrics(2, 512)
    assert usage.snapshot()["sampled_peak_memory_MB"] is None
    usage.record(
        {
            "memory_stats": {"usage": 320 * 1048576},
            "cpu_stats": {"cpu_usage": {"total_usage": 1000000000}},
        },
        1,
    )
    usage.record(
        {
            "memory_stats": {"usage": 100 * 1048576},
            "cpu_stats": {"cpu_usage": {"total_usage": 3000000000}},
        },
        3,
    )
    assert usage.snapshot()["latest"]["cpu_cores"] == 1
    assert usage.snapshot()["observed_cpu_seconds"] == 3
    assert usage.snapshot()["sampled_peak_memory_MB"] == 320
    for i in range(150):
        usage.record({"memory_stats": {"usage": 1048576}}, 4 + i)
    assert len(usage.snapshot(True)["samples"]) == 120
    assert usage.snapshot()["sample_count"] == 152
    assert usage.snapshot()["sampled_peak_memory_MB"] == 320


def test_metrics_keep_missing_data_distinct_from_zero():
    from metrics import run_metrics, summarize_metrics
    from datetime import datetime, timezone

    now = datetime.now(timezone.utc)
    run = SimpleNamespace(
        status="SUCCEEDED",
        created_at=now - timedelta(seconds=10),
        started_at=now - timedelta(seconds=8),
        finished_at=now,
        attempts=[
            {
                "duration_seconds": 8,
                "status": "SUCCEEDED",
                "resource_usage": {
                    "observed_cpu_seconds": 0,
                    "sampled_peak_memory_MB": None,
                    "sample_count": 1,
                },
            }
        ],
    )
    metrics = run_metrics(run)
    assert metrics["queue_seconds"] == 2
    assert metrics["turnaround_seconds"] == 10
    assert metrics["observed_cpu_seconds"] == 0
    assert metrics["sampled_peak_memory_MB"] is None
    assert summarize_metrics([run])["p95_turnaround_seconds"] == 10


def test_memory_retry_from_callback_to_alternate_runner(tmp_path, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "sqlite:///" + str(tmp_path / "unused.db"))
    monkeypatch.setenv("ADMIN_API_KEY", "test-admin-key")
    monkeypatch.setenv("RUNNER_KEY", "test-runner-key")
    monkeypatch.setenv("FLASK_SECRET_KEY", "local-test-session-secret")
    app = importlib.import_module("app")
    scheduler = importlib.import_module("scheduler")
    engine = create_engine("sqlite:///" + str(tmp_path / "experiment.db"))
    app.Base.metadata.create_all(engine)
    session = sessionmaker(bind=engine, expire_on_commit=False)
    monkeypatch.setattr(app, "Session", session)
    monkeypatch.setattr(app, "ADMIN_API_KEY", "test-admin-key")
    monkeypatch.setattr(app, "RUNNER_KEY", "test-runner-key")
    monkeypatch.setattr(app, "MAX_ATTEMPTS", 3)
    db = session()
    db.add(
        app.User(
            id="admin",
            name="admin",
            api_key_hash=app.hash_key("test-admin-key"),
            role="admin",
            active=True,
        )
    )
    db.add(
        app.User(
            id="user",
            name="user",
            api_key_hash=app.hash_key("test-user-key"),
            role="user",
            active=True,
        )
    )
    for name, memory in [("runner-a", 512), ("runner-b", 1024)]:
        db.add(
            app.Runner(
                id=name,
                url="http://" + name + ":8001",
                platform="linux/amd64",
                host_os="linux",
                cpu_total=1,
                memory_total_mb=memory,
                drained=False,
                last_seen=app.now(),
                images=["verification/memory-experiment:dev"],
            )
        )
    db.commit()
    db.close()
    client = TestClient(app.app)
    headers = {"X-API-Key": "test-admin-key"}
    internal = {"X-Runner-Key": "test-runner-key"}
    assert (
        client.post(
            "/api/v1/admin/verifiers",
            headers=headers,
            json={
                "name": "memory-experiment",
                "version": "dev",
                "image": "verification/memory-experiment:dev",
                "max_cpu": 1,
                "max_memory_mb": 1024,
                "max_timeout_seconds": 120,
            },
        ).status_code
        == 200
    )
    payload = json.loads((ROOT / "examples/memory-retry.json").read_text())
    assert (
        client.post(
            "/api/v1/jobs", headers={"X-API-Key": "test-user-key"}, json=payload
        ).status_code
        == 403
    )
    job = client.post("/api/v1/jobs", headers=headers, json=payload)
    assert job.status_code == 201, job.text
    batch = job.json()["id"]
    run_id = job.json()["runs"][0]["id"]
    db = session()
    dispatches = []

    def accept(url, json, headers, timeout):
        dispatches.append((url, json["resources"]["memory_mb"]))
        return SimpleNamespace(status_code=202, raise_for_status=lambda: None)

    monkeypatch.setattr(scheduler.requests, "post", accept)
    scheduler.schedule_once(db)
    run = db.get(app.JobRun, run_id)
    first = run.runner_id
    assert first == "runner-b"
    db.close()
    fail = {
        "attempt": 1,
        "runner_id": first,
        "result": {
            "status": "resource_exhausted",
            "failure": {"kind": "out_of_memory"},
            "runtime": {"duration_seconds": 2},
            "resource_usage": {
                "sample_count": 1,
                "sampled_peak_memory_MB": 250,
                "observed_cpu_seconds": 1,
            },
        },
    }
    assert (
        client.post(
            f"/internal/runs/{run_id}/result", headers=internal, json=fail
        ).status_code
        == 204
    )
    db = session()
    run = db.get(app.JobRun, run_id)
    assert run.status == "QUEUED"
    assert run.memory_requested_mb == 512
    scheduler.schedule_once(db)
    db.refresh(run)
    assert run.attempt == 2
    assert run.runner_id == "runner-a"
    db.close()
    success = {
        "attempt": 2,
        "runner_id": "runner-a",
        "result": {
            "status": "succeeded",
            "runtime": {"duration_seconds": 4},
            "resource_usage": {
                "sample_count": 2,
                "sampled_peak_memory_MB": 340,
                "observed_cpu_seconds": 2,
            },
        },
    }
    assert (
        client.post(
            f"/internal/runs/{run_id}/result", headers=internal, json=success
        ).status_code
        == 204
    )
    report = client.get(f"/api/v1/jobs/{batch}/report", headers=headers).json()
    assert report["conclusion"] == "success"
    assert report["performance"]["oom_attempts"] == 1
    assert report["runs"][0]["performance"]["attempt_runtime_seconds"] == 6
    assert report["runs"][0]["performance"]["observed_cpu_seconds"] == 3
    assert (
        report["runs"][0]["attempts"][0]["resource_usage"]["sampled_peak_memory_MB"]
        == 250
    )
    assert dispatches == [
        ("http://runner-b:8001/internal/executions", 256),
        ("http://runner-a:8001/internal/executions", 512),
    ]
    metrics = client.get("/api/v1/metrics", headers=headers).json()
    assert metrics["summary"]["retried_runs"] == 1
    assert metrics["summary"]["largest_sampled_peak_memory_MB"] == 340
    own = client.get("/api/v1/metrics", headers={"X-API-Key": "test-user-key"}).json()
    assert own["summary"]["runs"] == 0
    assert client.get("/api/v1/metrics?hours=0", headers=headers).status_code == 400
    assert client.get("/api/v1/metrics").status_code == 401
    assert "/api/v1/metrics" in client.get("/openapi.json").json()["paths"]


def test_concurrent_accounts_submit_independent_batches(tmp_path, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor

    monkeypatch.setenv("DATABASE_URL", "sqlite:///" + str(tmp_path / "unused.db"))
    monkeypatch.setenv("ADMIN_API_KEY", "test-admin-key")
    monkeypatch.setenv("RUNNER_KEY", "test-runner-key")
    monkeypatch.setenv("FLASK_SECRET_KEY", "local-test-session-secret")
    app = importlib.import_module("app")
    engine = create_engine("sqlite:///" + str(tmp_path / "users.db"))
    app.Base.metadata.create_all(engine)
    session = sessionmaker(bind=engine, expire_on_commit=False)
    monkeypatch.setattr(app, "Session", session)
    db = session()
    db.add(
        app.User(
            id="admin",
            name="admin",
            api_key_hash=app.hash_key("test-admin-key"),
            role="admin",
            active=True,
        )
    )
    db.commit()
    db.close()
    client = TestClient(app.app)
    admin = {"X-API-Key": "test-admin-key"}
    assert (
        client.post(
            "/api/v1/admin/verifiers",
            headers=admin,
            json={"name": "tlc", "version": "dev", "image": "verification/tlc:dev"},
        ).status_code
        == 200
    )
    accounts = []
    for index in range(5):
        response = client.post(
            "/api/v1/admin/users",
            headers=admin,
            json={"name": f"load-{index}", "role": "user", "duration_hours": 24},
        )
        assert response.status_code == 201
        accounts.append(response.json())
    payload = json.loads((ROOT / "examples/load-test.json").read_text())

    def submit(account):
        headers = {"X-API-Key": account["api_key"]}
        batches = []
        for _ in range(2):
            result = client.post("/api/v1/jobs", headers=headers, json=payload)
            assert result.status_code == 201, result.text
            batches.append(result.json()["id"])
        return batches

    with ThreadPoolExecutor(max_workers=5) as pool:
        batches = list(pool.map(submit, accounts))
    assert len({batch for group in batches for batch in group}) == 10
    assert client.get("/api/v1/metrics", headers=admin).json()["summary"]["runs"] == 10
    assert (
        client.get("/api/v1/metrics", headers=admin).json()["summary"][
            "submitting_accounts"
        ]
        == 5
    )
    first = {"X-API-Key": accounts[0]["api_key"]}
    assert client.get("/api/v1/metrics", headers=first).json()["summary"]["runs"] == 2
    assert client.get(
        f"/api/v1/jobs/{batches[1][0]}/report", headers=first
    ).status_code in (403, 404)
