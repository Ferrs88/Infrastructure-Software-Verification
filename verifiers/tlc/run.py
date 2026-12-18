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
JOB_DIRECTORY = Path("/job")
JAR = "/opt/tla/tla2tools.jar"


def save_json(name, data):
    target = JOB_DIRECTORY / name
    temporary = JOB_DIRECTORY / (name + ".tmp")
    with open(temporary, "w") as file:
        json.dump(data, file)
    os.replace(temporary, target)


def safe_file(name):
    if not isinstance(name, str) or not name or "\\" in name or "\x00" in name:
        raise ValueError("Invalid file name")
    path = PurePosixPath(name)
    if path.is_absolute() or ".." in path.parts:
        raise ValueError("Invalid file name")
    file = WORKSPACE.joinpath(*path.parts)
    if not file.is_file() or not file.resolve().is_relative_to(WORKSPACE.resolve()):
        raise ValueError("File not found: " + name)
    return file


def prepare_source(source):
    if source.get("type") == "builtin":
        name = source.get("name", "")
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}", name):
            raise ValueError("Invalid built-in test name")
        directory = Path("/opt/verifier-tests") / name
        if not directory.is_dir():
            raise ValueError("Unknown built-in test")
        shutil.copytree(directory, WORKSPACE, dirs_exist_ok=True)


def apply_parameters(parameters, parameter_file=None):
    if not isinstance(parameters, dict):
        raise ValueError("Invalid parameter values")
    for name, number in parameters.items():
        if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]*", name):
            raise ValueError("Invalid parameter name")
        replacement = parameter_literal(number)
        pattern = re.compile(
            r"^(\s*" + re.escape(name) + r"\s*==\s*)([^\n\r]+)$", re.MULTILINE
        )
        matches = []
        files = (
            [safe_file(parameter_file)] if parameter_file else WORKSPACE.rglob("*.tla")
        )
        for file in files:
            if file.is_symlink():
                continue
            contents = file.read_text(encoding="utf-8")
            count = len(pattern.findall(contents))
            if count:
                matches.append((file, contents, count))
        if sum(item[2] for item in matches) != 1:
            raise ValueError("Expected exactly one single-line definition for " + name)
        file, contents, count = matches[0]
        replaced = pattern.sub(
            lambda match: match.group(1) + replacement, contents, count=1
        )
        file.write_text(replaced, encoding="utf-8")


def extract_trace(output):
    trace = []
    matches = re.findall(
        r"State\s+(\d+):[^\n]*\n(.*?)(?=\nState\s+\d+:|\n\d[\d,]* states generated|\Z)",
        output,
        re.DOTALL,
    )
    for number, text in matches:
        trace.append({"state": int(number), "text": text.strip()})
    return trace


def exploration_metrics(line, previous=None):
    metrics = dict(previous or {})
    patterns = {
        "states_generated": r"([\d,]+) states generated",
        "states_checked": r"Progress:\s*([\d,]+) states checked",
        "distinct_states": r"([\d,]+) distinct states(?: found)?",
        "states_left": r"([\d,]+) states left on queue",
        "depth": r"depth of the complete state graph search is ([\d,]+)",
    }
    for name, pattern in patterns.items():
        matches = re.findall(pattern, line, re.I)
        if matches:
            metrics[name] = int(matches[-1].replace(",", ""))
    if "distinct_states" in metrics and "states_left" in metrics:
        metrics["states_explored"] = max(
            0, metrics["distinct_states"] - metrics["states_left"]
        )
    return metrics


def configured_checks(path):
    if path is None:
        return []
    checks = []
    for line in path.read_text(encoding="utf-8").splitlines():
        match = re.match(
            r"^\s*(INVARIANT|PROPERTY)\s+([A-Za-z_][A-Za-z0-9_]*)\s*(?:\\\*.*)?$",
            line,
            re.I,
        )
        if match:
            checks.append(
                {
                    "kind": (
                        "safety"
                        if match.group(1).upper() == "INVARIANT"
                        else "temporal"
                    ),
                    "name": match.group(2),
                }
            )
    return checks


def extract_coverage(output):
    sections = list(
        re.finditer(r"(?mi)^.*Coverage statistics(?: at[^\n]*)?:?\s*$", output)
    )
    if not sections:
        return None
    lines = output[sections[-1].end() :].splitlines()
    items = []
    for line in lines[:200]:
        if not line.strip():
            if items:
                break
            continue
        match = re.match(
            r"^\s*(\|*\s*(?:<[^\n]+>|line \d+[^\n:]* of module [A-Za-z0-9_]+|[A-Za-z_][A-Za-z0-9_]*))\s*:\s*([\d,]+)(?::([\d,]+))?\s*$",
            line,
        )
        if match:
            item = {
                "action": match.group(1).strip(),
                "count": int(match.group(2).replace(",", "")),
            }
            if match.group(3) is not None:
                item["cost"] = int(match.group(3).replace(",", ""))
            items.append(item)
        elif items:
            break
    return {
        "kind": "action_evaluations",
        "actions": items[:100],
        "raw_excerpt": "\n".join(lines[:80])[:6000],
        "note": "TLC coverage counts action evaluations / distinct states; it is not a code coverage percentage.",
    }


