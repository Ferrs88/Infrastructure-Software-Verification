import hashlib
import json
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.append(str(ROOT / "runner"))
from github_files import download_files
from client import save_results

EXAMPLE = ROOT / "examples/report"
IMAGES = {
    "tlc": "verification/report-tlc:1.7.4",
    "memory-experiment": "verification/report-memory:dev",
}
HASHES = {
    "TwoPhase.tla": "e6e72ed0097cca55e80b97af33c3bc54792a504bcbdf639d6d9c666f49c17817",
    "TwoPhase.cfg": "6f443b596657a26c817ee130a89c0ba84aa1cd06a60d07db449d06382de4fd87",
    "TCommit.tla": "98974d8c5ee007f4f62188737c20c7dcdb05af099cc53a59c8b8651331fd925d",
}


def github_job():
    return json.loads((ROOT / "controller/static/two-phase.json").read_text())


def fetch_modules():
    source = github_job()["source"]
    with tempfile.TemporaryDirectory() as temp:
        download_files(source, temp)
        modules = {}
        for path in source["paths"]:
            file = Path(temp) / path
            if hashlib.sha256(file.read_bytes()).hexdigest() != HASHES[file.name]:
                raise RuntimeError("Source digest mismatch for " + path)
            modules[file.name] = file.read_text(encoding="utf-8")
        return modules


def recovery_job(modules, count, lose):
    job = github_job()
    members = ", ".join("r" + str(i) for i in range(1, count + 1))
    cfg = (EXAMPLE / "Recovery.cfg").read_text().replace("r1, r2, r3", members)
    files = {name: modules[name] for name in ("TwoPhase.tla", "TCommit.tla")}
    files["Recovery.tla"] = (EXAMPLE / "Recovery.tla").read_text()
    files["Recovery.cfg"] = cfg
    job["source"] = {"type": "inline", "files": files}
    label = "Lost decision" if lose else "Durable decision"
    job["verification"] = {
        "entrypoint": "Recovery.tla",
        "config": "Recovery.cfg",
        "name": f"{label}, {count} participants",
        "parameter_sets": [{"LoseDecision": lose}],
    }
    return job


def memory_job(direct):
    job = json.loads((ROOT / "examples/memory-retry.json").read_text())
    if direct:
        job["resources"]["memory_min_mb"] = 512
        job["verification"]["name"] = "Memory control, start at 512 MB"
    return job


def check_run(case, run, docker):
    attempts = run["attempts"]
    data = run["metrics"]
    if case in ("retry", "direct"):
        if run["status"] != "SUCCEEDED" or data.get("allocated_MB") != 320:
            return False
        expected = [("runner-large", 2048, 512, "SUCCEEDED")]
        if case == "retry":
            expected.insert(0, ("runner-small", 256, 256, "RESOURCE_EXHAUSTED"))
            if len(run["retry_events"]) != 1:
                return False
            event = run["retry_events"][0]
            if event["cause"] != "out_of_memory" or event["runner_changed"] is not True:
                return False
            if docker and event["docker_oom_killed"] is not True:
                return False
            if not docker and attempts[0]["failure"].get("mechanism") != "RLIMIT_AS":
                return False
        return [
            (a["runner_id"], a["runner_capacity_MB"], a["memory_mb"], a["status"])
            for a in attempts
        ] == expected
    if case == "lost-3":
        return (
            run["status"] == "VIOLATED"
            and (run["failure"] or {}).get("property") == "Agreement"
            and len(run.get("trace") or []) == 12
        )
    expected = {
        "github": 288,
        "durable-3": 360,
        "durable-4": 1840,
        "durable-5": 9888,
        "durable-6": 54976,
    }
    return (
        run["status"] == "SUCCEEDED"
        and data.get("distinct_states") == expected[case]
        and data.get("states_left") == 0
    )


def run_suite(client, output, repeats, docker=True, environment=None):
    for name, image in IMAGES.items():
        client.request(
            "/api/v1/admin/verifiers",
            {"name": name, "image": image, "version": image.split(":")[1]},
        )
    modules = fetch_modules()
    cases = {"github": github_job()}
    for n in range(3, 7):
        cases[f"durable-{n}"] = recovery_job(modules, n, 0)
    cases["lost-3"] = recovery_job(modules, 3, 1)
    cases["direct"] = memory_job(True)
    cases["retry"] = memory_job(False)

    summary = {
        "total": len(cases) * repeats,
        "passed": 0,
        "failed": 0,
        "complete": False,
    }
    results = {
        "summary": summary,
        "mode": "docker" if docker else "linux-process",
        "repetitions": repeats,
        "source": {**github_job()["source"], "sha256": HASHES},
        "runners": client.request("/api/v1/runners"),
        "runs": [],
    }
    if environment:
        results["environment"] = environment
    for repeat in range(1, repeats + 1):
        for case, payload in cases.items():
            batch = client.submit(payload)["id"]
            print(repeat, case, batch, flush=True)
            timed_out = False
            try:
                report = client.wait(batch, timeout=180, interval=0.5)
            except TimeoutError:
                report = client.request("/api/v1/jobs/" + batch + "/report")
                timed_out = True
            run = report["runs"][0]
            passed = (
                not timed_out
                and len(report["runs"]) == 1
                and check_run(case, run, docker)
            )
            row = {
                "repeat": repeat,
                "case": case,
                "passed": passed,
                "batch_id": batch,
                "run_id": run["id"],
                "status": run["status"],
                "verifier": report["verifier"],
                "parameters": run["parameters"],
                "metrics": run["metrics"],
                "performance": run["performance"],
                "attempts": run["attempts"],
                "retry_events": run["retry_events"],
            }
            for key in ("failure", "trace", "violation"):
                if run.get(key):
                    row[key] = run[key]
            if not passed:
                row["progress"] = run["progress"]
                row["diagnostics"] = (run.get("result") or {}).get("diagnostics")
            if timed_out:
                row["timed_out"] = True
            results["runs"].append(row)
            summary["passed" if passed else "failed"] += 1
            summary["complete"] = (
                not timed_out and len(results["runs"]) == summary["total"]
            )
            save_results(output, results)
            print("PASS" if passed else "FAIL", run["status"], run["id"], flush=True)
            for event in run["retry_events"]:
                print(
                    f"{event['from_runner']} ({event['from_limit_MB']} MB) -> {event['to_runner']} ({event['to_limit_MB']} MB)"
                )
            if timed_out:
                raise RuntimeError(f"Timed out waiting for {batch}. See {output}")
    print(
        f"{summary['passed']} of {summary['total']} checks met expectations. Results: {output}"
    )
    if summary["failed"]:
        raise RuntimeError(f"Unexpected results. See {output}")
