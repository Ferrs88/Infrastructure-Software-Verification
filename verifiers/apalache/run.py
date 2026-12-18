import collections
import json
import os
import re
import shutil
import subprocess
import time
from pathlib import Path
from pathlib import PurePosixPath

from parameters import parameter_literal

WORKSPACE = Path("/workspace")
JOB_DIR = Path("/job")


def save_json(name, value):
    target = JOB_DIR / name
    temp = JOB_DIR / (name + ".tmp")
    with open(temp, "w") as file:
        json.dump(value, file)
    os.replace(temp, target)


def safe_file(name):
    if not isinstance(name, str) or not name or "\\" in name or "\x00" in name:
        raise ValueError("Invalid file path")
    path = PurePosixPath(name)
    if path.is_absolute() or ".." in path.parts:
        raise ValueError("Invalid file path")
    target = WORKSPACE.joinpath(*path.parts)
    if not target.is_file() or not target.resolve().is_relative_to(WORKSPACE.resolve()):
        raise ValueError("File not found: " + name)
    return target


def prepare_source(source):
    if source.get("type") != "builtin":
        return
    name = source.get("name", "")
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}", name):
        raise ValueError("Invalid built-in test name")
    directory = Path("/opt/verifier-tests") / name
    if not directory.is_dir():
        raise ValueError("Unknown built-in test")
    shutil.copytree(directory, WORKSPACE, dirs_exist_ok=True)


def apply_parameters(parameters, parameter_file=None):
    if not isinstance(parameters, dict):
        raise ValueError("Invalid parameters")
    for name, value in parameters.items():
        if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]*", name):
            raise ValueError("Invalid parameter name")
        literal = parameter_literal(value)
        pattern = re.compile(
            r"^(\s*" + re.escape(name) + r"\s*==\s*)([^\n\r]+)$", re.MULTILINE
        )
        candidates = []
        files = (
            [safe_file(parameter_file)] if parameter_file else WORKSPACE.rglob("*.tla")
        )
        for file in files:
            if file.is_symlink():
                continue
            contents = file.read_text(encoding="utf-8")
            count = len(pattern.findall(contents))
            if count:
                candidates.append((file, contents, count))
        if sum(item[2] for item in candidates) != 1:
            raise ValueError("Expected one single-line definition for " + name)
        file, contents, _ = candidates[0]
        file.write_text(
            pattern.sub(lambda m: m.group(1) + literal, contents, count=1),
            encoding="utf-8",
        )


def identifier(value):
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]*", value):
        raise ValueError("Expected a valid TLA+ operator name")
    return value


def itf_trace(folder):
    files = sorted(folder.rglob("*.itf.json"))
    if not files:
        return []
    with open(files[0]) as file:
        data = json.load(file)
    trace = []
    for position, state in enumerate(data.get("states", [])[:40], 1):
        if not isinstance(state, dict):
            continue
        values = {key: value for key, value in state.items() if not key.startswith("#")}
        lines = [
            name + " = " + json.dumps(value, ensure_ascii=False)
            for name, value in values.items()
        ]
        trace.append({"state": position, "text": "\n".join(lines)[:4000]})
    return trace


def parse_result(output, exit_code, folder, limit, checked_property=None):
    result = {
        "status": "tool_error",
        "metrics": {"bound": limit},
        "diagnostics": {"exit_code": exit_code, "output_tail": output[-12000:]},
    }
    trace = itf_trace(folder)
    if re.search(r"OutOfMemoryError|Java heap space|out of memory", output, re.I):
        result["status"] = "resource_exhausted"
        result["failure"] = {
            "stage": "model_checking",
            "kind": "out_of_memory",
            "message": "Apalache ran out of memory",
        }
    elif re.search(
        r"state invariant \d+ violated|Checker has found an error|Deadlock reached|temporal property.{0,60}violated",
        output,
        re.I,
    ):
        result["status"] = "violated"
        deadlock = "Deadlock reached" in output
        kind = "deadlock" if deadlock else "invariant_violation"
        message = "Deadlock reached" if deadlock else "Apalache found a counterexample"
        result["failure"] = {
            "stage": "model_checking",
            "kind": kind,
            "message": message,
        }
        if checked_property:
            result["failure"]["property"] = checked_property
        if trace:
            result["trace"] = trace
            result["metrics"]["trace_steps"] = len(trace)
    elif (
        re.search(r"The outcome is:\s*NoError|EXITCODE:\s*OK", output, re.I)
        or exit_code == 0
    ):
        result["status"] = "succeeded"
        result["summary"] = "No counterexample found within the checked bound"
        if trace:
            result["example_trace"] = trace
    else:
        invalid = re.search(
            r"parse error|type error|typecheck|typing error|semantic error|syntax error|unsupported expression",
            output,
            re.I,
        )
        result["status"] = "invalid_input" if invalid else "tool_error"
        errors = re.findall(r"(?:ERROR|Error|Exception):?\s+([^\n]+)", output)
        result["failure"] = {
            "stage": "model_checking",
            "kind": "invalid_model" if invalid else "apalache_error",
            "message": (
                errors[-1][:500] if errors else "Apalache failed; inspect diagnostics"
            ),
        }
    return result


