import importlib
import sys
from datetime import timedelta
from pathlib import Path

from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "controller"))


def test_access_expiry_revoke_ci_report_and_flag_policy(tmp_path, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "sqlite:///" + str(tmp_path / "platform.db"))
    monkeypatch.setenv("ADMIN_API_KEY", "test-admin-key")
    monkeypatch.setenv("RUNNER_KEY", "test-runner-key")
    monkeypatch.setenv("FLASK_SECRET_KEY", "local-test-session-secret")

    server = importlib.import_module("app")
    server.setup_database()
    client = TestClient(server.app)
    headers = {"X-API-Key": "test-admin-key"}
    created = client.post(
        "/api/v1/admin/users",
        headers=headers,
        json={"name": "ci-account", "role": "user", "duration_hours": 24},
    )
    assert created.status_code == 201
    user = created.json()
    user_headers = {"X-API-Key": user["api_key"]}
    assert client.get("/api/v1/me", headers=user_headers).json()["id"] == user["id"]
    assert "api_key" not in client.get("/api/v1/admin/users", headers=headers).json()[1]

    verifier = client.post(
        "/api/v1/admin/verifiers",
        headers=headers,
        json={
            "name": "tlc",
            "version": "dev",
            "image": "verification/tlc:dev",
            "platforms": ["linux/arm64", "linux/amd64", "linux/arm64"],
            "max_cpu": 4,
            "max_memory_mb": 8192,
            "max_timeout_seconds": 300,
        },
    )
    assert verifier.status_code == 200
    registered = client.get("/api/v1/verifiers", headers=headers).json()
    assert next(v for v in registered if v["name"] == "tlc")["platforms"] == [
        "linux/arm64",
        "linux/amd64",
    ]
    job = client.post(
        "/api/v1/jobs",
        headers=user_headers,
        json={
            "source": {"type": "builtin", "name": "counter-safe"},
            "verifier": {"name": "tlc", "version": "dev"},
            "verification": {
                "name": "CI test",
                "entrypoint": "Counter.tla",
                "configs": ["Counter.cfg"],
            },
            "resources": {
                "cpu_min": 1,
                "cpu_max": 1,
                "memory_min_mb": 512,
                "memory_max_mb": 4096,
                "timeout_seconds": 120,
            },
        },
    )
    assert job.status_code == 201, job.text
    batch_id = job.json()["id"]
    run_id = job.json()["runs"][0]["id"]
    report_url = f"/api/v1/jobs/{batch_id}/report"
    report = client.get(report_url, headers=user_headers).json()
    assert report["conclusion"] == "pending"
    assert report["batch_id"] == batch_id
    assert report["runs"][0]["id"] == run_id

    db = server.Session()
    run = db.get(server.JobRun, run_id)
    run.status = "SUCCEEDED"
    run.result = {"status": "succeeded", "metrics": {"states_generated": 5}}
    db.commit()
    db.close()
    report = client.get(report_url, headers=user_headers).json()
    assert report["conclusion"] == "success"
    assert report["runs"][0]["metrics"]["states_generated"] == 5

    db = server.Session()
    runner = server.Runner(
        id="win-docker-runner",
        url="http://127.0.0.1:8001",
        platform="linux/amd64",
        host_os="windows",
        images=[],
        cpu_total=4,
        memory_total_mb=8192,
        drained=False,
        last_seen=server.now(),
    )
    db.add(runner)
    db.commit()
    from scheduler import waiting_reason

    verifier_row = (
        db.query(server.Verifier).filter_by(name="tlc", version="dev").first()
    )
    job_row = db.get(server.Job, batch_id)
    run_row = db.get(server.JobRun, run_id)
    assert "has image" in waiting_reason(
        db, verifier_row, job_row, run_row, server.now() - timedelta(seconds=30)
    )
    runner.images = ["verification/tlc:dev"]
    db.commit()
    assert (
        waiting_reason(
            db, verifier_row, job_row, run_row, server.now() - timedelta(seconds=30)
        )
        == "Waiting for scheduler"
    )
    db.close()
    assert (
        client.get("/api/v1/runners", headers=headers).json()[0]["host_os"] == "windows"
    )

    expiry = client.patch(
        f"/api/v1/admin/users/{user['id']}",
        headers=headers,
        json={"duration_hours": 48},
    )
    assert expiry.status_code == 200
    assert expiry.json()["access_valid"]

    db = server.Session()
    server_user = db.get(server.User, user["id"])
    server_user.expires_at = server.now() - timedelta(hours=1)
    db.commit()
    db.close()
    assert client.get("/api/v1/me", headers=user_headers).status_code == 401
    assert (
        client.patch(
            f"/api/v1/admin/users/{user['id']}",
            headers=headers,
            json={"duration_hours": 24},
        ).status_code
        == 200
    )
    revoke = client.post(f"/api/v1/admin/users/{user['id']}/revoke", headers=headers)
    assert revoke.status_code == 200
    assert client.get("/api/v1/me", headers=user_headers).status_code == 401
    assert client.get(report_url, headers=headers).status_code == 200
    assert (
        client.post(
            f"/api/v1/admin/users/{user['id']}/rotate-key", headers=headers
        ).status_code
        == 400
    )
    admin_id = client.get("/api/v1/me", headers=headers).json()["id"]
    assert (
        client.post(
            f"/api/v1/admin/users/{admin_id}/revoke", headers=headers
        ).status_code
        == 400
    )

    from commands import match_available_flags

    found = match_available_flags(
        "quint",
        {"run": ["--max-steps", "--backend"], "verify": ["--backend"], "test": []},
    )
    names = {x["name"]: x["modes"] for x in found}
    assert names["--max-steps"] == ["run"]
    assert names["--backend"] == ["verify"]
    assert "--init" not in names
    assert client.get("/docs").status_code == 200
    assert "/api/v1/jobs/{job_id}/report" in client.get("/openapi.json").json()["paths"]

    preview = client.post(
        "/api/v1/config/inspect",
        headers=headers,
        json={
            "source": {
                "type": "inline",
                "files": {
                    "Counter.tla": "---- MODULE Counter ----\nVARIABLE x\nInit == x = 0\nNext == x' = x\nSafe == x = 0\nSpec == Init /\\ [][Next]_<<x>>\n====",
                    "Counter.cfg": "SPECIFICATION Spec\nINVARIANT Safe\n",
                },
            },
            "verifier": {"name": "tlc", "version": "dev"},
            "verification": {"entrypoint": "Counter.tla", "config": "Counter.cfg"},
        },
    )
    assert preview.status_code == 200, preview.text
    assert preview.json()["config"]["text"].startswith("SPECIFICATION")
    assert preview.json()["validated_by_verifier"] is False

    db = server.Session()
    runner = db.get(server.Runner, "win-docker-runner")
    runner.images = ["verification/tlc:dev", "verification/tlc:2.0"]
    db.commit()
    db.close()
    upgrade = client.post(
        "/api/v1/admin/verifiers/" + verifier.json()["id"] + "/upgrade",
        headers=headers,
        json={"version": "2.0", "image": "verification/tlc:2.0"},
    )
    assert upgrade.status_code == 201, upgrade.text
    assert upgrade.json()["version"] == "2.0"
    assert (
        client.post(
            "/api/v1/admin/verifiers/" + verifier.json()["id"] + "/upgrade",
            headers=headers,
            json={"version": "2.0", "image": "verification/tlc:2.0"},
        ).status_code
        == 409
    )
    assert (
        client.get("/api/v1/jobs/" + batch_id, headers=headers).json()["verifier"][
            "version"
        ]
        == "dev"
    )
    assert (
        client.get("/api/v1/verifier-options?name=tlc", headers=headers).status_code
        == 200
    )
