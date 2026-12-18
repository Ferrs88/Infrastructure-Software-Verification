import argparse
import json
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from client import Client, client_from_env, result_file, save_results


def p95(values):
    if not values:
        return None
    from math import ceil

    return round(sorted(values)[ceil(len(values) * 0.95) - 1], 3)


def user_workload(url, user, payload, jobs, timeout, interval):
    client = Client(url, user["api_key"])
    rows = []
    for index in range(jobs):
        row = {"user_id": user["id"], "job_number": index + 1}
        started = time.monotonic()
        try:
            job = json.loads(json.dumps(payload))
            job["verification"]["name"] = (
                "Load test " + user["name"] + " " + str(index + 1)
            )
            created = client.submit(job)
            row["batch_id"] = created["id"]
            row["submit_seconds"] = round(time.monotonic() - started, 3)
            report = client.wait(created["id"], timeout, interval)
            row["conclusion"] = report["conclusion"]
            row["runs"] = report["runs"]
        except TimeoutError as error:
            row["conclusion"] = "client_timeout"
            row["error"] = str(error)[:500]
            if row.get("batch_id"):
                try:
                    client.request(
                        f"/api/v1/jobs/{row['batch_id']}/cancel", method="POST"
                    )
                except Exception:
                    row["error"] += "; cancellation request failed"
        except Exception as error:
            row["conclusion"] = "client_error"
            row["error"] = str(error)[:500]
        row["client_elapsed_seconds"] = round(time.monotonic() - started, 3)
        rows.append(row)
    return rows


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--users", type=int, default=5)
    parser.add_argument("--jobs-per-user", type=int, default=2)
    parser.add_argument("--job", default="examples/load-test.json")
    parser.add_argument("--output")
    parser.add_argument("--timeout", type=int, default=600)
    parser.add_argument("--interval", type=float, default=2)
    args = parser.parse_args()
    if (
        not 1 <= args.users <= 50
        or not 1 <= args.jobs_per_user <= 20
        or not 1 <= args.interval <= 60
        or not 1 <= args.timeout <= 3600
    ):
        parser.error(
            "Use 1-50 users, 1-20 jobs per user, interval 1-60 and timeout 1-3600 seconds"
        )
    output = result_file("load-test", args.output)
    admin = client_from_env(admin=True)
    payload = json.loads(Path(args.job).read_text())
    accounts = []
    rows = []
    run_name = uuid.uuid4().hex[:8]
    try:
        for index in range(args.users):
            accounts.append(
                admin.request(
                    "/api/v1/admin/users",
                    {
                        "name": f"load-{run_name}-{index + 1}",
                        "role": "user",
                        "duration_hours": 24,
                    },
                )
            )
        before = admin.request("/api/v1/metrics")
        started = time.monotonic()
        with ThreadPoolExecutor(max_workers=args.users) as pool:
            futures = [
                pool.submit(
                    user_workload,
                    admin.url,
                    account,
                    payload,
                    args.jobs_per_user,
                    args.timeout,
                    args.interval,
                )
                for account in accounts
            ]
            for future in futures:
                rows.extend(future.result())
        elapsed = time.monotonic() - started
        completed = [row for row in rows if "runs" in row]
        summary = {
            "users": args.users,
            "jobs_per_user": args.jobs_per_user,
            "requested_batches": args.users * args.jobs_per_user,
            "completed_batches": len(completed),
            "successful_batches": sum(row["conclusion"] == "success" for row in rows),
            "client_errors": len(rows) - len(completed),
            "elapsed_seconds": round(elapsed, 3),
            "completed_batches_per_second": round(len(completed) / elapsed, 3),
            "p95_submit_seconds": p95(
                [row["submit_seconds"] for row in rows if "submit_seconds" in row]
            ),
            "p95_client_elapsed_seconds": p95(
                [row["client_elapsed_seconds"] for row in completed]
            ),
        }
        results = {"summary": summary, "batches": rows, "before": before}
        try:
            results["after"] = admin.request("/api/v1/metrics")
        finally:
            save_results(output, results)
        print(json.dumps(summary, indent=2))
        return 0 if all(row["conclusion"] == "success" for row in rows) else 1
    finally:
        for account in accounts:
            try:
                admin.request(
                    f"/api/v1/admin/users/{account['id']}/revoke", method="POST"
                )
            except Exception:
                print("Could not revoke account:", account["id"], flush=True)


if __name__ == "__main__":
    raise SystemExit(main())