def parse_result(output, exit_code, mode="modelcheck"):
    result = {
        "status": "failed",
        "properties": [],
        "metrics": {},
        "diagnostics": {"exit_code": exit_code, "output_tail": output[-12000:]},
    }
    invariant = re.search(
        r"Invariant\s+([A-Za-z_][A-Za-z0-9_]*)\s+is violated", output, re.IGNORECASE
    )
    if invariant:
        name = invariant.group(1)
        result["status"] = "violated"
        result["failure"] = {
            "stage": "model_checking",
            "kind": "invariant_violation",
            "property": name,
            "message": "Invariant " + name + " is violated",
        }
        result["properties"] = [{"name": name, "status": "violated"}]
        result["trace"] = extract_trace(output)
    elif "Deadlock reached" in output:
        result["status"] = "violated"
        result["failure"] = {
            "stage": "model_checking",
            "kind": "deadlock",
            "message": "TLC reached a deadlock",
        }
        result["trace"] = extract_trace(output)
    elif "OutOfMemoryError" in output or "Java heap space" in output:
        result["status"] = "resource_exhausted"
        result["failure"] = {
            "stage": "model_checking",
            "kind": "out_of_memory",
            "message": "Java ran out of memory",
        }
    elif exit_code == 0 and "No error has been found" in output:
        result["status"] = "succeeded"
    elif (
        mode == "simulate"
        and exit_code == 0
        and "Running Random Simulation" in output
        and re.search(r"(?m)^Finished in \d", output)
        and not re.search(
            r"(?mi)^(?:Error:|\*\*\* Errors:|Fatal error:|Exception in thread)", output
        )
        and "Semantic errors:" not in output
    ):
        result["status"] = "succeeded"
        result["summary"] = (
            "Random simulation completed without a reported violation. This does not establish that the model is safe."
        )
    else:
        error = re.search(r"Error:\s*(.+)", output, re.IGNORECASE)
        message = error.group(1).strip() if error else "TLC failed; see diagnostics"
        invalid = any(
            word in output
            for word in (
                "Parsing error",
                "Semantic errors",
                "Lexical error",
                "Syntax error",
            )
        )
        result["status"] = "invalid_input" if invalid else "failed"
        result["failure"] = {
            "stage": "model_checking",
            "kind": "tlc_error",
            "message": message,
        }
    location = re.search(
        r"line\s+(\d+),\s*col\s+(\d+).*?module\s+([A-Za-z0-9_]+)", output, re.IGNORECASE
    )
    if location and "failure" in result:
        result["failure"]["location"] = {
            "line": int(location.group(1)),
            "column": int(location.group(2)),
            "module": location.group(3),
        }
    result["metrics"].update(exploration_metrics(output))
    result["metrics"]["trace_steps"] = len(result.get("trace", []))
    coverage = extract_coverage(output)
    if coverage:
        result["coverage"] = coverage
    return result


