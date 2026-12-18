import argparse
import os
import secrets
import shutil
import subprocess
import sys
import time
from urllib.error import URLError

from client import Client, result_file
from report_suite import ROOT, IMAGES, run_suite

URL = "http://127.0.0.1:8010"
LAB = ROOT / ".report-lab"
COMPOSE = ["docker", "compose", "-p", "verification-report", "-f", "compose.report.yml"]


def prepare_keys():
    LAB.mkdir(mode=0o700, exist_ok=True)
    for name, file in [
        ("REPORT_ADMIN_KEY", "admin-key"),
        ("REPORT_RUNNER_KEY", "runner-key"),
        ("REPORT_SECRET", "session-key"),
    ]:
        path = LAB / file
        if not path.exists():
            with path.open("x") as stream:
                path.chmod(0o600)
                stream.write(secrets.token_hex(32) + "\n")
        os.environ[name] = path.read_text().strip()


def wait_for_runners(client):
    last = "No response"
    for _ in range(90):
        try:
            runners = client.request("/api/v1/runners")
            last = str([(r["id"], r["state"], r["verifier_images"]) for r in runners])
            available = {
                r["id"]: r["resources"]["memory_available_mb"]
                for r in runners
                if r["state"] == "available"
                and set(IMAGES.values()) <= set(r["verifier_images"])
            }
            if available == {"runner-small": 256, "runner-large": 2048}:
                return
        except (URLError, RuntimeError, OSError) as error:
            last = str(error)
        time.sleep(1)
    raise RuntimeError("Runners did not become available. " + last)


def main():
    parser = argparse.ArgumentParser(
        description="Run an isolated two-runner verification experiment."
    )
    parser.add_argument("--repeat", type=int, choices=range(1, 11), default=1)
    parser.add_argument("--output")
    parser.add_argument("--stop", action="store_true")
    parser.add_argument("--tests-only", action="store_true")
    args = parser.parse_args()
    os.chdir(ROOT)
    if not shutil.which("docker"):
        parser.error("Start Docker Desktop or install Docker Engine with Compose v2.")
    prepare_keys()
    if args.stop:
        subprocess.check_call(COMPOSE + ["down"])
        return
    subprocess.check_call(
        ["docker", "info", "--format", "{{.OSType}}/{{.Architecture}}"]
    )
    print("Running tests before starting the experiment", flush=True)
    subprocess.check_call(COMPOSE + ["run", "--rm", "--no-deps", "tests"])
    if args.tests_only:
        return
    output = result_file("report", args.output)
    subprocess.check_call(
        [
            "docker",
            "build",
            "--build-arg",
            "VERIFIER_VERSION=1.7.4",
            "-t",
            IMAGES["tlc"],
            "./verifiers/tlc",
        ]
    )
    subprocess.check_call(
        [
            "docker",
            "build",
            "-t",
            IMAGES["memory-experiment"],
            "./verifiers/memory-experiment",
        ]
    )
    subprocess.check_call(
        COMPOSE + ["up", "-d", "--build", "controller", "runner-small", "runner-large"]
    )
    client = Client(URL, os.environ["REPORT_ADMIN_KEY"])
    wait_for_runners(client)
    print("Dashboard:", URL, "  Login key: cat .report-lab/admin-key", flush=True)
    try:
        run_suite(client, output, args.repeat)
    finally:
        print("Stop the report setup with: python3 scripts/report.py --stop")


if __name__ == "__main__":
    try:
        main()
    except (RuntimeError, ValueError, OSError, subprocess.CalledProcessError) as error:
        sys.exit(str(error))
