import json
import sys
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "controller"), str(ROOT / "scripts")]
from report_suite import IMAGES, check_run, github_job, memory_job, recovery_job
from github_files import download_files
from reporting import retry_events


@pytest.fixture
def lab(tmp_path, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "sqlite:///" + str(tmp_path / "test.db"))
    monkeypatch.setenv("ADMIN_API_KEY", "test-key")
    monkeypatch.setenv("RUNNER_KEY", "runner-key")
    monkeypatch.setenv("FLASK_SECRET_KEY", "test-secret")
    import app

    engine = create_engine("sqlite:///" + str(tmp_path / "jobs.db"))
    app.Base.metadata.create_all(engine)
    sessions = sessionmaker(bind=engine, expire_on_commit=False)
    monkeypatch.setattr(app, "Session", sessions)
    with sessions() as db:
        db.add(
            app.User(
                id="admin",
                name="admin",
                api_key_hash=app.hash_key("test-key"),
                role="admin",
            )
        )
        for name, MB in [("runner-small", 256), ("runner-large", 2048)]:
            db.add(
                app.Runner(
                    id=name,
                    url="http://" + name,
                    platform="linux/arm64",
                    cpu_total=1,
                    memory_total_mb=MB,
                    last_seen=app.now(),
                    images=list(IMAGES.values()),
                )
            )
        db.commit()
    client = TestClient(app.app, headers={"X-API-Key": "test-key"})
    for name, image in IMAGES.items():
        client.post(
            "/api/v1/admin/verifiers",
            json={"name": name, "image": image, "version": image.split(":")[1]},
        ).raise_for_status()
    return client, app


def test_report_github_job_and_preview(lab, monkeypatch):
    client, app = lab
    payload = github_job()
    preview = Mock(
        return_value={
            payload["verification"]["entrypoint"]: "TPTypeOK == TRUE\nTPSpec == TRUE",
            payload["verification"][
                "config"
            ]: "SPECIFICATION TPSpec\nINVARIANT TPTypeOK",
        }
    )
    monkeypatch.setattr(app, "github_preview", preview)
    review = client.post("/api/v1/config/inspect", json=payload)
    assert (
        review.status_code == 200 and review.json()["checks"][0]["name"] == "TPTypeOK"
    )
    batch = client.post("/api/v1/jobs", json=payload).json()["id"]
    report = client.get("/api/v1/jobs/" + batch + "/report").json()
    links = report["runs"][0]["source_links"]
    assert links["folder"].endswith(
        "/tree/" + payload["source"]["commit"] + "/specifications/transaction_commit"
    )
    assert links["model"].endswith("/TwoPhase.tla") and links["config"].endswith(
        "/TwoPhase.cfg"
    )
    assert report["source"]["paths"] == payload["source"]["paths"]
    payload["source"]["paths"].pop(0)
    for endpoint in ("/api/v1/jobs", "/api/v1/config/inspect"):
        assert client.post(endpoint, json=payload).status_code == 400
    preview.assert_called_once()


@pytest.mark.parametrize(
    "change",
    [
        {"commit": "main"},
        {"repository": "https://github.com.evil.test/owner/repo"},
        {"paths": ["../model.tla"]},
        {"paths": ["/root.tla"]},
        {"paths": ["model.sh"]},
        {"paths": []},
        {"paths": ["m.tla", "m.tla"]},
    ],
)
def test_invalid_github_inputs(lab, change):
    client, app = lab
    data = github_job()
    data["source"].update(change)
    assert client.post("/api/v1/jobs", json=data).status_code == 400


def test_download_limited_files(tmp_path, monkeypatch):
    opener = Mock()
    opener.open.side_effect = [BytesIO(b"test"), BytesIO(b"config"), BytesIO(b"module")]
    monkeypatch.setattr("github_files.build_opener", lambda *args: opener)
    source = github_job()["source"]
    download_files(source, tmp_path)
    assert [p.args[0] for p in opener.open.call_args_list] == [
        f"https://raw.githubusercontent.com/tlaplus/Examples/{source['commit']}/{name}"
        for name in source["paths"]
    ]
    assert (tmp_path / source["paths"][2]).read_text() == "module"
    opener.open.side_effect = [BytesIO(b"a" * 1048576), BytesIO(b"b")]
    with pytest.raises(ValueError, match="exceed"):
        download_files(source, tmp_path / "large")


def test_recovery_configs_and_fault_switch():
    modules = {"TwoPhase.tla": "", "TCommit.tla": ""}
    safe = recovery_job(modules, 6, 0)
    assert "r5, r6}" in safe["source"]["files"]["Recovery.cfg"]
    assert "INVARIANT Agreement" in safe["source"]["files"]["Recovery.cfg"]
    assert recovery_job(modules, 3, 1)["verification"]["parameter_sets"] == [
        {"LoseDecision": 1}
    ]
    assert safe["verification"]["parameter_sets"] == [{"LoseDecision": 0}]