def main():
    with open(JOB_DIRECTORY / "job.json") as file:
        job = json.load(file)
    source = job.get("source", {})
    verification = job["verification"]
    phases = []
    current = None
    phase_start = 0

    def phase(name, detail):
        nonlocal current, phase_start
        timestamp = time.time()
        if current is not None:
            phases.append(
                {"name": current, "duration_seconds": round(timestamp - phase_start, 2)}
            )
        current = name
        phase_start = timestamp
        save_json(
            "progress.json",
            {"stage": name, "detail": detail[:300], "started_at": timestamp},
        )

    try:
        phase("preparing_model", "Preparing TLA+ files and parameters")
        prepare_source(source)
        apply_parameters(
            verification.get("parameters", {}), verification.get("parameter_file")
        )
        entry = safe_file(verification["entrypoint"])
        config = verification.get("config")
        cfg_file = safe_file(config) if config else None
        cwd = entry.parent
        enabled_checks = configured_checks(cfg_file)
        if verification.get("language", "tla") == "pluscal":
            phase("pluscal_translation", "Translating PlusCal")
            translation = subprocess.run(
                ["java", "-cp", JAR, "pcal.trans", entry.name],
                cwd=cwd,
                capture_output=True,
                text=True,
            )
            if translation.returncode != 0:
                raise ValueError(
                    "PlusCal translation failed: "
                    + (translation.stdout + translation.stderr)[-3000:]
                )
        phase("tlc_loading", "Starting TLC and loading model")
        settings = verification.get("tlc", {})
        if not isinstance(settings, dict):
            raise ValueError("Invalid TLC settings")
        mode = settings.get("mode", "modelcheck")
        if mode not in ("modelcheck", "simulate"):
            raise ValueError("Invalid TLC execution mode")
        command = ["java", "-XX:+UseParallelGC", "-jar", JAR]
        if mode == "simulate":
            command += [
                "-simulate",
                "num=" + str(settings.get("simulation_runs", 100)),
                "-depth",
                str(settings.get("simulation_depth", 20)),
            ]
            if settings.get("seed") is not None:
                command += ["-seed", str(settings["seed"])]
        if settings.get("coverage_interval", 0):
            command += ["-coverage", str(settings["coverage_interval"])]
        allowed = {
            "-workers": r"(?:[1-9]|[1-5][0-9]|6[0-4])",
            "-coverage": r"[1-9][0-9]{0,2}",
            "-seed": r"[0-9]{1,18}",
            "-depth": r"[1-9][0-9]{0,4}",
        }
        single = {"-simulate", "-difftrace"}
        args = verification.get("custom_args", [])
        if not isinstance(args, list) or len(args) > 12:
            raise ValueError("Invalid TLC arguments")
        for arg in args:
            if not isinstance(arg, str):
                raise ValueError("Invalid TLC argument")
            flag, sep, value = arg.partition("=")
            if sep and flag in allowed and re.fullmatch(allowed[flag], value):
                command.extend([flag, value])
            elif not sep and flag in single:
                command.append(flag)
            else:
                raise ValueError("Unsupported TLC argument: " + arg[:60])
        if mode == "simulate" and any(
            arg.startswith("-simulate") or arg.startswith("-depth") for arg in args
        ):
            raise ValueError("Use TLC simulation settings instead of duplicate flags")
        if cfg_file:
            command.extend(["-config", str(cfg_file)])
        command.append(entry.name)
        proc = subprocess.Popen(
            command,
            cwd=cwd,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            bufsize=1,
        )
        lines = collections.deque()
        stored = 0
        counters = {}
        history = []
        with open(JOB_DIRECTORY / "output.log", "w") as logfile:
            for line in proc.stdout:
                logfile.write(line)
                logfile.flush()
                lines.append(line)
                stored += len(line)
                while stored > 50000 and lines:
                    stored -= len(lines.popleft())
                if current == "tlc_loading" and (
                    "Starting..." in line or "Computing initial states" in line
                ):
                    phase("model_checking", "Exploring model states")
                if any(
                    part in line.lower()
                    for part in (
                        "states generated",
                        "states checked",
                        "distinct states",
                        "states left on queue",
                        "depth of the complete",
                    )
                ):
                    updated = exploration_metrics(line, counters)
                    if updated != counters:
                        counters = updated
                        history.append(
                            {
                                "at_seconds": round(time.time() - phase_start, 1),
                                **counters,
                            }
                        )
                        history = history[-30:]
                    save_json(
                        "progress.json",
                        {
                            "stage": current,
                            "detail": line.strip()[:300],
                            "started_at": phase_start,
                            **counters,
                            "history": history,
                        },
                    )
        exit_code = proc.wait()
        phase("processing_result", "Parsing TLC output")
        output = "".join(lines)
        result = parse_result(output, exit_code, mode)
        if counters:
            result.setdefault("metrics", {}).update(counters)
            result["exploration_history"] = history
        if enabled_checks:
            result["checks"] = [
                {
                    **check,
                    "status": (
                        ("no_violation_observed" if mode == "simulate" else "succeeded")
                        if result["status"] == "succeeded"
                        else (
                            "violated"
                            if result.get("failure", {}).get("property")
                            == check["name"]
                            else "not_confirmed"
                        )
                    ),
                }
                for check in enabled_checks
            ]
        result["method"] = "simulation" if mode == "simulate" else "explicit_state"
        result["execution"] = {
            "mode": mode,
            "simulation_depth": (
                settings.get("simulation_depth") if mode == "simulate" else None
            ),
            "simulation_runs": (
                settings.get("simulation_runs", 100) if mode == "simulate" else None
            ),
            "random_seed": settings.get("seed"),
            "coverage_interval_minutes": settings.get("coverage_interval", 0),
        }
        result["command"] = command
        phase("finished", result["status"])
        result["stages"] = [item for item in phases if item["name"] != "finished"]
        save_json("result.json", result)
    except Exception as exc:
        if current is not None:
            phases.append(
                {
                    "name": current,
                    "duration_seconds": round(time.time() - phase_start, 2),
                }
            )
        result = {
            "status": "invalid_input" if isinstance(exc, ValueError) else "tool_error",
            "failure": {
                "stage": current or "preparing_model",
                "kind": "input_error",
                "message": str(exc)[:3000],
            },
            "stages": phases,
        }
        save_json("result.json", result)


if __name__ == "__main__":
    main()
