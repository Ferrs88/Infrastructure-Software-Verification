import argparse
import json
from pathlib import Path

from client import client_from_env


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", default="results/memory-retry.json")
    parser.add_argument("--timeout", type=int, default=180)
    args = parser.parse_args()
    admin = client_from_env(admin=True)
    admin.request(
        "/api/v1/admin/verifiers",
        {
            "name": "memory-experiment",
            "version": "dev",
            "image": "verification/memory-experiment:dev",
            "platforms": ["linux/arm64", "linux/amd64"],
            "max_cpu": 1,
            "max_memory_mb": 1024,
            "max_timeout_seconds": 120,
        },
    )
    created = admin.submit(json.loads(Path("examples/memory-retry.json").read_text()))
    batch_id = created["id"]
    print("Batch ID:", batch_id, flush=True)
    try:
        report = admin.wait(batch_id, args.timeout)
    except TimeoutError:
        report = admin.request(f"/api/v1/jobs/{batch_id}/report")
    attempts = report["runs"][0].get("attempts") or []
    passed = (
        len(attempts) == 2
        and attempts[0]["memory_mb"] == 256
        and attempts[0]["status"] == "RESOURCE_EXHAUSTED"
        and attempts[1]["memory_mb"] == 512
        and attempts[1]["status"] == "SUCCEEDED"
    )
    result = {"expected_retry_observed": passed, "report": report}
    output = Path(args.output)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(result, indent=2))
    print(
        json.dumps(
            {
                "expected_retry_observed": passed,
                "attempts": [
                    {
                        "attempt": a["attempt"],
                        "runner_id": a["runner_id"],
                        "memory_mb": a["memory_mb"],
                        "status": a["status"],
                        "duration_seconds": a["duration_seconds"],
                    }
                    for a in attempts
                ],
            },
            indent=2,
        )
    )
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
