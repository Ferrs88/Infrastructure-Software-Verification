import json
import os
import re
import shutil
from pathlib import Path, PurePosixPath
from parameters import parameter_literal

WORKSPACE = Path("/workspace")
JOB_DIR = Path("/job")
JOB_DIR.mkdir(exist_ok=True)


def write_json(name, value):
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
