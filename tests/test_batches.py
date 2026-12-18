import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "controller"))
from batches import expand_runs, safe_path


def test_multiple_configs_and_epochs():
    verification = {
        "entrypoint": "models/MultipleActiveRounds.tla",
        "configs": ["rounds.cfg", "inductive.cfg"],
        "sweeps": {"MaxEpoch": {"start": 1, "stop": 10, "step": 1}},
    }
    runs = expand_runs(verification)
    assert len(runs) == 20
    assert runs[0]["config"] == "rounds.cfg"
    assert runs[0]["parameters"] == {"MaxEpoch": 1}
    assert runs[-1]["config"] == "inductive.cfg"
    assert runs[-1]["parameters"] == {"MaxEpoch": 10}


def test_reject_path_traversal():
    for path in ("../../tmp/file.cfg", "/etc/passwd", "a\\..\\x.cfg"):
        try:
            safe_path(path)
            raise AssertionError("Path accepted: " + path)
        except ValueError:
            pass


def test_limit():
    try:
        expand_runs(
            {
                "entrypoint": "Model.tla",
                "configs": ["a.cfg", "b.cfg"],
                "sweeps": {"MaxEpoch": {"start": 1, "stop": 60}},
            }
        )
        raise AssertionError("Expected invalid batch size")
    except ValueError:
        pass


def test_explicit_set_sweep():
    runs = expand_runs(
        {
            "entrypoint": "Model.tla",
            "configs": ["check.cfg"],
            "sweeps": {"MC_CNodes": {"values": ["{c1,c2}", "{c1,c2,c3}"]}},
        }
    )
    assert [run["parameters"]["MC_CNodes"] for run in runs] == ["{c1,c2}", "{c1,c2,c3}"]


def test_multiple_models():
    verification = {
        "cases": [
            {
                "entrypoint": "MultipleActiveRounds.tla",
                "configs": ["roundsA.cfg", "roundsB.cfg"],
            },
            {"entrypoint": "InductiveRounds.tla", "configs": ["inductive.cfg"]},
        ],
        "sweeps": {"MaxEpoch": {"start": 1, "stop": 3}},
    }
    runs = expand_runs(verification)
    assert len(runs) == 9
    assert runs[0]["entrypoint"] == "MultipleActiveRounds.tla"
    assert runs[-1]["entrypoint"] == "InductiveRounds.tla"


def test_paired_parameter_sets():
    runs = expand_runs(
        {
            "entrypoint": "MultipleActiveRounds.tla",
            "configs": ["Main.cfg"],
            "parameter_sets": [
                {"MCTBlocks": 2, "MaxEpoch": 1},
                {"MCTBlocks": 5, "MaxEpoch": 2},
            ],
        }
    )
    assert len(runs) == 2
    assert [run["parameters"] for run in runs] == [
        {"MCTBlocks": 2, "MaxEpoch": 1},
        {"MCTBlocks": 5, "MaxEpoch": 2},
    ]


def test_two_independent_ranges():
    runs = expand_runs(
        {
            "entrypoint": "MultipleActiveRounds.tla",
            "sweeps": {
                "MCTBlocks": {"start": 2, "stop": 3},
                "MaxEpoch": {"start": 1, "stop": 2},
            },
        }
    )
    assert len(runs) == 4
    assert [r["parameters"] for r in runs] == [
        {"MCTBlocks": 2, "MaxEpoch": 1},
        {"MCTBlocks": 2, "MaxEpoch": 2},
        {"MCTBlocks": 3, "MaxEpoch": 1},
        {"MCTBlocks": 3, "MaxEpoch": 2},
    ]


def test_pairs_and_independent_sweep():
    runs = expand_runs(
        {
            "entrypoint": "MultipleActiveRounds.tla",
            "configs": ["Normal.cfg", "Inductive.cfg"],
            "parameter_sets": [
                {"MCTBlocks": 2, "MaxEpoch": 1},
                {"MCTBlocks": 5, "MaxEpoch": 2},
            ],
            "sweeps": {"MC_FNodes": {"values": ['{"f1"}', '{"f1", "f2"}']}},
        }
    )
    assert len(runs) == 8
    assert runs[0]["parameters"] == {
        "MCTBlocks": 2,
        "MaxEpoch": 1,
        "MC_FNodes": '{"f1"}',
    }
    assert runs[-1]["parameters"] == {
        "MCTBlocks": 5,
        "MaxEpoch": 2,
        "MC_FNodes": '{"f1", "f2"}',
    }


def test_sweep_values_can_be_an_array():
    runs = expand_runs({"entrypoint": "Model.tla", "sweeps": {"MaxEpoch": [1, 5, 10]}})
    assert [r["parameters"]["MaxEpoch"] for r in runs] == [1, 5, 10]


def test_reject_same_name_in_pairs_and_sweeps():
    import pytest

    with pytest.raises(ValueError, match="both parameter_sets and sweeps"):
        expand_runs(
            {
                "entrypoint": "Model.tla",
                "parameter_sets": [{"MaxEpoch": 2}],
                "sweeps": {"MaxEpoch": [1, 2]},
            }
        )


def test_limit_multiplied_before_expansion():
    import pytest

    with pytest.raises(ValueError, match="Too many runs"):
        expand_runs(
            {
                "entrypoint": "Model.tla",
                "sweeps": {
                    "One": {"start": 1, "stop": 100},
                    "Two": {"start": 1, "stop": 100},
                    "Three": {"start": 1, "stop": 100},
                },
            }
        )


def test_nested_quoted_tla_sets():
    from batches import parameter_literal

    assert parameter_literal('{"c1", "c2", "c3"}') == '{"c1", "c2", "c3"}'
    expression = '{{"c1", "c2", "f1"}, {"c2", "c3", "f1"}}'
    assert parameter_literal(expression) == expression


def test_reject_unsafe_parameter_expression():
    import pytest
    from batches import parameter_literal

    for value in [
        "{a}\nNext == TRUE",
        '{"a"',
        "{a} == TRUE",
        "{a,}",
        "{a,,b}",
        "a + b",
        "{a}\\x00",
    ]:
        with pytest.raises(ValueError):
            parameter_literal(value)
