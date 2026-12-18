import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "verifiers" / "tlc"))
from run import parse_result, extract_trace


def test_invariant_trace():
    output = """Error: Invariant ExpectedTwo is violated.
State 1: <Initial predicate>
/\\ x = 0

State 2: <Increment>
/\\ x = 1

4 states generated, 3 distinct states found
"""
    result = parse_result(output, 12)
    assert result["status"] == "violated"
    assert result["failure"]["property"] == "ExpectedTwo"
    assert len(result["trace"]) == 2


def test_success():
    assert (
        parse_result("Model checking completed. No error has been found.", 0)["status"]
        == "succeeded"
    )


def test_java_oom():
    assert (
        parse_result("java.lang.OutOfMemoryError: Java heap space", 1)["status"]
        == "resource_exhausted"
    )


def test_safe_operator_replacement(tmp_path):
    import run

    old = run.WORKSPACE
    try:
        run.WORKSPACE = tmp_path
        model = tmp_path / "EpochCounter.tla"
        model.write_text("MaxEpoch == 2\nMC_Epochs == -1..MaxEpoch\n")
        run.apply_parameters({"MaxEpoch": 10})
        assert "MaxEpoch == 10" in model.read_text()
        assert "MC_Epochs == -1..MaxEpoch" in model.read_text()
    finally:
        run.WORKSPACE = old


def test_safe_set_replacement(tmp_path):
    import run

    old = run.WORKSPACE
    try:
        run.WORKSPACE = tmp_path
        model = tmp_path / "Model.tla"
        model.write_text("MC_CNodes == {c1,c2}\n")
        run.apply_parameters({"MC_CNodes": "{c1,c2,c3}"})
        assert "MC_CNodes == {c1,c2,c3}" in model.read_text()
    finally:
        run.WORKSPACE = old


def test_updates_two_definitions_in_one_run():
    import tempfile
    import sys
    from pathlib import Path
    from unittest.mock import patch

    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "Model.tla"
        path.write_text(
            "MCTBlocks == 4\nMaxEpoch == 2\nMC_Epochs == -1..MaxEpoch\nMC_Heights == -1..(MCTBlocks - 1)\n"
        )
        sys.path.insert(
            0, str(Path(__file__).resolve().parents[1] / "verifiers" / "tlc")
        )
        import run

        with patch.object(run, "WORKSPACE", Path(folder)):
            run.apply_parameters({"MCTBlocks": 5, "MaxEpoch": 2})
        content = path.read_text()
        assert "MCTBlocks == 5" in content
        assert "MaxEpoch == 2" in content
        assert "MC_Epochs == -1..MaxEpoch" in content
        assert "MC_Heights == -1..(MCTBlocks - 1)" in content


def test_updates_quoted_node_sets_and_nested_quorums():
    import tempfile
    from pathlib import Path
    from unittest.mock import patch
    import run

    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "Model.tla"
        path.write_text(
            'MC_CNodes == {"c1", "c2", "c3"}\nMC_Quorums == {{"c1", "c2", "f1"}}\n'
        )
        with patch.object(run, "WORKSPACE", Path(folder)):
            run.apply_parameters(
                {
                    "MC_CNodes": '{"c1", "c2"}',
                    "MC_Quorums": '{{"c1", "c2", "f1"}, {"c1", "c3", "f1"}}',
                }
            )
        content = path.read_text()
        assert 'MC_CNodes == {"c1", "c2"}' in content
        assert 'MC_Quorums == {{"c1", "c2", "f1"}, {"c1", "c3", "f1"}}' in content


def test_simulation_completed_without_violation():
    output = """TLC2 Version 2.19
Running Random Simulation with seed 8451835890844624083 with 1 worker on 2 cores.
Starting... (2026-11-12 06:40:56)
Computed 1 initial states...
Progress: 301 states checked.
Finished in 00s at (2026-11-12 06:40:56)
"""
    from run import exploration_metrics

    result = parse_result(output, 0, "simulate")
    assert result["status"] == "succeeded"
    assert result["metrics"]["states_checked"] == 301
    assert "not establish" in result["summary"]
    assert (
        exploration_metrics("Progress: 1,234 states checked.")["states_checked"] == 1234
    )


def test_simulation_not_successful_if_error_or_nonzero():
    output = """Running Random Simulation with seed 42
Error: Spec evaluation failed
Finished in 00s at (2026-11-12 06:40:56)
"""
    assert parse_result(output, 0, "simulate")["status"] == "failed"
    output = "Running Random Simulation with seed 42\nFinished in 00s at (2026-11-12 06:40:56)"
    assert parse_result(output, 1, "simulate")["status"] == "failed"
    assert parse_result(output, 0, "modelcheck")["status"] == "failed"


def test_simulation_violation_not_overwritten():
    output = r"""Running Random Simulation with seed 42
Error: Invariant Nonnegative is violated.
State 1: <Initial predicate>
/\ x = 0
State 2: <Fault>
/\ x = -1
Finished in 00s at (2026-11-12 06:40:56)
"""
    result = parse_result(output, 0, "simulate")
    assert result["status"] == "violated"
    assert result["failure"]["property"] == "Nonnegative"
