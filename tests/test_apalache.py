import importlib.util
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "verifiers" / "apalache"))
spec = importlib.util.spec_from_file_location(
    "apalache_adapter", ROOT / "verifiers" / "apalache" / "run.py"
)
adapter = importlib.util.module_from_spec(spec)
spec.loader.exec_module(adapter)


def test_bounded_success(tmp_path):
    result = adapter.parse_result(
        "The outcome is: NoError\nEXITCODE: OK", 0, tmp_path, 10
    )
    assert result["status"] == "succeeded"
    assert result["metrics"]["bound"] == 10
    assert "within" in result["summary"]


def test_violation_trace(tmp_path):
    directory = tmp_path / "run1"
    directory.mkdir()
    (directory / "counterexample1.itf.json").write_text(
        json.dumps(
            {
                "vars": ["x"],
                "states": [
                    {"#meta": {"index": 0}, "x": {"#bigint": "0"}},
                    {"#meta": {"index": 1}, "x": {"#bigint": "1"}},
                ],
            }
        )
    )
    result = adapter.parse_result(
        "State 1: state invariant 0 violated.\nThe outcome is: Error",
        12,
        tmp_path,
        10,
        "NeverOne",
    )
    assert result["status"] == "violated"
    assert result["failure"]["property"] == "NeverOne"
    assert result["trace"][1]["state"] == 2
    assert '"#bigint": "1"' in result["trace"][1]["text"]


def test_memory_failure(tmp_path):
    result = adapter.parse_result(
        "java.lang.OutOfMemoryError: Java heap space", 1, tmp_path, 5
    )
    assert result["status"] == "resource_exhausted"
    assert result["failure"]["kind"] == "out_of_memory"


def test_source_parameter_replacement(tmp_path):
    old = adapter.WORKSPACE
    try:
        adapter.WORKSPACE = tmp_path
        (tmp_path / "ApalacheCounter.tla").write_text("MaxEpoch == 2\nNext == TRUE\n")
        adapter.apply_parameters({"MaxEpoch": 10})
        assert "MaxEpoch == 10" in (tmp_path / "ApalacheCounter.tla").read_text()
    finally:
        adapter.WORKSPACE = old


def test_reject_unsafe_builtin(tmp_path):
    try:
        adapter.prepare_source({"type": "builtin", "name": "../secrets"})
    except ValueError:
        return
    assert False


def test_inductive_validation():
    assert adapter.identifier("WithinBound") == "WithinBound"
    try:
        adapter.identifier("WithinBound; rm -rf /")
    except ValueError:
        return
    assert False
