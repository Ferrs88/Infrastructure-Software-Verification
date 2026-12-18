import importlib.util
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "controller"))

from batches import expand_runs
from commands import validate_custom_args


def test_quint_entrypoint_allowed():
    runs = expand_runs({"entrypoint": "Counter.qnt"}, ".qnt")
    assert len(runs) == 1
    assert runs[0]["entrypoint"] == "Counter.qnt"


def test_quint_wrong_entrypoint_rejected():
    try:
        expand_runs({"entrypoint": "Counter.tla"}, ".qnt")
        assert False
    except ValueError:
        pass


def test_custom_args_accept_quint_flags():
    args = ["--invariant=safe", "--max-steps=20"]
    assert validate_custom_args("quint", args, "run") == args


def test_custom_args_reject_shell():
    for args in ([";rm -rf /"], ["--main=$(whoami)"], ["--backend=apalache"]):
        try:
            validate_custom_args("quint", args, "verify")
            assert False
        except ValueError:
            pass


def test_tlaps_flags():
    assert validate_custom_args("tlaps", ["-C"]) == ["-C"]
    try:
        validate_custom_args("tlaps", ["--exec=sh"])
        assert False
    except ValueError:
        pass


def test_other_verifier_not_allowed_custom_flags():
    try:
        validate_custom_args("tlc", ["--help"])
        assert False
    except ValueError:
        pass
