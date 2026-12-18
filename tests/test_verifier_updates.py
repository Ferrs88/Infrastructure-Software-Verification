import importlib
import json
import sys
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import docker
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "controller"))
sys.path.insert(1, str(ROOT / "runner"))
ADMIN = {"X-API-Key": "admin-key"}
USER = {"X-API-Key": "user-key"}
PATH = "/api/v1/admin/verifier-updates"


@pytest.fixture
def platform(tmp_path, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "sqlite:///" + str(tmp_path / "base.db"))
    monkeypatch.setenv("RUNNER_KEY", "runner-key")
    monkeypatch.setenv("ADMIN_API_KEY", "admin-key")
    monkeypatch.setenv("FLASK_SECRET_KEY", "test-secret")
    app = importlib.import_module("app")
    versions = importlib.import_module("versions")
    sessions = sessionmaker(
        bind=create_engine("sqlite:///" + str(tmp_path / "settings.db")),
        expire_on_commit=False,
    )
    app.Base.metadata.create_all(sessions.kw["bind"])
    monkeypatch.setattr(app, "Session", sessions)
    monkeypatch.setattr(versions, "Session", sessions)
    monkeypatch.setattr(app, "documentation", lambda *args: {})
    monkeypatch.setattr(app, "discover_tests", lambda verifier, session: [])
    with sessions() as db:
        for role in ("admin", "user"):
            db.add(
                app.User(
                    id=role,
                    name=role,
                    role=role,
                    api_key_hash=app.hash_key(role + "-key"),
                )
            )
        db.add(
            app.Runner(
                id="mini",
                url="http://mini",
                platform="linux/arm64",
                cpu_total=4,
                memory_total_mb=8192,
                images=["verification/tlc:dev"],
                last_seen=app.now(),
            )
        )
        db.commit()
    client = TestClient(app.app)
    register(client, "tlc", "dev")
    return client, versions


def register(client, name, version):
    result = client.post(
        "/api/v1/admin/verifiers",
        headers=ADMIN,
        json={
            "name": name,
            "version": version,
            "image": f"verification/{name}:{version}",
            "max_cpu": 3,
            "max_memory_mb": 8192,
            "max_timeout_seconds": 300,
        },
    )
    assert result.status_code == 200, result.text


def submit(client, **choice):
    job = json.loads((ROOT / "examples/load-test.json").read_text())
    job["verifier"] = {"name": "tlc", **choice}
    return client.post("/api/v1/jobs", headers=USER, json=job)


def status(client):
    return client.get(PATH, headers=ADMIN).json()["policies"][0]


def test_admin_access_and_release_validation(platform):
    client, versions = platform
    assert client.get(PATH).status_code == 401
    assert client.get(PATH, headers=USER).status_code == 403
    assert (
        client.put(PATH + "/tlc", headers=USER, json={"mode": "latest"}).status_code
        == 403
    )
    for body in [
        {"mode": "latest", "url": "https://example.com"},
        {"mode": "rolling"},
        {"mode": "pinned"},
        {"mode": "pinned", "version": "1.2.3/other"},
        {"mode": "latest", "version": "dev"},
    ]:
        assert client.put(PATH + "/tlc", headers=ADMIN, json=body).status_code == 400
    assert submit(client, version="latest").status_code == 400
    assert submit(client, version="7.7.7").status_code == 400
    assert client.get(PATH, headers=ADMIN).json()["policies"] == []
    assert (
        "requestBody"
        in client.get("/openapi.json").json()["paths"][PATH + "/{name}"]["put"]
    )


def test_pin_latest_and_job_history(platform, monkeypatch):
    client, versions = platform
    for version in ["1.9.0", "1.10.0", "1.11.0-pre"]:
        register(client, "tlc", version)
    assert submit(client).json()["verifier"]["version"] == "1.10.0"
    pin = client.put(
        PATH + "/tlc", headers=ADMIN, json={"mode": "pinned", "version": "1.9.0"}
    )
    assert pin.json()["status"] == "pinned"
    monkeypatch.setattr(
        versions,
        "github_release",
        lambda *args: pytest.fail("Pinned versions must stay offline"),
    )
    versions.update_once()
    assert submit(client, version="latest").json()["verifier"]["version"] == "1.10.0"
    assert submit(client, version="dev").json()["verifier"]["version"] == "dev"
    assert (
        client.get("/api/v1/verifier-options?name=tlc", headers=USER).json()["version"]
        == "1.9.0"
    )
    job = submit(client, version="default").json()
    assert job["verifier"]["version"] == "1.9.0"
    client.put(
        PATH + "/tlc", headers=ADMIN, json={"mode": "pinned", "version": "1.10.0"}
    )
    assert (
        submit(client, version="default", expected_version="1.9.0").status_code == 409
    )
    url = "/api/v1/jobs/" + job["id"]
    for path in [url, url + "/report", url + "/runs/" + job["runs"][0]["id"]]:
        assert client.get(path, headers=USER).json()["verifier"]["version"] == "1.9.0"
    assert (
        client.post(
            "/api/v1/admin/verifiers",
            headers=ADMIN,
            json={"name": "tlc", "version": "1.9.0", "image": "verification/tlc:new"},
        ).status_code
        == 409
    )


