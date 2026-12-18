import json
import os
import re
import shutil
import subprocess
import time
from pathlib import Path

from common import apply_parameters, prepare_source, safe_file, write_json

JOB = Path("/job")


def save_result(result):
    write_json("result.json", result)


def progress(stage, detail, started):
    write_json(
        "progress.json", {"stage": stage, "detail": detail, "started_at": started}
    )


def run():
    job = json.loads((JOB / "job.json").read_text())
    verification = job["verification"]
    stages = []
    start = time.time()
    progress("preparation", "Copying proof and applying parameters", start)
    prepare_source(job.get("source", {}))
    entry = safe_file(verification["entrypoint"])
    if entry.suffix != ".tla":
        raise ValueError("TLAPS requires a .tla proof module")
    if verification.get("config"):
        raise ValueError("TLAPS uses TLA+ proofs, not TLC .cfg files")
    parameters = verification.get("parameters", {})
    if parameters:
        apply_parameters(parameters, verification.get("parameter_file"))
    stages.append(
        {"name": "preparation", "duration_seconds": round(time.time() - start, 2)}
    )
    args = verification.get("custom_args", [])
    if args not in ([], ["-C"]):
        raise ValueError("TLAPS only accepts the optional -C argument")
    start = time.time()
    progress("proof_checking", "Running tlapm", start)
    command = ["tlapm", *args, str(entry.relative_to(Path("/workspace")))]
    process = subprocess.run(command, cwd="/workspace", capture_output=True, text=True)
    output = process.stdout + "\n" + process.stderr
    stages.append(
        {"name": "proof_checking", "duration_seconds": round(time.time() - start, 2)}
    )
    failed = process.returncode != 0 or bool(
        re.search(r"(?i)\b(?:unproved|not proved|proof failed)\b", output)
    )
    result = {
        "status": "failed" if failed else "succeeded",
        "summary": (
            "Proof obligations could not all be discharged"
            if failed
            else "TLAPS proof check completed"
        ),
        "stages": stages,
        "diagnostics": {
            "exit_code": process.returncode,
            "output_tail": output[-12000:],
        },
    }
    if failed:
        errors = [
            line.strip()
            for line in output.splitlines()
            if re.search(r"(?i)\b(error|unproved|failed)\b", line)
        ]
        result["failure"] = {
            "kind": "proof_failure",
            "stage": "proof_checking",
            "message": (
                errors[0][:500]
                if errors
                else "Check TLAPS output for failed obligations"
            ),
        }
    save_result(result)


try:
    run()
except (ValueError, KeyError, OSError) as exc:
    save_result(
        {
            "status": "invalid_input",
            "failure": {
                "stage": "preparation",
                "kind": "invalid_input",
                "message": str(exc),
            },
        }
    )
except Exception as exc:
    save_result(
        {
            "status": "tool_error",
            "failure": {
                "stage": "proof_checking",
                "kind": "tool_error",
                "message": str(exc),
            },
        }
    )
