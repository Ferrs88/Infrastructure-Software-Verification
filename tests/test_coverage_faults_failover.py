import importlib.util
import sys
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "controller"))
sys.path.insert(0, str(ROOT / "verifiers" / "tlc"))

from batches import expand_runs
from config_review import inspect_configuration


def load_tlc():
    spec = importlib.util.spec_from_file_location(
        "tlc_coverage_test", ROOT / "verifiers/tlc/run.py"
    )
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_coverage_and_simulation_method():
    tlc = load_tlc()
    output = """Coverage statistics at 2026-11-12:
<Next line 13, col 1 to line 13, col 4 of module Counter>: 0:2
line 23, col 6 to line 23, col 40 of module Counter: 1536
|line 23, col 18 to line 23, col 40 of module Counter: 192:4608
No error has been found.
"""
    result = tlc.parse_result(output, 0)
    assert result["status"] == "succeeded"
    assert result["coverage"]["actions"][0]["count"] == 0
    assert result["coverage"]["actions"][2]["cost"] == 4608
    assert "Coverage statistics" not in result["coverage"]["raw_excerpt"]
    assert "line 23" in result["coverage"]["raw_excerpt"]


def test_fault_scenarios_are_separate_labeled_cases():
    specs = {
        "entrypoint": "FaultCounter.tla",
        "configs": ["FaultCounter.cfg"],
        "fault_scenarios": [
            {"name": "Normal", "parameters": {"FaultsEnabled": 0}},
            {"name": "Fault enabled", "parameters": {"FaultsEnabled": 1}},
        ],
    }
    runs = expand_runs(specs)
    assert len(runs) == 2
    assert [run["parameters"] for run in runs] == [
        {"FaultsEnabled": 0},
        {"FaultsEnabled": 1},
    ]
    assert [run["case_name"] for run in runs] == [
        "FaultCounter.tla / Normal",
        "FaultCounter.tla / Fault enabled",
    ]
    with pytest.raises(ValueError, match="overlap"):
        expand_runs({**specs, "sweeps": {"FaultsEnabled": [0, 1]}})
    with pytest.raises(ValueError, match="Too many runs"):
        expand_runs({**specs, "sweeps": {"MaxCount": {"start": 1, "stop": 60}}})


def test_configuration_static_review():
    model = (
        ROOT / "verifiers/tlc/tests/fault-scenario-counter/FaultCounter.tla"
    ).read_text()
    cfg = (
        ROOT / "verifiers/tlc/tests/fault-scenario-counter/FaultCounter.cfg"
    ).read_text()
    report = inspect_configuration(
        "FaultCounter.cfg", cfg, "FaultCounter.tla", model, "tlc", False
    )
    assert report["validity"] == "static_review_only"
    assert {item["name"] for item in report["checks"]} == {"Nonnegative", "Spec"}
    assert not report["validated_by_verifier"]
    broken = inspect_configuration(
        "bad.cfg",
        "INIT Init\nNEXT Next\nSPECIFICATION Spec\nCHECK_DEADLOCK maybe",
        "FaultCounter.tla",
        model,
    )
    assert broken["validity"] == "errors_detected"
    assert sum(item["level"] == "error" for item in broken["issues"]) >= 2


def test_oom_retry_prefers_other_runner(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "sqlite:///:memory:")
    monkeypatch.setenv("RUNNER_KEY", "test-key")
    from models import Base, Job, JobRun, Runner, User, Verifier, now
    import scheduler

    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    session = sessionmaker(bind=engine)()
    session.add(
        User(id="admin", name="admin", role="admin", active=True, api_key_hash="hash")
    )
    session.add(
        Verifier(
            id="v",
            name="tlc",
            version="dev",
            image="verification/tlc:dev",
            platforms=["linux/amd64"],
            max_cpu=8,
            max_memory_mb=16384,
            max_timeout_seconds=3600,
            enabled=True,
            tests=[],
        )
    )
    session.add(
        Job(
            id="job",
            owner_id="admin",
            status="QUEUED",
            priority=0,
            source={"type": "builtin", "name": "counter-safe"},
            verification={"entrypoint": "Counter.tla"},
            verifier_name="tlc",
            verifier_version="dev",
            cpu_min=1,
            cpu_max=2,
            memory_min_mb=2048,
            memory_max_mb=8192,
            timeout_seconds=120,
        )
    )
    run = JobRun(
        id="run",
        job_id="job",
        entrypoint="Counter.tla",
        config="Counter.cfg",
        parameters={},
        status="QUEUED",
        memory_requested_mb=4096,
        attempt=1,
        attempts=[
            {
                "attempt": 1,
                "status": "RESOURCE_EXHAUSTED",
                "runner_id": "runner-big",
                "memory_mb": 2048,
            }
        ],
    )
    session.add(run)
    for name, ram in (("runner-big", 8192), ("runner-other", 6144)):
        session.add(
            Runner(
                id=name,
                url="http://" + name + ":8001",
                platform="linux/amd64",
                host_os="linux",
                images=["verification/tlc:dev"],
                cpu_total=4,
                memory_total_mb=ram,
                drained=False,
                last_seen=now(),
            )
        )
    session.commit()
    destinations = []

    def fake_post(url, json, headers, timeout):
        destinations.append(url)
        return SimpleNamespace(status_code=202, raise_for_status=lambda: None)

    monkeypatch.setattr(scheduler.requests, "post", fake_post)
    scheduler.schedule_once(session)
    session.refresh(run)
    assert run.status == "RUNNING"
    assert run.runner_id == "runner-other"
    assert run.attempt == 2
    assert destinations == ["http://runner-other:8001/internal/executions"]
    session.close()