def main():
    with open(JOB_DIR / "job.json") as file:
        job = json.load(file)
    verification = job.get("verification", {})
    apalache = verification.get("apalache", {}) or {}
    stages = []
    current = None
    phase_start = 0

    def phase(name, detail):
        nonlocal current, phase_start
        now = time.time()
        if current:
            stages.append(
                {"name": current, "duration_seconds": round(now - phase_start, 2)}
            )
        current = name
        phase_start = now
        save_json(
            "progress.json", {"stage": name, "detail": detail[:300], "started_at": now}
        )

    try:
        if verification.get("language", "tla") != "tla":
            raise ValueError("Apalache adapter expects translated TLA+ source")
        phase("preparing_model", "Preparing model and parameter values")
        prepare_source(job.get("source", {}))
        apply_parameters(
            verification.get("parameters", {}), verification.get("parameter_file")
        )
        entry = safe_file(verification["entrypoint"])
        config = verification.get("config")
        cfg = safe_file(config) if config else None
        if not isinstance(apalache, dict):
            raise ValueError("Invalid Apalache settings")
        mode = apalache.get("mode", "bounded")
        if mode not in ("bounded", "simulate", "inductive"):
            raise ValueError("Unsupported Apalache mode")
        length = apalache.get("length", 10)
        if type(length) is not int or not 0 <= length <= 1000:
            raise ValueError("Apalache bound must be between 0 and 1000")
        initial = apalache.get("init")
        if initial:
            initial = identifier(initial)
        next_action = apalache.get("next")
        if next_action:
            next_action = identifier(next_action)
        invariant = apalache.get("invariant")
        if invariant:
            invariant = identifier(invariant)
        property_name = apalache.get("property")
        if property_name:
            property_name = identifier(property_name)
        temporal_name = apalache.get("temporal")
        if temporal_name:
            temporal_name = identifier(temporal_name)
        run_safety = apalache.get("run_safety", True)
        run_temporal = apalache.get("run_temporal", False)
        if type(run_safety) is not bool or type(run_temporal) is not bool:
            raise ValueError("Invalid check selection")
        if not run_safety and not run_temporal:
            raise ValueError("Select a safety or temporal check")
        if run_temporal and not temporal_name:
            raise ValueError("Temporal property operator required")
        if mode == "inductive" and not run_safety:
            raise ValueError("Inductive mode requires a safety check")
        if mode == "inductive" and not invariant:
            raise ValueError("Inductive mode needs an invariant operator")
        max_run = apalache.get("max_run", 20)
        if type(max_run) is not int or not 1 <= max_run <= 1000:
            raise ValueError("max_run must be between 1 and 1000")
        commands = []
        if mode == "inductive":
            commands = [
                ("induction_initial", initial or "Init", invariant, 0, None),
                ("induction_step", invariant, invariant, 1, None),
            ]
            if property_name:
                commands.append(
                    ("induction_property", invariant, property_name, 0, None)
                )
        elif run_safety:
            commands.append(
                (
                    "simulation" if mode == "simulate" else "bounded_safety",
                    initial,
                    invariant,
                    length,
                    None,
                )
            )
        if run_temporal:
            commands.append(("bounded_temporal", initial, None, length, temporal_name))
        extras = verification.get("custom_args", [])
        if not isinstance(extras, list) or len(extras) > 12:
            raise ValueError("Invalid extra arguments")
        allowed = {
            "--no-deadlock": r"true|false",
            "--timeout-smt": r"[0-9]{1,5}",
            "--algo": r"incremental|offline",
            "--smt-solver": r"z3|cvc5",
        }
        for arg in extras:
            if not isinstance(arg, str) or len(arg) > 120:
                raise ValueError("Invalid verifier argument")
            name, sep, value = arg.partition("=")
            if not sep or name not in allowed or not re.fullmatch(allowed[name], value):
                raise ValueError("Unsupported Apalache argument")
        memory = int(job.get("memory_mb", 4096))
        env = dict(os.environ)
        env["JVM_ARGS"] = "-Xmx" + str(max(256, int(memory * 0.65))) + "m"
        limited = mode != "inductive" or run_temporal
        overall = {
            "status": "succeeded",
            "checks": [],
            "stages": stages,
            "method": mode,
            "bound": length if limited else None,
            "guarantee": "bounded" if limited else "inductive",
            "selected_properties": {
                "safety": invariant,
                "property": property_name,
                "temporal": temporal_name,
            },
        }
        for index, (stage, init, inv, bound, temporal) in enumerate(commands):
            phase(
                stage,
                "Checking "
                + (temporal or inv or "configured properties")
                + " (bound "
                + str(bound)
                + ")",
            )
            folder = JOB_DIR / ("apalache-" + str(index))
            folder.mkdir(parents=True, exist_ok=True)
            launcher = "/opt/apalache/bin/apalache-mc"
            if not Path(launcher).is_file():
                raise FileNotFoundError("Apalache executable not found: " + launcher)
            simulated = stage == "simulation"
            command = [
                launcher,
                "--run-dir=" + str(folder),
                "simulate" if simulated else "check",
                "--length=" + str(bound),
                "--output-traces",
                *extras,
            ]
            if init:
                command.append("--init=" + init)
            if next_action:
                command.append("--next=" + next_action)
            if cfg:
                command.append("--config=" + str(cfg))
            if inv:
                command.append("--inv=" + inv)
            if temporal:
                command.append("--temporal=" + temporal)
            if simulated:
                command.append("--max-run=" + str(max_run))
            command.append(str(entry))
            proc = subprocess.Popen(
                command,
                cwd=entry.parent,
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                bufsize=1,
            )
            lines = collections.deque()
            stored = 0
            with open(JOB_DIR / "output.log", "a") as logfile:
                logfile.write("\n" + stage + ": " + " ".join(command[:-1]) + "\n")
                for line in proc.stdout:
                    logfile.write(line)
                    logfile.flush()
                    lines.append(line)
                    stored += len(line)
                    while stored > 60000 and lines:
                        stored -= len(lines.popleft())
                    if "Step " in line or "PASS #" in line or "step " in line.lower():
                        match = re.search(r"(?:Step|PASS #)\s*(\d+)", line, re.I)
                        progress = {
                            "stage": stage,
                            "detail": line.strip()[:300],
                            "started_at": phase_start,
                            "max_steps": bound,
                            "method": (
                                "inductive"
                                if stage.startswith("induction")
                                else "bounded"
                            ),
                        }
                        if match:
                            progress["steps_checked"] = int(match.group(1))
                        save_json("progress.json", progress)
            exit_code = proc.wait()
            output = "".join(lines)
            check = parse_result(output, exit_code, folder, bound, temporal or inv)
            overall["checks"].append(
                {
                    "name": stage,
                    "status": check["status"],
                    "bound": bound,
                    "kind": (
                        "temporal"
                        if temporal
                        else "inductive" if stage.startswith("induction") else "safety"
                    ),
                    "property": temporal or inv,
                }
            )
            if check.get("example_trace") and not overall.get("example_trace"):
                overall["example_trace"] = check["example_trace"]
            if check["status"] != "succeeded":
                overall.update(check)
                if "failure" in overall:
                    overall["failure"]["stage"] = stage
                break
        if overall["status"] == "succeeded":
            if mode == "inductive":
                overall["summary"] = "Inductive invariant checks passed" + (
                    "; bounded temporal check passed" if run_temporal else ""
                )
            elif mode == "simulate":
                overall["summary"] = (
                    "No counterexample observed during simulation; this is not a proof"
                )
            else:
                overall["summary"] = (
                    "No counterexample found within "
                    + str(length)
                    + " steps; not an unbounded proof"
                )
        phase("processing_result", "Writing result")
        overall["stages"] = [
            item for item in stages if item["name"] != "processing_result"
        ]
        save_json("result.json", overall)
    except Exception as error:
        if current:
            stages.append(
                {
                    "name": current,
                    "duration_seconds": round(time.time() - phase_start, 2),
                }
            )
        invalid = isinstance(error, (ValueError, KeyError))
        save_json(
            "result.json",
            {
                "status": "invalid_input" if invalid else "tool_error",
                "failure": {
                    "stage": current or "preparing_model",
                    "kind": "input_error" if invalid else "apalache_error",
                    "message": str(error)[:3000],
                },
                "stages": stages,
            },
        )


if __name__ == "__main__":
    main()
