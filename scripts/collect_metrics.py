import argparse
import json
import os
import subprocess
import time
from datetime import datetime, timezone

from client import client_from_env, result_file


def docker(*args):
    return subprocess.check_output(["docker", *args], text=True, timeout=30).strip()


def size_MB(value):
    units = {
        "B": 1,
        "kB": 1000,
        "KB": 1000,
        "MB": 1000000,
        "GB": 1000000000,
        "KiB": 1024,
        "MB": 1048576,
        "GiB": 1073741824,
        "TiB": 1099511627776,
        "TB": 1000000000000,
    }
    for unit in sorted(units, key=len, reverse=True):
        if value.endswith(unit):
            try:
                return round(
                    float(value[: -len(unit)].strip()) * units[unit] / 1048576, 4
                )
            except ValueError:
                return None
    return None


def percentage(value):
    try:
        return float(value.rstrip("%"))
    except (AttributeError, ValueError):
        return None


def container_stats(compose):
    service_ids = docker("compose", "-f", compose, "ps", "-q").splitlines()
    verifier_ids = docker(
        "ps", "-q", "--filter", "label=verification.run_id"
    ).splitlines()
    ids = list(dict.fromkeys(service_ids + verifier_ids))
    if not ids:
        return []
    rows = docker("stats", "--no-stream", "--format", "{{json .}}", *ids)
    result = []
    for line in rows.splitlines():
        item = json.loads(line)
        if item.get("MemUsage") in (None, "--"):
            continue
        memory = item["MemUsage"].split(" / ")
        result.append(
            {
                "container": item.get("Name"),
                "container_id": item.get("ID"),
                "cpu_percent": percentage(item.get("CPUPerc")),
                "memory_MB": size_MB(memory[0]),
                "memory_limit_MB": size_MB(memory[1]) if len(memory) > 1 else None,
                "memory_percent": percentage(item.get("MemPerc")),
                "network_io": item.get("NetIO"),
                "block_io": item.get("BlockIO"),
                "pids": item.get("PIDs"),
            }
        )
    return result


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--duration", type=int, default=60)
    parser.add_argument("--interval", type=float, default=5)
    parser.add_argument("--compose", default="docker-compose.yml")
    parser.add_argument("--output")
    args = parser.parse_args()
    if not 1 <= args.duration <= 86400 or not 1 <= args.interval <= 600:
        parser.error("Invalid duration or interval")
    output = result_file("resources", args.output)
    admin = client_from_env(admin=True) if os.environ.get("VERIFY_ADMIN_KEY") else None
    started = time.monotonic()
    with output.open("x", encoding="utf-8") as file:
        file.write("[\n")
        separator = ""
        try:
            while time.monotonic() - started < args.duration:
                elapsed = time.monotonic() - started
                sample = {
                    "timestamp": datetime.now(timezone.utc).isoformat(),
                    "elapsed_seconds": round(elapsed, 3),
                }
                try:
                    sample["containers"] = container_stats(args.compose)
                except (subprocess.SubprocessError, OSError, ValueError) as error:
                    sample["docker_error"] = str(error)[:200]
                    print("Docker sample unavailable:", sample["docker_error"])
                if admin:
                    try:
                        sample["platform"] = admin.request("/api/v1/metrics")
                    except Exception as error:
                        sample["api_error"] = str(error)[:200]
                        print("API sample unavailable:", sample["api_error"])
                file.write(separator + json.dumps(sample))
                file.flush()
                separator = ",\n"
                delay = min(elapsed + args.interval, args.duration)
                time.sleep(max(0, started + delay - time.monotonic()))
        finally:
            file.write("\n]\n")
    print("Saved samples to", output)


if __name__ == "__main__":
    main()
