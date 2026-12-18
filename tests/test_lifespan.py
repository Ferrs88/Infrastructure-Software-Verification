import importlib
import importlib.util
import sys
import threading
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import docker
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "controller"), str(ROOT / "runner")]


def load_controller(monkeypatch, tmp_path):
    monkeypatch.setenv("DATABASE_URL", "sqlite:///" + str(tmp_path / "db.sqlite"))
    monkeypatch.setenv("ADMIN_API_KEY", "test-key")
    monkeypatch.setenv("RUNNER_KEY", "test-runner")
    monkeypatch.setenv("FLASK_SECRET_KEY", "test-session")
    return importlib.import_module("app")


def test_controller_starts_and_stops_workers(monkeypatch, tmp_path):
    app = load_controller(monkeypatch, tmp_path)
    started = threading.Event()
    ready = [threading.Event(), threading.Event()]
    ended = [threading.Event(), threading.Event()]

    def worker(index):
        def loop(stop):
            if started.is_set():
                ready[index].set()
            if stop.wait(5):
                ended[index].set()

        return loop

    monkeypatch.setattr(app, "setup_database", started.set)
    monkeypatch.setattr(app, "schedule_loop", worker(0))
    monkeypatch.setattr(app, "update_loop", worker(1))
    with TestClient(app.app) as client:
        assert all(event.wait(2) for event in ready)
        assert client.get("/login").status_code == 200
        assert not any(event.is_set() for event in ended)
    assert all(event.is_set() for event in ended)


def test_runner_stops_when_controller_unavailable(monkeypatch):
    for name, value in {
        "RUNNER_NAME": "local",
        "RUNNER_KEY": "test-runner",
        "RUNNER_CPU": "2",
        "RUNNER_MEMORY_MB": "1024",
        "RUNNER_PLATFORM": "linux/amd64",
        "RUNNER_URL": "http://local",
        "CONTROLLER_URL": "http://controller",
    }.items():
        monkeypatch.setenv(name, value)
    engine = Mock()
    engine.images.list.return_value = []
    monkeypatch.setattr(docker, "from_env", lambda: engine)
    spec = importlib.util.spec_from_file_location(
        "runner_lifecycle", ROOT / "runner/app.py"
    )
    runner = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(runner)
    registered = threading.Event()
    threads = []

    def offline(*args, **kwargs):
        threads.append(threading.current_thread())
        registered.set()
        return SimpleNamespace(status_code=503)

    monkeypatch.setattr(runner.requests, "post", offline)
    with TestClient(runner.app):
        assert registered.wait(2)
        assert threads[0].is_alive()
    assert not threads[0].is_alive()


def test_custom_verifier_check_plan(monkeypatch, tmp_path):
    app = load_controller(monkeypatch, tmp_path)
    job = SimpleNamespace(verifier_name="lab-check", verification={})
    assert app.check_plan(job) == {"method": "custom", "checks": []}
    job.verifier_name = "tlaps"
    assert app.check_plan(job)["method"] == "proof"


def test_plan_step_limits(monkeypatch, tmp_path):
    app = load_controller(monkeypatch, tmp_path)
    job = SimpleNamespace(verifier_name="tlc", verification={})
    assert app.check_plan(job)["max_steps"] is None
    settings = {"mode": "inductive", "invariant": "CounterInv"}
    job = SimpleNamespace(verifier_name="apalache", verification={"apalache": settings})
    assert app.check_plan(job)["max_steps"] is None
    settings.update(run_temporal=True, temporal="Eventually", length=4)
    assert app.check_plan(job)["max_steps"] == 4
    settings.update(mode="bounded", run_safety=False, length=0)
    plan = app.check_plan(job)
    assert plan["max_steps"] == 0
    assert plan["checks"] == ["Bounded temporal property"]