def test_report_dispatch_and_evidence(lab, monkeypatch, capsys):
    import scheduler

    client, app = lab
    monkeypatch.setattr(scheduler, "BEST_FIT", True)
    monkeypatch.setattr(
        scheduler.requests, "post", Mock(return_value=Mock(status_code=202))
    )
    job = client.post("/api/v1/jobs", json=memory_job(False)).json()
    run = job["runs"][0]["id"]
    failure = {
        "status": "resource_exhausted",
        "failure": {"kind": "out_of_memory", "docker_oom_killed": True},
    }
    success = {"status": "succeeded", "metrics": {"allocated_MB": 320}}
    for n, runner, result in [
        (1, "runner-small", failure),
        (2, "runner-large", success),
    ]:
        with app.Session() as db:
            scheduler.schedule_once(db)
            assert db.get(app.JobRun, run).runner_id == runner
        body = {"runner_id": runner, "attempt": n, "result": result}
        headers = {"X-Runner-Key": app.RUNNER_KEY}
        response = client.post(
            f"/internal/runs/{run}/result", json=body, headers=headers
        )
        assert response.status_code == 204
    events = [
        json.loads(line)
        for line in capsys.readouterr().out.splitlines()
        if line.startswith("{")
    ]
    assert [e["event"] for e in events] == [
        "memory_exhausted",
        "retry_accepted",
        "memory_retry",
    ]
    base = "/api/v1/jobs/" + job["id"]
    evidence = client.get(base + "/report").json()["runs"][0]
    assert check_run("retry", evidence, True)
    assert evidence["retry_events"] == [events[-1]]
    assert client.get(base + "/runs/" + run).json()["retry_events"] == [events[-1]]
    evidence["retry_events"][0]["docker_oom_killed"] = None
    assert not check_run("retry", evidence, True)


def test_retry_keeps_same_runner_and_unknown_history_distinct():
    attempts = [
        {"runner_id": "one", "status": "RESOURCE_EXHAUSTED"},
        {"runner_id": "one", "status": "SUCCEEDED"},
    ]
    run = SimpleNamespace(id="run", job_id="job", attempts=attempts)
    assert retry_events(run)[0]["runner_changed"] is False
    attempts[0].pop("runner_id")
    assert retry_events(run)[0]["runner_changed"] is None
    attempts[0]["status"] = "FAILED"
    assert retry_events(run) == []


def test_report_uses_one_json_file(tmp_path, monkeypatch):
    import report_suite
    from client import result_file

    monkeypatch.setattr(
        report_suite, "fetch_modules", lambda: {"TwoPhase.tla": "", "TCommit.tla": ""}
    )
    client = Mock()
    client.submit.return_value = {"id": "batch"}
    run = {
        "id": "run",
        "status": "SUCCEEDED",
        "parameters": {},
        "attempts": [],
        "retry_events": [],
        "metrics": {"distinct_states": 288, "states_left": 0},
        "performance": {},
    }
    first = {"runs": [run], "verifier": {"name": "tlc"}}
    client.wait.side_effect = [first, TimeoutError()]
    pending = dict(run, id="pending", status="QUEUED", progress={"stage": "waiting"})
    client.request.side_effect = [
        None,
        None,
        [],
        {"runs": [pending], "verifier": first["verifier"]},
    ]
    path = result_file("report", tmp_path / "results.json")
    with pytest.raises(RuntimeError, match="Timed out"):
        report_suite.run_suite(client, path, 1)
    assert list(tmp_path.iterdir()) == [path]
    results = json.loads(path.read_text())
    assert results["summary"] == {
        "total": 8,
        "passed": 1,
        "failed": 1,
        "complete": False,
    }
    assert results["runs"][0]["metrics"]["distinct_states"] == 288
    assert results["runs"][1]["timed_out"]
    with pytest.raises(ValueError):
        result_file("report", path)


def test_load_results_exclude_account_keys(tmp_path, monkeypatch):
    import load_test

    path = tmp_path / "load.json"
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "load_test.py",
            "--users",
            "1",
            "--jobs-per-user",
            "1",
            "--job",
            str(ROOT / "examples/load-test.json"),
            "--output",
            str(path),
        ],
    )
    admin = Mock()
    account = {"id": "a", "name": "test", "api_key": "private-key"}
    admin.request.side_effect = [account, {}, {}, None]
    monkeypatch.setattr(load_test, "client_from_env", Mock(return_value=admin))
    client = Mock()
    client.submit.return_value = {"id": "batch"}
    client.wait.return_value = {"conclusion": "success", "runs": [{"id": "run"}]}
    monkeypatch.setattr(load_test, "Client", Mock(return_value=client))
    assert load_test.main() == 0
    assert list(tmp_path.iterdir()) == [path]
    assert "private-key" not in path.read_text()
    assert json.loads(path.read_text())["batches"][0]["runs"][0]["id"] == "run"
    admin.request.assert_called_with("/api/v1/admin/users/a/revoke", method="POST")


def test_metrics_share_one_file(tmp_path, monkeypatch):
    import collect_metrics

    path = tmp_path / "samples.json"
    monkeypatch.setattr(
        sys, "argv", ["collect_metrics.py", "--duration", "1", "--output", str(path)]
    )
    monkeypatch.setenv("VERIFY_ADMIN_KEY", "private-key")
    api = Mock()
    api.request.return_value = {"active": 2}
    monkeypatch.setattr(collect_metrics, "client_from_env", Mock(return_value=api))
    monkeypatch.setattr(
        collect_metrics, "container_stats", lambda compose: [{"memory_MB": 12}]
    )
    collect_metrics.main()
    assert list(tmp_path.iterdir()) == [path]
    sample = json.loads(path.read_text())[0]
    assert sample["platform"]["active"] == 2
    assert sample["containers"][0]["memory_MB"] == 12