def test_automatic_update_and_rollback(platform, monkeypatch):
    client, versions = platform
    first = submit(client).json()
    lookup = Mock(return_value={"tag_name": "v1.7.4"})
    monkeypatch.setattr(versions, "github_release", lookup)
    post = Mock(
        return_value=SimpleNamespace(
            status_code=200, json=lambda: {"image": "verification/tlc:1.7.4"}
        )
    )
    monkeypatch.setattr(versions.requests, "post", post)
    assert (
        client.put(PATH + "/tlc", headers=ADMIN, json={"mode": "latest"}).json()[
            "status"
        ]
        == "queued"
    )
    assert submit(client).json()["verifier"]["version"] == "dev"
    versions.update_once()
    assert status(client)["status"] == "current", status(client)
    assert post.call_args.args[0] == "http://mini/internal/verifiers/install"
    assert post.call_args.kwargs["json"]["version"] == "1.7.4"
    assert submit(client).json()["verifier"]["version"] == "1.7.4"
    assert (
        client.get("/api/v1/jobs/" + first["id"], headers=USER).json()["verifier"][
            "version"
        ]
        == "dev"
    )
    rows = client.get("/api/v1/verifiers", headers=USER).json()
    assert [row["version"] for row in rows if row["is_default"]] == ["1.7.4"]
    assert rows[0]["max_cpu"] == 3
    versions.update_once()
    lookup.assert_called_once()
    with versions.Session() as db:
        db.get(versions.VerifierPolicy, "tlc").checked_at = versions.now() - timedelta(
            days=2
        )
        db.commit()
    versions.update_once()
    assert lookup.call_count == 2
    post.assert_called_once()
    client.put(PATH + "/tlc", headers=ADMIN, json={"mode": "pinned", "version": "dev"})
    assert submit(client).json()["verifier"]["version"] == "dev"
    assert submit(client, version="1.7.4").status_code == 201


@pytest.mark.parametrize(
    "failure",
    [
        "network",
        "build",
        "prerelease",
        "bad-tag",
        "wrong-image",
        "offline",
        "downgrade",
    ],
)
def test_failed_update_preserves_default(platform, monkeypatch, failure):
    client, versions = platform
    register(client, "tlc", "1.7.4")
    data = {"tag_name": "v1.8.0"}
    if failure == "prerelease":
        data["prerelease"] = True
    if failure == "bad-tag":
        data["tag_name"] = "v1.8.0; anything"
    if failure == "downgrade":
        data["tag_name"] = "v1.7.3"
    if failure == "offline":
        with versions.Session() as db:
            db.get(versions.Runner, "mini").drained = True
            db.commit()
    lookup = Mock(return_value=data)
    if failure == "network":
        lookup.side_effect = versions.requests.ConnectionError("offline")
    monkeypatch.setattr(versions, "github_release", lookup)
    response = SimpleNamespace(
        status_code=502 if failure == "build" else 200, json=lambda: {"image": "wrong"}
    )
    post = Mock(return_value=response)
    monkeypatch.setattr(versions.requests, "post", post)
    client.put(PATH + "/tlc", headers=ADMIN, json={"mode": "latest"})
    versions.update_once()
    assert status(client)["status"] == "failed"
    assert submit(client).json()["verifier"]["version"] == "1.7.4"
    assert submit(client, version="1.8.0").status_code == 400
    if failure not in ("build", "wrong-image"):
        post.assert_not_called()


def test_pin_during_build_wins(platform, monkeypatch):
    client, versions = platform

    def pin(*args):
        client.put(
            PATH + "/tlc", headers=ADMIN, json={"mode": "pinned", "version": "dev"}
        )

    monkeypatch.setattr(versions, "install", pin)
    client.put(
        PATH + "/tlc", headers=ADMIN, json={"mode": "pinned", "version": "1.7.4"}
    )
    versions.update_once()
    assert status(client)["status"] == "pinned"
    assert submit(client).json()["verifier"]["version"] == "dev"
    assert submit(client, version="1.7.4").status_code == 400


