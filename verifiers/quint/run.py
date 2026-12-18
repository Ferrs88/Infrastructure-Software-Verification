import json
import os
import re
import shutil
import subprocess
import time
from pathlib import Path

WORKSPACE = Path("/workspace")
JOB = Path("/job")
MODES = ("parse", "typecheck", "test", "run", "verify")
FLAGS = {
    "--main": ("all", r"[A-Za-z_][A-Za-z0-9_]*"),
    "--invariant": ("run,verify", r"[A-Za-z_][A-Za-z0-9_]*"),
    "--init": ("run,verify", r"[A-Za-z_][A-Za-z0-9_]*"),
    "--step": ("run,verify", r"[A-Za-z_][A-Za-z0-9_]*"),
    "--max-steps": ("run,verify", r"[0-9]{1,4}"),
    "--max-samples": ("run,test", r"[0-9]{1,6}"),
    "--verbosity": ("all", r"[0-5]"),
    "--backend": ("verify", r"tlc"),
    "--match": ("test", r"[A-Za-z_][A-Za-z0-9_]*"),
}


def write_json(name, value):
    target = JOB / name
    temp = JOB / (name + ".tmp")
    temp.write_text(json.dumps(value))
    os.replace(temp, target)


def progress(stage, detail, started):
    write_json(
        "progress.json", {"stage": stage, "detail": detail, "started_at": started}
    )


def safe_file(name):
    if not isinstance(name, str) or not name or "\\" in name or "\x00" in name:
        raise ValueError("Invalid path")
    path = Path(name)
    if path.is_absolute() or ".." in path.parts:
        raise ValueError("Invalid path")
    target = (WORKSPACE / path).resolve()
    if not target.is_file() or not target.is_relative_to(WORKSPACE.resolve()):
        raise ValueError("Source file not found: " + name)
    return target


def copy_builtin(source):
    if source.get("type") != "builtin":
        return
    name = source.get("name", "")
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}", name):
        raise ValueError("Invalid builtin test name")
    folder = Path("/opt/verifier-tests") / name
    if not folder.is_dir():
        raise ValueError("Unknown builtin test")
    shutil.copytree(folder, WORKSPACE, dirs_exist_ok=True)


def validate_args(args, mode):
    if not isinstance(args, list) or len(args) > 12:
        raise ValueError("Too many custom arguments")
    for arg in args:
        if not isinstance(arg, str) or len(arg) > 120:
            raise ValueError("Invalid custom argument")
        name, separator, value = arg.partition("=")
        if not separator or name not in FLAGS:
            raise ValueError("Only approved --flag=value arguments are allowed")
        modes, pattern = FLAGS[name]
        if modes != "all" and mode not in modes.split(","):
            raise ValueError("Flag not supported by this Quint mode")
        if not re.fullmatch(pattern, value):
            raise ValueError("Invalid value for " + name)
    return args


def run():
    job = json.loads((JOB / "job.json").read_text())
    verification = job["verification"]
    stages = []
    started = time.time()
    progress("preparation", "Preparing Quint files", started)
    copy_builtin(job.get("source", {}))
    entry = safe_file(verification["entrypoint"])
    if entry.suffix != ".qnt":
        raise ValueError("Expected .qnt file")
    if verification.get("config"):
        raise ValueError("Quint does not use .cfg files")
    if verification.get("parameters"):
        raise ValueError(
            "Quint parameter rewriting is not yet supported; use separate Quint source files"
        )
    options = verification.get("quint", {})
    mode = options.get("mode", "typecheck")
    if mode not in MODES:
        raise ValueError("Invalid Quint mode")
    args = validate_args(verification.get("custom_args", []), mode)
    if mode == "verify" and not any(x.startswith("--backend=") for x in args):
        args = ["--backend=tlc", *args]
    stages.append(
        {"name": "preparation", "duration_seconds": round(time.time() - started, 2)}
    )
    started = time.time()
    progress(mode, "Running quint " + mode, started)
    command = ["quint", mode, *args, str(entry.relative_to(WORKSPACE))]
    process = subprocess.run(command, cwd=WORKSPACE, capture_output=True, text=True)
    output = process.stdout + "\n" + process.stderr
    stages.append({"name": mode, "duration_seconds": round(time.time() - started, 2)})
    violated = mode in ("run", "verify") and bool(
        re.search(r"(?i)(invariant.{0,100}violat|found.{0,70}counterexample)", output)
    )
    failed = process.returncode != 0
    status = "violated" if violated else "failed" if failed else "succeeded"
    result = {
        "status": status,
        "summary": (
            "Quint " + mode + " completed"
            if not failed and not violated
            else "Quint " + mode + " reported a problem"
        ),
        "stages": stages,
        "diagnostics": {
            "exit_code": process.returncode,
            "output_tail": output[-12000:],
        },
    }
    if failed or violated:
        errors = [
            line.strip()
            for line in output.splitlines()
            if re.search(r"(?i)(error|violat|failed|counterexample)", line)
        ]
        result["failure"] = {
            "stage": mode,
            "kind": "invariant_violation" if violated else "quint_error",
            "message": errors[0][:500] if errors else "See Quint output",
        }
    write_json("result.json", result)


try:
    run()
except (ValueError, KeyError, OSError) as exc:
    write_json(
        "result.json",
        {
            "status": "invalid_input",
            "failure": {
                "stage": "preparation",
                "kind": "invalid_input",
                "message": str(exc),
            },
        },
    )
except Exception as exc:
    write_json(
        "result.json",
        {
            "status": "tool_error",
            "failure": {
                "stage": "execution",
                "kind": "tool_error",
                "message": str(exc),
            },
        },
    )
