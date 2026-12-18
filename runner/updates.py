import re
import subprocess
import uuid
import docker


def build_command(name, version, digest, platform, staging):
    if name not in ("tlc", "apalache", "quint", "tlaps") or not isinstance(
        version, str
    ):
        raise ValueError(
            "Unsupported verifier"
        )  # For now we just support these four verifiers, could be extended in the future
    if name in ("apalache", "tlaps"):
        platform = "linux/amd64"
        command = [
            "docker",
            "buildx",
            "build",
            "--load",
            "--platform",
            platform,
            "--tag",
            staging,
        ]
        if name == "tlaps":
            if (
                not isinstance(digest, str)
                or not re.fullmatch("[a-f0-9]{64}", digest)
                or version
                != "1.6.0-pre-"
                + digest[
                    :12
                ]  # we use this version so that it's easier to experiment now.
            ):
                raise ValueError("Invalid TLAPS checksum or version")
            command += ["--build-arg", "TLAPS_SHA256=" + digest]
        else:
            if (
                not re.fullmatch(r"[0-9]{1,6}\.[0-9]{1,6}\.[0-9]{1,6}", version)
                or digest is not None
            ):
                raise ValueError("Expected a numeric release")
            command += ["--build-arg", "VERIFIER_VERSION=" + version]
    return command + ["/opt/verifiers/" + name]


def installed(client, tag):
    try:
        return client.images.get(tag)
    except docker.errors.ImageNotFound:
        return None


def install_image(client, data, platform, smoke_test):
    name = data.get("name")
    version = data.get("version")
    staging = "verifier-build:" + uuid.uuid4().hex
    command = build_command(name, version, data.get("sha256"), platform, staging)
    repository = "verification/" + name
    tag = repository + ":" + version
    image = installed(client, tag)
    if image:
        smoke_test(name, image.id)
        return tag
    try:
        subprocess.run(command, check=True)
        image = client.images.get(staging)
        image.tag(repository, version)
        smoke_test(name, image.id)
        return tag
    finally:
        try:
            client.images.remove(staging)
        except docker.errors.ImageNotFound:
            pass


def sample_job(name):
    tests = {
        "tlc": ("counter-safe", "Counter.tla", "Counter.cfg"),
        "apalache": ("counter-safe", "ApalacheCounter.tla", "ApalacheCounter.cfg"),
        "quint": ("counter-safe", "Counter.qnt", None),
        "tlaps": ("proof-counter", "CounterProof.tla", None),
    }
    test, entry, config = tests[name]
    settings = {"entrypoint": entry, "config": config}
    if name == "apalache":
        settings["apalache"] = {"length": 1}
    return {
        "source": {"type": "builtin", "name": test},
        "verification": settings,
        "memory_mb": 2048,
    }