def test_tlaps_rolling_and_quint_release_filter(platform, monkeypatch):
    client, versions = platform
    register(client, "tlaps", "1.6.0-pre")
    digest = "a2" * 32
    release = {
        "tag_name": "1.6.0-pre",
        "prerelease": True,
        "assets": [
            {
                "name": "tlapm-1.6.0-pre-x86_64-linux-gnu.tar.gz",
                "digest": "sha256:" + digest,
            }
        ],
    }
    response = Mock(status_code=200)
    response.json.return_value = release
    monkeypatch.setattr(versions.requests, "get", Mock(return_value=response))
    install = Mock()
    monkeypatch.setattr(versions, "install", install)
    client.put(PATH + "/tlaps", headers=ADMIN, json={"mode": "rolling"})
    versions.update_once()
    assert status(client)["active_version"] == "1.6.0-pre-" + digest[:12]
    assert install.call_args.args[-1] == digest
    response.json.return_value = [
        {"tag_name": "evaluator/v1.2.3"},
        {"tag_name": "v0.35.0"},
    ]
    assert versions.github_release("quint")["tag_name"] == "v0.35.0"


def test_build_commands_and_sample_inputs():
    import updates

    for name in ["tlc", "quint", "apalache", "tlaps"]:
        digest = "a" * 64 if name == "tlaps" else None
        version = "1.6.0-pre-" + digest[:12] if digest else "1.2.3"
        command = updates.build_command(name, version, digest, "linux/arm64", "staging")
        assert command[-1] == "/opt/verifiers/" + name
        assert command[command.index("--platform") + 1] == (
            "linux/amd64" if name in ("tlaps", "apalache") else "linux/arm64"
        )
        assert (
            "TLAPS_SHA256=" + digest if digest else "VERIFIER_VERSION=" + version
        ) in command
        sample = updates.sample_job(name)
        test = ROOT / "verifiers" / name / "tests" / sample["source"]["name"]
        assert (test / sample["verification"]["entrypoint"]).is_file()
    for name, version in [
        ("../custom", "1.0.0"),
        ("quint", "latest"),
        ("tlaps", "1.6.0-pre"),
        ("tlc", "1.2.3 -t x"),
    ]:
        with pytest.raises(ValueError):
            updates.build_command(name, version, None, "linux/arm64", "staging")


def test_runner_tags_only_after_successful_smoke_test(monkeypatch):
    import updates

    client = Mock()
    image = Mock(id="sha256:test")
    missing = docker.errors.ImageNotFound("not found")
    client.images.get.side_effect = [missing, image, missing, missing, image]
    monkeypatch.setattr(updates.subprocess, "run", Mock())
    data = {"name": "tlc", "version": "1.7.4"}

    def smoke_test(name, image_id):
        assert name == "tlc" and image_id == image.id
        image.tag.assert_not_called()

    assert (
        updates.install_image(client, data, "linux/amd64", smoke_test)
        == "verification/tlc:1.7.4"
    )
    image.tag.assert_called_once_with("verification/tlc", tag="1.7.4")
    with pytest.raises(ValueError):
        updates.install_image(
            client, data, "linux/amd64", Mock(side_effect=ValueError("Test failed"))
        )
    assert image.tag.call_count == 1
    assert client.images.remove.call_count == 2


def test_wait_for_updating_runner(platform, monkeypatch):
    import app
    import scheduler

    client, versions = platform
    job = submit(client).json()
    path = "/internal/runners/mini/heartbeat"
    headers = {"X-Runner-Key": app.RUNNER_KEY}
    assert (
        client.post(path, headers=headers, json={"updating": True}).status_code == 204
    )
    assert client.get("/api/v1/runners", headers=USER).json()[0]["state"] == "updating"
    post = Mock(return_value=Mock(status_code=202))
    monkeypatch.setattr(scheduler.requests, "post", post)
    with versions.Session() as db:
        scheduler.schedule_once(db)
    post.assert_not_called()
    queued = client.get("/api/v1/jobs/" + job["id"], headers=USER).json()
    assert "updating" in queued["queue_reason"]
    client.post(path, headers=headers, json={"updating": False})
    with versions.Session() as db:
        scheduler.schedule_once(db)
    assert post.call_args.kwargs["json"]["verifier"]["image"] == "verification/tlc:dev"


