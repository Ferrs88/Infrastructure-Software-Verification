import argparse
import json
from pathlib import Path

from client import client_from_env


def prepare_job(path, source_dir=None):
    job = json.loads(Path(path).read_text())
    if source_dir:
        root = Path(source_dir)
        if not root.is_dir():
            raise ValueError("Source directory not found")
        files = {}
        for file in sorted(root.rglob("*")):
            if (
                file.is_symlink()
                or not file.is_file()
                or file.suffix not in (".tla", ".cfg", ".qnt", ".json")
            ):
                continue
            relative = file.relative_to(root)
            if any(part.startswith(".") for part in relative.parts):
                continue
            files[relative.as_posix()] = file.read_text(encoding="utf-8")
        if (
            not files
            or len(files) > 50
            or sum(len(v.encode()) for v in files.values()) > 1048576
        ):
            raise ValueError(
                "Select a source directory with 1-50 model files, up to 1 MB total"
            )
        job["source"] = {"type": "inline", "files": files}
    return job


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("job")
    parser.add_argument("--source-dir")
    parser.add_argument(
        "--version", help="An exact verifier version, default or latest"
    )
    parser.add_argument("--output", default="verification-report.json")
    parser.add_argument("--timeout", type=int, default=600)
    parser.add_argument("--admin", action="store_true")
    args = parser.parse_args()
    client = client_from_env(args.admin)
    job = prepare_job(args.job, args.source_dir)
    if args.version:
        job["verifier"]["version"] = args.version
    created = client.submit(job)
    print(
        "Verifier:",
        created["verifier"]["name"],
        created["verifier"]["version"],
        flush=True,
    )
    batch_id = created["id"]
    print("Batch ID:", batch_id, flush=True)
    for run in created["runs"]:
        print("Run ID:", run["id"], flush=True)
    try:
        report = client.wait(batch_id, args.timeout)
    except TimeoutError:
        report = client.request(f"/api/v1/jobs/{batch_id}/report")
    output = Path(args.output)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(report, indent=2))
    print("Conclusion:", report["conclusion"])
    return {"success": 0, "violation": 2, "pending": 124}.get(report["conclusion"], 1)


if __name__ == "__main__":
    raise SystemExit(main())