def test_runner_install_and_controller_promotion(platform, monkeypatch):
    import updates

    client, versions = platform
    for name, value in {
        "CONTROLLER_URL": "http://controller",
        "RUNNER_URL": "http://mini",
        "RUNNER_NAME": "mini",
        "RUNNER_CPU": "4",
        "RUNNER_MEMORY_MB": "8192",
        "RUNNER_PLATFORM": "linux/arm64",
        "RUNNER_KEY": versions.RUNNER_KEY,
    }.items():
        monkeypatch.setenv(name, value)
    docker_client = Mock()
    monkeypatch.setattr(docker, "from_env", lambda: docker_client)
    spec = importlib.util.spec_from_file_location(
        "update_runner", ROOT / "runner/app.py"
    )
    runner = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(runner)
    remote = TestClient(runner.app)
    endpoint = "/internal/verifiers/install"
    headers = {"X-Runner-Key": versions.RUNNER_KEY}
    body = {"name": "tlc", "version": "1.7.4"}
    assert remote.post(endpoint, json=body).status_code == 403
    monkeypatch.setenv("RUNNER_ALLOW_VERIFIER_UPDATES", "false")
    assert remote.post(endpoint, json=body, headers=headers).status_code == 403
    monkeypatch.setenv("RUNNER_ALLOW_VERIFIER_UPDATES", "true")
    runner.executions["test"] = {}
    assert remote.post(endpoint, json=body, headers=headers).status_code == 409
    runner.executions.clear()
    built = Mock(id="sha256:new")
    missing = docker.errors.ImageNotFound("not found")
    docker_client.images.get.side_effect = [missing, built, missing]
    container = docker_client.containers.create.return_value
    container.wait.return_value = {"StatusCode": 0}
    container.get_archive.return_value = (
        [runner.file_archive("result.json", '{"status":"succeeded"}')],
        {},
    )
    build = Mock()
    monkeypatch.setattr(updates.subprocess, "run", build)

    def forward(url, **kwargs):
        assert url == "http://mini" + endpoint
        return remote.post(endpoint, headers=kwargs["headers"], json=kwargs["json"])

    monkeypatch.setattr(versions.requests, "post", forward)
    client.put(
        PATH + "/tlc", headers=ADMIN, json={"mode": "pinned", "version": "1.7.4"}
    )
    versions.update_once()
    assert status(client)["status"] == "pinned", status(client)
    assert "VERIFIER_VERSION=1.7.4" in build.call_args.args[0]
    assert docker_client.containers.create.call_args.kwargs["network_disabled"]
    container.remove.assert_called_once_with(force=True)
    assert submit(client).json()["verifier"]["version"] == "1.7.4"
    built.tag.assert_called_once_with("verification/tlc", tag="1.7.4")
    assert not runner.update_lock.locked()


def test_missing_registered_image_and_partial_update(platform, monkeypatch):
    client, versions = platform
    register(client, "tlc", "1.7.4")
    client.put(PATH + "/tlc", headers=ADMIN, json={"mode": "pinned", "version": "dev"})
    with versions.Session() as db:
        db.add(
            versions.Runner(
                id="other",
                url="http://other",
                platform="linux/amd64",
                cpu_total=2,
                memory_total_mb=4096,
                images=[],
                last_seen=versions.now(),
            )
        )
        db.commit()

    def install(runner, name, version, digest):
        if runner.id == "other":
            raise ValueError("runner busy")

    monkeypatch.setattr(versions, "install", install)
    pending = client.put(
        PATH + "/tlc",
        headers=ADMIN,
        json={"mode": "pinned", "version": "1.7.4", "install": True},
    )
    assert pending.json()["status"] == "queued"
    assert submit(client).json()["verifier"]["version"] == "dev"
    versions.update_once()
    assert status(client)["status"] == "partial"
    assert "other" in status(client)["message"]
    with versions.Session() as db:
        assert "verification/tlc:1.7.4" in db.get(versions.Runner, "mini").images
        assert not db.get(versions.Runner, "other").images
        db.get(versions.VerifierPolicy, "tlc").checked_at = versions.now() - timedelta(
            minutes=10
        )
        db.commit()
    retry = Mock()
    monkeypatch.setattr(versions, "install", retry)
    versions.update_once()
    retry.assert_called_once()
    assert retry.call_args.args[0].id == "other"
    assert status(client)["status"] == "pinned"
